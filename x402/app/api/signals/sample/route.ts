import { NextResponse } from "next/server";
import { withCors, corsPreflight } from "@/lib/x402";
import { withRateLimit } from "@/lib/rateLimit";
import { samplePayload, snapshotOr503 } from "@/lib/data";

export const OPTIONS = corsPreflight;
export const GET = withCors(withRateLimit(async () => {
  const snap = snapshotOr503();
  if (snap.ok === false) return snap.response;
  return NextResponse.json(samplePayload(snap.data), { headers: { "cache-control": "public, max-age=30" } });
}));
