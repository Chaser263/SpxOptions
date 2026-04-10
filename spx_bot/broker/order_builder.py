"""Build Schwab-compatible order JSON for 0DTE option trades."""
from __future__ import annotations


def build_option_order(
    option_symbol: str,
    quantity: int,
    action: str = "BUY_TO_OPEN",
    order_type: str = "MARKET",
    limit_price: float | None = None,
    duration: str = "DAY",
) -> dict:
    """Build a single-leg option order dict for Schwab's place_order API.

    Args:
        option_symbol: OCC-format symbol (e.g. "SPY   260409C00555000")
        quantity: number of contracts
        action: BUY_TO_OPEN, SELL_TO_CLOSE, BUY_TO_CLOSE, SELL_TO_OPEN
        order_type: MARKET or LIMIT
        limit_price: required if order_type is LIMIT
        duration: DAY or GOOD_TILL_CANCEL
    """
    order = {
        "orderType": order_type,
        "session": "NORMAL",
        "duration": duration,
        "orderStrategyType": "SINGLE",
        "orderLegCollection": [
            {
                "instruction": action,
                "quantity": quantity,
                "instrument": {
                    "symbol": option_symbol,
                    "assetType": "OPTION",
                },
            }
        ],
    }
    if order_type == "LIMIT" and limit_price is not None:
        order["price"] = str(round(limit_price, 2))
    return order


def build_oco_bracket(
    option_symbol: str,
    quantity: int,
    profit_target_price: float,
    stop_loss_price: float,
) -> dict:
    """Build an OCO (one-cancels-other) bracket to manage an open position.

    After entry fill, place this to auto-exit at PT or SL.
    """
    return {
        "orderStrategyType": "OCO",
        "childOrderStrategies": [
            {
                "orderType": "LIMIT",
                "session": "NORMAL",
                "duration": "DAY",
                "price": str(round(profit_target_price, 2)),
                "orderStrategyType": "SINGLE",
                "orderLegCollection": [
                    {
                        "instruction": "SELL_TO_CLOSE",
                        "quantity": quantity,
                        "instrument": {
                            "symbol": option_symbol,
                            "assetType": "OPTION",
                        },
                    }
                ],
            },
            {
                "orderType": "STOP",
                "session": "NORMAL",
                "duration": "DAY",
                "stopPrice": str(round(stop_loss_price, 2)),
                "orderStrategyType": "SINGLE",
                "orderLegCollection": [
                    {
                        "instruction": "SELL_TO_CLOSE",
                        "quantity": quantity,
                        "instrument": {
                            "symbol": option_symbol,
                            "assetType": "OPTION",
                        },
                    }
                ],
            },
        ],
    }
