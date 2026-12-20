# Paper Desk BACKTEST (simulated, not live results)

Window: 2026-10-22 20:15 to 2026-11-21 19:15 CST (30 days), BTC/ETH/SOL/XRP Hyperliquid perps, 15m candles + real hourly fundingHistory.
Market context: every coin fell about 28-34% over the window (BTC 84,047 -> 60,155; ETH 2,473 -> 1,686; SOL 106.9 -> 70.3; XRP 1.365 -> 0.930), so this was close to ideal tape for a short-only desk.
Start $150 per account. Fees: HL base tier maker 0.015% / taker 0.045%. Slippage: 1bp on maker fills, 2bp on timeouts, 3bp on stops.

| run | acct | closed trades | W/L | win rate | net P&L (end equity) | max DD (MTM) | biggest loss | liquidations | exits |
|---|---|---|---|---|---|---|---|---|---|
| overnight 18-05 CST, all available gates | 5x | 158 | 56/102 | 35.4% | $-27.76 ($122.24) | 19.8% | $-2.05 | 0 | stop 128, TP2 18, timeout 12 |
| overnight 18-05 CST, all available gates | 40x | 140 | 50/90 | 35.7% | $-94.25 ($55.75) | 66.9% | $-5.98 | 0 | stop 117, TP2 15, timeout 8 |
| all hours, all available gates | 5x | 340 | 136/204 | 40.0% | $-29.94 ($120.06) | 32.7% | $-2.01 | 0 | stop 258, TP2 53, timeout 29 |
| all hours, all available gates | 40x | 244 | 94/150 | 38.5% | $-101.22 ($48.78) | 82.6% | $-8.08 | 0 | stop 192, TP2 28, timeout 24 |
| overnight, macro+ETF gates off | 5x | 175 | 64/111 | 36.6% | $-22.66 ($127.34) | 20.3% | $-2.59 | 0 | stop 137, TP2 24, timeout 14 |
| overnight, macro+ETF gates off | 40x | 152 | 58/94 | 38.2% | $-81.00 ($69.00) | 65.7% | $-15.86 | 0 | stop 121, TP2 21, timeout 10 |

Main run: 1986 trigger bars, 1426 gated (reasons, can overlap: {'outside session': 1089, 'squeeze: rsi oversold': 301, 'squeeze: funding/premium': 182, 'score too low': 308, 'macro risk-on': 256}), 3 post-only orders expired unfilled.

## What it says
- Even in a 30% straight-down month the rules **lost money**: about 35% winners, average win about the same size as average loss, so fees plus many small stop-outs on bounces wear the account down.
- 40x shows the same edge (or lack of one) times about 8: -$94 on $150 with a 67% drawdown, versus -$28 / 20% at 5x. No liquidations happened in this window because the hard stops (0.6-2%, ATR-based) were hit before the shadow account's liquidation prices (about +1.2% for BTC at 40x, +2% for ETH at 25x, +2.4% for SOL/XRP at 20x). A wider BTC stop or one gap through a stop at 40x would have been a liquidation.
- The post's claimed 66/96 wins and $150 -> $3,285 are nowhere near what these rules produce. The post gives no rules to reproduce it.

## Limitations (read before trusting any number)
- No historical order book: post-only entry is assumed filled at the signal bar close if the next bar's high trades above it (probably optimistic on fills, and fills come when price bounces up). Stop slippage is a fixed 3bp, not a book walk.
- 15m bars, not 1m: the order inside a bar is unknown, so the worst case is assumed (stop or liquidation before take-profit).
- Roles OFF (no history): Whale Watch, News Filter, OI part of Funding/OI Watch and Squeeze Gate. Squeeze Gate uses historical funding + premium + RSI only.
- Macro uses prior completed Yahoo daily closes; ETF Flows uses farside prior-day totals (BTC ETFs applied to all coins).
- The trigger rule and every threshold are Paper Desk defaults (see STRATEGY.md); the source never specified them. One 30-day window, no out-of-sample test, no parameter search (on purpose, to avoid curve fitting).
- Shadow 40x uses min(40, asset max leverage), so only BTC actually runs at 40x.

Raw output: backtest_results.json (per-trade list for the main run). Re-run: `cd /workspace/paper-desk && python3 backtest.py`.
