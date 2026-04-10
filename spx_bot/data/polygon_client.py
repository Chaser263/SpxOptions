"""Polygon.io REST client for 1-minute aggregate bars.

Recommended (free):
  - Indices Basic plan ($0/mo): ticker="I:SPX". 1 year 1-min SPX cash index
    history. Rate limit: 5 req/min. This client handles 429s via sleep/retry.

Alternative (paid):
  - Stocks Starter ($29/mo): ticker="SPY" (ETF proxy, ~1/10 SPX price).

Docs: https://polygon.io/docs/indices/get_v2_aggs_ticker__indicesticker__range__multiplier___timespan___from___to
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Iterator

import pandas as pd
import requests

from ..config import settings

BASE_URL = "https://api.polygon.io"


class PolygonClient:
    def __init__(self, api_key: str | None = None, session: requests.Session | None = None):
        self.api_key = api_key or settings.polygon_api_key
        if not self.api_key:
            raise RuntimeError(
                "POLYGON_API_KEY not set. Copy .env.example to .env and fill it in."
            )
        self.session = session or requests.Session()

    # ----- aggregates (minute bars) -----

    def get_aggs(
        self,
        ticker: str,
        start: str | date,
        end: str | date,
        multiplier: int = 1,
        timespan: str = "minute",
        adjusted: bool = True,
        limit: int = 50000,
    ) -> pd.DataFrame:
        """Fetch aggregate bars. Handles pagination via `next_url`."""
        start = _as_iso(start)
        end = _as_iso(end)
        url = (
            f"{BASE_URL}/v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/"
            f"{start}/{end}"
        )
        params = {
            "adjusted": "true" if adjusted else "false",
            "sort": "asc",
            "limit": limit,
            "apiKey": self.api_key,
        }

        rows: list[dict] = []
        next_url: str | None = url
        first = True
        while next_url:
            if first:
                resp = self.session.get(next_url, params=params, timeout=30)
                first = False
            else:
                # next_url already contains query; just add apiKey
                sep = "&" if "?" in next_url else "?"
                resp = self.session.get(
                    f"{next_url}{sep}apiKey={self.api_key}", timeout=30
                )

            if resp.status_code == 429:
                # free tier rate limit: 5 req/min
                time.sleep(15)
                continue
            resp.raise_for_status()
            payload = resp.json()
            results = payload.get("results") or []
            rows.extend(results)
            next_url = payload.get("next_url")

        if not rows:
            return pd.DataFrame(
                columns=["open", "high", "low", "close", "volume", "vwap", "trades"]
            )

        df = pd.DataFrame(rows)
        # Polygon fields: t (ms), o, h, l, c, v, vw, n
        df["timestamp"] = pd.to_datetime(df["t"], unit="ms", utc=True).dt.tz_convert(
            "America/New_York"
        )
        df = df.rename(
            columns={
                "o": "open",
                "h": "high",
                "l": "low",
                "c": "close",
                "v": "volume",
                "vw": "vwap",
                "n": "trades",
            }
        )
        # Indices have no volume/vwap/trades — fill with 0 so downstream code works.
        for col in ("volume", "vwap", "trades"):
            if col not in df.columns:
                df[col] = 0
        df = df.set_index("timestamp")[
            ["open", "high", "low", "close", "volume", "vwap", "trades"]
        ].sort_index()
        return df

    def get_year_of_minute_bars(
        self,
        ticker: str,
        end: date | None = None,
        chunk_days: int = 30,
    ) -> pd.DataFrame:
        """Pull ~1 year of minute bars in chunks (avoids 50k row cap per request)."""
        end = end or datetime.now().date()
        start = end - timedelta(days=365)
        pieces: list[pd.DataFrame] = []
        for chunk_start, chunk_end in _date_chunks(start, end, chunk_days):
            df = self.get_aggs(ticker, chunk_start, chunk_end)
            if len(df):
                pieces.append(df)
            # polite pacing (free tier: 5 req/min)
            time.sleep(0.25)
        if not pieces:
            return pd.DataFrame()
        return pd.concat(pieces).sort_index().loc[~pd.concat(pieces).index.duplicated()]


def _as_iso(d: str | date) -> str:
    if isinstance(d, date):
        return d.isoformat()
    return d


def _date_chunks(
    start: date, end: date, chunk_days: int
) -> Iterator[tuple[date, date]]:
    cur = start
    while cur < end:
        nxt = min(cur + timedelta(days=chunk_days), end)
        yield cur, nxt
        cur = nxt + timedelta(days=1)
