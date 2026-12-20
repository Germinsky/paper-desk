import { declareDiscoveryExtension } from "@x402/extensions/bazaar";
import { DISCLAIMER, SAMPLE_COIN } from "@/lib/x402";

export const SQUEEZE_EXAMPLE = {
  as_of: "2026-11-21T20:38:18-06:00",
  as_of_cst: "2026-11-21 20:38:18 CST",
  disclaimer: DISCLAIMER,
  paper: true, simulated: true, not_financial_advice: true,
  coin: SAMPLE_COIN,
  crowded_shorts: false,
  verdict: "PASS",
  reason: "no crowded-short block on available inputs (unchecked: rsi)",
  reasons: [] as string[],
  funding_h: -0.0000103511,
  premium: -0.0005806772,
  oi_change: 0.000030754672107224934,
  rsi: null as number | null,
  rsi_reason: "RSI was not in the last_pass snapshot; unchecked, not invented.",
  mark: 59551.0,
  missing: ["rsi"],
};

export const FUNDING_EXAMPLE = {
  as_of: SQUEEZE_EXAMPLE.as_of, as_of_cst: SQUEEZE_EXAMPLE.as_of_cst,
  disclaimer: DISCLAIMER, paper: true, simulated: true, not_financial_advice: true,
  coin: SAMPLE_COIN, mark: 59551.0, funding_h: -0.0000103511, premium: -0.0005806772,
  oi: 37282.63656, oi_change: 0.000030754672107224934, px_change: 0,
  units: { funding_h: "fraction per hour", premium: "mark vs oracle, fraction", oi_change: "fraction vs previous desk pass" },
};

export const MACRO_EXAMPLE = {
  as_of: SQUEEZE_EXAMPLE.as_of, as_of_cst: SQUEEZE_EXAMPLE.as_of_cst,
  disclaimer: DISCLAIMER, paper: true, simulated: true, not_financial_advice: true,
  combined_score: { score: 2, components: { macro: 1, etf_flows: 1 }, reason: null },
  macro: { score: 1, detail: "NQ -5.28%, VIX 35.9 (+26.2%), DXY -0.09% (daily close 2026-11-20); pts=2",
    components: { nasdaq: { change: -0.0528, points: 1 }, vix: { close: 35.9, change: 0.262, points: 1 }, dollar: { change: -0.0009, points: 0 } } },
  etf_flows: { score: 1, detail: "BTC spot ETF net flow 2026-11-20: -124.5M USD", last_day: { date: "2026-11-20", net_musd: -124.5 } },
};

export const TRACK_EXAMPLE = {
  as_of: SQUEEZE_EXAMPLE.as_of, as_of_cst: SQUEEZE_EXAMPLE.as_of_cst,
  disclaimer: DISCLAIMER, paper: true, simulated: true, not_financial_advice: true,
  label: "paper/simulated, not a live track record of real money",
  by_account: {
    "5x": { starting_equity: 150, equity: 150, closed_trades: 0, wins: 0, losses: 0, win_rate: null, win_rate_reason: "no closed paper trades yet", pnl: 0, max_drawdown: 0, liquidations: 0 },
    "40x": { starting_equity: 150, equity: 150, closed_trades: 0, wins: 0, losses: 0, win_rate: null, win_rate_reason: "no closed paper trades yet", pnl: 0, max_drawdown: 0, liquidations: 0 },
  },
  fills: [] as any[],
  gated_signals: [] as any[],
  skipped_roles: [{ ts_cst: "2026-11-21 19:25", reason: "Macro Scout: Yahoo Finance unavailable (HTTPError); score 0" }],
};

const coinSchema = { type: "string", enum: ["BTC", "ETH", "SOL", "XRP"], description: "Perp coin on the paper desk whitelist", example: SAMPLE_COIN };

export const squeezeDiscovery = declareDiscoveryExtension({
  input: { coin: SAMPLE_COIN },
  inputSchema: { type: "object", properties: { coin: { ...coinSchema } }, required: ["coin"] },
  output: { example: SQUEEZE_EXAMPLE, schema: { type: "object", properties: {
    coin: { type: "string" }, verdict: { enum: ["PASS", "BLOCK", null] }, crowded_shorts: { type: ["boolean", "null"] },
    reason: { type: "string" }, funding_h: { type: ["number", "null"] }, premium: { type: ["number", "null"] },
    oi_change: { type: ["number", "null"] }, rsi: { type: ["number", "null"] }, as_of: { type: ["string", "null"], format: "date-time" },
    disclaimer: { type: "string" },
  }, required: ["coin", "disclaimer"] } },
} as any);

export const fundingDiscovery = declareDiscoveryExtension({
  input: { coin: SAMPLE_COIN },
  inputSchema: { type: "object", properties: { coin: { ...coinSchema } }, required: ["coin"] },
  output: { example: FUNDING_EXAMPLE, schema: { type: "object", properties: {
    coin: { type: "string" }, funding_h: { type: ["number", "null"] }, premium: { type: ["number", "null"] },
    oi: { type: ["number", "null"] }, oi_change: { type: ["number", "null"] }, as_of: { type: ["string", "null"], format: "date-time" },
    disclaimer: { type: "string" },
  }, required: ["coin", "disclaimer"] } },
} as any);

export const macroDiscovery = declareDiscoveryExtension({
  input: {},
  inputSchema: { type: "object", properties: {} },
  output: { example: MACRO_EXAMPLE, schema: { type: "object", properties: {
    combined_score: { type: "object" }, macro: { type: "object" }, etf_flows: { type: "object" },
    as_of: { type: ["string", "null"], format: "date-time" }, disclaimer: { type: "string" },
  }, required: ["disclaimer"] } },
} as any);

export const trackDiscovery = declareDiscoveryExtension({
  input: {},
  inputSchema: { type: "object", properties: {} },
  output: { example: TRACK_EXAMPLE, schema: { type: "object", properties: {
    label: { type: "string" }, by_account: { type: "object" }, fills: { type: "array" },
    gated_signals: { type: "array" }, as_of: { type: ["string", "null"], format: "date-time" }, disclaimer: { type: "string" },
  }, required: ["disclaimer", "label"] } },
} as any);
