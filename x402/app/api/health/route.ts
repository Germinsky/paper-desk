import { NextResponse } from "next/server";
import { CORS_HEADERS, DISCLAIMER, IS_TESTNET, NETWORK_NAME, PAY_TO_CONFIGURED, FACILITATOR_NAME } from "@/lib/x402";
import { loadSnapshot } from "@/lib/data";
import { withRateLimit } from "@/lib/rateLimit";

export const GET = withRateLimit(async () => {
  const snap = loadSnapshot();
  return NextResponse.json({
    ok: true,
    service: "Paper Desk",
    free: true,
    network: NETWORK_NAME,
    testnet: IS_TESTNET,
    facilitator: FACILITATOR_NAME,
    pay_to_configured: PAY_TO_CONFIGURED,
    snapshot: snap.ok ? { as_of: snap.data.as_of, as_of_cst: snap.data.as_of_cst } : { as_of: null, reason: (snap as { ok: false; reason: string }).reason },
    disclaimer: DISCLAIMER,
  }, { headers: { "cache-control": "no-store", ...CORS_HEADERS } });
});
