"""Fetch 1 year of 1-minute bars from Polygon and cache to parquet.

Usage:
    # Uses POLYGON_API_KEY from .env
    python scripts/01_fetch_data.py                    # defaults to SPY
    python scripts/01_fetch_data.py --ticker I:SPX     # requires Indices plan
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spx_bot.data.polygon_client import PolygonClient
from spx_bot.data.loader import save_minute_bars


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ticker", default="SPY", help="SPY (Stocks plan) or I:SPX (Indices plan)")
    args = parser.parse_args()

    print(f"Fetching 1yr of 1-min bars for {args.ticker} from Polygon...")
    client = PolygonClient()
    df = client.get_year_of_minute_bars(args.ticker)
    if df.empty:
        print("ERROR: no data returned. Check API key and plan entitlements.")
        return 1
    path = save_minute_bars(df, args.ticker)
    print(f"Saved {len(df):,} rows -> {path}")
    print(f"Range: {df.index.min()} .. {df.index.max()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
