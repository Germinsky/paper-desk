import { NextRequest, NextResponse } from "next/server";
import {
  PAY_TO_CONFIGURED, PRICES, PUBLIC_BASE, SAMPLE_COIN, accept, corsPreflight, server,
  unconfiguredPayTo, with402Body, withCors, withX402,
} from "@/lib/x402";
import { withRateLimit } from "@/lib/rateLimit";
import { badCoin, parseCoin, snapshotOr503 } from "@/lib/data";

export { corsPreflight };

type Built = (data: any, coin?: string) => any;

export function paidCoinRoute(opts: {
  path: string;
  priceKey: keyof typeof PRICES;
  description: string;
  extensions: any;
  build: Built;
  usage: string;
}) {
  const handler = async (req: NextRequest) => {
    const snap = snapshotOr503();
    if (snap.ok === false) return snap.response as any;
    const coin = (req.nextUrl.searchParams.get("coin") || "").trim().toUpperCase();
    return NextResponse.json(opts.build(snap.data, coin));
  };
  const paid = with402Body(
    withX402(handler, {
      [opts.path]: {
        accepts: accept(PRICES[opts.priceKey]),
        description: opts.description,
        mimeType: "application/json",
        extensions: opts.extensions,
      },
    } as any, server),
    {
      usage: opts.usage,
      sample: `${PUBLIC_BASE}/api/signals/sample`,
      example: `${PUBLIC_BASE}${opts.path}?coin=${SAMPLE_COIN}`,
      docs: `${PUBLIC_BASE}/llms.txt`,
    },
  );
  const route = withCors(withRateLimit(async (req: NextRequest) => {
    if (!PAY_TO_CONFIGURED) return unconfiguredPayTo();
    const picked = parseCoin(req.nextUrl.searchParams.get("coin"));
    const hasPayment = !!(req.headers.get("payment-signature") || req.headers.get("x-payment"));
    if ("error" in picked) {
      // Bare or placeholder coin, no payment: 402 discovery challenge (real example in body).
      if (picked.error === "missing" && !hasPayment) return paid(req);
      return NextResponse.json(badCoin(picked.error, picked.value), { status: 400, headers: { "cache-control": "no-store" } });
    }
    return paid(req);
  }));
  return { GET: route, OPTIONS: corsPreflight };
}

export function paidPlainRoute(opts: {
  path: string;
  priceKey: keyof typeof PRICES;
  description: string;
  extensions: any;
  build: Built;
  usage: string;
  examplePath: string;
}) {
  const handler = async () => {
    const snap = snapshotOr503();
    if (snap.ok === false) return snap.response as any;
    return NextResponse.json(opts.build(snap.data));
  };
  const paid = with402Body(
    withX402(handler, {
      [opts.path]: {
        accepts: accept(PRICES[opts.priceKey]),
        description: opts.description,
        mimeType: "application/json",
        extensions: opts.extensions,
      },
    } as any, server),
    {
      usage: opts.usage,
      sample: `${PUBLIC_BASE}/api/signals/sample`,
      example: `${PUBLIC_BASE}${opts.examplePath}`,
      docs: `${PUBLIC_BASE}/llms.txt`,
    },
  );
  const route = withCors(withRateLimit(async (req: NextRequest) => {
    if (!PAY_TO_CONFIGURED) return unconfiguredPayTo();
    return paid(req);
  }));
  return { GET: route, OPTIONS: corsPreflight };
}
