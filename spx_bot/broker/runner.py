"""Live signal runner: monitors SPY 1-min bars, generates ema_pullback_htf signals,
and places 0DTE option orders via Schwab.

Usage:
    python -m spx_bot.broker.runner              # paper mode (default)
    python -m spx_bot.broker.runner --live        # real orders
    python -m spx_bot.broker.runner --dry-run     # compute signals only, no orders
"""
from __future__ import annotations

import argparse
import logging
import math
import time
from datetime import date, datetime, timedelta

import pandas as pd

from ..config import settings
from ..indicators import ema
from ..data.loader import resample
from ..backtest.signals import SignalConfig
from .schwab_client import SchwabBroker
from .order_builder import build_option_order, build_oco_bracket

log = logging.getLogger(__name__)

# Validated config: ema_pullback + htf15_20, PT 1.0 / SL 0.5 / hold 30
SIGNAL_CONFIG = SignalConfig(
    name="ema_pullback_htf",
    ema_period=100,
    ema_slope_window=10,
    htf_timeframe="15min",
    htf_ema_period=20,
    cooldown_minutes=30,
    latest_entry_hhmm="15:00",
    earliest_entry_hhmm="09:45",
)

PROFIT_TARGET_PCT = 1.0   # +100% of premium
STOP_LOSS_PCT = 0.5       # -50% of premium
ALLOC_PER_TRADE = 500.0   # $500 per signal (~$5K / 10 signals per week)
POLL_INTERVAL_SEC = 60    # check every minute


class LiveRunner:
    """Poll SPY price, maintain a rolling 1-min bar buffer, fire signals."""

    def __init__(self, broker: SchwabBroker, underlying: str = "SPY"):
        self.broker = broker
        self.underlying = underlying
        self.bars: pd.DataFrame = pd.DataFrame()
        self.last_signal_time: pd.Timestamp | None = None

    def fetch_intraday_bars(self) -> pd.DataFrame:
        """Fetch today's 1-min bars from Schwab price_history."""
        resp = self.broker._client.price_history(
            self.underlying,
            periodType="day",
            period="1",
            frequencyType="minute",
            frequency=1,
            needExtendedHoursData=False,
        )
        resp.raise_for_status()
        data = resp.json()
        candles = data.get("candles", [])
        if not candles:
            return pd.DataFrame()

        df = pd.DataFrame(candles)
        df["timestamp"] = pd.to_datetime(df["datetime"], unit="ms", utc=True).dt.tz_convert(
            "America/New_York"
        )
        df = df.rename(columns={"open": "open", "high": "high", "low": "low", "close": "close"})
        # Schwab may not return volume for all, fill with 0
        for col in ("volume", "vwap", "trades"):
            if col not in df.columns:
                df[col] = 0
        df = df.set_index("timestamp")[["open", "high", "low", "close", "volume", "vwap", "trades"]]
        return df.sort_index()

    def check_signal(self, bars: pd.DataFrame) -> tuple[int, str] | None:
        """Check if the latest bar triggers an ema_pullback_htf signal.

        Returns (direction, reason) or None.
        """
        if len(bars) < SIGNAL_CONFIG.ema_period + 10:
            return None

        cfg = SIGNAL_CONFIG
        close = bars["close"]

        # 1-min EMA(100) pullback detection
        e = ema(close, cfg.ema_period)
        slope = e.diff(cfg.ema_slope_window)
        prev_close = close.shift(1)
        prev_ema = e.shift(1)

        long_pullback = (slope > 0) & (prev_close < prev_ema) & (close >= e)
        short_pullback = (slope < 0) & (prev_close > prev_ema) & (close <= e)

        # HTF 15-min EMA(20) filter
        tf_bars = resample(bars, cfg.htf_timeframe)
        htf_ema = ema(tf_bars["close"], cfg.htf_ema_period)
        htf_ema_1min = htf_ema.reindex(bars.index, method="ffill")

        long_htf = close > htf_ema_1min
        short_htf = close < htf_ema_1min

        long_signal = long_pullback & long_htf
        short_signal = short_pullback & short_htf

        # Check the last bar only
        last_ts = bars.index[-1]

        # Time filter
        t = last_ts.time()
        from datetime import time as dtime
        eh, em = (int(x) for x in cfg.earliest_entry_hhmm.split(":"))
        lh, lm = (int(x) for x in cfg.latest_entry_hhmm.split(":"))
        if not (dtime(eh, em) <= t <= dtime(lh, lm)):
            return None

        # Cooldown
        if self.last_signal_time is not None:
            elapsed = (last_ts - self.last_signal_time).total_seconds()
            if elapsed < cfg.cooldown_minutes * 60:
                return None

        if long_signal.iloc[-1]:
            return (1, "ema_pullback_htf_long")
        if short_signal.iloc[-1]:
            return (-1, "ema_pullback_htf_short")

        return None

    def execute_signal(self, direction: int, reason: str) -> dict | None:
        """Look up ATM 0DTE option, size position, place order + bracket."""
        try:
            opt = self.broker.get_0dte_atm_option(self.underlying, direction)
        except RuntimeError as e:
            log.error("Could not find 0DTE option: %s", e)
            return None

        mid_price = opt["mid"]
        if mid_price <= 0.01:
            log.warning("Option mid price too low ($%.2f), skipping", mid_price)
            return None

        cost_per_contract = mid_price * 100
        n_contracts = int(ALLOC_PER_TRADE // cost_per_contract)
        if n_contracts < 1:
            log.warning("Cannot afford 1 contract at $%.2f (budget $%.0f)", cost_per_contract, ALLOC_PER_TRADE)
            return None

        # Entry order
        entry_order = build_option_order(
            option_symbol=opt["symbol"],
            quantity=n_contracts,
            action="BUY_TO_OPEN",
            order_type="LIMIT",
            limit_price=opt["ask"],  # willing to pay ask for fill certainty
        )

        log.info(
            "SIGNAL: %s | %s strike=%.0f | %d contracts @ $%.2f | total $%.0f",
            reason, opt["symbol"], opt["strike"], n_contracts, mid_price, cost_per_contract * n_contracts,
        )

        result = self.broker.place_order(entry_order)

        # Build bracket for exit management
        pt_price = mid_price * (1 + PROFIT_TARGET_PCT)
        sl_price = mid_price * (1 - STOP_LOSS_PCT)

        bracket = build_oco_bracket(
            option_symbol=opt["symbol"],
            quantity=n_contracts,
            profit_target_price=pt_price,
            stop_loss_price=sl_price,
        )

        if not self.broker.paper and result.get("order_id"):
            # In live mode, place the bracket after entry fills
            # For now, log it — proper fill-monitoring would go here
            log.info("Bracket ready: PT=$%.2f SL=$%.2f (place after fill)", pt_price, sl_price)

        if self.broker.paper:
            log.info("[PAPER] Bracket: PT=$%.2f SL=$%.2f", pt_price, sl_price)

        return {
            "entry": result,
            "option": opt,
            "contracts": n_contracts,
            "bracket": bracket,
        }

    def run_loop(self, dry_run: bool = False):
        """Main polling loop. Runs during market hours."""
        log.info("Starting LiveRunner: %s mode, underlying=%s",
                 "PAPER" if self.broker.paper else "LIVE", self.underlying)
        log.info("Config: PT=%.0f%% SL=%.0f%% alloc=$%.0f cooldown=%dmin",
                 PROFIT_TARGET_PCT * 100, STOP_LOSS_PCT * 100,
                 ALLOC_PER_TRADE, SIGNAL_CONFIG.cooldown_minutes)

        while True:
            now = datetime.now()
            # Only run during market hours (roughly 9:30-16:00 ET)
            hour_min = now.hour * 100 + now.minute
            if hour_min < 930 or hour_min > 1600:
                log.debug("Outside market hours, sleeping 60s")
                time.sleep(60)
                continue

            try:
                bars = self.fetch_intraday_bars()
                if bars.empty:
                    log.debug("No bars yet")
                    time.sleep(POLL_INTERVAL_SEC)
                    continue

                signal = self.check_signal(bars)
                if signal:
                    direction, reason = signal
                    log.info("Signal detected: %s (dir=%+d)", reason, direction)
                    self.last_signal_time = bars.index[-1]

                    if not dry_run:
                        self.execute_signal(direction, reason)
                    else:
                        log.info("[DRY-RUN] Would execute %s", reason)

            except Exception:
                log.exception("Error in run loop")

            time.sleep(POLL_INTERVAL_SEC)


def main():
    parser = argparse.ArgumentParser(description="Live SPY 0DTE signal runner")
    parser.add_argument("--live", action="store_true", help="Place real orders (default: paper)")
    parser.add_argument("--dry-run", action="store_true", help="Signals only, no orders at all")
    parser.add_argument("--underlying", default="SPY")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    broker = SchwabBroker(paper=not args.live)
    runner = LiveRunner(broker, underlying=args.underlying)
    runner.run_loop(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
