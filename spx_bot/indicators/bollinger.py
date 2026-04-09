"""Bollinger Bands."""
from __future__ import annotations

import pandas as pd


def bollinger_bands(
    close: pd.Series, period: int = 14, num_std: float = 2.0
) -> pd.DataFrame:
    """Return DataFrame with columns: middle, upper, lower, bandwidth, percent_b."""
    middle = close.rolling(period, min_periods=period).mean()
    std = close.rolling(period, min_periods=period).std(ddof=0)
    upper = middle + num_std * std
    lower = middle - num_std * std
    bandwidth = (upper - lower) / middle
    percent_b = (close - lower) / (upper - lower)
    return pd.DataFrame(
        {
            "middle": middle,
            "upper": upper,
            "lower": lower,
            "bandwidth": bandwidth,
            "percent_b": percent_b,
        }
    )
