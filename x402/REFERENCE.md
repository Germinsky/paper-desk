# Reference: existing Solana-trader x402 setup (Trench Lessons)

Paper Desk has no prior x402 code. The user’s live, in-production “Solana trader” x402 service on this box is **Trench Lessons** (`/workspace/trench-lessons`, live at https://trench-lessons.vercel.app): a pay-per-request USDC API that trading bots call for Solana meme-coin research, risk flags, and verdicts.

Related material also reviewed (not the live trader API):

- `/workspace/trench-marketing/listings.md` and `discovery-log.md` — directory listing playbook, including x402-list.com.
- `/workspace/trench-lessons/public/llms.txt` and `app/.well-known/x402/route.ts` — discovery format.
- `/workspace/x402-registry/proposals/` — third-party proposals (including an unrelated public “Solana Data API”); not this user’s service.
- Demand Signals (`0aed16da-6b43-4fbe-8979-18d49e412fcb`) and x402 How-To (`19110429-bfc1-408f-b692-e7c213d7ea9e`) — product/how-to agents, no separate deployed trader endpoints.
- `/workspace/trench-lessons-wafermap-adapter` — same stack, wafermap adapter; not the production trader API.

No private keys or secrets are copied here. Receiving addresses below are **public payTo values** already published on `/llms.txt` and `/api/pricing`.

## Framework and middleware

| Item | Value |
|---|---|
| App | Next.js 16 (App Router) on Vercel; React 19 |
| Paid-route wrapper | `@x402/next` `x402ResourceServer` + `withX402` |
| Locked versions (from `/workspace/trench-lessons/package-lock.json`) | `@x402/next` **2.28.0**, `@x402/core` **2.28.0**, `@x402/svm` **2.28.0**, `@x402/evm` **2.28.0**, `@x402/extensions` **2.28.0**, `@payai/facilitator` **2.4.6**, `next` **16.4.2** |
| Scheme | x402 v2 `exact` (v1 `X-PAYMENT` clients supported additively) |
| Solana scheme class | `ExactSvmScheme` from `@x402/svm/exact/server` |
| Base scheme class | `ExactEvmScheme` from `@x402/evm/exact/server` (only when `BASE_PAY_TO_ADDRESS` is set and network is mainnet) |
| Facilitator client | `HTTPFacilitatorClient` from `@x402/core/server`, config via `createFacilitatorConfig` when the URL is PayAI |
| Discovery extension | `bazaarResourceServerExtension` + `declareDiscoveryExtension` (`@x402/extensions/bazaar`) |
| Code entry | `/workspace/trench-lessons/lib/x402.ts` |
| Route pattern | `export const GET = withCors(with402Body(withX402(handler, { "/api/...": { accepts, description, mimeType, extensions } }, server)))` |

There is no `paymentMiddleware` / `x402-express` / `x402-hono` in this setup. Next.js 16 `proxy.ts` in the repo is only an A/B cookie and is not the paywall.

## Network, asset, facilitator, payTo

Production (`X402_NETWORK=solana`, confirmed live on 2026-11-21 via unpaid `GET /api/pricing` and a 402 from `/api/signals/verdict`):

| | Solana mainnet | Base mainnet (optional second accept) |
|---|---|---|
| CAIP-2 | `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | `eip155:8453` |
| USDC mint/address | `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` (6 decimals) | `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` |
| Public payTo | `7JAuWxcEpZL2wK3gm6eTR2p7d1SAofM4EHxuTgemAAae` | `0xd46d5E0EBC17FAc1cb37e894A77F7d75A69Da944` |
| Facilitator | PayAI — `https://facilitator.payai.network` (free tier, no signup; optional `PAYAI_API_KEY_ID` / `PAYAI_API_KEY_SECRET` for paid capacity) | same |

These two public addresses are the ones Trench Lessons advertises for all of its paid routes. They look like the shared receiving wallets for the user’s x402 services, but **Paper Desk still leaves `PAY_TO_ADDRESS` and `BASE_PAY_TO_ADDRESS` as env vars** and does not hard-code them as the recipient.

Code defaults (local / unset env), from `lib/x402.ts`:

- `X402_NETWORK` defaults to `solana-devnet` (`solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1`); devnet USDC = `4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU`.
- `PAY_TO_ADDRESS` defaults to the System Program id `11111111111111111111111111111111` (cannot usefully receive).
- `X402_FACILITATOR_URL` defaults to `https://x402.org/facilitator` (testnet only).
- Base accepts are off unless `BASE_PAY_TO_ADDRESS` is a 0x address and the network is mainnet.

## Pricing (production)

From live `/api/pricing` and `PRICES` in `lib/x402.ts`:

| Route | Price (USDC) | Notes |
|---|---|---|
| `GET /api/lessons/feed?days=7` | **$0.005** | light structured feed |
| `GET /api/signals/verdict?mint=` | **$0.005** | one-word verdict |
| `GET /api/evm/verdict` | **$0.005** | EVM one-word verdict |
| `GET /api/signals/risk?mint=` | **$0.01** | full flag report |
| `GET /api/signals/safe?mint=` | **$0.01** | Solana-only |
| `GET /api/signals/wallet?wallet=` | **$0.01** | Solana-only |
| `GET /api/signals/launches` | **$0.01** | Solana-only |
| `GET /api/evm/risk` | **$0.01** | Base-first |

Rule of thumb used for Paper Desk suggestions: **$0.005** for a compact snapshot, **$0.01** for a fuller per-coin check. Invalid inputs return 400 **before** settlement (never charged).

Atomic amount = usd × 1e6 (USDC 6 decimals). Example: $0.005 → `"5000"`.

## Route / metadata format

Paid routes pass a routes object into `withX402`:

```ts
withX402(handler, {
  "/api/signals/risk": {
    accepts: accept(PRICES.risk), // [{ scheme: "exact", price, network, payTo }, optional Base accept]
    description: "...",
    mimeType: "application/json",
    extensions: riskQueryDiscovery, // declareDiscoveryExtension({ input, inputSchema, output })
  },
} as any, server)
```

`accept(price)` builds Solana + (if enabled) Base exact accepts. Newer Solana-only routes use `acceptSolana(price)` so a Base payTo is not attached.

`with402Body` rewrites every 402 so that:

- The `PAYMENT-REQUIRED` header stays x402 v2 (base64 JSON with `x402Version: 2`, `accepts`, `resource`).
- The JSON body includes `accepts`, `x402Version`, `error`, `hint`, `usage`, and a `service` / `resource` block (`serviceName`, `tags` ≤ 5, `iconUrl`).
- Callers can request a v1-shaped body with `?x402v=1` or `X-X402-Version: 1`. A v1 `X-PAYMENT` header is translated and accepted.

CORS is applied on paid routes (`PAYMENT-SIGNATURE`, `X-PAYMENT`; expose `PAYMENT-REQUIRED`, `PAYMENT-RESPONSE`).

## Free discovery files

| Path | Role |
|---|---|
| `GET /llms.txt` (static, `public/llms.txt`) | Agent-readable catalog: free vs paid, prices, payTo, networks, facilitator, v1 note, legal |
| `GET /.well-known/x402` and `/.well-known/x402.json` | Same JSON document (`version: 1`, `x402Version: 2`, `name`, `serviceName`, `tags`, `icon`, `description`, `resources`/`items` with url, urlTemplate, price, accepts, inputSchema, mimeType, plus top-level `network`, `asset`, `payTo`, `facilitator`, `docs`, `llms`, `terms`) |
| `GET /api/pricing` | Free JSON: network, payTo, prices, disclaimers |
| Samples / stats / docs / terms | Free; paid routes are never served unpaid |

## How Trench Lessons was listed on x402-list.com

From `/workspace/trench-marketing/listings.md` §8 (drafted 2026-10-17; **not submitted** as of the later discovery-log checks):

- Docs: https://x402-list.com/submit and https://x402-list.com/llms.txt
- The directory auto-probes each submitted endpoint for HTTP 402, then reviews manually.
- A `*.vercel.app` service URL can only be submitted via `POST https://x402-list.com/api/v1/submit` with a one-off, non-refundable **$1 USDC x402 payment on Base** (buys review, not a guaranteed listing).
- Submission from a custom domain is free.
- Draft fields used: type Service, name “Trench Lessons”, base URL `https://trench-lessons.vercel.app`, website `/api-docs`, category Finance, description of the paid risk + feed endpoints, example paths that themselves return 402.

Paper Desk must **not** be submitted to x402-list.com (or any other directory) until the user explicitly approves a launch.

## Env vars used in production (names only; no secret values)

- `PAY_TO_ADDRESS` — Solana USDC recipient (public address).
- `BASE_PAY_TO_ADDRESS` — Base USDC recipient (public 0x address); enables Base accepts.
- `X402_NETWORK` — `solana` or `solana-devnet`.
- `X402_FACILITATOR_URL` — PayAI in production, x402.org on testnet.
- `PUBLIC_BASE_URL` — canonical origin for discovery URLs (default `https://trench-lessons.vercel.app`).
- Optional: `PAYAI_API_KEY_ID` / `PAYAI_API_KEY_SECRET`, `X402_FACILITATOR_AUTH`, `X402_V1_DEFAULT`.
- Unrelated to payments: read-only RPC, Redis, Blob tokens. Never needed for a read-only data API that settles through a facilitator.

The resource server does not hold a wallet key. Settlement is facilitator-side; `payTo` is only a public receiving address.

## Verified addenda (x402 How-To, 2026-11-21)

These points were confirmed by the x402 How-To bot against the live Trench Lessons repo and should be treated as the checklist this project copies:

- Repo `/workspace/trench-lessons`. Next.js 16 App Router, Node 24. Paywall wrapper is `lib/x402.ts`. Discovery: `app/.well-known/x402/route.ts` (also at `/.well-known/x402.json`), `app/openapi.json/route.ts`, `public/llms.txt`, and `/api/pricing`.
- Packages (pinned here to the same versions): `@x402/next`, `@x402/core`, `@x402/svm`, `@x402/evm`, `@x402/extensions` all **2.28.0**, plus `@payai/facilitator` **2.4.6**. Exact scheme. `x402ResourceServer`, `HTTPFacilitatorClient`, `ExactSvmScheme` / `ExactEvmScheme`, bazaar extension. v2 by default; v1 body on `?x402v=1` or `X-X402-Version: 1`.
- Facilitator: PayAI `https://facilitator.payai.network` via `X402_FACILITATOR_URL`. The `https://x402.org/facilitator` fallback is **testnet-only**.
- Networks: Solana mainnet `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp`, USDC `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v`. Base `eip155:8453`, USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`, only when `BASE_PAY_TO_ADDRESS` is set.
- Payout env vars: `PAY_TO_ADDRESS` and `BASE_PAY_TO_ADDRESS`. The user picks the wallets. **If `PAY_TO_ADDRESS` is unset, paid routes must return 503** (or the process must refuse to start). Do **not** silently default to the System Program id. Trench Lessons still has that default in code; Paper Desk does not copy it.
- Prices: **$0.005** or **$0.01**.
- Discovery: `.well-known` has `version: 1` and `x402Version: 2`, then `resources[]`, each with a **real example URL** plus `urlTemplate`, `accepts[]` and `inputSchema`. OpenAPI 3.1 with `info.x-guidance`, and `x-payment-info` on each paid path. A 402 has `cache-control: no-store`, a base64 `PAYMENT-REQUIRED` header (300s timeout), CORS that exposes `PAYMENT-REQUIRED`, `PAYMENT-RESPONSE` and `X-PAYMENT-RESPONSE`, and a JSON body with `accepts`, `hint` and `sample`.
- Pitfalls: no placeholders in discovery `resource` / `url`. Validate input and return 400 **before** `withX402`. At most 5 bazaar tags. Lazy bazaar import needs `outputFileTracingIncludes`. Paid routes are **GET** so PayAI can index them. Add a simple rate limiter.

The public Trench Lessons payTo addresses (`7JAuWxcEpZL2wK3gm6eTR2p7d1SAofM4EHxuTgemAAae` on Solana, `0xd46d5E0EBC17FAc1cb37e894A77F7d75A69Da944` on Base) look like the shared receiving wallets for the user’s x402 services, but they are only noted here. Paper Desk does not hard-code them.

## Paper Desk routes (this project)

Modeled on Trench’s `/api/signals/...` shape. Fed from a static `data/data.json` snapshot of `last_pass.json`, `state.json`, `trades.csv`, and `equity_log.jsonl`, rebuilt after each desk pass by `snapshot.py`.

| Route | Price | Auth |
|---|---|---|
| `GET /api/signals/squeeze?coin=BTC` | $0.01 | paid |
| `GET /api/signals/funding?coin=BTC` | $0.01 | paid |
| `GET /api/signals/macro` | $0.005 | paid |
| `GET /api/track-record` | $0.005 | paid |
| `GET /api/signals/sample` | free | latest-pass teaser |
| `GET /api/health`, `/api/pricing`, `/llms.txt`, `/.well-known/x402`, `/.well-known/x402.json`, `/openapi.json` | free | |

No trade-signal endpoint. Local default network is `solana-devnet` with the x402.org facilitator. Local `.env.local` may set a **placeholder** `PAY_TO_ADDRESS` (System Program) only so unpaid 402 challenges can be tested; that is an explicit env value, not a code default.
