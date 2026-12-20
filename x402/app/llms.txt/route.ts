import {
  BASE_ENABLED, BASE_NETWORK, BASE_PAY_TO, BASE_USDC, DISCLAIMER, FACILITATOR_NAME,
  IS_TESTNET, NETWORK, PAY_TO, PAY_TO_CONFIGURED, PRICES, PUBLIC_BASE, SAMPLE_COIN, SOLANA_USDC,
} from "@/lib/x402";

export async function GET() {
  const solPay = PAY_TO_CONFIGURED
    ? `→ payTo ${PAY_TO}`
    : "(PAY_TO_ADDRESS unset; paid routes return 503)";
  const baseLine = BASE_ENABLED
    ? `Base ${BASE_NETWORK} (USDC ${BASE_USDC}) → payTo ${BASE_PAY_TO}; both via ${FACILITATOR_NAME}.`
    : "Base is not enabled (set BASE_PAY_TO_ADDRESS on mainnet to accept Base USDC).";
  const body = `# Paper Desk

> Read-only paper-trading desk data (Hyperliquid perps squeeze/funding, macro + ETF score, paper track record) sold pay-per-request via x402 (HTTP 402, USDC). ${DISCLAIMER} No trade-signal endpoint is offered.

## Free
- [Health](${PUBLIC_BASE}/api/health)
- [Pricing JSON](${PUBLIC_BASE}/api/pricing): network, payTo (if configured), prices
- [Latest-pass teaser](${PUBLIC_BASE}/api/signals/sample)
- [x402 discovery](${PUBLIC_BASE}/.well-known/x402)
- [OpenAPI 3.1](${PUBLIC_BASE}/openapi.json)
- [Terms](${PUBLIC_BASE}/terms)

## Paid (x402, exact scheme, GET only so facilitators can index them)
Prices follow the Trench Lessons ladder: $0.01 for a per-coin check, $0.005 for a compact snapshot. Pay with USDC on Solana (CAIP-2 ${NETWORK}, USDC mint ${SOLANA_USDC}) ${solPay}, via the ${FACILITATOR_NAME} facilitator${IS_TESTNET ? " (testnet — use PayAI https://facilitator.payai.network on mainnet; x402.org is testnet-only)" : ""}. ${baseLine} If PAY_TO_ADDRESS is unset, paid routes return 503 rather than falling back to a default wallet.
- GET ${PUBLIC_BASE}/api/signals/squeeze?coin=${SAMPLE_COIN} — ${PRICES.squeeze} — crowded-short / Squeeze Gate verdict (PASS/BLOCK) with funding, premium (mark vs oracle), OI change, and RSI, plus reason. coin=BTC|ETH|SOL|XRP. Invalid or placeholder coin → 400, never charged. Missing fields are null with a reason. Free teaser: ${PUBLIC_BASE}/api/signals/sample
- GET ${PUBLIC_BASE}/api/signals/funding?coin=${SAMPLE_COIN} — ${PRICES.funding} — funding rate, premium, OI and OI change vs the previous desk pass for one coin. Same coin validation.
- GET ${PUBLIC_BASE}/api/signals/macro — ${PRICES.macro} — combined macro score (Nasdaq, VIX, dollar) and BTC spot ETF flows, with each component.
- GET ${PUBLIC_BASE}/api/track-record — ${PRICES.trackRecord} — logged paper record (fills, gated signals with reasons, win rate, P&L and max drawdown at 5x and the 40x shadow account). Clearly labeled paper/simulated.

x402 v1 clients: the default 402 is v2 (PAYMENT-REQUIRED header, CAIP-2 networks). Append ?x402v=1 (or send X-X402-Version: 1) to get a v1-shaped 402 body. X-PAYMENT payments are accepted and mirrored in X-PAYMENT-RESPONSE.

Call without payment to receive 402 with a base64 PAYMENT-REQUIRED header (300s timeout, cache-control: no-store); pay with an x402 client and retry with PAYMENT-SIGNATURE. Payments are final per call. Do not list or charge until the user approves a launch (see LAUNCH.md). A paid trade-signal endpoint is blocked until 100+ live paper trades show positive P&L after fees.
`;
  return new Response(body, { headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "public, max-age=300" } });
}
