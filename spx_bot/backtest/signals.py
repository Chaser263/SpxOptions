"""Signal generation for BB / RSI / EMA and combinations.

Signals produced here are *candidate entries*: timestamp + direction (+1 long / -1 short).
They are intraday-only and cleaned so that rapid-fire repeats are filtered by a cooldown.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from ..indicators import bollinger_bands, ema, rsi
from ..data.loader import resample, restrict_to_rth


SignalName = Literal[
    "bb_mean_reversion",
    "bb_breakout",
    "rsi_reversal",
    "ema_pullback",
    "ema_pullback_htf",
    "bb_rsi_confluence",
    "bb_ema_trend",
    "rsi_ema_trend",
    "triple_confluence",
]


@dataclass
class SignalConfig:
    name: SignalName
    # Bollinger
    bb_timeframe: str = "14min"
    bb_period: int = 14
    bb_std: float = 2.0
    # RSI
    rsi_timeframe: str = "30min"
    rsi_period: int = 14
    rsi_oversold: float = 30.0
    rsi_overbought: float = 70.0
    # EMA
    ema_timeframe: str = "1min"
    ema_period: int = 100
    ema_slope_window: int = 10  # bars to measure slope for trend direction
    # Higher-timeframe EMA trend filter (used by ema_pullback_htf)
    htf_timeframe: str = "15min"
    htf_ema_period: int = 20
    # Entry filtering
    cooldown_minutes: int = 30
    require_rth: bool = True
    # Entry window (blocks trades too close to close for 0DTE backtests)
    latest_entry_hhmm: str = "15:00"
    earliest_entry_hhmm: str = "09:45"

    # free-form extras
    extras: dict = field(default_factory=dict)


def generate_signals(bars_1min: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    """Return DataFrame indexed by entry timestamp with columns: direction, reason.

    direction: +1 long (buy call), -1 short (buy put).
    """
    if cfg.require_rth:
        bars_1min = restrict_to_rth(bars_1min)

    if cfg.name == "bb_mean_reversion":
        sig = _bb_mean_reversion(bars_1min, cfg)
    elif cfg.name == "bb_breakout":
        sig = _bb_breakout(bars_1min, cfg)
    elif cfg.name == "rsi_reversal":
        sig = _rsi_reversal(bars_1min, cfg)
    elif cfg.name == "ema_pullback":
        sig = _ema_pullback(bars_1min, cfg)
    elif cfg.name == "ema_pullback_htf":
        sig = _ema_pullback_htf(bars_1min, cfg)
    elif cfg.name == "bb_rsi_confluence":
        sig = _bb_rsi_confluence(bars_1min, cfg)
    elif cfg.name == "bb_ema_trend":
        sig = _bb_ema_trend(bars_1min, cfg)
    elif cfg.name == "rsi_ema_trend":
        sig = _rsi_ema_trend(bars_1min, cfg)
    elif cfg.name == "triple_confluence":
        sig = _triple_confluence(bars_1min, cfg)
    else:
        raise ValueError(f"Unknown signal: {cfg.name}")

    sig = _apply_time_filter(sig, cfg)
    sig = _apply_cooldown(sig, cfg.cooldown_minutes)
    return sig


# ---------- helpers ----------


def _align_to_1min(series: pd.Series, index_1min: pd.DatetimeIndex) -> pd.Series:
    """Forward-fill a higher-timeframe series onto the 1-min grid."""
    return series.reindex(index_1min, method="ffill")


def _bb_cross(close: pd.Series, bb: pd.DataFrame) -> pd.DataFrame:
    """Detect crosses below lower (bullish reversal) / above upper (bearish reversal)."""
    prev_close = close.shift(1)
    prev_lower = bb["lower"].shift(1)
    prev_upper = bb["upper"].shift(1)
    cross_up_lower = (prev_close < prev_lower) & (close >= bb["lower"])
    cross_down_upper = (prev_close > prev_upper) & (close <= bb["upper"])
    return pd.DataFrame({"cross_up_lower": cross_up_lower, "cross_down_upper": cross_down_upper})


def _apply_time_filter(sig: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    if sig.empty:
        return sig
    t = sig.index.time
    eh, em = (int(x) for x in cfg.earliest_entry_hhmm.split(":"))
    lh, lm = (int(x) for x in cfg.latest_entry_hhmm.split(":"))
    from datetime import time as dtime

    mask = (np.array(t) >= dtime(eh, em)) & (np.array(t) <= dtime(lh, lm))
    return sig[mask]


def _apply_cooldown(sig: pd.DataFrame, minutes: int) -> pd.DataFrame:
    if sig.empty or minutes <= 0:
        return sig
    keep = []
    last_kept = None
    for ts in sig.index:
        if last_kept is None or (ts - last_kept).total_seconds() >= minutes * 60:
            keep.append(ts)
            last_kept = ts
    return sig.loc[keep]


# ---------- individual signals ----------


def _bb_mean_reversion(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    tf_bars = resample(bars, cfg.bb_timeframe)
    bb = bollinger_bands(tf_bars["close"], cfg.bb_period, cfg.bb_std)
    cross = _bb_cross(tf_bars["close"], bb)

    out = pd.DataFrame(index=tf_bars.index)
    out["direction"] = 0
    out.loc[cross["cross_up_lower"], "direction"] = 1
    out.loc[cross["cross_down_upper"], "direction"] = -1
    out["reason"] = "bb_mean_reversion"
    out = out[out["direction"] != 0]
    return out


def _bb_breakout(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    tf_bars = resample(bars, cfg.bb_timeframe)
    bb = bollinger_bands(tf_bars["close"], cfg.bb_period, cfg.bb_std)
    prev_close = tf_bars["close"].shift(1)
    long_break = (prev_close <= bb["upper"].shift(1)) & (tf_bars["close"] > bb["upper"])
    short_break = (prev_close >= bb["lower"].shift(1)) & (tf_bars["close"] < bb["lower"])

    out = pd.DataFrame(index=tf_bars.index)
    out["direction"] = 0
    out.loc[long_break, "direction"] = 1
    out.loc[short_break, "direction"] = -1
    out["reason"] = "bb_breakout"
    return out[out["direction"] != 0]


def _rsi_reversal(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    tf_bars = resample(bars, cfg.rsi_timeframe)
    r = rsi(tf_bars["close"], cfg.rsi_period)
    prev = r.shift(1)
    long_signal = (prev < cfg.rsi_oversold) & (r >= cfg.rsi_oversold)
    short_signal = (prev > cfg.rsi_overbought) & (r <= cfg.rsi_overbought)

    out = pd.DataFrame(index=tf_bars.index)
    out["direction"] = 0
    out.loc[long_signal, "direction"] = 1
    out.loc[short_signal, "direction"] = -1
    out["reason"] = "rsi_reversal"
    return out[out["direction"] != 0]


def _ema_pullback(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    e = ema(bars["close"], cfg.ema_period)
    slope = e.diff(cfg.ema_slope_window)
    close = bars["close"]
    prev_close = close.shift(1)
    prev_ema = e.shift(1)

    # Uptrend pullback: EMA rising, prior bar below EMA, current bar crosses back above
    long_signal = (slope > 0) & (prev_close < prev_ema) & (close >= e)
    # Downtrend pullback
    short_signal = (slope < 0) & (prev_close > prev_ema) & (close <= e)

    out = pd.DataFrame(index=bars.index)
    out["direction"] = 0
    out.loc[long_signal, "direction"] = 1
    out.loc[short_signal, "direction"] = -1
    out["reason"] = "ema_pullback"
    return out[out["direction"] != 0]


def _ema_pullback_htf(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    """EMA pullback filtered by higher-timeframe EMA trend alignment.

    Walk-forward validated on SPY: 48% WR @ PT 1.0/SL 0.5 -> +13pp edge
    over 33.3% breakeven, PF 1.31, ~10 setups/wk, after friction.
    """
    base_sig = _ema_pullback(bars, cfg)
    if base_sig.empty:
        return base_sig

    htf_bars = resample(bars, cfg.htf_timeframe)
    htf_ema = ema(htf_bars["close"], cfg.htf_ema_period)
    htf_ema_1min = _align_to_1min(htf_ema, bars.index)

    close_at_sig = bars["close"].reindex(base_sig.index, method="ffill")
    ema_at_sig = htf_ema_1min.reindex(base_sig.index, method="ffill")

    keep_long = (base_sig["direction"] == 1) & (close_at_sig > ema_at_sig)
    keep_short = (base_sig["direction"] == -1) & (close_at_sig < ema_at_sig)
    out = base_sig[keep_long | keep_short].copy()
    out["reason"] = "ema_pullback_htf"
    return out


# ---------- combinations ----------


def _bb_rsi_confluence(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    bb_sig = _bb_mean_reversion(bars, cfg)
    tf_rsi = resample(bars, cfg.rsi_timeframe)
    r = rsi(tf_rsi["close"], cfg.rsi_period)
    r_on_1min = _align_to_1min(r, bars.index)

    # require RSI in oversold/overbought zone at BB cross timestamp
    rsi_at_sig = r_on_1min.reindex(bb_sig.index, method="ffill")
    keep_long = (bb_sig["direction"] == 1) & (rsi_at_sig < cfg.rsi_oversold + 10)
    keep_short = (bb_sig["direction"] == -1) & (rsi_at_sig > cfg.rsi_overbought - 10)
    keep = keep_long | keep_short
    out = bb_sig[keep].copy()
    out["reason"] = "bb_rsi_confluence"
    return out


def _bb_ema_trend(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    """BB mean-reversion only in the direction of the EMA trend."""
    bb_sig = _bb_mean_reversion(bars, cfg)
    e = ema(bars["close"], cfg.ema_period)
    slope = e.diff(cfg.ema_slope_window)
    slope_at_sig = slope.reindex(bb_sig.index, method="ffill")
    price_vs_ema = (bars["close"] - e).reindex(bb_sig.index, method="ffill")

    keep_long = (bb_sig["direction"] == 1) & (slope_at_sig > 0) & (price_vs_ema > 0)
    keep_short = (bb_sig["direction"] == -1) & (slope_at_sig < 0) & (price_vs_ema < 0)
    out = bb_sig[keep_long | keep_short].copy()
    out["reason"] = "bb_ema_trend"
    return out


def _rsi_ema_trend(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    rsi_sig = _rsi_reversal(bars, cfg)
    e = ema(bars["close"], cfg.ema_period)
    slope = e.diff(cfg.ema_slope_window)
    slope_at_sig = slope.reindex(rsi_sig.index, method="ffill")

    keep_long = (rsi_sig["direction"] == 1) & (slope_at_sig > 0)
    keep_short = (rsi_sig["direction"] == -1) & (slope_at_sig < 0)
    out = rsi_sig[keep_long | keep_short].copy()
    out["reason"] = "rsi_ema_trend"
    return out


def _triple_confluence(bars: pd.DataFrame, cfg: SignalConfig) -> pd.DataFrame:
    """BB cross + RSI zone + EMA trend direction all align."""
    bb_sig = _bb_mean_reversion(bars, cfg)

    tf_rsi = resample(bars, cfg.rsi_timeframe)
    r = rsi(tf_rsi["close"], cfg.rsi_period)
    r_on_1min = _align_to_1min(r, bars.index)
    rsi_at_sig = r_on_1min.reindex(bb_sig.index, method="ffill")

    e = ema(bars["close"], cfg.ema_period)
    slope = e.diff(cfg.ema_slope_window)
    slope_at_sig = slope.reindex(bb_sig.index, method="ffill")

    keep_long = (
        (bb_sig["direction"] == 1)
        & (rsi_at_sig < cfg.rsi_oversold + 10)
        & (slope_at_sig > 0)
    )
    keep_short = (
        (bb_sig["direction"] == -1)
        & (rsi_at_sig > cfg.rsi_overbought - 10)
        & (slope_at_sig < 0)
    )
    out = bb_sig[keep_long | keep_short].copy()
    out["reason"] = "triple_confluence"
    return out
