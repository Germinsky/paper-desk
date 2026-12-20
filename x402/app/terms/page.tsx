import { DISCLAIMER } from "@/lib/x402";
export const metadata = { title: "Terms — Paper Desk" };
export default function Terms() {
  return (
    <main style={{ maxWidth: 720, margin: "0 auto", padding: "48px 24px", lineHeight: 1.6 }}>
      <h1>Terms</h1>
      <p>{DISCLAIMER}</p>
      <p>Data comes from a paper-trading desk that never places real orders and never holds wallet keys. Figures can be incomplete, late, or wrong. Payments, if a paid route is ever enabled in production, are final per call. Do not use this as the basis for real trades. No warranty. We may rate-limit or block abusive clients.</p>
      <p><a href="/" style={{ color: "#8ab4f8" }}>Home</a></p>
    </main>
  );
}
