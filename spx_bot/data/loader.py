"""Loading, caching, and resampling of minute bar data."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..config import DATA_DIR


def cache_path(ticker: str) -> Path:
    safe = ticker.replace(":", "_")
    return DATA_DIR / f"{safe}_1min.parquet"


def save_minute_bars(df: pd.DataFrame, ticker: str) -> Path:
    path = cache_path(ticker)
    df.to_parquet(path)
    return path


def load_minute_bars(ticker: str) -> pd.DataFrame:
    path = cache_path(ticker)
    if not path.exists():
        raise FileNotFoundError(
            f"No cached data for {ticker} at {path}. "
            f"Run scripts/01_fetch_data.py first."
        )
    df = pd.read_parquet(path)
    # ensure tz-aware ET index
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC").tz_convert("America/New_York")
    return df


def restrict_to_rth(df: pd.DataFrame) -> pd.DataFrame:
    """Regular trading hours: 09:30 - 16:00 ET, Mon-Fri."""
    df = df.between_time("09:30", "15:59")
    df = df[df.index.dayofweek < 5]
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Resample 1-min bars to a coarser timeframe. rule e.g. '14min', '30min'."""
    agg = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }
    cols = [c for c in agg if c in df.columns]
    out = df[cols].resample(rule, label="right", closed="right").agg({c: agg[c] for c in cols})
    return out.dropna(subset=["close"])
