"""Schwab API wrapper for quotes, option chains, and order management.

Uses schwabdev (https://github.com/tylerebowers/Schwabdev) for API access.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

import schwabdev

from ..config import settings

log = logging.getLogger(__name__)


class SchwabBroker:
    """Thin wrapper around schwabdev.Client focused on 0DTE SPY options."""

    def __init__(
        self,
        app_key: str | None = None,
        app_secret: str | None = None,
        callback_url: str | None = None,
        tokens_db: str | None = None,
        paper: bool = True,
    ):
        self.paper = paper
        self._client = schwabdev.Client(
            app_key=app_key or settings.schwab_app_key,
            app_secret=app_secret or settings.schwab_app_secret,
            callback_url=callback_url or settings.schwab_callback_url,
            tokens_db=tokens_db or settings.schwab_tokens_file,
        )
        self._streamer: schwabdev.Stream | None = None
        self._account_hash: str | None = settings.schwab_account_hash or None

    @property
    def streamer(self) -> schwabdev.Stream:
        """Lazy-init streaming connection."""
        if self._streamer is None:
            self._streamer = schwabdev.Stream(self._client)
        return self._streamer

    # ---- account ----

    @property
    def account_hash(self) -> str:
        if not self._account_hash:
            resp = self._client.linked_accounts()
            resp.raise_for_status()
            accounts = resp.json()
            if not accounts:
                raise RuntimeError("No linked Schwab accounts found")
            self._account_hash = accounts[0]["hashValue"]
            log.info("Using account hash: %s", self._account_hash)
        return self._account_hash

    def account_balance(self) -> dict[str, Any]:
        resp = self._client.account_details(self.account_hash, fields="positions")
        resp.raise_for_status()
        data = resp.json()
        bal = data.get("securitiesAccount", {}).get("currentBalances", {})
        return {
            "liquidation_value": bal.get("liquidationValue", 0),
            "cash_available": bal.get("cashAvailableForTrading", 0),
            "buying_power": bal.get("buyingPower", 0),
        }

    # ---- quotes ----

    def get_quote(self, symbol: str) -> dict[str, Any]:
        resp = self._client.quote(symbol)
        resp.raise_for_status()
        data = resp.json()
        q = data.get(symbol, {}).get("quote", {})
        return {
            "last": q.get("lastPrice", 0),
            "bid": q.get("bidPrice", 0),
            "ask": q.get("askPrice", 0),
            "mid": (q.get("bidPrice", 0) + q.get("askPrice", 0)) / 2,
        }

    # ---- option chain ----

    def get_0dte_atm_option(
        self,
        underlying: str = "SPY",
        direction: int = 1,
    ) -> dict[str, Any]:
        """Find the ATM 0DTE call (direction=+1) or put (direction=-1).

        Returns dict with keys: symbol, strike, bid, ask, mid, expiration.
        """
        contract_type = "CALL" if direction == 1 else "PUT"
        today = date.today().isoformat()

        resp = self._client.option_chains(
            symbol=underlying,
            contractType=contract_type,
            strikeCount=5,
            fromDate=today,
            toDate=today,
            includeUnderlyingQuote=True,
        )
        resp.raise_for_status()
        chain = resp.json()

        # Get underlying price for ATM selection
        underlying_price = chain.get("underlyingPrice", 0)
        if not underlying_price:
            quote = self.get_quote(underlying)
            underlying_price = quote["last"]

        # Find the closest strike
        map_key = "callExpDateMap" if direction == 1 else "putExpDateMap"
        exp_map = chain.get(map_key, {})
        if not exp_map:
            raise RuntimeError(f"No 0DTE {contract_type} options found for {underlying}")

        # exp_map: {"2026-04-09:0": {"550.0": [...], "551.0": [...]}}
        best = None
        best_dist = float("inf")
        for exp_key, strikes in exp_map.items():
            for strike_str, contracts in strikes.items():
                strike = float(strike_str)
                dist = abs(strike - underlying_price)
                if dist < best_dist and contracts:
                    best_dist = dist
                    c = contracts[0]
                    best = {
                        "symbol": c["symbol"],
                        "strike": strike,
                        "bid": c.get("bid", 0),
                        "ask": c.get("ask", 0),
                        "mid": (c.get("bid", 0) + c.get("ask", 0)) / 2,
                        "expiration": exp_key.split(":")[0],
                        "underlying_price": underlying_price,
                    }

        if best is None:
            raise RuntimeError(f"Could not find ATM 0DTE option for {underlying}")
        return best

    # ---- orders ----

    def place_order(self, order: dict) -> dict[str, Any]:
        """Place an order. In paper mode, logs but does not submit."""
        if self.paper:
            log.info("[PAPER] Would place order: %s", order)
            return {"status": "paper", "order": order}

        resp = self._client.place_order(self.account_hash, order)
        resp.raise_for_status()
        # Schwab returns 201 with Location header containing order ID
        order_id = None
        location = resp.headers.get("Location", "")
        if location:
            order_id = location.rsplit("/", 1)[-1]
        return {"status": "placed", "order_id": order_id}

    def get_order(self, order_id: str) -> dict[str, Any]:
        resp = self._client.order_details(self.account_hash, order_id)
        resp.raise_for_status()
        return resp.json()

    def cancel_order(self, order_id: str) -> None:
        resp = self._client.cancel_order(self.account_hash, order_id)
        resp.raise_for_status()

    def get_positions(self) -> list[dict]:
        resp = self._client.account_details(self.account_hash, fields="positions")
        resp.raise_for_status()
        data = resp.json()
        positions = data.get("securitiesAccount", {}).get("positions", [])
        return [
            {
                "symbol": p["instrument"]["symbol"],
                "quantity": p["longQuantity"] - p["shortQuantity"],
                "avg_price": p.get("averagePrice", 0),
                "market_value": p.get("marketValue", 0),
                "pnl": p.get("longOpenProfitLoss", 0) + p.get("shortOpenProfitLoss", 0),
            }
            for p in positions
        ]
