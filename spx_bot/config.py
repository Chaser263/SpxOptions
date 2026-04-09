"""Central configuration. Loads from environment / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data_cache"
RESULTS_DIR = ROOT / "results"
DATA_DIR.mkdir(exist_ok=True)
RESULTS_DIR.mkdir(exist_ok=True)


@dataclass(frozen=True)
class Settings:
    polygon_api_key: str = os.getenv("POLYGON_API_KEY", "")
    schwab_app_key: str = os.getenv("SCHWAB_APP_KEY", "")
    schwab_app_secret: str = os.getenv("SCHWAB_APP_SECRET", "")
    schwab_callback_url: str = os.getenv("SCHWAB_CALLBACK_URL", "https://127.0.0.1")
    schwab_tokens_file: str = os.getenv("SCHWAB_TOKENS_FILE", str(ROOT / "tokens.json"))
    schwab_account_hash: str = os.getenv("SCHWAB_ACCOUNT_HASH", "")

    # Default backtest ticker. "I:SPX" is free on Polygon's Indices Basic plan
    # (1 year of 1-min historical data, $0/mo). Switch to "SPY" only if you
    # want the Stocks Starter plan instead.
    backtest_ticker: str = os.getenv("BACKTEST_TICKER", "I:SPX")

    # Trading parameters
    initial_capital: float = float(os.getenv("INITIAL_CAPITAL", "5000"))
    risk_per_trade_pct: float = float(os.getenv("RISK_PER_TRADE_PCT", "0.02"))  # 2% = $100


settings = Settings()
