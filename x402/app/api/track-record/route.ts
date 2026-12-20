import { paidPlainRoute } from "@/lib/paid";
import { trackDiscovery } from "@/lib/discovery";
import { trackPayload } from "@/lib/data";
import { PUBLIC_BASE } from "@/lib/x402";

export const { GET, OPTIONS } = paidPlainRoute({
  path: "/api/track-record",
  priceKey: "trackRecord",
  description: "Paper Desk logged paper record: fills, gated signals with reasons, win rate, P&L and max drawdown at 5x and the 40x shadow account. Clearly labeled paper/simulated, not financial advice, not a live money track record.",
  extensions: trackDiscovery,
  build: (data) => trackPayload(data),
  usage: `GET ${PUBLIC_BASE}/api/track-record. $0.005 USDC via x402. This is the paper log only.`,
  examplePath: "/api/track-record",
});
