"""Run the full parameter sweep over BB / RSI / EMA (+ combinations).

Outputs:
    results/summary.csv      - one row per (signal, params) combination
    results/trades_<name>.csv - detailed trade log per strategy
    results/best_signal.json  - chosen signal meeting targets (if any)

Usage:
    python scripts/02_run_backtest.py --ticker SPY
"""
from __future__ import annotations

import argparse
import json
import sys
from itertools import product
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spx_bot.config import RESULTS_DIR
from spx_bot.data.loader import load_minute_bars
from spx_bot.backtest import SignalConfig, run_backtest, summarize


# Parameter grids kept modest so total runs stay reasonable
BB_PERIODS = [14]
BB_STDS = [2.0, 2.5]
BB_TIMEFRAMES = ["14min"]

RSI_PERIODS = [14]
RSI_TIMEFRAMES = ["30min"]
RSI_LEVELS = [(30, 70), (25, 75), (20, 80)]

EMA_PERIODS = [100]

PROFIT_STOP_COMBOS = [
    # (profit_target_pct, stop_loss_pct, max_hold_minutes)
    (1.00, 0.50, 60),
    (1.00, 0.50, 30),   # walk-forward validated for ema_pullback_htf
    (0.50, 0.50, 30),
    (0.30, 0.30, 20),
    (2.00, 0.50, 90),
]

SIGNALS = [
    "bb_mean_reversion",
    "bb_breakout",
    "rsi_reversal",
    "ema_pullback",
    "ema_pullback_htf",
    "bb_rsi_confluence",
    "bb_ema_trend",
    "rsi_ema_trend",
    "triple_confluence",
]


def build_configs():
    cfgs: list[tuple[SignalConfig, dict]] = []
    for signal in SIGNALS:
        for bb_p, bb_s, bb_tf in product(BB_PERIODS, BB_STDS, BB_TIMEFRAMES):
            for rsi_p, rsi_tf, (rl, rh) in product(RSI_PERIODS, RSI_TIMEFRAMES, RSI_LEVELS):
                for ema_p in EMA_PERIODS:
                    for pt, sl, mh in PROFIT_STOP_COMBOS:
                        cfg = SignalConfig(
                            name=signal,
                            bb_timeframe=bb_tf,
                            bb_period=bb_p,
                            bb_std=bb_s,
                            rsi_timeframe=rsi_tf,
                            rsi_period=rsi_p,
                            rsi_oversold=rl,
                            rsi_overbought=rh,
                            ema_period=ema_p,
                        )
                        cfgs.append((cfg, {"profit_target_pct": pt, "stop_loss_pct": sl, "max_hold_minutes": mh}))
    # dedupe: some strategies don't depend on every parameter
    seen = set()
    unique = []
    for cfg, risk in cfgs:
        key = _cfg_key(cfg, risk)
        if key in seen:
            continue
        seen.add(key)
        unique.append((cfg, risk))
    return unique


def _cfg_key(cfg: SignalConfig, risk: dict) -> tuple:
    relevant = {
        "bb_mean_reversion": ("bb_period", "bb_std", "bb_timeframe"),
        "bb_breakout": ("bb_period", "bb_std", "bb_timeframe"),
        "rsi_reversal": ("rsi_period", "rsi_timeframe", "rsi_oversold", "rsi_overbought"),
        "ema_pullback": ("ema_period",),
        "ema_pullback_htf": ("ema_period", "htf_timeframe", "htf_ema_period"),
        "bb_rsi_confluence": ("bb_period", "bb_std", "bb_timeframe", "rsi_period", "rsi_timeframe", "rsi_oversold", "rsi_overbought"),
        "bb_ema_trend": ("bb_period", "bb_std", "bb_timeframe", "ema_period"),
        "rsi_ema_trend": ("rsi_period", "rsi_timeframe", "rsi_oversold", "rsi_overbought", "ema_period"),
        "triple_confluence": ("bb_period", "bb_std", "bb_timeframe", "rsi_period", "rsi_timeframe", "rsi_oversold", "rsi_overbought", "ema_period"),
    }
    fields = relevant.get(cfg.name, ())
    return (cfg.name,) + tuple(getattr(cfg, f) for f in fields) + tuple(sorted(risk.items()))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ticker", default="SPY")
    parser.add_argument("--win-target", type=float, default=0.80)
    parser.add_argument("--min-weekly-setups", type=float, default=2.0)
    parser.add_argument("--slippage", type=float, default=0.05,
                        help="Slippage per contract per side (default $0.05)")
    parser.add_argument("--commission", type=float, default=0.65,
                        help="Commission per contract per side (default $0.65)")
    args = parser.parse_args()

    print(f"Loading {args.ticker} minute bars...")
    bars = load_minute_bars(args.ticker)
    print(f"  {len(bars):,} bars, range {bars.index.min()} .. {bars.index.max()}")

    configs = build_configs()
    print(f"Running {len(configs)} parameter combinations...")

    rows = []
    for i, (cfg, risk) in enumerate(configs, 1):
        result = run_backtest(bars, cfg, **risk,
                              slippage_per_side=args.slippage,
                              commission_per_side=args.commission)
        summary = summarize(result, win_target=args.win_target, min_trades_per_week=args.min_weekly_setups)
        row = summary.as_dict()
        row.update({
            "bb_period": cfg.bb_period,
            "bb_std": cfg.bb_std,
            "bb_timeframe": cfg.bb_timeframe,
            "rsi_period": cfg.rsi_period,
            "rsi_timeframe": cfg.rsi_timeframe,
            "rsi_oversold": cfg.rsi_oversold,
            "rsi_overbought": cfg.rsi_overbought,
            "ema_period": cfg.ema_period,
            **risk,
        })
        rows.append(row)
        print(
            f"  [{i:>3}/{len(configs)}] {cfg.name:20s} "
            f"n={summary.n_trades:>4}  wr={summary.win_rate*100:5.1f}%  "
            f"tpw={summary.avg_trades_per_week:5.2f}  "
            f"exp=${summary.expectancy:7.2f}  pf={summary.profit_factor:5.2f}"
        )

        # Save trade log for strategies that meet both targets
        if summary.meets_win_target and summary.meets_frequency_target and not result.trades.empty:
            key = f"{cfg.name}_bb{cfg.bb_period}-{cfg.bb_std}_rsi{cfg.rsi_period}-{int(cfg.rsi_oversold)}-{int(cfg.rsi_overbought)}_ema{cfg.ema_period}_pt{risk['profit_target_pct']}_sl{risk['stop_loss_pct']}"
            result.trades.to_csv(RESULTS_DIR / f"trades_{key}.csv", index=False)

    df = pd.DataFrame(rows).sort_values(
        ["meets_win_target", "meets_frequency_target", "win_rate", "avg_trades_per_week"],
        ascending=[False, False, False, False],
    )
    df.to_csv(RESULTS_DIR / "summary.csv", index=False)
    print(f"\nSaved {RESULTS_DIR / 'summary.csv'}")

    qualifying = df[df["meets_win_target"] & df["meets_frequency_target"]]
    if len(qualifying):
        best = qualifying.iloc[0].to_dict()
        (RESULTS_DIR / "best_signal.json").write_text(json.dumps(best, indent=2, default=str))
        print("\n=== QUALIFYING STRATEGIES (>=80% win rate, >=2/week) ===")
        print(qualifying[["signal", "n_trades", "win_rate", "avg_trades_per_week", "expectancy", "profit_factor"]].to_string(index=False))
        print(f"\nBest -> {best['signal']} wr={best['win_rate']*100:.1f}% tpw={best['avg_trades_per_week']:.2f}")
    else:
        top = df.head(10)
        print("\n=== NO STRATEGIES MET BOTH TARGETS ===")
        print("Top 10 by win rate:")
        print(top[["signal", "n_trades", "win_rate", "avg_trades_per_week", "expectancy", "profit_factor"]].to_string(index=False))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
