"""Backtest metrics: win rate, setup frequency, expectancy, drawdown."""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from .engine import BacktestResult


@dataclass
class Summary:
    signal: str
    n_trades: int
    win_rate: float
    avg_trades_per_week: float
    avg_pnl_per_contract: float
    median_pnl_per_contract: float
    total_pnl_per_contract: float
    expectancy: float
    profit_factor: float
    max_drawdown: float
    avg_hold_minutes: float
    meets_win_target: bool   # >=80%
    meets_frequency_target: bool  # >=2/week

    def as_dict(self) -> dict:
        return asdict(self)


def summarize(
    result: BacktestResult,
    win_target: float = 0.80,
    min_trades_per_week: float = 2.0,
) -> Summary:
    trades = result.trades
    n = len(trades)
    if n == 0:
        return Summary(
            signal=result.signal_name, n_trades=0, win_rate=0.0,
            avg_trades_per_week=0.0, avg_pnl_per_contract=0.0,
            median_pnl_per_contract=0.0, total_pnl_per_contract=0.0,
            expectancy=0.0, profit_factor=0.0, max_drawdown=0.0,
            avg_hold_minutes=0.0, meets_win_target=False,
            meets_frequency_target=False,
        )

    wins = trades[trades["pnl_per_contract"] > 0]
    losses = trades[trades["pnl_per_contract"] <= 0]
    win_rate = len(wins) / n

    span = trades["entry_time"].max() - trades["entry_time"].min()
    weeks = max(span.total_seconds() / (7 * 86400), 1e-9)
    trades_per_week = n / weeks

    pnl = trades["pnl_per_contract"]
    avg_win = wins["pnl_per_contract"].mean() if len(wins) else 0.0
    avg_loss = losses["pnl_per_contract"].mean() if len(losses) else 0.0
    expectancy = win_rate * avg_win + (1 - win_rate) * avg_loss

    gross_win = wins["pnl_per_contract"].sum() if len(wins) else 0.0
    gross_loss = abs(losses["pnl_per_contract"].sum()) if len(losses) else 0.0
    profit_factor = gross_win / gross_loss if gross_loss > 0 else np.inf

    equity = pnl.cumsum()
    peak = equity.cummax()
    dd = (equity - peak).min() if len(equity) else 0.0

    hold = (
        pd.to_datetime(trades["exit_time"]) - pd.to_datetime(trades["entry_time"])
    ).dt.total_seconds() / 60

    return Summary(
        signal=result.signal_name,
        n_trades=n,
        win_rate=round(float(win_rate), 4),
        avg_trades_per_week=round(float(trades_per_week), 2),
        avg_pnl_per_contract=round(float(pnl.mean()), 2),
        median_pnl_per_contract=round(float(pnl.median()), 2),
        total_pnl_per_contract=round(float(pnl.sum()), 2),
        expectancy=round(float(expectancy), 2),
        profit_factor=round(float(profit_factor), 2),
        max_drawdown=round(float(dd), 2),
        avg_hold_minutes=round(float(hold.mean()), 1),
        meets_win_target=bool(win_rate >= win_target),
        meets_frequency_target=bool(trades_per_week >= min_trades_per_week),
    )
