import { DISCLAIMER, PRICES, PUBLIC_BASE } from "@/lib/x402";

export default function Page() {
  return (
    <main style={{ maxWidth: 720, margin: "0 auto", padding: "48px 24px", lineHeight: 1.5 }}>
      <p style={{ letterSpacing: "0.12em", fontSize: 12, color: "#8b9098" }}>PAPER / SIMULATED</p>
      <h1 style={{ fontSize: 32, margin: "8px 0 16px" }}>Paper Desk x402</h1>
      <p>{DISCLAIMER} This service is prepared locally and is not listed for sale yet. There is no trade-signal endpoint.</p>
      <h2>Free</h2>
      <ul>
        <li><a href="/api/health" style={{ color: "#8ab4f8" }}>GET /api/health</a></li>
        <li><a href="/api/pricing" style={{ color: "#8ab4f8" }}>GET /api/pricing</a></li>
        <li><a href="/api/signals/sample" style={{ color: "#8ab4f8" }}>GET /api/signals/sample</a> — latest-pass teaser</li>
        <li><a href="/llms.txt" style={{ color: "#8ab4f8" }}>/llms.txt</a></li>
        <li><a href="/.well-known/x402" style={{ color: "#8ab4f8" }}>/.well-known/x402</a></li>
        <li><a href="/openapi.json" style={{ color: "#8ab4f8" }}>/openapi.json</a></li>
        <li><a href="/terms" style={{ color: "#8ab4f8" }}>/terms</a></li>
      </ul>
      <h2>Paid (x402, GET)</h2>
      <ul>
        <li>GET /api/signals/squeeze?coin=BTC — {PRICES.squeeze}</li>
        <li>GET /api/signals/funding?coin=BTC — {PRICES.funding}</li>
        <li>GET /api/signals/macro — {PRICES.macro}</li>
        <li>GET /api/track-record — {PRICES.trackRecord}</li>
      </ul>
      <p style={{ color: "#8b9098", fontSize: 13 }}>Base: {PUBLIC_BASE}. Unpaid calls to paid routes return HTTP 402. Invalid coin returns 400 before any charge.</p>
    </main>
  );
}
