import { NextResponse } from "next/server";
import {
  BASE_ENABLED, BASE_NETWORK, BASE_PAY_TO, BASE_USDC, CORS_HEADERS, DISCLAIMER,
  FACILITATOR_NAME, IS_TESTNET, NETWORK, NETWORK_NAME, PAY_TO, PAY_TO_CONFIGURED, PRICES, SOLANA_USDC,
} from "@/lib/x402";
import { withRateLimit } from "@/lib/rateLimit";

export const GET = withRateLimit(async () => {
  return NextResponse.json({
    disclaimer: DISCLAIMER,
    protocol: "x402",
    network: NETWORK_NAME,
    caip2: NETWORK,
    testnet: IS_TESTNET,
    asset: "USDC",
    assetAddress: SOLANA_USDC,
    facilitator: FACILITATOR_NAME,
    payToConfigured: PAY_TO_CONFIGURED,
    payTo: PAY_TO_CONFIGURED ? PAY_TO : null,
    ...(BASE_ENABLED ? { base: { network: BASE_NETWORK, asset: "USDC", assetAddress: BASE_USDC, payTo: BASE_PAY_TO, facilitator: FACILITATOR_NAME } } : {}),
    prices: {
      "/api/signals/squeeze?coin=BTC": PRICES.squeeze,
      "/api/signals/funding?coin=BTC": PRICES.funding,
      "/api/signals/macro": PRICES.macro,
      "/api/track-record": PRICES.trackRecord,
    },
    free: ["/api/health", "/api/pricing", "/api/signals/sample", "/llms.txt", "/.well-known/x402", "/openapi.json"],
    x402v1: "append ?x402v=1 (or header X-X402-Version: 1) for a v1-shaped 402 body; X-PAYMENT accepted on paid routes",
    note: "Paid routes are GET so facilitators can index them. Invalid coin returns 400 before payment. No trade-signal endpoint is offered.",
  }, { headers: { "cache-control": "public, max-age=300", ...CORS_HEADERS } });
});
