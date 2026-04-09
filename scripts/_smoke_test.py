"""Smoke test the backtest with synthetic data - no API key required.

Generates fake but realistic-looking 1-min bars, runs one signal, prints summary.
Delete or ignore once real data is loaded.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spx_bot.backtest import SignalConfig, run_backtest, summarize


def synthetic_bars(days: int = 30, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2026-01-02 09:30", tz="America/New_York")
    rows = []
    price = 500.0
    for d in range(days):
        day_start = start + pd.Timedelta(days=d)
        if day_start.dayofweek >= 5:
            continue
        for m in range(390):  # 09:30 - 16:00
            ts = day_start + pd.Timedelta(minutes=m)
            ret = rng.normal(0, 0.0008)
            price *= (1 + ret)
            high = price * (1 + abs(rng.normal(0, 0.0003)))
            low = price * (1 - abs(rng.normal(0, 0.0003)))
            open_ = price * (1 + rng.normal(0, 0.0002))
            rows.append({
                "timestamp": ts,
                "open": open_,
                "high": max(open_, price, high),
                "low": min(open_, price, low),
                "close": price,
                "volume": int(rng.integers(1000, 50000)),
            })
    df = pd.DataFrame(rows).set_index("timestamp")
    return df


def main() -> int:
    bars = synthetic_bars(days=45)
    print(f"Synthetic bars: {len(bars):,} rows, {bars.index.min()} .. {bars.index.max()}")

    for name in [
        "bb_mean_reversion",
        "rsi_reversal",
        "ema_pullback",
        "bb_rsi_confluence",
        "triple_confluence",
    ]:
        cfg = SignalConfig(name=name)
        result = run_backtest(bars, cfg)
        summary = summarize(result)
        print(f"  {name:20s} n={summary.n_trades:>4}  wr={summary.win_rate*100:5.1f}%  tpw={summary.avg_trades_per_week:5.2f}  exp=${summary.expectancy:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
