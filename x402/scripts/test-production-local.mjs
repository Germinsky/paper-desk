#!/usr/bin/env node
// Unpaid checks against a local `next start` production build.
// Never signs, sends, or settles a payment.
const BASE = process.env.TEST_BASE || "http://127.0.0.1:3403";
const ORIGIN = process.env.PUBLIC_BASE_URL || "https://paper-desk-x402.vercel.app";
const SOL_PAYTO = "7JAuWxcEpZL2wK3gm6eTR2p7d1SAofM4EHxuTgemAAae";
const BASE_PAYTO = "0xd46d5E0EBC17FAc1cb37e894A77F7d75A69Da944";
const SOL_NET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp";
const BASE_NET = "eip155:8453";
const SOL_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";
const BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";

function fail(msg, extra) {
  console.error("FAIL:", msg);
  if (extra !== undefined) console.error(typeof extra === "string" ? extra : JSON.stringify(extra, null, 2).slice(0, 2000));
  process.exit(1);
}

async function req(path) {
  const res = await fetch(BASE + path, { redirect: "manual" });
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch {}
  return { res, text, json, status: res.status, headers: res.headers };
}

function decodePR(header) {
  if (!header) return null;
  return JSON.parse(Buffer.from(header, "base64").toString("utf8"));
}

function hasPlaceholder(u) {
  return /\{[a-zA-Z_]+\}|:mint|<coin>|<COIN>/.test(u || "");
}

function assertAccepts(label, accepts, expectedAtomic) {
  const sol = (accepts || []).find((a) => a.network === SOL_NET);
  const evm = (accepts || []).find((a) => a.network === BASE_NET);
  if (!sol) fail(`${label} missing Solana mainnet accept`, accepts);
  if (!evm) fail(`${label} missing Base accept`, accepts);
  if (sol.scheme !== "exact" || evm.scheme !== "exact") fail(`${label} scheme != exact`, accepts);
  if (String(sol.amount ?? sol.maxAmountRequired) !== String(expectedAtomic)) fail(`${label} sol amount`, sol);
  if (String(evm.amount ?? evm.maxAmountRequired) !== String(expectedAtomic)) fail(`${label} base amount`, evm);
  if (sol.payTo !== SOL_PAYTO) fail(`${label} Solana payTo`, sol);
  if (evm.payTo !== BASE_PAYTO) fail(`${label} Base payTo`, evm);
  if ((sol.asset || "").toLowerCase() !== SOL_USDC.toLowerCase() && sol.asset !== SOL_USDC) {
    // asset may be omitted in some 402 bodies but should be in the header
  }
  if (sol.asset && sol.asset !== SOL_USDC) fail(`${label} Solana USDC asset`, sol);
  if (evm.asset && evm.asset.toLowerCase() !== BASE_USDC.toLowerCase()) fail(`${label} Base USDC asset`, evm);
  return { sol, evm };
}

function assert402(label, r, expectedAtomic) {
  if (r.status !== 402) fail(`${label} expected 402, got ${r.status}`, r.text.slice(0, 800));
  if (!/no-store/i.test(r.headers.get("cache-control") || "")) fail(`${label} missing cache-control: no-store`);
  const pr = decodePR(r.headers.get("payment-required"));
  if (!pr || pr.x402Version !== 2) fail(`${label} PAYMENT-REQUIRED not v2`, pr);
  const { sol, evm } = assertAccepts(label + " header", pr.accepts, expectedAtomic);
  if (!r.json?.accepts) fail(`${label} body missing accepts`, r.json);
  assertAccepts(label + " body", r.json.accepts, expectedAtomic);
  if (!r.json.hint) fail(`${label} missing hint`);
  if (!r.json.sample) fail(`${label} missing sample`);
  console.log(`  ok 402 ${label} amount=${expectedAtomic} sol=${sol.payTo} base=${evm.payTo}`);
  return pr;
}

const r = {};
r.health = await req("/api/health");
if (r.health.status !== 200) fail("health not 200", r.health.text);
if (r.health.headers.get("payment-required")) fail("health should be free");
if (r.health.json?.ok !== true) fail("health.ok", r.health.json);
if (r.health.json.network !== "solana") fail("health should report mainnet", r.health.json);
if (r.health.json.testnet !== false) fail("health.testnet should be false", r.health.json);
console.log("  ok free /api/health network=", r.health.json.network, "facilitator=", r.health.json.facilitator, "as_of=", r.health.json.snapshot?.as_of_cst);

r.pricing = await req("/api/pricing");
if (r.pricing.status !== 200) fail("pricing not 200", r.pricing.text);
if (r.pricing.json?.payTo !== SOL_PAYTO) fail("pricing payTo", r.pricing.json);
if (r.pricing.json?.base?.payTo !== BASE_PAYTO) fail("pricing base.payTo", r.pricing.json);
if (r.pricing.json?.caip2 !== SOL_NET) fail("pricing caip2", r.pricing.json);
if (r.pricing.json?.assetAddress !== SOL_USDC) fail("pricing asset", r.pricing.json);
console.log("  ok free /api/pricing payTo=", r.pricing.json.payTo, "base=", r.pricing.json.base.payTo);

r.sample = await req("/api/signals/sample");
if (r.sample.status !== 200 || r.sample.headers.get("payment-required")) fail("sample should be free 200", r.sample.text);
console.log("  ok free /api/signals/sample");

r.llms = await req("/llms.txt");
if (r.llms.status !== 200) fail("llms.txt not 200", r.llms.text.slice(0, 300));
for (const needle of [SOL_PAYTO, BASE_PAYTO, ORIGIN, SOL_NET, SOL_USDC, BASE_USDC]) {
  if (!r.llms.text.includes(needle)) fail(`llms.txt missing ${needle}`, r.llms.text);
}
if (hasPlaceholder(r.llms.text.split("\n").find((l) => l.includes("/api/signals/squeeze?coin=")) || "")) {
  fail("llms.txt squeeze URL looks like a template placeholder");
}
console.log("  ok free /llms.txt (addresses + placeholder origin)");

r.disc = await req("/.well-known/x402");
if (r.disc.status !== 200) fail("discovery not 200", r.disc.text.slice(0, 400));
const d = r.disc.json;
if (d.version !== 1 || d.x402Version !== 2) fail("discovery versions", d);
if (d.payTo !== SOL_PAYTO) fail("discovery payTo", d);
if (!d.base || d.base.payTo !== BASE_PAYTO) fail("discovery base.payTo", d);
if (d.network !== SOL_NET) fail("discovery network", d);
if (d.asset !== SOL_USDC) fail("discovery asset", d);
if (!Array.isArray(d.resources) || d.resources.length < 4) fail("discovery resources", d.resources);
for (const res of d.resources) {
  for (const key of ["url", "resource"]) {
    if (!res[key]) fail(`discovery missing ${key}`, res);
    if (hasPlaceholder(res[key])) fail(`placeholder in discovery ${key}: ${res[key]}`);
    if (!String(res[key]).startsWith(ORIGIN)) fail(`discovery ${key} should use placeholder origin ${ORIGIN}`, res[key]);
  }
  const acc = res.accepts || [];
  assertAccepts(`discovery ${res.path || res.url}`, acc, res.amount || acc[0]?.amount);
}
console.log("  ok free /.well-known/x402 resources=", d.resources.map((x) => x.path || x.url));

r.oa = await req("/openapi.json");
if (r.oa.status !== 200 || r.oa.json?.openapi !== "3.1.0") fail("openapi", r.oa.text.slice(0, 200));
const rec = r.oa.json.info?.["x-payment-recipients"];
if (!rec?.solana || rec.solana.payTo !== SOL_PAYTO) fail("openapi x-payment-recipients solana", rec);
if (!rec?.base || rec.base.payTo !== BASE_PAYTO) fail("openapi x-payment-recipients base", rec);
if (!r.oa.json.servers?.[0]?.url || r.oa.json.servers[0].url !== ORIGIN) fail("openapi servers url should be placeholder origin", r.oa.json.servers);
for (const p of ["/api/signals/squeeze", "/api/signals/funding", "/api/signals/macro", "/api/track-record"]) {
  const pi = r.oa.json.paths[p]?.get?.["x-payment-info"];
  if (!pi) fail(`openapi ${p} missing x-payment-info`);
  if (pi.payTo !== SOL_PAYTO) fail(`openapi ${p} x-payment-info.payTo`, pi);
  if (pi.base?.payTo !== BASE_PAYTO) fail(`openapi ${p} x-payment-info.base.payTo`, pi);
}
console.log("  ok free /openapi.json recipients + placeholder origin");

assert402("squeeze", await req("/api/signals/squeeze?coin=BTC"), 10000);
assert402("funding", await req("/api/signals/funding?coin=BTC"), 10000);
assert402("macro", await req("/api/signals/macro"), 5000);
assert402("track-record", await req("/api/track-record"), 5000);

r.bad = await req("/api/signals/squeeze?coin=DOGE");
if (r.bad.status !== 400) fail("invalid coin expected 400", r.bad.text);
if (r.bad.headers.get("payment-required")) fail("invalid coin must not be 402");
if (r.bad.json?.error !== "invalid_coin") fail("invalid coin body", r.bad.json);
console.log("  ok 400 invalid coin before paywall");

console.log("\nAll local production unpaid checks passed. No payment was signed or sent. No deploy.");
