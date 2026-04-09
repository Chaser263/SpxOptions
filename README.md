# SPX Indicator Backtest

Phase 1 + 2 of a three-phase plan:

1. **Phase 1** — Pull 1 year of SPX 1-minute historical data (Polygon **Indices Basic**, $0/mo).
2. **Phase 2** — Backtest BB(14min, 2σ), RSI(30min), EMA(100min), and combinations to find a setup with **≥80% win rate** and **≥2 setups/week**. Win measured as simulated 0DTE option P&L via Black-Scholes.
3. **Phase 3** — *(not yet built)* Live trading bot via `schwabdev` for SPX options.

Budget: $200 for data (currently using $0 via Polygon Indices Basic). Initial trade size: $5,000.

---

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# edit .env and add POLYGON_API_KEY
```

Get a free Polygon key at https://polygon.io → subscribe to **Indices Basic** (free tier gives 1yr 1-min SPX history, 5 req/min).

## Run the backtest

```bash
# 1. pull 1 year of SPX minute bars (cached to data_cache/I_SPX_1min.parquet)
python scripts/01_fetch_data.py --ticker I:SPX

# 2. run the full parameter sweep
python scripts/02_run_backtest.py --ticker I:SPX
```

Outputs land in `results/`:
- `summary.csv` — every (signal × params × risk) combination, sorted by win rate
- `trades_<strategy>.csv` — detailed trade logs for strategies meeting both targets
- `best_signal.json` — the top qualifying strategy, if any

## Signals tested

Individual:
- `bb_mean_reversion` — BB(14min, 2σ) cross back inside the band
- `bb_breakout` — BB breakout continuation
- `rsi_reversal` — RSI(30min) cross out of oversold/overbought
- `ema_pullback` — pullback to EMA(100min) in direction of EMA slope

Combinations:
- `bb_rsi_confluence` — BB cross + RSI zone
- `bb_ema_trend` — BB mean-reversion filtered by EMA trend
- `rsi_ema_trend` — RSI reversal filtered by EMA trend
- `triple_confluence` — all three aligned

Risk grids (per signal): profit target / stop / max hold combinations are swept in `scripts/02_run_backtest.py`.

## Win definition

For every signal, the engine:
1. Buys the ATM 0DTE option (call if long signal, put if short) priced via Black-Scholes.
2. Uses rolling realized vol from 1-min log returns as the IV proxy.
3. Walks forward minute-by-minute, exiting on profit target, stop loss, or max hold.
4. A "win" = positive P&L per contract (premium × 100 multiplier).

Tunable: `profit_target_pct`, `stop_loss_pct`, `max_hold_minutes`.

## Project layout

```
spx_bot/
  config.py                 # env / settings loader
  data/
    polygon_client.py       # Polygon REST client w/ rate limiting + pagination
    loader.py               # parquet cache, RTH filter, resampling
  indicators/
    bollinger.py rsi.py ema.py
  backtest/
    signals.py              # signal generators + combinations
    option_pricer.py        # Black-Scholes + trade walk-forward simulator
    engine.py               # ties it together
    analyzer.py             # win rate, expectancy, profit factor, drawdown
scripts/
  01_fetch_data.py
  02_run_backtest.py
  _smoke_test.py            # runs on synthetic data (no API key required)
```

## Honesty notes

- An **80% win rate** from vanilla BB/RSI/EMA on SPX is a high bar; historically these indicators sit in the 45–60% range. If nothing qualifies, `summary.csv` still shows the top 10 so you can judge next steps.
- Simulated option P&L uses **realized vol as IV**, which under-prices vol-of-vol and earnings/event premium. Real fills will differ — especially on 0DTE near the close where gamma and skew dominate.
- The backtest assumes you can always enter/exit at close-of-minute mid. No slippage or commissions modeled yet.
- Phase 3 (Schwab live bot) is **not built**. Ping when you're ready and I'll scaffold it using https://github.com/tylerebowers/Schwabdev.
