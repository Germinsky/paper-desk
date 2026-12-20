#!/usr/bin/env node
// Local unpaid checks only. Never signs, sends, or settles a payment.
const BASE = process.env.TEST_BASE || "http://127.0.0.1:3403";
const PLACEHOLDER_PAYTO = process.env.PAY_TO_ADDRESS || "11111111111111111111111111111111";

function fail(msg, extra) {
  console.error("FAIL:", msg);
  if (extra) console.error(extra);
  process.exit(1);
}

async function req(path, opts = {}) {
  const res = await fetch(BASE + path, { redirect: "manual", ...opts });
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch {}
  return { res, text, json, status: res.status, headers: res.headers };
}

function decodePR(header) {
  if (!header) return null;
  return JSON.parse(Buffer.from(header, "base64").toString("utf8"));
}

function assert402(label, r, expectedAtomic) {
  if (r.status !== 402) fail(`${label} expected 402, got ${r.status}`, r.text.slice(0, 500));
  const cc = r.headers.get("cache-control") || "";
  if (!/no-store/i.test(cc)) fail(`${label} missing cache-control: no-store`, cc);
  const hdr = r.headers.get("payment-required");
  if (!hdr) fail(`${label} missing PAYMENT-REQUIRED header`);
  const pr = decodePR(hdr);
  if (pr.x402Version !== 2) fail(`${label} PAYMENT-REQUIRED x402Version != 2`, pr);
  const acc = pr.accepts || [];
  if (!acc.length) fail(`${label} no accepts[]`, pr);
  const sol = acc.find((a) => String(a.network || "").startsWith("solana"));
  if (!sol) fail(`${label} no Solana accept`, acc);
  if (sol.scheme !== "exact") fail(`${label} scheme != exact`, sol);
  const amount = String(sol.amount ?? sol.maxAmountRequired);
  if (amount !== String(expectedAtomic)) fail(`${label} amount ${amount} != ${expectedAtomic}`, sol);
  if (sol.payTo !== PLACEHOLDER_PAYTO) fail(`${label} payTo ${sol.payTo} != local placeholder`, sol);
  if ((sol.maxTimeoutSeconds ?? 300) !== 300) fail(`${label} timeout != 300`, sol);
  if (!r.json || !r.json.accepts) fail(`${label} 402 body missing accepts`, r.json);
  if (!r.json.hint) fail(`${label} 402 body missing hint`);
  if (!r.json.sample) fail(`${label} 402 body missing sample`);
  if (!/not financial advice/i.test(r.json.disclaimer || "")) fail(`${label} 402 body missing disclaimer`);
  console.log(`  ok 402 ${label} amount=${amount} payTo=${sol.payTo} network=${sol.network}`);
  return pr;
}

const r = {};
r.health = await req("/api/health");
if (r.health.status !== 200) fail("health not 200", r.health.text);
if (r.health.headers.get("payment-required")) fail("health should not send PAYMENT-REQUIRED");
if (r.health.json?.ok !== true) fail("health body.ok != true", r.health.json);
console.log("  ok free /api/health", r.health.json.snapshot?.as_of_cst);

r.pricing = await req("/api/pricing");
if (r.pricing.status !== 200) fail("pricing not 200", r.pricing.text);
if (r.pricing.headers.get("payment-required")) fail("pricing should be free");
console.log("  ok free /api/pricing", r.pricing.json.prices);

r.sample = await req("/api/signals/sample");
if (r.sample.status !== 200) fail("sample not 200", r.sample.text);
if (r.sample.headers.get("payment-required")) fail("sample should be free");
if (r.sample.json?.teaser !== true) fail("sample is not a teaser", r.sample.json);
console.log("  ok free /api/signals/sample");

r.llms = await req("/llms.txt");
if (r.llms.status !== 200) fail("llms.txt not 200", r.llms.text.slice(0, 200));
if (!/Paper Desk/.test(r.llms.text)) fail("llms.txt missing title");
console.log("  ok free /llms.txt");

r.disc = await req("/.well-known/x402");
if (r.disc.status !== 200) fail("discovery not 200", r.disc.text.slice(0, 300));
const d = r.disc.json;
if (d.version !== 1 || d.x402Version !== 2) fail("discovery version fields", d);
if (!Array.isArray(d.resources) || d.resources.length < 4) fail("discovery resources", d.resources);
for (const res of d.resources) {
  for (const key of ["url", "resource"]) {
    const u = res[key];
    if (!u) fail(`discovery item missing ${key}`, res);
    if (/\{[a-zA-Z_]+\}|:mint|<coin>|<COIN>/.test(u)) fail(`placeholder in discovery ${key}: ${u}`);
  }
  if (res.urlTemplate && !res.urlTemplate.includes("{")) fail("urlTemplate should be the template form", res.urlTemplate);
}
console.log("  ok free /.well-known/x402 resources=", d.resources.map((x) => x.path || x.url));

r.oa = await req("/openapi.json");
if (r.oa.status !== 200 || r.oa.json?.openapi !== "3.1.0") fail("openapi", r.oa.text.slice(0, 200));
if (!r.oa.json.info?.["x-guidance"]) fail("openapi missing info.x-guidance");
for (const p of ["/api/signals/squeeze", "/api/signals/funding", "/api/signals/macro", "/api/track-record"]) {
  if (!r.oa.json.paths[p]?.get?.["x-payment-info"]) fail(`openapi ${p} missing x-payment-info`);
}
console.log("  ok free /openapi.json");

assert402("squeeze", await req("/api/signals/squeeze?coin=BTC"), 10000);
assert402("funding", await req("/api/signals/funding?coin=BTC"), 10000);
assert402("macro", await req("/api/signals/macro"), 5000);
assert402("track-record", await req("/api/track-record"), 5000);

r.bad = await req("/api/signals/squeeze?coin=DOGE");
if (r.bad.status !== 400) fail("invalid coin expected 400", r.bad.text);
if (r.bad.headers.get("payment-required")) fail("invalid coin must not be charged / 402");
if (r.bad.json?.error !== "invalid_coin") fail("invalid coin body", r.bad.json);
console.log("  ok 400 invalid coin before paywall");

// v1-shaped body on request, header still v2
r.v1 = await req("/api/signals/macro?x402v=1");
if (r.v1.status !== 402) fail("v1 probe expected 402", r.v1.text);
if (r.v1.json?.x402Version !== 1) fail("v1 body x402Version", r.v1.json);
const prV2 = decodePR(r.v1.headers.get("payment-required"));
if (prV2.x402Version !== 2) fail("PAYMENT-REQUIRED must stay v2 even when body is v1", prV2);
console.log("  ok v1 body / v2 header on ?x402v=1");

console.log("\nAll local unpaid checks passed. No payment was signed or sent.");
