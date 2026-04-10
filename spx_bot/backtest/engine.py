"""Backtest engine: feed signals -> simulated option trades -> trade log."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import pandas as pd

from .option_pricer import realized_vol_annualized, simulate_trade_pnl, TradeResult
from .signals import SignalConfig, generate_signals


@dataclass
class BacktestResult:
    signal_name: str
    trades: pd.DataFrame
    config: SignalConfig


def run_backtest(
    bars_1min: pd.DataFrame,
    cfg: SignalConfig,
    profit_target_pct: float = 1.0,
    stop_loss_pct: float = 0.5,
    max_hold_minutes: int = 60,
    iv_lookback_minutes: int = 390,
    slippage_per_side: float = 0.0,
    commission_per_side: float = 0.0,
) -> BacktestResult:
    signals = generate_signals(bars_1min, cfg)
    iv_series = realized_vol_annualized(bars_1min["close"], iv_lookback_minutes)

    trades: list[TradeResult] = []
    for ts, row in signals.iterrows():
        tr = simulate_trade_pnl(
            entry_time=ts,
            direction=int(row["direction"]),
            bars_1min=bars_1min,
            iv_series=iv_series,
            profit_target_pct=profit_target_pct,
            stop_loss_pct=stop_loss_pct,
            max_hold_minutes=max_hold_minutes,
            slippage_per_side=slippage_per_side,
            commission_per_side=commission_per_side,
        )
        if tr is not None:
            trades.append(tr)

    df = pd.DataFrame([t.__dict__ for t in trades])
    return BacktestResult(signal_name=cfg.name, trades=df, config=cfg)
