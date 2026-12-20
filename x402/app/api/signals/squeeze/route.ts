import { paidCoinRoute } from "@/lib/paid";
import { squeezeDiscovery } from "@/lib/discovery";
import { squeezePayload } from "@/lib/data";
import { PUBLIC_BASE, SAMPLE_COIN } from "@/lib/x402";

export const { GET, OPTIONS } = paidCoinRoute({
  path: "/api/signals/squeeze",
  priceKey: "squeeze",
  description: "Paper Desk Squeeze Gate: whether shorts look crowded on a Hyperliquid perp (BTC/ETH/SOL/XRP), with funding, premium (mark vs oracle), OI change, and RSI, plus a PASS/BLOCK verdict and reason. Paper/simulated, not financial advice, not a trade signal.",
  extensions: squeezeDiscovery,
  build: (data, coin) => squeezePayload(data, coin as any),
  usage: `GET ${PUBLIC_BASE}/api/signals/squeeze?coin=${SAMPLE_COIN} (coin=BTC|ETH|SOL|XRP). $0.01 USDC via x402. Invalid/placeholder coin is rejected 400 before settlement (never charged). Free teaser: ${PUBLIC_BASE}/api/signals/sample`,
});
