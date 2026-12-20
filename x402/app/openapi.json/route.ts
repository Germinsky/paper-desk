import { NextResponse } from "next/server";
import { BASE_ENABLED, BASE_NETWORK, BASE_PAY_TO, BASE_USDC, DISCLAIMER, NETWORK, PAY_TO, PAY_TO_CONFIGURED, PRICES, PUBLIC_BASE, SAMPLE_COIN, SOLANA_USDC } from "@/lib/x402";
import { FUNDING_EXAMPLE, MACRO_EXAMPLE, SQUEEZE_EXAMPLE, TRACK_EXAMPLE } from "@/lib/discovery";

const pay = (amount: string) => ({
  price: { mode: "fixed", currency: "USD", amount },
  protocols: [{ x402: {} }],
  network: NETWORK,
  asset: SOLANA_USDC,
  payTo: PAY_TO_CONFIGURED ? PAY_TO : null,
  ...(BASE_ENABLED ? { base: { network: BASE_NETWORK, asset: BASE_USDC, payTo: BASE_PAY_TO } } : {}),
});
const json = (schema: any, example?: any) => ({ "application/json": { schema, ...(example ? { example } : {}) } });
const coinParam = {
  name: "coin", in: "query", required: true,
  description: "Hyperliquid perp on the paper desk whitelist",
  schema: { type: "string", enum: ["BTC", "ETH", "SOL", "XRP"] },
  example: SAMPLE_COIN,
};

export async function GET() {
  return NextResponse.json({
    openapi: "3.1.0",
    info: {
      title: "Paper Desk API",
      version: "0.1.0",
      description: "Read-only paper-trading desk data over x402 (USDC). Paper/simulated, not financial advice, no trade signals.",
      "x-guidance": "Paid GET endpoints, no account needed; pay per call with x402 (USDC on Solana, and Base when BASE_PAY_TO_ADDRESS is set). 1) GET /api/signals/squeeze?coin=BTC ($0.01): crowded-short / Squeeze Gate verdict (PASS/BLOCK) with funding, premium, OI change, and RSI; missing fields are null with a reason; invalid coin returns 400 before payment. 2) GET /api/signals/funding?coin=BTC ($0.01): funding rate, premium, OI and OI delta for that coin. 3) GET /api/signals/macro ($0.005): combined macro score (Nasdaq, VIX, dollar) plus BTC ETF flows, with components. 4) GET /api/track-record ($0.005): paper fills, gated signals with reasons, win rate, P&L and drawdown at 5x and the 40x shadow account, clearly labeled paper/simulated. Free teaser: GET /api/signals/sample (latest-pass teaser). Also free: /api/health, /api/pricing, /llms.txt, /.well-known/x402, /openapi.json. x402 v2 is the default 402; append ?x402v=1 or send X-X402-Version: 1 for a v1-shaped body. Payments are final. There is no paid trade-signal endpoint.",
      termsOfService: `${PUBLIC_BASE}/terms`,
      "x-payment-recipients": {
        solana: { network: NETWORK, asset: SOLANA_USDC, payTo: PAY_TO_CONFIGURED ? PAY_TO : null },
        ...(BASE_ENABLED ? { base: { network: BASE_NETWORK, asset: BASE_USDC, payTo: BASE_PAY_TO } } : {}),
      },
    },
    servers: [{ url: PUBLIC_BASE }],
    paths: {
      "/api/signals/squeeze": {
        get: {
          operationId: "getSqueezeGate",
          summary: "Squeeze Gate (crowded shorts) for one coin",
          description: `PASS/BLOCK verdict plus funding, premium, OI change, and RSI. Example: /api/signals/squeeze?coin=${SAMPLE_COIN}. Free teaser: /api/signals/sample.`,
          tags: ["Signals"],
          "x-payment-info": pay("0.01"),
          parameters: [coinParam],
          responses: {
            "200": { description: "Squeeze report", content: json({ type: "object" }, SQUEEZE_EXAMPLE) },
            "400": { description: "Missing or invalid coin (rejected before payment; not charged)" },
            "402": { description: "Payment Required" },
            "503": { description: "PAY_TO_ADDRESS unset, or snapshot unavailable" },
          },
        },
      },
      "/api/signals/funding": {
        get: {
          operationId: "getFundingOi",
          summary: "Funding and open interest for one coin",
          description: `Hourly funding, mark vs oracle premium, OI and OI change. Example: /api/signals/funding?coin=${SAMPLE_COIN}.`,
          tags: ["Signals"],
          "x-payment-info": pay("0.01"),
          parameters: [coinParam],
          responses: {
            "200": { description: "Funding/OI snapshot", content: json({ type: "object" }, FUNDING_EXAMPLE) },
            "400": { description: "Missing or invalid coin (rejected before payment; not charged)" },
            "402": { description: "Payment Required" },
            "503": { description: "PAY_TO_ADDRESS unset, or snapshot unavailable" },
          },
        },
      },
      "/api/signals/macro": {
        get: {
          operationId: "getMacroScore",
          summary: "Macro score and ETF flows",
          description: "Combined Nasdaq/VIX/dollar score plus BTC spot ETF flows, with components.",
          tags: ["Signals"],
          "x-payment-info": pay("0.005"),
          responses: {
            "200": { description: "Macro and ETF score", content: json({ type: "object" }, MACRO_EXAMPLE) },
            "402": { description: "Payment Required" },
            "503": { description: "PAY_TO_ADDRESS unset, or snapshot unavailable" },
          },
        },
      },
      "/api/track-record": {
        get: {
          operationId: "getTrackRecord",
          summary: "Paper track record",
          description: "Logged paper fills, gated signals, win rate, P&L and drawdown at 5x and 40x. Labeled paper/simulated.",
          tags: ["Track record"],
          "x-payment-info": pay("0.005"),
          responses: {
            "200": { description: "Paper track record", content: json({ type: "object" }, TRACK_EXAMPLE) },
            "402": { description: "Payment Required" },
            "503": { description: "PAY_TO_ADDRESS unset, or snapshot unavailable" },
          },
        },
      },
      "/api/signals/sample": {
        get: {
          operationId: "getSampleTeaser",
          summary: "Free latest-pass teaser",
          description: "Unpaid teaser of the last desk pass (verdict + combined score + links to paid routes).",
          tags: ["Free"],
          responses: { "200": { description: "Free teaser" } },
        },
      },
      "/api/health": {
        get: { operationId: "getHealth", summary: "Health", tags: ["Free"], responses: { "200": { description: "Health" } } },
      },
      "/api/pricing": {
        get: { operationId: "getPricing", summary: "Prices and payTo", tags: ["Free"], responses: { "200": { description: "Pricing" } } },
      },
    },
    "x-disclaimer": DISCLAIMER,
    "x-prices": PRICES,
  }, { headers: { "cache-control": "public, max-age=300" } });
}
