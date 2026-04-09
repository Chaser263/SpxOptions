"""Exponential Moving Average."""
from __future__ import annotations

import pandas as pd


def ema(close: pd.Series, period: int = 100) -> pd.Series:
    return close.ewm(span=period, adjust=False, min_periods=period).mean()
