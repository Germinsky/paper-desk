import { CORS_HEADERS, DISCLAIMER } from "@/lib/x402";

// Simple in-memory sliding window. Fine for a single local/Node process; not a cluster store.
const WINDOW_MS = 60_000;
const MAX = Number(process.env.RATE_LIMIT_PER_MIN || 60);
const hits = new Map<string, number[]>();

function ipOf(req: Request): string {
  const xf = req.headers.get("x-forwarded-for");
  if (xf) return xf.split(",")[0].trim();
  return req.headers.get("x-real-ip") || "local";
}

export function rateLimit(req: Request): Response | null {
  const ip = ipOf(req);
  const now = Date.now();
  const arr = (hits.get(ip) || []).filter((t) => now - t < WINDOW_MS);
  arr.push(now);
  hits.set(ip, arr);
  if (arr.length > MAX) {
    return new Response(JSON.stringify({
      error: "rate_limited",
      message: `Too many requests: max ${MAX} per 60s. Retry later.`,
      disclaimer: DISCLAIMER,
    }), {
      status: 429,
      headers: { "content-type": "application/json", "retry-after": "60", "cache-control": "no-store", ...CORS_HEADERS },
    });
  }
  return null;
}

/** Apply rate limit (and CORS preflight) before any paywall so a 429 is never charged. */
export function withRateLimit<T extends (req: any, ctx?: any) => Promise<Response>>(h: T): T {
  return (async (req: any, ctx?: any) => {
    if (req.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }
    const limited = rateLimit(req);
    if (limited) return limited;
    return h(req, ctx);
  }) as T;
}
