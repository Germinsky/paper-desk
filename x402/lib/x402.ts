import { x402ResourceServer, withX402 as baseWithX402 } from "@x402/next";
import { HTTPFacilitatorClient } from "@x402/core/server";
import { ExactSvmScheme } from "@x402/svm/exact/server";
import { ExactEvmScheme } from "@x402/evm/exact/server";
import { createFacilitatorConfig } from "@payai/facilitator";
import { bazaarResourceServerExtension } from "@x402/extensions/bazaar";
import { COINS, DISCLAIMER, PUBLIC_BASE, SAMPLE_COIN, type Coin } from "@/lib/constants";
export { COINS, DISCLAIMER, PUBLIC_BASE, SAMPLE_COIN, type Coin };

// Single switch: X402_NETWORK = "solana-devnet" (default for local) | "solana" (mainnet, launch only).
const NETWORKS = {
  "solana-devnet": "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
  solana: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
} as const;
export const NETWORK_NAME = (process.env.X402_NETWORK === "solana" ? "solana" : "solana-devnet") as keyof typeof NETWORKS;
export const NETWORK = NETWORKS[NETWORK_NAME];
export const IS_TESTNET = NETWORK_NAME !== "solana";
export const SOLANA_USDC = NETWORK_NAME === "solana"
  ? "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
  : "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU";

// x402.org facilitator is testnet-only. For mainnet set X402_FACILITATOR_URL=https://facilitator.payai.network
export const FACILITATOR_URL = process.env.X402_FACILITATOR_URL || "https://x402.org/facilitator";

// No silent System Program default. If PAY_TO_ADDRESS is unset, paid routes return 503.
const PAY_TO_RAW = (process.env.PAY_TO_ADDRESS || "").trim();
export const PAY_TO_CONFIGURED = PAY_TO_RAW.length > 0;
export const PAY_TO = PAY_TO_RAW;
export const PAY_TO_UNCONFIGURED_BODY = {
  error: "pay_to_unconfigured",
  message: "PAY_TO_ADDRESS is not set. Paid routes are disabled until a public receiving address is provided. This process never holds a wallet key.",
  disclaimer: "Paper/simulated, not financial advice.",
};

function facilitatorConfig(): any {
  if (/payai\.network/.test(FACILITATOR_URL)) {
    return { ...createFacilitatorConfig(process.env.PAYAI_API_KEY_ID, process.env.PAYAI_API_KEY_SECRET), url: FACILITATOR_URL };
  }
  const auth = process.env.X402_FACILITATOR_AUTH;
  if (!auth) return { url: FACILITATOR_URL };
  const h = { Authorization: auth };
  return { url: FACILITATOR_URL, createAuthHeaders: async () => ({ verify: h, settle: h, supported: h }) };
}
export const FACILITATOR_NAME = /payai\.network/.test(FACILITATOR_URL) ? "PayAI" : new URL(FACILITATOR_URL).host;
export const server = new x402ResourceServer(new HTTPFacilitatorClient(facilitatorConfig())).register(NETWORK, new ExactSvmScheme());
server.registerExtension(bazaarResourceServerExtension);

export const BASE_NETWORK = "eip155:8453";
export const BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
export const BASE_PAY_TO = (process.env.BASE_PAY_TO_ADDRESS || "").trim();
export const BASE_ENABLED = /^0x[0-9a-fA-F]{40}$/.test(BASE_PAY_TO) && !IS_TESTNET;
if (BASE_ENABLED) server.register(BASE_NETWORK as any, new ExactEvmScheme());

export const PRICES = { squeeze: "$0.01", funding: "$0.01", macro: "$0.005", trackRecord: "$0.005" };

export const accept = (price: string) => {
  const out: any[] = [];
  if (PAY_TO_CONFIGURED) out.push({ scheme: "exact", price, network: NETWORK, payTo: PAY_TO });
  if (BASE_ENABLED) out.push({ scheme: "exact", price, network: BASE_NETWORK, payTo: BASE_PAY_TO });
  return out;
};

export const SERVICE = {
  serviceName: "Paper Desk",
  tags: ["hyperliquid", "funding", "squeeze", "paper-trading", "macro"],
  iconUrl: "",
};


export const CORS_HEADERS: Record<string, string> = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, HEAD, OPTIONS",
  "access-control-allow-headers": "PAYMENT-SIGNATURE, X-PAYMENT, Content-Type, X-X402-Version",
  "access-control-expose-headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-RESPONSE",
  "access-control-max-age": "86400",
};
export function withCors<T extends (req: any, ctx?: any) => Promise<Response>>(h: T): T {
  return (async (req: any, ctx?: any) => {
    const res = await h(req, ctx);
    const headers = new Headers(res.headers);
    for (const [k, v] of Object.entries(CORS_HEADERS)) headers.set(k, v);
    return new Response(res.body, { status: res.status, statusText: res.statusText, headers });
  }) as T;
}
export const corsPreflight = async () => new Response(null, { status: 204, headers: CORS_HEADERS });

export const DEFAULT_402_HINT =
  `Payment required: pay with USDC on ${IS_TESTNET ? "Solana devnet" : "Solana mainnet"} via an x402 client (@x402/fetch + @x402/svm), retry with PAYMENT-SIGNATURE. Docs: ${PUBLIC_BASE}/llms.txt`;

// ---- x402 v1 client compatibility (additive; v2 is the default) ----
const V1_TO_V2_NET: Record<string, string> = {
  solana: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
  "solana-devnet": "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
  base: "eip155:8453",
  "base-sepolia": "eip155:84532",
};
const V2_TO_V1_NET: Record<string, string> = Object.fromEntries(Object.entries(V1_TO_V2_NET).map(([k, v]) => [v, k]));
export function wantsV1(req: { headers: Headers; url: string }): boolean {
  if (req.headers.get("x-payment")) return true;
  if (req.headers.get("payment-signature")) return false;
  if ((req.headers.get("x-x402-version") || "").trim() === "1") return true;
  try {
    const u = new URL(req.url);
    const q = u.searchParams.get("x402v") ?? u.searchParams.get("x402version");
    if (q === "1") return true;
  } catch {}
  return process.env.X402_V1_DEFAULT === "1";
}
export function v1Accepts(pr: any, resourceUrl: string): any[] {
  const r = pr?.resource || {};
  return (pr?.accepts || []).flatMap((a: any) => {
    const network = V2_TO_V1_NET[a.network];
    if (!network) return [];
    const amount = a.amount ?? a.maxAmountRequired;
    if (amount === undefined) return [];
    return [{
      scheme: a.scheme, network, maxAmountRequired: String(amount), resource: resourceUrl,
      description: r.description || "", mimeType: r.mimeType || "application/json",
      payTo: a.payTo, maxTimeoutSeconds: a.maxTimeoutSeconds ?? 300, asset: a.asset, extra: a.extra || {},
    }];
  });
}
export function withV1<T extends (req: any, ctx?: any) => Promise<Response>>(h: T): T {
  return (async (req: any, ctx?: any) => {
    const v1 = req.headers.get("x-payment");
    if (v1 && !req.headers.get("payment-signature")) {
      try {
        const p1 = JSON.parse(Buffer.from(v1, "base64").toString("utf8"));
        const want = V1_TO_V2_NET[String(p1?.network)];
        if (want && p1?.payload && p1.scheme === "exact") {
          const hdrs = new Headers(req.headers); hdrs.delete("x-payment");
          const probe = await h(new (req.constructor)(req.url, { method: req.method, headers: hdrs }), ctx);
          const pr = JSON.parse(Buffer.from(probe.headers.get("payment-required") || "", "base64").toString("utf8"));
          const accepted = (pr.accepts || []).find((a: any) => a.network === want && a.scheme === "exact");
          if (accepted) {
            req.headers.set("payment-signature", Buffer.from(JSON.stringify({ x402Version: 2, resource: pr.resource, accepted, payload: p1.payload }), "utf8").toString("base64"));
          }
        }
      } catch { /* malformed v1 header: fall through to the normal 402 */ }
    }
    const res = await h(req, ctx);
    const settled = res.headers.get("payment-response");
    if (settled && !res.headers.get("x-payment-response")) {
      const headers = new Headers(res.headers);
      headers.set("x-payment-response", settled);
      return new Response(res.body, { status: res.status, statusText: res.statusText, headers });
    }
    return res;
  }) as T;
}
export const withX402 = ((handler: any, routes: any, srv: any) => withV1(baseWithX402(handler, routes, srv))) as typeof baseWithX402;

export function with402Body<T extends (req: any, ctx?: any) => Promise<Response>>(h: T, extra: Record<string, unknown> = {}): T {
  return (async (req: any, ctx?: any) => {
    const res = await h(req, ctx);
    if (res.status !== 402) return res;
    const hdr = res.headers.get("payment-required");
    if (!hdr) return res;
    let body: any = {};
    try { body = JSON.parse(await res.clone().text() || "{}"); } catch {}
    let pr: any;
    try { pr = JSON.parse(Buffer.from(hdr, "base64").toString("utf8")); } catch { return res; }
    // Keep a 300s timeout on accepts if the middleware omitted it.
    if (Array.isArray(pr.accepts)) {
      pr.accepts = pr.accepts.map((a: any) => ({ maxTimeoutSeconds: 300, ...a }));
    }
    pr.resource = { ...(pr.resource || {}), ...SERVICE };
    const out = {
      ...pr,
      ...(body && typeof body === "object" ? body : {}),
      hint: DEFAULT_402_HINT,
      ...extra,
      resource: pr.resource,
      service: { name: SERVICE.serviceName, tags: SERVICE.tags, icon: SERVICE.iconUrl },
      accepts: pr.accepts,
      x402Version: pr.x402Version,
      error: pr.error || "Payment required",
      disclaimer: DISCLAIMER,
    };
    const headers = new Headers(res.headers);
    headers.set("content-type", "application/json");
    headers.set("cache-control", "no-store");
    headers.delete("content-length");
    headers.set("payment-required", Buffer.from(JSON.stringify(pr), "utf8").toString("base64"));
    if (wantsV1(req)) {
      const { resource: _r, extensions: _e, service: _s, ...rest } = out as any;
      const accepts = v1Accepts(pr, pr.resource?.url || req.url);
      if (accepts.length) return new Response(JSON.stringify({ ...rest, x402Version: 1, accepts }), { status: 402, headers });
    }
    return new Response(JSON.stringify(out), { status: 402, headers });
  }) as T;
}

export function unconfiguredPayTo(): Response {
  return new Response(JSON.stringify(PAY_TO_UNCONFIGURED_BODY), {
    status: 503,
    headers: { "content-type": "application/json", "cache-control": "no-store", ...CORS_HEADERS },
  });
}
