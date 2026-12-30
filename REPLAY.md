# Paper Desk v2 research and paper operation

The revised profile is for paper trading only. No account, keys or exchange orders are involved. The original journal remains a record of the old strategy.

## Run one paper pass

From the repository root, use Python 3.10 or newer on Linux or macOS with a timezone database. Each invocation advances the simulated account once. Use the same data directory on successive passes. For a fair comparison keep the two profiles in separate, initially empty directories.

```sh
python3 desk_v2.py --shadow --data-dir ../paper-rebound
python3 desk_v2.py --shadow --profile original --data-dir ../paper-original
```

The paper runner watches BTC, ETH, SOL and XRP. The historical replay covers BTC, ETH and SOL. The v1 script is unchanged. The `--once` option of the repository's v2 script writes the main paper journal. No schedule or deployment is required for the commands above. A pass shortly after each 15-minute close gives the model a chance to see each signal. The first pass checks the most recent closed interval. Catch-up passes manage positions and skip signals that are at least 15 minutes old.

## Operating the paper desk

- A single invocation stops after one pass. An existing scheduler must run the v2 script to keep the journal current. Two runners should never share a journal.
- Use `python3 desk_v2.py --once --deploy` only for the main paper journal. Despite its name, the flag rebuilds local dashboard files after a successful pass. The code does not publish to Vercel. A separate deployment must serve both `site/index.html` and `site/data.json`.
- The chart can show public prices while the desk is offline. After 45 minutes without a pass, the page dates the snapshot, hides the position overlay and stops calculating unrealized P&L. A newer account snapshot restores the overlay. The paper balances and fills remain historical.
- If a required execution request fails or the latest closed minute is unavailable, the pass returns an error and leaves the saved execution cursor in place for retry. Internal gaps are logged and can hide price moves. Incomplete market coverage returns `degraded` and skips the dashboard build.
- On the first journal append after upgrading a v1 CSV, the writer adds the missing event ID header atomically. It preserves IDs already present in newer rows so crash recovery can recognize them. Keep a backup of your paper journal before switching versions.

## What changed

- **The revised model looks for a 15-minute close** above its 20-period exponential moving average (EMA) and below its 50-period EMA, while the latest complete BTC hourly close is below its hourly EMA20. This targets a rebound within a downtrend. It replaces the prior failed retest, coin hourly trend, alternate-coin relative weakness and SOL filters. The Chicago session, macro veto, squeeze checks, news filter and score threshold remain.
- **A short rests** at the higher of the ask and the signal close plus half of the 15-minute average true range. The price rounds up to the tick. A full eligible minute must trade through it before the 30-minute order expires. An unavailable book blocks new paper entries. The order clock starts at observation time. A fill candle's low cannot count toward profit if it might have happened before entry.
- **New orders and positions share two slots** per account. Size is capped by isolated margin, leverage and the planned loss at a normal stop. That last budget is 0.5% of equity for 5x and 1% for the 40x comparison account, including estimated execution costs. Gaps, funding and liquidation can exceed the plan. The 40x label is a requested ceiling. Actual leverage is constrained by the asset and liquidation guard. When taking half off, the revised size rounds down to an even number of lots.
- **Existing exits stay active**, including both targets, trailing after TP1, stops and the four-hour deadline. With 15 minutes left, a simulated buy limit is set one tick below the closed minute's last trade. Only a subsequent move strictly through it can cover the remainder at maker cost. Stops take priority. A miss still uses the taker fallback at the deadline. The journal keeps the FILL_TIMEOUT event and records the reason. Previously opened orders and positions without the new setting keep their previous timeout policy.
- **Slow macro and news requests** no longer consume the exchange client's request budget. A new shadow account can generate a report before it has any trades. Funding rows with duplicate timestamps cannot pay twice in one accrual batch.

## Continuous comparison

August 11 through December 18, 2026 UTC, with a single starting balance of $150 per account, including fees, simulated slippage and funding. Drawdown uses minute-close equity including unrealized P&L. All positions were closed at the end. The original 5x and 40x results were also checked against the source at commit `ffae8e8`.

| 5x profile | Trades | Wins | Net | Fees | Max drawdown |
|---|---:|---:|---:|---:|---:|
| Original v2 | 52 | 19 | −$9.09 | $4.14 | 11.87% |
| Old trigger with revised fills and sizing | 36 | 17 | +$0.38 | $0.83 | 1.79% |
| New trigger and fills with original sizing and slots | 66 | 34 | +$3.60 | $3.74 | 6.37% |
| Revised | 58 | 30 | +$2.85 | $1.38 | 2.08% |
| Revised with twice the slippage | 58 | 28 | +$1.77 | $1.32 | 2.05% |

The revised 5x run earned about five cents per completed trade. It had 71 expired orders and 37 passive timeout covers. The revised 40x simulation earned $5.68 with a 4.14% drawdown versus an original loss of $62.16 and a 52.01% drawdown. The change in exposure is substantial, so the high-leverage comparison is primarily a sizing test.

## Results by period

These runs each restart at $150. The first three windows informed decisions on entry logic and execution, including comparisons of multiple alternative signals. November initially tested a different version that lost $1.78. It was then used for selection. Only December was reserved for the final comparison.

| 5x window, UTC | Original net | Revised net | Revised trades | Revised with twice the slippage |
|---|---:|---:|---:|---:|
| Aug 11 – Sep 30 | −$3.15 | +$0.33 | 18 | −$0.06 |
| Oct 1–31 | −$2.44 | +$1.89 | 15 | +$1.56 |
| Nov 1–30 | −$7.99 | +$0.15 | 15 | −$0.04 |
| Dec 1–18, held out | +$4.55 | +$0.47 | 10 | +$0.33 |

In December the original outperformed the revision. The revised drawdown was 2.08% versus 4.36% originally. Ten revised trades cannot establish a reliable edge. A five-minute entry eligibility delay gave +$0.56 in December and −$0.73 in the development window. That sensitivity test keeps the limit reference fixed. It does not reconstruct a delayed order book.

## Additional checks

The same continuous 5x simulation returned +$3.01 with one minute of entry delay and +$1.99 with five minutes. With both five minutes of delay and doubled slippage it returned +$1.13. These delay checks retain the original price reference.

The separate December 19–28 UTC replay started each profile at $150 with no open trades. The original had four signals blocked and the revision had 70. Every revised signal failed both the macro veto and minimum score check. Sixteen also failed the squeeze check. Neither profile placed an order. Both earned $0, so this period supplies no trade-level evidence for profitability. The script counts overlapping reasons separately.

## Reproduce

The replay uses a separate cache, never writes to the journal and prints JSON lines. The first download needs access to Hugging Face and Hyperliquid's public info endpoint. Use the initial snapshot's macro data even if the main paper account has since refreshed its cache.

```sh
python3 -m pip install pytest pyarrow
python3 -m pytest -q
git show ffae8e8:state.json > /tmp/paper-desk-macro.json
python3 replay_v2.py --fetch --macro-state /tmp/paper-desk-macro.json
python3 replay_v2.py --split --macro-state /tmp/paper-desk-macro.json
python3 replay_v2.py --delay-min 1 --macro-state /tmp/paper-desk-macro.json
python3 replay_v2.py --delay-min 5 --macro-state /tmp/paper-desk-macro.json
python3 replay_v2.py --fetch --followup
```

The follow-up uses a second pinned December archive revision and separate funding rows. It downloads and caches daily closes via the existing Cboe and Yahoo adapters. The required dates must still be available from the feeds or in `cache/replay/followup_macro.json`. The loader checks the session dates and excludes later values.

The comparison uses BTC, ETH and SOL only. Data came from [Tessera Analytics](https://huggingface.co/datasets/tessera-analytics/hyperliquid-ohlcv-1m) for August through November, [JohnGavin finance-data](https://huggingface.co/datasets/JohnGavin/finance-data/tree/main/hyperliquid/perp_1m) for December and [Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) for hourly funding. The script pins archive revisions. The synthetic parity test is separate from performance measurement.

The replay uses 15-minute signals assembled from complete traded minutes and 1-minute execution. There were 107 missing or untraded BTC minutes, 110 ETH and 111 SOL. Nine coin-minutes overlapped pending orders or positions for the revised profile. No fills were assumed in missing minutes. A gap can hide price moves. Historical bid/ask queues, news, whale activity and open interest were unavailable. The signal close stands in for an ask. A trade through a limit is an approximation of execution. Funding uses the entry price as an estimate of notional. The replay models maker and taker [fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees) of 1.5 and 4.5 basis points, plus 1 basis point of maker slippage, 3 on stops and 12 on forced timeouts. The higher-cost run doubles slippage and recomputes size. None of these results guarantees a profit.
