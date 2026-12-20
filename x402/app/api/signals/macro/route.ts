import { paidPlainRoute } from "@/lib/paid";
import { macroDiscovery } from "@/lib/discovery";
import { macroPayload } from "@/lib/data";
import { PUBLIC_BASE } from "@/lib/x402";

export const { GET, OPTIONS } = paidPlainRoute({
  path: "/api/signals/macro",
  priceKey: "macro",
  description: "Paper Desk combined macro score (Nasdaq, VIX, dollar) and BTC spot ETF flows, with each component from the last desk pass. Paper/simulated, not financial advice, not a trade signal.",
  extensions: macroDiscovery,
  build: (data) => macroPayload(data),
  usage: `GET ${PUBLIC_BASE}/api/signals/macro. $0.005 USDC via x402. Free teaser: ${PUBLIC_BASE}/api/signals/sample`,
  examplePath: "/api/signals/macro",
});
