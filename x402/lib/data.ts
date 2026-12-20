import { readFileSync, statSync } from "node:fs";
import { resolve } from "node:path";
import { COINS, Coin, DISCLAIMER, PUBLIC_BASE, SAMPLE_COIN } from "@/lib/constants";

export const DATA_PATH = resolve(process.cwd(), "data", "data.json");

let cache: { mtime: number; data: any } | null = null;

export function loadSnapshot(): { ok: true; data: any } | { ok: false; reason: string } {
  try {
    const mtime = statSync(DATA_PATH).mtimeMs;
    if (cache && cache.mtime === mtime) return { ok: true, data: cache.data };
    const data = JSON.parse(readFileSync(DATA_PATH, "utf8"));
    cache = { mtime, data };
    return { ok: true, data };
  } catch (e: any) {
    return { ok: false, reason: `data.json is missing or unreadable (${e?.code || e?.name || "error"}). Run python3 snapshot.py after a desk pass.` };
  }
}

export function stamp(extra: Record<string, unknown> = {}) {
  const loaded = loadSnapshot();
  const asOf = loaded.ok ? loaded.data.as_of : null;
  const asOfCst = loaded.ok ? loaded.data.as_of_cst : null;
  return {
    as_of: asOf,
    as_of_cst: asOfCst,
    disclaimer: DISCLAIMER,
    paper: true,
    simulated: true,
    not_financial_advice: true,
    ...extra,
  };
}

export function isCoin(v: string): v is Coin {
  return (COINS as readonly string[]).includes(v);
}

export function parseCoin(raw: string | null): { coin: Coin } | { error: "missing" | "invalid"; value: string } {
  const v = (raw || "").trim().toUpperCase();
  if (!v || ["{COIN}", ":COIN", "<COIN>", "{coin}", ":coin", "<coin>"].includes(v)) {
    return { error: "missing", value: v };
  }
  if (!isCoin(v)) return { error: "invalid", value: v };
  return { coin: v };
}

export function badCoin(kind: "missing" | "invalid", value: string) {
  return {
    error: kind === "missing" ? "missing_coin" : "invalid_coin",
    message: kind === "missing"
      ? `Pass a coin query, e.g. ${PUBLIC_BASE}/api/signals/squeeze?coin=${SAMPLE_COIN}. You were not charged.`
      : `coin must be one of ${COINS.join(", ")} (got ${JSON.stringify(value)}). You were not charged.`,
    accepted: COINS,
    example: `${PUBLIC_BASE}/api/signals/squeeze?coin=${SAMPLE_COIN}`,
    disclaimer: DISCLAIMER,
  };
}

export function squeezePayload(data: any, coin: Coin) {
  const c = data?.coins?.[coin];
  if (!c) {
    return stamp({
      coin,
      crowded_shorts: null,
      verdict: null,
      reason: `${coin} is not in the latest snapshot`,
      funding_h: null, premium: null, oi_change: null, rsi: null,
    });
  }
  const g = c.squeeze || null;
  return stamp({
    coin,
    crowded_shorts: g ? g.crowded_shorts : null,
    verdict: g ? g.verdict : null,
    reason: g ? g.reason : (c.missing_reason || "squeeze gate not in snapshot"),
    reasons: g?.reasons ?? null,
    funding_h: c.funding_h ?? null,
    premium: c.premium ?? null,
    oi_change: c.oi_change ?? null,
    oi_change_reason: c.oi_change_reason ?? null,
    rsi: c.rsi ?? null,
    rsi_reason: c.rsi_reason ?? null,
    mark: c.mark ?? null,
    missing: g?.missing ?? (c.missing_reason ? ["snapshot"] : []),
    thresholds: g?.thresholds ?? null,
    detail: g?.detail ?? null,
  });
}

export function fundingPayload(data: any, coin: Coin) {
  const c = data?.coins?.[coin];
  if (!c) {
    return stamp({
      coin,
      funding_h: null, premium: null, oi: null, oi_change: null, px_change: null, mark: null,
      reason: `${coin} is not in the latest snapshot`,
    });
  }
  return stamp({
    coin,
    mark: c.mark ?? null,
    funding_h: c.funding_h ?? null,
    premium: c.premium ?? null,
    oi: c.oi ?? null,
    oi_change: c.oi_change ?? null,
    oi_change_reason: c.oi_change_reason ?? null,
    px_change: c.px_change ?? null,
    units: { funding_h: "fraction per hour (e.g. -0.00001 = -0.001%/h)", premium: "mark vs oracle, fraction", oi_change: "fraction vs previous desk pass" },
  });
}

export function macroPayload(data: any) {
  return stamp({
    combined_score: data?.combined_risk_score ?? { score: null, reason: "combined score missing from snapshot" },
    macro: data?.macro ?? { score: null, reason: "macro missing from snapshot" },
    etf_flows: data?.etf ?? { score: null, reason: "etf missing from snapshot" },
  });
}

export function trackPayload(data: any) {
  const t = data?.track || {};
  return stamp({
    label: t.label || "paper/simulated, not a live track record of real money",
    by_account: t.by_account ?? null,
    fills: t.fills ?? [],
    gated_signals: t.gated_signals ?? [],
    skipped_roles: t.skipped_roles ?? [],
    open_positions: t.open_positions ?? [],
    pending_orders: t.pending_orders ?? [],
    passes: t.passes ?? null,
    equity_log_points: Array.isArray(data?.equity_log) ? data.equity_log.length : 0,
    note: "Live paper log only. A separate 30-day historical backtest lives in the desk's backtest.md and is not mixed into these numbers.",
  });
}

export function samplePayload(data: any) {
  const btc = data?.coins?.[SAMPLE_COIN];
  return stamp({
    teaser: true,
    free: true,
    coin: SAMPLE_COIN,
    last_pass: data?.as_of_cst ?? null,
    accounts: data?.last_pass_accounts ?? null,
    squeeze_teaser: btc?.squeeze
      ? { coin: SAMPLE_COIN, verdict: btc.squeeze.verdict, crowded_shorts: btc.squeeze.crowded_shorts, reason: btc.squeeze.reason }
      : { coin: SAMPLE_COIN, verdict: null, reason: btc?.missing_reason || "no squeeze reading in snapshot" },
    combined_score: data?.combined_risk_score?.score ?? null,
    paid: {
      squeeze: `${PUBLIC_BASE}/api/signals/squeeze?coin=${SAMPLE_COIN}`,
      funding: `${PUBLIC_BASE}/api/signals/funding?coin=${SAMPLE_COIN}`,
      macro: `${PUBLIC_BASE}/api/signals/macro`,
      track_record: `${PUBLIC_BASE}/api/track-record`,
    },
  });
}

export function snapshotOr503(): { ok: true; data: any } | { ok: false; response: Response } {
  const loaded = loadSnapshot();
  if (loaded.ok === true) return { ok: true as const, data: loaded.data };
  const reason = loaded.ok === false ? loaded.reason : "snapshot unavailable";
  return { ok: false as const, response: new Response(JSON.stringify(stamp({ error: "snapshot_unavailable", reason })), {
    status: 503, headers: { "content-type": "application/json", "cache-control": "no-store" },
  }) };
}
