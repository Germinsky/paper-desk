"""Shared config, data fetchers and pure strategy logic for Paper Desk.
PAPER TRADING ONLY. This module never places orders, holds no keys, and only
calls public read-only endpoints."""
import json, math, re, time, html, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

CST = ZoneInfo("America/Chicago")
HL_INFO = "https://api.hyperliquid.xyz/info"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

CFG = {
    "whitelist": ["BTC", "ETH", "SOL", "XRP"],
    "start_balance": 150.0,
    "accounts": {"5x": 5, "40x": 40},       # requested leverage; capped by each asset's HL maxLeverage
    "margin_frac": 0.20,                    # isolated margin per trade = 20% of account equity
    "max_open": 3,                          # article freqtrade example: max_open_trades 3
    "fee_maker": 0.00015,                   # Hyperliquid perps base tier (tier 0) maker 0.015%
    "fee_taker": 0.00045,                   # Hyperliquid perps base tier (tier 0) taker 0.045%
    "maker_slip": 0.0001,                   # 1 bp haircut on maker fills (conservative; queue/adverse selection)
    "min_taker_slip": 0.0002,               # floor 2 bp on taker fills, else book-walk estimate
    "stop_min": 0.006, "stop_max": 0.02, "stop_atr_mult": 1.5,
    "tp1_r": 1.0, "tp1_frac": 0.5, "tp2_r": 2.0, "tp2_min_r": 1.5,
    "max_hold_h": 4.0,
    "order_ttl_min": 30,                    # post-only entry expires if not traded through within 30 min
    "cooldown_min": 60,                     # after a stop/liq on a coin
    "daily_loss_limit": 0.10,               # stop new entries after -10% on the session
    "blown_equity": 10.0,
    "squeeze_funding_block": -0.0000125,    # hourly; shorts paying >= HL baseline 0.01%/8h -> crowded shorts
    "squeeze_premium_block": -0.0015,       # mark well below oracle -> shorts crowded
    "squeeze_rsi_block": 25.0,              # 15m RSI under 25 -> oversold, squeeze risk
    "squeeze_oi_jump": 0.03,                # OI up >3% since previous pass while price fell + negative funding
    "trigger_mom": -0.003,                  # close vs 4 bars (1h) ago
    "min_score": 1,
    "session_hours": (18, 5),               # entries only 18:00-05:00 CST (overnight desk); management always
    "whale_min_notional": {"BTC": 100000, "ETH": 50000, "SOL": 25000, "XRP": 25000},
    "news_feeds": ["https://cointelegraph.com/rss", "https://www.coindesk.com/arc/outboundfeeds/rss/?outputType=xml"],
}

COIN_WORDS = {"BTC": ["bitcoin", "btc"], "ETH": ["ether", "ethereum", " eth"], "SOL": ["solana", " sol "], "XRP": ["xrp", "ripple"]}
BULL_WORDS = ["approve", "approval", "surge", "soar", "rally", "rallies", "jump", "record high", "all-time high", "ath",
              "inflow", "rate cut", "partnership", "adopt", "buys", "bought", "reserve", "pump", "rebound", "short squeeze"]
BEAR_WORDS = ["hack", "exploit", "outflow", "sues", "lawsuit", "crash", "plunge", "liquidat", "ban", "selloff", "sell-off",
              "dump", "tumble", "slump", "fraud", "insolven", "bankrupt", "drop", "falls", "slides"]

# ---------------------------------------------------------------- http
def _req(url, data=None, timeout=12, headers=None):
    h = {"User-Agent": "Mozilla/5.0" if "yahoo.com" in url else UA}
    if headers: h.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode(); h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

# ---- Hyperliquid public info API: one shared, throttled, retrying helper (read-only, no keys).
# HL limits REST by aggregated weight per IP (1200/min; l2Book 2, most info 20, candleSnapshot +1 per 60 bars,
# fundingHistory/recentTrades +1 per 20 items). The box egress IP may be shared, so we space calls, retry 429/5xx
# with exponential backoff + jitter (honoring Retry-After), and stop retrying once the per-process budget is spent
# so a pass always finishes well inside the cron `timeout 90`.
import os as _os, random as _random
CALLS = {"n": 0, "ok": 0, "retries": 0, "r429": 0, "r5xx": 0, "net": 0, "failed": 0, "slept_s": 0.0, "cache_hits": 0}
HL_MIN_GAP_S = float(_os.environ.get("HL_MIN_GAP_S", "0.7"))      # spacing between HL requests
HL_BUDGET_S = float(_os.environ.get("HL_BUDGET_S", "55"))         # no new HL attempts/retries after this many s
HL_BACKOFF = [2, 4, 8, 16]                                         # base delays; +/-25% jitter
_T0 = time.time(); _LAST = [0.0]

class HLUnavailable(Exception):
    """HL request gave up (retries exhausted or time budget spent). Callers skip that piece of work."""

def hl_budget_left():
    return HL_BUDGET_S - (time.time() - _T0)

def _hl_sleep(sec):
    if sec > 0: time.sleep(sec); CALLS["slept_s"] += sec

def hl(payload, timeout=12, retries=len(HL_BACKOFF) + 1):
    last = None
    for k in range(retries):
        left = hl_budget_left()
        if left < 2: raise HLUnavailable(f"HL time budget spent ({HL_BUDGET_S:.0f}s); last error: {last}")
        _hl_sleep(HL_MIN_GAP_S - (time.time() - _LAST[0]))
        CALLS["n"] += 1; _LAST[0] = time.time()
        retry_after = None
        try:
            out = json.loads(_req(HL_INFO, payload, max(3, min(timeout, left - 1))))
            CALLS["ok"] += 1
            return out
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 429: CALLS["r429"] += 1
            elif 500 <= e.code < 600: CALLS["r5xx"] += 1
            else: CALLS["failed"] += 1; raise                    # 4xx other than 429: a real request error, don't retry
            try: retry_after = float(e.headers.get("Retry-After")) if e.headers and e.headers.get("Retry-After") else None
            except (TypeError, ValueError): retry_after = None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = f"{type(e).__name__}: {getattr(e, 'reason', e)}"; CALLS["net"] += 1
        if k == retries - 1: break
        base = HL_BACKOFF[min(k, len(HL_BACKOFF) - 1)]
        delay = max(retry_after or 0, base * _random.uniform(0.75, 1.25))
        if delay > hl_budget_left() - 3: break                    # not enough budget for another try
        CALLS["retries"] += 1
        _hl_sleep(delay)
    CALLS["failed"] += 1
    raise HLUnavailable(f"{payload.get('type')} gave up after {k + 1} tries ({last})")

def hl_candles(coin, interval, start_ms, end_ms):
    return hl({"type": "candleSnapshot", "req": {"coin": coin, "interval": interval, "startTime": int(start_ms), "endTime": int(end_ms)}})

# ---- on-disk candle cache: each pass fetches only bars from the last cached bar onward (re-fetching that bar,
# since it may have been in progress). Bars are real HL candles only; nothing is synthesized.
CACHE_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "cache")
_IV_MS = {"1m": 60000, "15m": 900000, "1h": 3600000}
_KEEP_MS = {"1m": 2 * 86400000, "15m": 4 * 86400000, "1h": 30 * 86400000}

def _cache_path(coin, interval): return _os.path.join(CACHE_DIR, f"{coin}_{interval}.json")

def _cache_load(coin, interval):
    try:
        with open(_cache_path(coin, interval)) as f: d = json.load(f)
        return {int(c["t"]): c for c in d.get("bars", [])}
    except Exception: return {}

def _cache_save(coin, interval, bars):
    try:
        _os.makedirs(CACHE_DIR, exist_ok=True)
        p = _cache_path(coin, interval); tmp = p + ".tmp"
        with open(tmp, "w") as f: json.dump({"coin": coin, "interval": interval, "saved_ms": int(time.time() * 1000),
                                             "bars": [bars[t] for t in sorted(bars)]}, f)
        _os.replace(tmp, p)
    except Exception: pass                                         # cache is an optimization only

def candles(coin, interval, start_ms, end_ms):
    """Same contract as hl_candles (bars with t in [start, end]), served from disk cache + an incremental fetch."""
    iv = _IV_MS[interval]; start_ms, end_ms = int(start_ms), int(end_ms)
    bars = _cache_load(coin, interval)
    ts = sorted(bars)
    # cache usable only if it is contiguous and covers the window start (first bar at/before the bar containing start)
    contiguous = all(b - a == iv for a, b in zip(ts, ts[1:]))
    if ts and contiguous and ts[0] <= start_ms - start_ms % iv and ts[-1] >= start_ms - iv:
        fetch_from = ts[-1]; CALLS["cache_hits"] += 1
    else:
        bars, fetch_from = {}, start_ms
    new = hl_candles(coin, interval, fetch_from, end_ms)
    if bars and new and int(new[0]["t"]) != fetch_from:            # unexpected gap: refetch the full window
        bars = {}; new = hl_candles(coin, interval, start_ms, end_ms)
    for c in new or []: bars[int(c["t"])] = c
    keep_from = int(time.time() * 1000) - _KEEP_MS.get(interval, 86400000)
    bars = {t: c for t, c in bars.items() if t >= min(keep_from, start_ms - start_ms % iv)}
    _cache_save(coin, interval, bars)
    # match HL's window semantics: the bar containing start_ms through bars opening at/before end_ms
    lo = start_ms - start_ms % iv
    return [bars[t] for t in sorted(bars) if lo <= t <= end_ms]

def hl_funding(coin, start_ms, end_ms=None):
    out, s = [], int(start_ms)
    while True:
        p = {"type": "fundingHistory", "coin": coin, "startTime": s}
        if end_ms: p["endTime"] = int(end_ms)
        chunk = hl(p)
        if not chunk: break
        out += chunk
        if len(chunk) < 500: break
        s = chunk[-1]["time"] + 1
    return out

def meta_ctx():
    m, ctxs = hl({"type": "metaAndAssetCtxs"})
    tables = {t[0]: t[1] for t in m.get("marginTables", [])}
    res = {}
    for a, c in zip(m["universe"], ctxs):
        res[a["name"]] = {"szDecimals": a["szDecimals"], "maxLeverage": a["maxLeverage"],
                          "marginTable": tables.get(a.get("marginTableId")), **c}
    return res

# ---------------------------------------------------------------- macro / etf / news
def yahoo_daily(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(symbol)}?interval=1d&range=3mo"
    r = json.loads(_req(url))["chart"]["result"][0]
    ts = r["timestamp"]; cl = r["indicators"]["quote"][0]["close"]
    return [(t, c) for t, c in zip(ts, cl) if c is not None]

def macro_from_series(nq, vix, dxy, at_ts=None):
    """Return (score, detail). Uses last completed daily bars at/before at_ts. +1 = risk-off (supports shorts)."""
    def upto(s):
        return [x for x in s if at_ts is None or x[0] + 86400 <= at_ts]  # only bars whose day finished
    nq, vix, dxy = upto(nq), upto(vix), upto(dxy)
    if len(nq) < 2 or len(vix) < 2: return 0, "insufficient macro history"
    nq_ch = nq[-1][1] / nq[-2][1] - 1
    vix_lv = vix[-1][1]; vix_ch = vix[-1][1] / vix[-2][1] - 1
    dxy_ch = (dxy[-1][1] / dxy[-2][1] - 1) if len(dxy) >= 2 else 0.0
    pts = 0
    if nq_ch <= -0.005: pts += 1
    if nq_ch >= 0.005: pts -= 1
    if vix_lv >= 20 or vix_ch >= 0.05: pts += 1
    if vix_lv < 15 and vix_ch < 0: pts -= 1
    if dxy_ch >= 0.003: pts += 1
    score = 1 if pts >= 2 else (-1 if pts <= -1 else 0)
    asof = datetime.fromtimestamp(nq[-1][0], CST).strftime("%Y-%m-%d")
    return score, f"NQ {nq_ch:+.2%}, VIX {vix_lv:.1f} ({vix_ch:+.1%}), DXY {dxy_ch:+.2%} (daily close {asof}); pts={pts}"

def farside_btc_flows():
    """List of (date, total_net_flow_musd) from farside.co.uk all-data table."""
    t = _req("https://farside.co.uk/bitcoin-etf-flow-all-data/", timeout=20).decode("utf-8", "ignore")
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        if not cells: continue
        try: d = datetime.strptime(cells[0], "%d %b %Y").date()
        except ValueError: continue
        v = cells[-1].replace(",", "")
        if v in ("-", ""): continue
        neg = v.startswith("(")
        try: val = float(v.strip("()"))
        except ValueError: continue
        out.append((d.isoformat(), -val if neg else val))
    return out

def etf_score(flows, before_date=None):
    f = [x for x in flows if before_date is None or x[0] < before_date]
    if not f: return 0, "no ETF flow rows"
    d, v = f[-1]
    s = 1 if v <= -100 else (-1 if v >= 100 else 0)
    return s, f"BTC spot ETF net flow {d}: {v:+.1f}M USD"

def fetch_news(max_age_h=3):
    items, errs = [], []
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    now = datetime.now(timezone.utc)
    for u in CFG["news_feeds"]:
        try:
            root = ET.fromstring(_req(u, timeout=10))
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                pd = it.findtext("pubDate")
                try: dt = parsedate_to_datetime(pd)
                except Exception: continue
                if (now - dt).total_seconds() <= max_age_h * 3600:
                    items.append({"title": title, "time": dt.isoformat(), "src": u.split("/")[2]})
        except Exception as e:
            errs.append(f"{u.split('/')[2]}: {type(e).__name__}")
    return items, errs

def news_check(coin, items):
    """(block, score, detail). Bullish coin/market headline in last 3h blocks a short; bearish adds +1."""
    words = COIN_WORDS[coin] + ["crypto"]
    bull, bear = [], []
    for it in items:
        t = " " + it["title"].lower() + " "
        if not any(w in t for w in words): continue
        if any(b in t for b in BULL_WORDS): bull.append(it["title"])
        elif any(b in t for b in BEAR_WORDS): bear.append(it["title"])
    if bull: return True, 0, "bullish headline: " + bull[0][:90]
    if bear: return False, 1, "bearish headline: " + bear[0][:90]
    return False, 0, f"{len(items)} headlines, none decisive for {coin}"

# ---------------------------------------------------------------- indicators
def ema(vals, n):
    k = 2 / (n + 1); e = vals[0]; out = []
    for v in vals:
        e = v * k + e * (1 - k); out.append(e)
    return out

def rsi(closes, n=14):
    if len(closes) <= n: return 50.0
    g = l = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]; g += max(d, 0); l += max(-d, 0)
    g /= n; l /= n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n; l = (l * (n - 1) + max(-d, 0)) / n
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)

def atr(c, n=14):
    trs = []
    for i in range(1, len(c)):
        h, l, pc = float(c[i]["h"]), float(c[i]["l"]), float(c[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    trs = trs[-n:]
    return sum(trs) / len(trs) if trs else 0.0

def trigger_and_levels(c15):
    """c15: list of CLOSED 15m candles (dicts with o,h,l,c,t). Returns dict."""
    closes = [float(x["c"]) for x in c15]
    e20, e50 = ema(closes, 20)[-1], ema(closes, 50)[-1]
    px = closes[-1]
    mom = px / closes[-5] - 1 if len(closes) >= 5 else 0
    trig = px < e20 < e50 and mom <= CFG["trigger_mom"]
    a = atr(c15)
    stop_pct = min(max(CFG["stop_atr_mult"] * a / px, CFG["stop_min"]), CFG["stop_max"])
    low24 = min(float(x["l"]) for x in c15[-96:])
    return {"trigger": trig, "close": px, "ema20": e20, "ema50": e50, "mom1h": mom, "rsi": rsi(closes[-60:]),
            "atr": a, "stop_pct": stop_pct, "low24": low24}

def liq_map(px, lv):
    """Approximate where longs are stacked: the 24h swing low (stops + liquidations of late longs sit under it).
    Returns (score, tp2_level_or_None, detail)."""
    dist = px / lv["low24"] - 1
    if 0.003 <= dist <= 0.03:
        return 1, lv["low24"], f"long-stop/liq cluster est. at 24h low {lv['low24']:.6g} ({dist:.2%} below)"
    return 0, None, f"24h low {lv['low24']:.6g} is {dist:.2%} below (outside 0.3-3% band)"

def funding_check(funding_h, oi_ch, px_ch, premium):
    """Funding/OI Watch + Squeeze Gate. Returns (score, block_reason_or_None, detail)."""
    det = f"funding {funding_h*100:+.4f}%/h, premium {premium*100:+.3f}%" + (f", OI {oi_ch:+.2%} since last pass" if oi_ch is not None else ", OI change n/a")
    if funding_h <= CFG["squeeze_funding_block"]:
        return 0, f"crowded shorts: funding {funding_h*100:+.4f}%/h <= {CFG['squeeze_funding_block']*100:.4f}%/h", det
    if premium <= CFG["squeeze_premium_block"]:
        return 0, f"crowded shorts: premium {premium*100:+.3f}%", det
    if oi_ch is not None and oi_ch >= CFG["squeeze_oi_jump"] and px_ch is not None and px_ch < 0 and funding_h < 0:
        return 0, f"crowded shorts: OI +{oi_ch:.1%} into falling price with negative funding", det
    return (1 if funding_h > 0.0000125 else 0), None, det

def squeeze_gate(funding_h, premium, oi_ch, px_ch, rsi=None):
    """Squeeze Gate only: crowded-short check. Returns a JSON-ready dict.
    verdict is BLOCK if any available rule fires, else PASS. Missing inputs
    are listed and never invented (RSI is often absent on an idempotent no-op)."""
    _score, fblock, det = funding_check(funding_h, oi_ch, px_ch, premium)
    reasons = []
    if fblock:
        reasons.append(fblock)
    missing = []
    if oi_ch is None:
        missing.append("oi_change")
    if rsi is None:
        missing.append("rsi")
    elif rsi <= CFG["squeeze_rsi_block"]:
        reasons.append(f"15m RSI {rsi:.1f} oversold")
    verdict = "BLOCK" if reasons else "PASS"
    if reasons:
        reason = "; ".join(reasons)
    else:
        reason = "no crowded-short block on available inputs"
        if missing:
            reason += f" (unchecked: {', '.join(missing)})"
    return {
        "verdict": verdict,
        "crowded_shorts": bool(reasons),
        "reason": reason,
        "reasons": reasons,
        "missing": missing,
        "detail": det,
        "thresholds": {
            "funding_h_block": CFG["squeeze_funding_block"],
            "premium_block": CFG["squeeze_premium_block"],
            "oi_jump": CFG["squeeze_oi_jump"],
            "rsi_block": CFG["squeeze_rsi_block"],
        },
    }

def liq_price_short(entry, lev, max_lev_tier):
    """Hyperliquid isolated liquidation price for a short (fees ignored).
    liq = price - side*margin_available/size/(1 - l*side), side=-1, l = 1/(2*maxLeverage of tier)."""
    l = 1.0 / (2 * max_lev_tier)
    return entry * (1 + (1.0 / lev - l) / (1 + l))

def tier_max_lev(info, notional):
    t = info.get("marginTable")
    best = info["maxLeverage"]
    if t:
        for tier in t["marginTiers"]:
            if notional >= float(tier["lowerBound"]): best = min(info["maxLeverage"], tier["maxLeverage"])
    return best

def book_walk_slip(levels, size, ref_px):
    """Average-fill slippage (fraction) walking one side of an l2Book for `size` coins."""
    rem, cost = size, 0.0
    for lv in levels:
        take = min(rem, float(lv["sz"])); cost += take * float(lv["px"]); rem -= take
        if rem <= 1e-12: break
    if rem > 1e-12: return 0.01  # not enough depth shown: 1% penalty
    avg = cost / size
    return abs(avg / ref_px - 1)

def round_sz(sz, dec):
    f = 10 ** dec
    return math.floor(sz * f) / f

def in_session(dt_cst):
    a, b = CFG["session_hours"]
    return dt_cst.hour >= a or dt_cst.hour < b

def session_date(dt_cst):
    """Overnight session key: the calendar date the night started (cutoff noon CST)."""
    return (dt_cst - timedelta(hours=12)).date().isoformat()

# ---------------------------------------------------------------- simulated execution (shared by live + backtest)
def new_order(acct, lev_req, info, coin, px, lv, tp2_level, equity, ts_ms, pid):
    margin = CFG["margin_frac"] * equity
    lev = min(lev_req, info["maxLeverage"])
    notional = margin * lev
    lev = min(lev, tier_max_lev(info, notional)); notional = margin * lev
    size = round_sz(notional / px, info["szDecimals"])
    if size * px < 10: return None  # HL min order value $10
    return {"id": pid, "acct": acct, "coin": coin, "lev": lev, "order_px": px, "placed_ms": ts_ms,
            "expires_ms": ts_ms + CFG["order_ttl_min"] * 60000, "size": size, "margin": margin,
            "stop_pct": lv["stop_pct"], "tp2_level": tp2_level, "status": "pending",
            "tier_lev": tier_max_lev(info, notional)}

def fill_entry(o, fill_ts):
    """Post-only sell fills at its resting price (minus 1bp haircut) once price trades THROUGH it."""
    entry = o["order_px"] * (1 - CFG["maker_slip"])
    notional = entry * o["size"]
    R = entry * o["stop_pct"]
    tp1 = entry - CFG["tp1_r"] * R
    tp2 = entry - CFG["tp2_r"] * R
    if o.get("tp2_level") and entry - o["tp2_level"] >= CFG["tp2_min_r"] * R:
        tp2 = max(tp2, o["tp2_level"] * 1.001)  # cover just above the long-liq cluster if it is nearer than 2R
    fee = notional * CFG["fee_maker"]
    o.update({"status": "open", "entry_px": entry, "entry_ms": fill_ts, "size_open": o["size"], "notional": notional,
              "stop": entry * (1 + o["stop_pct"]), "tp1": tp1, "tp2": tp2, "tp1_done": False, "low_since": entry,
              "liq_px": liq_price_short(entry, o["lev"], o["tier_lev"]), "fees": fee, "realized": -fee,
              "funding": 0.0, "funding_until": fill_ts})
    return {"event": "FILL_ENTRY", "price": entry, "size": o["size"], "fee": fee, "slip": CFG["maker_slip"], "pnl": -fee}

def manage_candle(p, c, stop_slip):
    """Process one candle for an open short. Worst case ordering inside a candle: adverse (liq/stop) before favorable (TP).
    Returns list of event dicts; mutates p."""
    ev = []
    o, h, l = float(c["o"]), float(c["h"]), float(c["l"])
    ts = int(c["t"])
    adverse = min(p["stop"], p["liq_px"])
    if h >= adverse:
        if p["liq_px"] <= p["stop"]:
            frac = p["size_open"] / p["size"]
            loss = -p["margin"] * frac
            ev.append({"event": "LIQUIDATED", "price": p["liq_px"], "size": p["size_open"], "fee": 0.0, "slip": 0.0,
                       "pnl": loss, "ts": ts, "why": f"high {h:.6g} >= liq {p['liq_px']:.6g} (isolated margin lost)"})
        else:
            fill = max(p["stop"], o) * (1 + stop_slip)
            fee = fill * p["size_open"] * CFG["fee_taker"]
            pnl = (p["entry_px"] - fill) * p["size_open"] - fee
            ev.append({"event": "FILL_STOP", "price": fill, "size": p["size_open"], "fee": fee, "slip": stop_slip,
                       "pnl": pnl, "ts": ts, "why": f"high {h:.6g} >= stop {p['stop']:.6g}"})
        p["size_open"] = 0; p["status"] = "closed"
        return ev
    if not p["tp1_done"] and l < p["tp1"]:
        sz = round(p["size"] * CFG["tp1_frac"], 8)
        fill = p["tp1"] * (1 + CFG["maker_slip"])
        fee = fill * sz * CFG["fee_maker"]
        pnl = (p["entry_px"] - fill) * sz - fee
        ev.append({"event": "FILL_TP1", "price": fill, "size": sz, "fee": fee, "slip": CFG["maker_slip"], "pnl": pnl, "ts": ts,
                   "why": f"low {l:.6g} < tp1 {p['tp1']:.6g}; stop -> breakeven"})
        p["size_open"] = round(p["size_open"] - sz, 8); p["tp1_done"] = True
        p["stop"] = min(p["stop"], p["entry_px"])
    if p["tp1_done"] and l < p["tp2"] and p["size_open"] > 0:
        sz = p["size_open"]
        fill = p["tp2"] * (1 + CFG["maker_slip"])
        fee = fill * sz * CFG["fee_maker"]
        pnl = (p["entry_px"] - fill) * sz - fee
        ev.append({"event": "FILL_TP2", "price": fill, "size": sz, "fee": fee, "slip": CFG["maker_slip"], "pnl": pnl, "ts": ts,
                   "why": f"low {l:.6g} < tp2 {p['tp2']:.6g}"})
        p["size_open"] = 0; p["status"] = "closed"
        return ev
    p["low_since"] = min(p["low_since"], l)
    p["stop"] = min(p["stop"], p["low_since"] * (1 + p["stop_pct"]))   # trailing stop (only ever moves down)
    return ev

def apply_funding(p, fund_rows, upto_ms):
    """Short receives positive funding, pays negative. Uses real hourly fundingHistory rows."""
    amt = 0.0
    for r in fund_rows:
        t = int(r["time"])
        if p["funding_until"] < t <= upto_ms:
            amt += float(r["fundingRate"]) * p["size_open"] * p["entry_px"]
    p["funding_until"] = max(p["funding_until"], upto_ms)
    p["funding"] += amt
    return amt
