"""Black-Scholes pricing and simulated trade P&L.

For 0DTE/short-dated SPX options we estimate entry & exit premium using BS.
Inputs needed:
  - spot at entry, spot at exit
  - strike (we use ATM at entry)
  - time to expiry (minutes until 16:00 ET)
  - implied volatility (we use a rough regime estimate derived from recent realized vol)
  - risk-free rate (constant ~5%)
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import norm


RISK_FREE_RATE = 0.05
SECONDS_PER_YEAR = 365 * 24 * 3600


def bs_price(
    spot: float,
    strike: float,
    tte_years: float,
    iv: float,
    r: float = RISK_FREE_RATE,
    option_type: str = "call",
) -> float:
    """Black-Scholes price for European option (no dividends)."""
    if tte_years <= 0 or iv <= 0:
        intrinsic = max(spot - strike, 0) if option_type == "call" else max(strike - spot, 0)
        return intrinsic
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * tte_years) / (iv * math.sqrt(tte_years))
    d2 = d1 - iv * math.sqrt(tte_years)
    if option_type == "call":
        return spot * norm.cdf(d1) - strike * math.exp(-r * tte_years) * norm.cdf(d2)
    else:
        return strike * math.exp(-r * tte_years) * norm.cdf(-d2) - spot * norm.cdf(-d1)


def realized_vol_annualized(closes: pd.Series, lookback_minutes: int = 390) -> pd.Series:
    """Rolling realized vol from 1-min log returns, annualized."""
    rets = np.log(closes / closes.shift(1))
    # 390 min per trading day, 252 days per year
    vol = rets.rolling(lookback_minutes, min_periods=60).std() * math.sqrt(252 * 390)
    return vol


@dataclass
class TradeResult:
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    direction: int           # +1 call, -1 put
    entry_spot: float
    exit_spot: float
    strike: float
    entry_premium: float
    exit_premium: float
    iv_used: float
    pnl_per_contract: float  # dollars per contract (premium * 100 multiplier)
    pnl_pct: float           # as fraction of entry premium
    exit_reason: str
    friction_per_contract: float = 0.0  # total friction deducted (slippage + commission)


def simulate_trade_pnl(
    entry_time: pd.Timestamp,
    direction: int,
    bars_1min: pd.DataFrame,
    iv_series: pd.Series,
    # risk management
    profit_target_pct: float = 1.0,   # +100% of premium
    stop_loss_pct: float = 0.5,       # -50% of premium
    max_hold_minutes: int = 60,
    option_multiplier: int = 100,
    # friction: per-contract, per-side costs
    slippage_per_side: float = 0.0,   # dollars per contract per side (e.g. 0.05)
    commission_per_side: float = 0.0, # dollars per contract per side (e.g. 0.65)
) -> TradeResult | None:
    """Walk forward from entry_time and simulate exit under BS pricing.

    Strike = ATM at entry (rounded to nearest dollar for SPX / nearest 1 for SPY).
    Expiry = 16:00 ET same day (0DTE).
    """
    if entry_time not in bars_1min.index:
        return None
    entry_bar = bars_1min.loc[entry_time]
    spot = float(entry_bar["close"])

    # 0DTE: time to expiry in years
    expiry = entry_time.replace(hour=16, minute=0, second=0, microsecond=0)
    tte_sec = max((expiry - entry_time).total_seconds(), 60.0)
    tte_years = tte_sec / SECONDS_PER_YEAR

    iv = float(iv_series.loc[:entry_time].iloc[-1]) if len(iv_series.loc[:entry_time]) else 0.15
    if not np.isfinite(iv) or iv <= 0:
        iv = 0.15

    # SPX strikes step in 5-dollar increments (roughly); SPY in 1-dollar.
    # Round to nearest 5 if spot > 1000 (SPX-like), else nearest 1 (SPY-like).
    strike = round(spot / 5) * 5 if spot > 1000 else round(spot)
    option_type = "call" if direction == 1 else "put"
    entry_premium = bs_price(spot, strike, tte_years, iv, option_type=option_type)
    if entry_premium <= 0.01:
        return None

    # Round-trip friction: 2 sides × (slippage + commission) per contract
    friction = 2 * (slippage_per_side + commission_per_side)

    def _result(ts, cur_spot, premium, reason):
        raw_pnl = (premium - entry_premium) * option_multiplier
        pnl_pct = (premium - entry_premium) / entry_premium
        return TradeResult(
            entry_time, ts, direction, spot, cur_spot, strike,
            entry_premium, premium, iv,
            raw_pnl - friction,
            pnl_pct, reason, friction,
        )

    # Walk forward minute by minute
    forward = bars_1min.loc[entry_time:].iloc[1 : max_hold_minutes + 1]
    if forward.empty:
        return None

    for ts, row in forward.iterrows():
        cur_spot = float(row["close"])
        cur_tte_sec = max((expiry - ts).total_seconds(), 60.0)
        cur_tte_years = cur_tte_sec / SECONDS_PER_YEAR
        premium = bs_price(cur_spot, strike, cur_tte_years, iv, option_type=option_type)
        pnl_pct = (premium - entry_premium) / entry_premium

        if pnl_pct >= profit_target_pct:
            return _result(ts, cur_spot, premium, "profit_target")
        if pnl_pct <= -stop_loss_pct:
            return _result(ts, cur_spot, premium, "stop_loss")
        if ts >= expiry - pd.Timedelta(minutes=1):
            return _result(ts, cur_spot, premium, "expiry")

    # Time-based exit
    ts = forward.index[-1]
    cur_spot = float(forward.iloc[-1]["close"])
    cur_tte_sec = max((expiry - ts).total_seconds(), 60.0)
    cur_tte_years = cur_tte_sec / SECONDS_PER_YEAR
    premium = bs_price(cur_spot, strike, cur_tte_years, iv, option_type=option_type)
    return _result(ts, cur_spot, premium, "time_exit")
