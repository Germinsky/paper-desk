import { NextResponse } from "next/server";
import {
  BASE_ENABLED, BASE_NETWORK, BASE_PAY_TO, BASE_USDC, DISCLAIMER, FACILITATOR_NAME,
  IS_TESTNET, NETWORK, NETWORK_NAME, PAY_TO, PAY_TO_CONFIGURED, PRICES, PUBLIC_BASE,
  SAMPLE_COIN, SERVICE, SOLANA_USDC,
} from "@/lib/x402";
import { FUNDING_EXAMPLE, MACRO_EXAMPLE, SQUEEZE_EXAMPLE, TRACK_EXAMPLE } from "@/lib/discovery";

const atomic = (usd: string) => String(Math.round(parseFloat(usd.replace("$", "")) * 1e6));
const pay = (usd: string) => ({
  price: usd, priceUsd: usd.replace("$", ""), currency: "USD",
  amount: atomic(usd), maxAmountRequired: atomic(usd), amountUsdc: parseFloat(usd.replace("$", "")),
  network: NETWORK, caip2: NETWORK, chain: NETWORK_NAME, networkName: NETWORK_NAME === "solana" ? "solana-mainnet" : "solana-devnet",
  asset: SOLANA_USDC, assetSymbol: "USDC", decimals: 6,
  payTo: PAY_TO_CONFIGURED ? PAY_TO : null, scheme: "exact",
  facilitator: FACILITATOR_NAME, paymentProvider: FACILITATOR_NAME,
});
const accepts = (usd: string) => {
  const p = pay(usd);
  const out: any[] = [];
  if (PAY_TO_CONFIGURED) out.push({ scheme: "exact", network: p.network, asset: p.asset, amount: p.amount, maxAmountRequired: p.amount, payTo: p.payTo, maxTimeoutSeconds: 300 });
  if (BASE_ENABLED) out.push({ scheme: "exact", network: BASE_NETWORK, asset: BASE_USDC, amount: p.amount, maxAmountRequired: p.amount, payTo: BASE_PAY_TO, maxTimeoutSeconds: 300 });
  return out;
};

export async function GET() {
  const squeezeUrl = `${PUBLIC_BASE}/api/signals/squeeze?coin=${SAMPLE_COIN}`;
  const squeeze = {
    url: squeezeUrl, resource: squeezeUrl, endpoint: squeezeUrl,
    path: `/api/signals/squeeze?coin=${SAMPLE_COIN}`,
    urlTemplate: `${PUBLIC_BASE}/api/signals/squeeze?coin={coin}`,
    pathTemplate: "/api/signals/squeeze?coin={coin}",
    queryParams: { coin: SAMPLE_COIN },
    queryParamsSchema: { type: "object", properties: { coin: { type: "string", enum: ["BTC", "ETH", "SOL", "XRP"], example: SAMPLE_COIN } }, required: ["coin"] },
    method: "GET", name: "Paper Desk squeeze gate",
    description: "Whether shorts look crowded on a Hyperliquid perp, with funding, premium, OI change, RSI, and a PASS/BLOCK verdict. Paper/simulated, not financial advice, not a trade signal. Invalid coin returns 400 before payment.",
    ...pay(PRICES.squeeze), accepts: accepts(PRICES.squeeze), mimeType: "application/json",
    inputSchema: { type: "object", properties: { coin: { type: "string", enum: ["BTC", "ETH", "SOL", "XRP"], in: "query", example: SAMPLE_COIN } }, required: ["coin"] },
    outputExample: SQUEEZE_EXAMPLE,
    freeSample: `${PUBLIC_BASE}/api/signals/sample`,
  };
  const fundingUrl = `${PUBLIC_BASE}/api/signals/funding?coin=${SAMPLE_COIN}`;
  const funding = {
    url: fundingUrl, resource: fundingUrl, endpoint: fundingUrl,
    path: `/api/signals/funding?coin=${SAMPLE_COIN}`,
    urlTemplate: `${PUBLIC_BASE}/api/signals/funding?coin={coin}`,
    pathTemplate: "/api/signals/funding?coin={coin}",
    queryParams: { coin: SAMPLE_COIN },
    queryParamsSchema: squeeze.queryParamsSchema,
    method: "GET", name: "Paper Desk funding and OI",
    description: "Hourly funding, mark vs oracle premium, and open-interest change vs the previous desk pass for BTC, ETH, SOL, or XRP. Paper/simulated, not financial advice.",
    ...pay(PRICES.funding), accepts: accepts(PRICES.funding), mimeType: "application/json",
    inputSchema: squeeze.inputSchema, outputExample: FUNDING_EXAMPLE,
    freeSample: `${PUBLIC_BASE}/api/signals/sample`,
  };
  const macroUrl = `${PUBLIC_BASE}/api/signals/macro`;
  const macro = {
    url: macroUrl, resource: macroUrl, endpoint: macroUrl, path: "/api/signals/macro",
    method: "GET", name: "Paper Desk macro and ETF score",
    description: "Combined macro score (Nasdaq, VIX, dollar) and BTC spot ETF flows, with each component. Paper/simulated, not financial advice.",
    ...pay(PRICES.macro), accepts: accepts(PRICES.macro), mimeType: "application/json",
    outputExample: MACRO_EXAMPLE,
    freeSample: `${PUBLIC_BASE}/api/signals/sample`,
  };
  const trackUrl = `${PUBLIC_BASE}/api/track-record`;
  const track = {
    url: trackUrl, resource: trackUrl, endpoint: trackUrl, path: "/api/track-record",
    method: "GET", name: "Paper Desk paper track record",
    description: "Logged paper record: fills, gated signals with reasons, win rate, P&L and max drawdown at 5x and the 40x shadow account. Labeled paper/simulated, not a live-money track record.",
    ...pay(PRICES.trackRecord), accepts: accepts(PRICES.trackRecord), mimeType: "application/json",
    outputExample: TRACK_EXAMPLE,
  };
  return NextResponse.json({
    version: 1,
    x402Version: 2,
    name: "Paper Desk",
    ...SERVICE, icon: SERVICE.iconUrl,
    description: "Read-only paper-trading desk data (Hyperliquid squeeze/funding, macro + ETF score, paper track record), pay-per-request via x402. Paper/simulated, not financial advice, no trade signals.",
    resources: [squeeze, funding, macro, track],
    items: [squeeze, funding, macro, track],
    network: NETWORK, chain: NETWORK_NAME,
    chains: BASE_ENABLED ? [NETWORK_NAME, "base"] : [NETWORK_NAME],
    networks: BASE_ENABLED ? [NETWORK, BASE_NETWORK] : [NETWORK],
    asset: SOLANA_USDC,
    payTo: PAY_TO_CONFIGURED ? PAY_TO : null,
    payToConfigured: PAY_TO_CONFIGURED,
    testnet: IS_TESTNET,
    recipients: PAY_TO_CONFIGURED ? (BASE_ENABLED ? [PAY_TO, BASE_PAY_TO] : [PAY_TO]) : [],
    ...(BASE_ENABLED ? { base: { network: BASE_NETWORK, asset: BASE_USDC, payTo: BASE_PAY_TO, facilitator: FACILITATOR_NAME } } : {}),
    facilitator: FACILITATOR_NAME, facilitators: [FACILITATOR_NAME],
    docs: `${PUBLIC_BASE}/llms.txt`, llms: `${PUBLIC_BASE}/llms.txt`, terms: `${PUBLIC_BASE}/terms`,
    openapi: `${PUBLIC_BASE}/openapi.json`,
    disclaimer: DISCLAIMER,
  }, { headers: { "cache-control": "public, max-age=300" } });
}
