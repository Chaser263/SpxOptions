"""Live signal runner using schwabdev streaming.

Streams SPY 1-min candles via schwabdev.Stream (websocket), generates
ema_pullback_htf signals, and places 0DTE option orders via Schwab.

Based on schwabdev patterns from https://github.com/tylerebowers/Schwabdev
See: docs/examples/stream_demo.py, docs/examples/extra/processing_streaming_data.py

Usage:
    python scripts/03_live_runner.py              # paper mode (default)
    python scripts/03_live_runner.py --live        # real orders
    python scripts/03_live_runner.py --dry-run     # compute signals only, no orders
"""
from __future__ import annotations

import argparse
import json
import logging
import time
import threading
from datetime import datetime

import pandas as pd
import schwabdev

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

# schwabdev CHART_EQUITY field indices (from schwabdev/translate.py, corrected mapping):
# 0=key, 1=Sequence, 2=Open, 3=High, 4=Low, 5=Close, 6=Volume, 7=Chart Time, 8=Chart Day
CE_OPEN = "2"
CE_HIGH = "3"
CE_LOW = "4"
CE_CLOSE = "5"
CE_VOLUME = "6"
CE_CHART_TIME = "7"


class LiveRunner:
    """Stream SPY 1-min candles, maintain bar buffer, fire signals."""

    def __init__(self, broker: SchwabBroker, underlying: str = "SPY"):
        self.broker = broker
        self.underlying = underlying
        self.bars: pd.DataFrame = pd.DataFrame()
        self.last_signal_time: pd.Timestamp | None = None
        self._dry_run = False
        # Shared message buffer (schwabdev pattern from processing_streaming_data.py)
        self._message_buffer: list[str] = []

    # ---- data ----

    def bootstrap_bars(self):
        """Fetch recent intraday bars via price_history to seed the EMA buffer."""
        log.info("Bootstrapping bars via price_history...")
        resp = self.broker._client.price_history(
            self.underlying,
            periodType="day",
            period="5",
            frequencyType="minute",
            frequency=1,
            needExtendedHoursData=False,
        )
        resp.raise_for_status()
        data = resp.json()
        candles = data.get("candles", [])
        if not candles:
            log.warning("No candles returned from price_history")
            return

        df = pd.DataFrame(candles)
        df["timestamp"] = pd.to_datetime(df["datetime"], unit="ms", utc=True).dt.tz_convert(
            "America/New_York"
        )
        for col in ("volume", "vwap", "trades"):
            if col not in df.columns:
                df[col] = 0
        self.bars = df.set_index("timestamp")[
            ["open", "high", "low", "close", "volume", "vwap", "trades"]
        ].sort_index()
        log.info("Bootstrapped %d bars (%s .. %s)",
                 len(self.bars), self.bars.index[0], self.bars.index[-1])

    def _stream_response_handler(self, message: str):
        """Buffer incoming stream messages (schwabdev pattern: don't process in handler)."""
        self._message_buffer.append(message)

    def _process_buffer(self):
        """Drain the message buffer and append new candles to self.bars."""
        while self._message_buffer:
            raw = self._message_buffer.pop(0)
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            for rtype, services in msg.items():
                if rtype == "data":
                    for service in services:
                        if service.get("service") != "CHART_EQUITY":
                            continue
                        for content in service.get("content", []):
                            symbol = content.get("key", "")
                            if symbol != self.underlying:
                                continue
                            ts_ms = content.get(CE_CHART_TIME)
                            if ts_ms is None:
                                continue
                            ts = pd.Timestamp(ts_ms, unit="ms", tz="UTC").tz_convert(
                                "America/New_York"
                            )
                            row = {
                                "open": float(content.get(CE_OPEN, 0)),
                                "high": float(content.get(CE_HIGH, 0)),
                                "low": float(content.get(CE_LOW, 0)),
                                "close": float(content.get(CE_CLOSE, 0)),
                                "volume": float(content.get(CE_VOLUME, 0)),
                                "vwap": 0,
                                "trades": 0,
                            }
                            new_bar = pd.DataFrame(
                                [row],
                                index=pd.DatetimeIndex([ts], name="timestamp"),
                            )
                            self.bars = pd.concat([self.bars, new_bar])
                            self.bars = self.bars[
                                ~self.bars.index.duplicated(keep="last")
                            ].sort_index()

                            # Keep buffer manageable
                            if len(self.bars) > 500:
                                self.bars = self.bars.iloc[-500:]

                            log.debug("Bar: %s  C=%.2f", ts, row["close"])

                elif rtype == "notify":
                    pass  # heartbeat
                elif rtype == "response":
                    pass  # login/subscription ack

    # ---- signal ----

    def check_signal(self, bars: pd.DataFrame) -> tuple[int, str] | None:
        """Check if the latest bar triggers an ema_pullback_htf signal."""
        if len(bars) < SIGNAL_CONFIG.ema_period + 10:
            return None

        cfg = SIGNAL_CONFIG
        close = bars["close"]

        e = ema(close, cfg.ema_period)
        slope = e.diff(cfg.ema_slope_window)
        prev_close = close.shift(1)
        prev_ema = e.shift(1)

        long_pullback = (slope > 0) & (prev_close < prev_ema) & (close >= e)
        short_pullback = (slope < 0) & (prev_close > prev_ema) & (close <= e)

        tf_bars = resample(bars, cfg.htf_timeframe)
        htf_ema = ema(tf_bars["close"], cfg.htf_ema_period)
        htf_ema_1min = htf_ema.reindex(bars.index, method="ffill")

        long_signal = long_pullback & (close > htf_ema_1min)
        short_signal = short_pullback & (close < htf_ema_1min)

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

    # ---- execution ----

    def execute_signal(self, direction: int, reason: str) -> dict | None:
        """Look up ATM 0DTE option, size position, place order."""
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
            log.warning("Cannot afford 1 contract at $%.2f (budget $%.0f)",
                        cost_per_contract, ALLOC_PER_TRADE)
            return None

        entry_order = build_option_order(
            option_symbol=opt["symbol"],
            quantity=n_contracts,
            action="BUY_TO_OPEN",
            order_type="LIMIT",
            limit_price=opt["ask"],
        )

        log.info(
            "SIGNAL: %s | %s strike=%.0f | %d cts @ $%.2f mid | total $%.0f",
            reason, opt["symbol"], opt["strike"], n_contracts, mid_price,
            cost_per_contract * n_contracts,
        )

        result = self.broker.place_order(entry_order)

        pt_price = mid_price * (1 + PROFIT_TARGET_PCT)
        sl_price = mid_price * (1 - STOP_LOSS_PCT)

        bracket = build_oco_bracket(
            option_symbol=opt["symbol"],
            quantity=n_contracts,
            profit_target_price=pt_price,
            stop_loss_price=sl_price,
        )

        if self.broker.paper:
            log.info("[PAPER] Entry + bracket: PT=$%.2f SL=$%.2f", pt_price, sl_price)
        elif result.get("order_id"):
            log.info("Entry placed (order_id=%s). Bracket ready: PT=$%.2f SL=$%.2f",
                     result["order_id"], pt_price, sl_price)

        return {
            "entry": result,
            "option": opt,
            "contracts": n_contracts,
            "bracket": bracket,
        }

    # ---- main loop ----

    def run_loop(self, dry_run: bool = False):
        """Start streaming and process signals."""
        self._dry_run = dry_run
        mode = "DRY-RUN" if dry_run else ("PAPER" if self.broker.paper else "LIVE")
        log.info("Starting LiveRunner: %s mode, underlying=%s", mode, self.underlying)
        log.info("Config: PT=%.0f%% SL=%.0f%% alloc=$%.0f cooldown=%dmin",
                 PROFIT_TARGET_PCT * 100, STOP_LOSS_PCT * 100,
                 ALLOC_PER_TRADE, SIGNAL_CONFIG.cooldown_minutes)

        # Bootstrap historical bars for EMA warm-up
        self.bootstrap_bars()

        # Start streaming 1-min candles (schwabdev pattern)
        streamer = self.broker.streamer
        streamer.start(self._stream_response_handler)

        # Subscribe to CHART_EQUITY for 1-min candles
        # Fields: 0=key, 1=seq, 2=open, 3=high, 4=low, 5=close, 6=volume, 7=chart_time, 8=chart_day
        streamer.send(streamer.chart_equity(self.underlying, "0,1,2,3,4,5,6,7,8"))
        log.info("Subscribed to %s CHART_EQUITY stream", self.underlying)

        # Consumer loop (schwabdev pattern: process buffer in main thread)
        try:
            while True:
                self._process_buffer()

                # After processing new bars, check for signals
                if not self.bars.empty and len(self.bars) >= SIGNAL_CONFIG.ema_period + 10:
                    signal = self.check_signal(self.bars)
                    if signal:
                        direction, reason = signal
                        log.info("Signal detected: %s (dir=%+d)", reason, direction)
                        self.last_signal_time = self.bars.index[-1]

                        if not dry_run:
                            self.execute_signal(direction, reason)
                        else:
                            log.info("[DRY-RUN] Would execute %s", reason)

                time.sleep(0.5)

        except KeyboardInterrupt:
            log.info("Shutting down...")
            streamer.stop()


def main():
    parser = argparse.ArgumentParser(description="Live SPY 0DTE signal runner")
    parser.add_argument("--live", action="store_true",
                        help="Place real orders (default: paper)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Signals only, no order calls at all")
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
