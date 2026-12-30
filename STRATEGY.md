# Paper Desk strategy (PAPER TRADING ONLY)

The rules below describe the legacy v1 desk. See [the v2 strategy and replay](REPLAY.md) for the current paper runner, historical comparison and limitations.

Source: @A_Pirate_I post https://x.com/A_Pirate_I/status/2124177053423431969 and the linked article
"AI Trading Desk-in-a-Box: Full 12-Step Roadmap to Connect Grok Bot to Your Trading Bots + Jev" (raw: source-article-raw.txt).

## What the source actually says
- The **post** lists 12 roles with one line each and no numbers: Macro Scout reads Nasdaq + VIX; ETF Flows tracks money leaving
  the funds; Whale Watch flags wallets selling; Liq Mapper finds where longs are stacked; Funding Watch tracks funding + OI;
  Squeeze Gate blocks crowded shorts; News Filter checks headlines before entry; Leverage Sizer sets margin/leverage;
  Executor opens on Hyperliquid post-only; TP Manager takes profit in two steps; Stop Guard trails every stop; Scribe logs every fill.
  Its only hard advice: "hard-code every stop and the leverage cap", "run the first night on screen", leverage "up to 40x".
  Its results ($150 -> $3,285, 96 shorts 66W/30L, 49 gated) are unverified claims with no log attached.
- The **linked article is a different design**: SCOUT + CHART (Grok) -> Jev decision gate (accept / verify_more / reject) ->
  Freqtrade as the only thing that can place orders, in dry_run. Concrete numbers it gives: dry_run true, max_open_trades 3,
  stake 50, stoploss -3%, 3-pair whitelist (BTC/ETH/SOL), autonomy levels (trading needs human approval until proven in dry_run;
  raising leverage/stake is always human), "No fill, no done" (never call a trade closed without fills), run 7 days in dry_run,
  position watch every 30 min, evening report. It explicitly says "I'm intentionally not putting fake performance numbers here."
- **Neither gives entry triggers, thresholds, TP levels, trail distance, or sizing math.** Everything numeric below is a
  documented default chosen by Paper Desk.

## Hard rules (code-enforced)
Paper only; public read-only endpoints; no keys, wallets, or orders. Every fill comes from a fetched book price or a real traded
candle price, plus Hyperliquid base-tier fees (maker 0.015%, taker 0.045%) and slippage. A failed data source logs ROLE_SKIPPED
and its score counts as 0; it is never faked. Lever cap 5x main account; shadow "40x" account uses min(40, asset maxLeverage).

## Roles, in run order (defaults chosen where the source is vague)
| # | Role | Data | Rule (default) |
|---|---|---|---|
| 0 | Trigger (article's CHART seat) | HL 15m candles | Closed 15m close < EMA20 < EMA50 **and** 1h momentum <= -0.3%. Evaluated once per new 15m candle (idempotent). |
| 1 | Macro Scout | Yahoo daily ^IXIC, ^VIX, DX-Y.NYB (cached 3h) | pts: NQ <= -0.5% +1 / >= +0.5% -1; VIX >= 20 or +5% d/d +1, VIX < 15 and falling -1; DXY >= +0.3% +1. pts>=2 -> +1 (risk-off), pts<=-1 -> -1 and **blocks** shorts. |
| 2 | ETF Flows | farside.co.uk BTC spot ETF total (cached 3h) | Last day net <= -$100M -> +1; >= +$100M -> -1. Applied to all coins (crypto beta). |
| 3 | Whale Watch | HL recentTrades + l2Book | Proxy (no wallet labels on public API): large taker sells (>= $100k BTC, $50k ETH, $25k SOL/XRP) beat large buys, or ask-minus-bid depth imbalance within 0.5% of mid > 0.25 -> +1. |
| 4 | Liq Mapper | 15m candles | Long stops/liqs assumed stacked under the 24h swing low. If it is 0.3-3% below price -> +1 and it becomes the TP2 target (if >= 1.5R away). |
| 5 | Funding/OI Watch | metaAndAssetCtxs | Funding > +0.00125%/h (longs paying above baseline) -> +1. OI change tracked pass to pass. |
| 6 | Squeeze Gate | funding, premium, OI, RSI | **Blocks** if funding <= -0.00125%/h (shorts paying), premium <= -0.15%, OI +3% into falling price with negative funding, or 15m RSI <= 25. |
| 7 | News Filter | Cointelegraph + CoinDesk RSS, last 3h | Coin/crypto headline with bullish keywords **blocks**; bearish keywords +1. Crude keyword filter. |
| - | Score gate | | Need score >= 1, no blocks, and entry window 18:00-05:00 CST. Every gated trigger is logged with reasons. |
| 8 | Leverage Sizer | | Isolated margin = 20% of account equity; notional = margin x leverage (5x main; shadow min(40, asset max): BTC 40, ETH 25, SOL/XRP 20). Max 3 open, one per coin, 60-min cooldown after a stop, no new entries after -10% on the session, HL $10 minimum. |
| 9 | Executor | live l2Book | Post-only sell resting at the fetched best ask. Fills only when a later 1m candle trades **through** that price (high > ask); 1bp haircut, maker fee. Expires unfilled after 30 min. |
| 10 | TP Manager | 1m candles | TP1 = 1R: cover 50% (maker), stop to breakeven. TP2 = 2R, or just above the Liq Mapper level if nearer (>= 1.5R). |
| 11 | Stop Guard | 1m candles | Initial stop = clamp(1.5 x ATR14(15m), 0.6%, 2.0%) above entry. Trails at lowest low since entry + same distance; only moves down. Stop fill = max(stop, candle open) + live-book-walk slippage (>= 2bp) + taker fee. Max hold 4h then market cover at live book. Shadow account also checks HL isolated liquidation price (maintenance = 1/(2 x tier max leverage)); intrabar worst case: liq/stop before TP. |
| 12 | Scribe | | trades.csv (every order, fill, funding, liquidation, gated signal, skipped role), daily.md, state.json, last_pass.json. |

Funding: real hourly fundingHistory applied to the open size (short receives positive funding), booked at close.
