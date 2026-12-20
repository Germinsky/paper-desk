import { paidCoinRoute } from "@/lib/paid";
import { fundingDiscovery } from "@/lib/discovery";
import { fundingPayload } from "@/lib/data";
import { PUBLIC_BASE, SAMPLE_COIN } from "@/lib/x402";

export const { GET, OPTIONS } = paidCoinRoute({
  path: "/api/signals/funding",
  priceKey: "funding",
  description: "Paper Desk funding and open-interest snapshot for a Hyperliquid perp (BTC/ETH/SOL/XRP): hourly funding, mark vs oracle premium, OI and OI change vs the previous desk pass. Paper/simulated, not financial advice, not a trade signal.",
  extensions: fundingDiscovery,
  build: (data, coin) => fundingPayload(data, coin as any),
  usage: `GET ${PUBLIC_BASE}/api/signals/funding?coin=${SAMPLE_COIN} (coin=BTC|ETH|SOL|XRP). $0.01 USDC via x402. Invalid/placeholder coin is rejected 400 before settlement (never charged). Free teaser: ${PUBLIC_BASE}/api/signals/sample`,
});
