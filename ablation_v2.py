#!/usr/bin/env python3
"""Non-destructive v2 ablation backtest harness for Paper Desk.
- Does NOT modify desk.py, desk_core.py, state.json, trades.csv, daily.md, or main cache/*.json.
- Caches fetched historical data under /workspace/paper-desk/cache/ablation/.
- Uses 50 days of public HL 15m + 5m candles + fundingHistory, Yahoo daily (^IXIC, ^VIX, ^VIX3M, DX-Y.NYB),
  and Farside BTC ETF flows.
- Honest 5m execution simulator: checks adverse stop/liq on the fill bar itself (no entry-bar blindspot).
"""
import json, math, os, random, re, sys, time, html, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(DIR, "cache", "ablation")
os.makedirs(CACHE_DIR, exist_ok=True)

CST = ZoneInfo("America/Chicago")
ET = ZoneInfo("America/New_York")
HL_INFO = "https://api.hyperliquid.xyz/info"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

COINS = ["BTC", "ETH", "SOL", "XRP"]
DAYS = 50
BAR15 = 15 * 60000
BAR5 = 5 * 60000
STOP_SLIP = 0.0003  # 3 bps fixed taker stop slippage (no historical book)

BASE_CFG = {
    "start_balance": 150.0,
    "accounts": {"5x": 5, "40x": 40},
    "margin_frac": 0.20,
    "max_open": 3,
    "fee_maker": 0.00015,
    "fee_taker": 0.00045,
    "maker_slip": 0.0001,
    "min_taker_slip": 0.0002,
    "stop_min": 0.006,
    "stop_max": 0.02,
    "stop_atr_mult": 1.5,
    "tp1_r": 1.0,
    "tp1_frac": 0.5,
    "tp2_r": 2.0,
    "tp2_min_r": 1.5,
    "max_hold_h": 4.0,
    "order_ttl_min": 30,
    "cooldown_min": 60,
    "daily_loss_limit": 0.10,
    "blown_equity": 10.0,
    "squeeze_funding_block": -0.0000125,
    "squeeze_premium_block": -0.0015,
    "squeeze_rsi_block": 25.0,
    "trigger_mom": -0.003,
    "min_score": 1,
}

# ---------------- HTTP & Caching ----------------
_LAST_HL = [0.0]

def _req(url, data=None, timeout=15):
    h = {"User-Agent": "Mozilla/5.0" if "yahoo.com" in url else UA}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def hl(payload, retries=6):
    backoff = [2, 4, 8, 12, 16, 20]
    for k in range(retries):
        gap = 0.85 - (time.time() - _LAST_HL[0])
        if gap > 0:
            time.sleep(gap)
        _LAST_HL[0] = time.time()
        try:
            return json.loads(_req(HL_INFO, payload, timeout=15))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and k < retries - 1:
                ra = e.headers.get("Retry-After") if e.headers else None
                d = max(float(ra) if ra else 0, backoff[k] * random.uniform(0.8, 1.2))
                time.sleep(d)
                continue
            raise
        except Exception:
            if k < retries - 1:
                time.sleep(backoff[k])
                continue
            raise

def cache_get(name, max_age_h=12):
    p = os.path.join(CACHE_DIR, name)
    if os.path.exists(p) and (time.time() - os.path.getmtime(p)) < max_age_h * 3600:
        with open(p) as f:
            return json.load(f)
    return None

def cache_set(name, obj):
    p = os.path.join(CACHE_DIR, name)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, p)

def fetch_candles_chunked(coin, interval, start_ms, end_ms, iv_ms):
    key = f"{coin}_{interval}_{DAYS}d.json"
    hit = cache_get(key)
    if hit is not None:
        return hit
    bars = {}
    step = 4500 * iv_ms
    cur = start_ms
    while cur < end_ms:
        nxt = min(end_ms, cur + step)
        chunk = hl({"type": "candleSnapshot", "req": {"coin": coin, "interval": interval, "startTime": int(cur), "endTime": int(nxt)}})
        for c in chunk or []:
            bars[int(c["t"])] = c
        cur = nxt
    out = [bars[t] for t in sorted(bars) if int(bars[t]["T"]) <= end_ms]
    cache_set(key, out)
    return out

def fetch_funding(coin, start_ms, end_ms):
    key = f"{coin}_funding_{DAYS}d.json"
    hit = cache_get(key)
    if hit is not None:
        return hit
    out, s = [], int(start_ms)
    while s < end_ms:
        chunk = hl({"type": "fundingHistory", "coin": coin, "startTime": s, "endTime": int(end_ms)})
        if not chunk:
            break
        out.extend(chunk)
        if len(chunk) < 500:
            break
        s = int(chunk[-1]["time"]) + 1
    cache_set(key, out)
    return out

def fetch_meta():
    hit = cache_get("meta_ctx.json")
    if hit is not None:
        return hit
    m, ctxs = hl({"type": "metaAndAssetCtxs"})
    tables = {t[0]: t[1] for t in m.get("marginTables", [])}
    res = {}
    for a, c in zip(m["universe"], ctxs):
        if a["name"] in COINS:
            res[a["name"]] = {"szDecimals": a["szDecimals"], "maxLeverage": a["maxLeverage"],
                              "marginTable": tables.get(a.get("marginTableId")), **c}
    cache_set("meta_ctx.json", res)
    return res

def fetch_yahoo(symbol, name):
    hit = cache_get(f"yahoo_{name}.json")
    if hit is not None:
        return hit
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(symbol)}?interval=1d&range=6mo"
    r = json.loads(_req(url))["chart"]["result"][0]
    ts = r["timestamp"]
    cl = r["indicators"]["quote"][0]["close"]
    out = [(int(t), float(c)) for t, c in zip(ts, cl) if c is not None]
    cache_set(f"yahoo_{name}.json", out)
    return out

def fetch_etf_flows():
    hit = cache_get("farside_etf.json")
    if hit is not None:
        return hit
    try:
        t = _req("https://farside.co.uk/bitcoin-etf-flow-all-data/", timeout=20).decode("utf-8", "ignore")
        out = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
            cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
            if not cells:
                continue
            try:
                d = datetime.strptime(cells[0], "%d %b %Y").date()
            except ValueError:
                continue
            v = cells[-1].replace(",", "")
            if v in ("-", ""):
                continue
            neg = v.startswith("(")
            try:
                val = float(v.strip("()"))
            except ValueError:
                continue
            out.append([d.isoformat(), -val if neg else val])
        cache_set("farside_etf.json", out)
        return out
    except Exception as e:
        print("ETF fetch failed:", e, file=sys.stderr)
        return []

def load_all_data():
    now = int(time.time() * 1000)
    end = now - now % BAR15
    start = end - DAYS * 86400000
    # Need extra lookback before start: 10d for 4h EMA50 + 7d for 168h funding z-score
    lb_start = start - 10 * 86400000
    info = fetch_meta()
    data = {}
    for c in COINS:
        c15 = fetch_candles_chunked(c, "15m", lb_start, end, BAR15)
        c5 = fetch_candles_chunked(c, "5m", start - BAR15, end, BAR5)
        fund = fetch_funding(c, start - 8 * 86400000, end)
        data[c] = {"c15": c15, "c5": c5, "f": fund}
    macro = {
        "nq": fetch_yahoo("^IXIC", "nq"),
        "vix": fetch_yahoo("^VIX", "vix"),
        "vix3m": fetch_yahoo("^VIX3M", "vix3m"),
        "dxy": fetch_yahoo("DX-Y.NYB", "dxy"),
    }
    flows = fetch_etf_flows()
    return start, end, data, info, macro, flows

# ---------------- Indicators & Helpers ----------------
def ema_series(vals, n):
    k = 2.0 / (n + 1)
    e = vals[0]
    out = []
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out

def rsi_last(closes, n=14):
    if len(closes) <= n:
        return 50.0
    g = l = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        g += max(d, 0.0); l += max(-d, 0.0)
    g /= n; l /= n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        g = (g * (n - 1) + max(d, 0.0)) / n
        l = (l * (n - 1) + max(-d, 0.0)) / n
    return 100.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l)

def atr_last(bars, n=14):
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = float(bars[i]["h"]), float(bars[i]["l"]), float(bars[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    trs = trs[-n:]
    return sum(trs) / len(trs) if trs else 0.0

def agg_candles(c15, mult_ms):
    """Aggregate 15m candles into closed higher-TF candles (1h=3600000, 4h=14400000)."""
    buckets = {}
    for b in c15:
        t = int(b["t"])
        bt = t - (t % mult_ms)
        o, h, l, c = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])
        if bt not in buckets:
            buckets[bt] = {"t": bt, "T": bt + mult_ms - 1, "o": o, "h": h, "l": l, "c": c, "n": 1}
        else:
            x = buckets[bt]
            x["h"] = max(x["h"], h); x["l"] = min(x["l"], l); x["c"] = c; x["n"] += 1
    need = mult_ms // BAR15
    return [buckets[k] for k in sorted(buckets) if buckets[k]["n"] == need]

def session_date(dt_cst):
    return (dt_cst - timedelta(hours=12)).date().isoformat()

def tier_max_lev(info, notional):
    t = info.get("marginTable")
    best = info["maxLeverage"]
    if t:
        for tier in t["marginTiers"]:
            if notional >= float(tier["lowerBound"]):
                best = min(info["maxLeverage"], tier["maxLeverage"])
    return best

def liq_price_short(entry, lev, max_lev_tier):
    l = 1.0 / (2 * max_lev_tier)
    return entry * (1.0 + (1.0 / lev - l) / (1.0 + l))

def round_sz(sz, dec):
    f = 10 ** dec
    return math.floor(sz * f) / f

# ---------------- Macro & ETF & Funding ----------------
def closed_daily_bars(series, at_ts):
    """Strictly closed US daily bars at/before at_ts (must be closed as of 16:15 ET)."""
    dt_et = datetime.fromtimestamp(at_ts, ET)
    cutoff_date = dt_et.date()
    if (dt_et.hour, dt_et.minute) < (16, 15):
        cutoff_date = cutoff_date - timedelta(days=1)
    out = []
    for ts, val in series:
        d_et = datetime.fromtimestamp(ts, ET).date()
        if d_et <= cutoff_date:
            out.append((ts, val, d_et))
    return out

def macro_v1(macro, at_ts):
    nq = closed_daily_bars(macro["nq"], at_ts)
    vix = closed_daily_bars(macro["vix"], at_ts)
    dxy = closed_daily_bars(macro["dxy"], at_ts)
    if len(nq) < 2 or len(vix) < 2:
        return 0, False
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
    return score, (score < 0)

def macro_v2(macro, at_ts):
    """Market Signals fixed Macro Scout:
    - Strictly closed daily bars
    - Vol crush -1 when vix_ch <= -5% (even if VIX >= 20)
    - VIX +1 ONLY on rising stress: vix_ch >= +5% OR VIX/VIX3M >= 1.0 OR (VIX/VIX3M >= 0.95 and vix_ch > 0)
    - Asymmetric DXY: +1 when >= +0.3%, -1 when <= -0.3%
    - Hard NQ veto: block shorts whenever NQ >= +1.0%
    """
    nq = closed_daily_bars(macro["nq"], at_ts)
    vix = closed_daily_bars(macro["vix"], at_ts)
    vix3m = closed_daily_bars(macro["vix3m"], at_ts)
    dxy = closed_daily_bars(macro["dxy"], at_ts)
    if len(nq) < 2 or len(vix) < 2:
        return 0, False
    nq_ch = nq[-1][1] / nq[-2][1] - 1
    vix_lv = vix[-1][1]; vix_ch = vix[-1][1] / vix[-2][1] - 1
    vix_ratio = (vix_lv / vix3m[-1][1]) if vix3m else 0.90
    dxy_ch = (dxy[-1][1] / dxy[-2][1] - 1) if len(dxy) >= 2 else 0.0
    if nq_ch >= 0.01:
        return -1, True  # hard NQ veto
    pts = 0
    if nq_ch <= -0.005: pts += 1
    if nq_ch >= 0.005: pts -= 1
    if vix_ch <= -0.05:
        pts -= 1  # vol crush overrides high VIX level
    elif vix_ch >= 0.05 or vix_ratio >= 1.0 or (vix_ratio >= 0.95 and vix_ch > 0):
        pts += 1
    elif vix_lv < 15 and vix_ch < 0:
        pts -= 1
    if dxy_ch >= 0.003: pts += 1
    if dxy_ch <= -0.003: pts -= 1
    score = 1 if pts >= 2 else (-1 if pts <= -1 else 0)
    return score, (score < 0)

def etf_score(flows, before_date):
    f = [x for x in flows if x[0] < before_date]
    if not f:
        return 0
    v = f[-1][1]
    return 1 if v <= -100 else (-1 if v >= 100 else 0)

# ---------------- Precompute per-coin features for speed ----------------
def precompute(data):
    feat = {}
    for c, d in data.items():
        c15 = d["c15"]
        closes = [float(x["c"]) for x in c15]
        e20 = ema_series(closes, 20)
        e50 = ema_series(closes, 50)
        idx15 = {int(x["t"]): i for i, x in enumerate(c15)}
        idx5 = {int(x["t"]): i for i, x in enumerate(d["c5"])}

        # 1h and 4h aggregated candles
        c1h = agg_candles(c15, 3600000)
        c1h_cl = [x["c"] for x in c1h]
        e20_1h = ema_series(c1h_cl, 20) if c1h_cl else []
        e50_1h = ema_series(c1h_cl, 50) if c1h_cl else []
        idx1h = {x["T"] + 1: i for i, x in enumerate(c1h)}  # keyed by close_ms

        c4h = agg_candles(c15, 14400000)
        c4h_cl = [x["c"] for x in c4h]
        e20_4h = ema_series(c4h_cl, 20) if c4h_cl else []
        e50_4h = ema_series(c4h_cl, 50) if c4h_cl else []
        idx4h = {x["T"] + 1: i for i, x in enumerate(c4h)}

        # Funding sorted array & timestamps
        f_rows = sorted(d["f"], key=lambda r: int(r["time"]))
        f_ts = [int(r["time"]) for r in f_rows]
        f_rates = [float(r["fundingRate"]) for r in f_rows]
        f_prems = [float(r["premium"]) for r in f_rows]

        feat[c] = {
            "c15": c15, "closes": closes, "e20": e20, "e50": e50, "idx15": idx15,
            "c5": d["c5"], "idx5": idx5,
            "c1h": c1h, "e20_1h": e20_1h, "e50_1h": e50_1h, "idx1h": idx1h,
            "c4h": c4h, "e20_4h": e20_4h, "e50_4h": e50_4h, "idx4h": idx4h,
            "f_rows": f_rows, "f_ts": f_ts, "f_rates": f_rates, "f_prems": f_prems,
        }
    return feat

import bisect

def latest_htf(htf_list, e20, e50, close_ms):
    # Binary search for last closed HTF bar whose (T+1) <= close_ms
    lo, hi, ans = 0, len(htf_list) - 1, -1
    while lo <= hi:
        mid = (lo + hi) // 2
        if htf_list[mid]["T"] + 1 <= close_ms:
            ans = mid; lo = mid + 1
        else:
            hi = mid - 1
    if ans < 0:
        return None
    return htf_list[ans]["c"], e20[ans], e50[ans]

def funding_stats(f_ts, f_rates, f_prems, close_ms):
    idx = bisect.bisect_right(f_ts, close_ms) - 1
    if idx < 0:
        return 0.0, 0.0, 0.0
    cur_f = f_rates[idx]
    cur_p = f_prems[idx]
    # 168h rolling z-score (fallback to >=24h)
    lo = max(0, idx - 167)
    win = f_rates[lo:idx + 1]
    if len(win) < 24:
        return cur_f, cur_p, 0.0
    mean = sum(win) / len(win)
    var = sum((x - mean) ** 2 for x in win) / len(win)
    std = math.sqrt(var)
    z = (cur_f - mean) / std if std > 1e-9 else 0.0
    return cur_f, cur_p, z

# ---------------- Simulation Engine ----------------
def run_sim(start, end, feat, info, macro, flows, opt, exec_tf="15m"):
    cfg = dict(BASE_CFG)
    cfg["stop_min"] = opt.get("stop_min", 0.006)
    cfg["stop_max"] = opt.get("stop_max", 0.02)
    cfg["stop_atr_mult"] = opt.get("stop_atr_mult", 1.5)
    cfg["tp2_r"] = opt.get("tp2_r", 2.0)
    cfg["min_score"] = opt.get("min_score", 1)

    coins = opt.get("coins", COINS)
    liq_guard = opt.get("liq_guard", False)
    trail_mode = opt.get("trail_mode", "v1_always")  # v1_always | post_tp1 | be_only
    use_low24_cap = opt.get("use_low24_cap", True)
    macro_mode = opt.get("macro_mode", "v1")  # v1 | v1_req | v2 | v2_req
    etf_mode = opt.get("etf_mode", "v1")  # v1 | off | invert
    trencher_regime = opt.get("trencher_regime", False)
    funding_z_mode = opt.get("funding_z_mode", False)
    entry_mode = opt.get("entry_mode", "v1_chase")  # v1_chase | pullback
    window_mode = opt.get("window_mode", "18_05")  # 18_05 | 19_05 | 19_0330
    sol_gate = opt.get("sol_gate", False)
    use_liq_score = opt.get("use_liq_score", True)

    accts = {a: {"eq": cfg["start_balance"], "peak": cfg["start_balance"], "mdd": 0.0, "blown": False, "sess": {}}
             for a in cfg["accounts"]}
    pos, orders, trades, cooldown = [], [], [], {}
    liqs = {a: 0 for a in accts}
    pid = 0

    def in_window(dt_cst):
        hm = dt_cst.hour * 60 + dt_cst.minute
        if window_mode == "18_05":
            return hm >= 18 * 60 or hm < 5 * 60
        elif window_mode == "19_05":
            return hm >= 19 * 60 or hm < 5 * 60
        elif window_mode == "19_0330":
            return hm >= 19 * 60 or hm < 3 * 60 + 30
        return True

    def apply_fund(p, upto_ms):
        f_ts = feat[p["coin"]]["f_ts"]
        f_rates = feat[p["coin"]]["f_rates"]
        i0 = bisect.bisect_right(f_ts, p["funding_until"])
        i1 = bisect.bisect_right(f_ts, upto_ms)
        amt = 0.0
        for k in range(i0, i1):
            amt += f_rates[k] * p["size_open"] * p["entry_px"]
        p["funding_until"] = max(p["funding_until"], upto_ms)
        p["funding"] += amt

    def manage_5m(p, bar, t5):
        o, h, l = float(bar["o"]), float(bar["h"]), float(bar["l"])
        a = accts[p["acct"]]
        adverse = min(p["stop"], p["liq_px"])
        if h >= adverse:
            if p["liq_px"] <= p["stop"]:
                frac = p["size_open"] / p["size"]
                loss = -p["margin"] * frac
                a["eq"] += loss; p["pnl"] += loss; p["status"] = "closed"; p["exit"] = "LIQUIDATED"
                liqs[p["acct"]] += 1
            else:
                fill = max(p["stop"], o) * (1 + STOP_SLIP)
                fee = fill * p["size_open"] * cfg["fee_taker"]
                pnl = (p["entry_px"] - fill) * p["size_open"] - fee
                a["eq"] += pnl; p["pnl"] += pnl; p["fees"] += fee; p["status"] = "closed"; p["exit"] = "FILL_STOP"
            p["size_open"] = 0
            return
        if not p["tp1_done"] and l < p["tp1"]:
            sz = round(p["size"] * cfg["tp1_frac"], 8)
            fill = p["tp1"] * (1 + cfg["maker_slip"])
            fee = fill * sz * cfg["fee_maker"]
            pnl = (p["entry_px"] - fill) * sz - fee
            a["eq"] += pnl; p["pnl"] += pnl; p["fees"] += fee
            p["size_open"] = round(p["size_open"] - sz, 8); p["tp1_done"] = True
            p["stop"] = min(p["stop"], p["entry_px"])
        if p["tp1_done"] and l < p["tp2"] and p["size_open"] > 0:
            sz = p["size_open"]
            fill = p["tp2"] * (1 + cfg["maker_slip"])
            fee = fill * sz * cfg["fee_maker"]
            pnl = (p["entry_px"] - fill) * sz - fee
            a["eq"] += pnl; p["pnl"] += pnl; p["fees"] += fee
            p["size_open"] = 0; p["status"] = "closed"; p["exit"] = "FILL_TP2"
            return
        p["low_since"] = min(p["low_since"], l)
        if trail_mode == "v1_always":
            p["stop"] = min(p["stop"], p["low_since"] * (1 + p["stop_pct"]))
        elif trail_mode == "post_tp1" and p["tp1_done"]:
            p["stop"] = min(p["stop"], p["low_since"] * (1 + p["stop_pct"]))
        # be_only: never trails tighter than breakeven

    exec_bar_ms = BAR5 if exec_tf == "5m" else BAR15
    bar_key = "c5" if exec_tf == "5m" else "c15"
    idx_key = "idx5" if exec_tf == "5m" else "idx15"
    for t5 in range(start, end, exec_bar_ms):
        # 1) Pending orders on this 5m bar
        for o in list(orders):
            i5 = feat[o["coin"]][idx_key].get(t5)
            if i5 is None:
                continue
            bar = feat[o["coin"]][bar_key][i5]
            if float(bar["h"]) > o["order_px"]:
                entry = o["order_px"] * (1 - cfg["maker_slip"])
                notional = entry * o["size"]
                R = entry * o["stop_pct"]
                tp1 = entry - cfg["tp1_r"] * R
                tp2 = entry - cfg["tp2_r"] * R
                if use_low24_cap and o.get("tp2_level") and (entry - o["tp2_level"] >= cfg["tp2_min_r"] * R):
                    tp2 = max(tp2, o["tp2_level"] * 1.001)
                fee = notional * cfg["fee_maker"]
                o.update({
                    "status": "open", "entry_px": entry, "entry_ms": t5, "size_open": o["size"],
                    "notional": notional, "stop": entry * (1 + o["stop_pct"]), "tp1": tp1, "tp2": tp2,
                    "tp1_done": False, "low_since": entry,
                    "liq_px": liq_price_short(entry, o["lev"], o["tier_lev"]),
                    "fees": fee, "pnl": -fee, "funding": 0.0, "funding_until": t5, "exit": ""
                })
                accts[o["acct"]]["eq"] -= fee
                pos.append(o); orders.remove(o)
                # HONEST: immediately check adverse stop/liq on the fill bar itself!
                manage_5m(o, bar, t5)
                if o["status"] == "closed":
                    a = accts[o["acct"]]
                    trades.append({"acct": o["acct"], "coin": o["coin"], "entry_ms": o["entry_ms"], "exit_ms": t5 + exec_bar_ms,
                                   "pnl": o["pnl"], "fees": o["fees"], "funding": 0.0, "exit": o["exit"], "lev": o["lev"], "tp1": o["tp1_done"]})
                    if o["exit"] in ("FILL_STOP", "LIQUIDATED"):
                        cooldown[(o["acct"], o["coin"])] = t5 + exec_bar_ms + cfg["cooldown_min"] * 60000
                    pos.remove(o)
                    if a["eq"] < cfg["blown_equity"]: a["blown"] = True
            elif t5 + exec_bar_ms > o["expires_ms"]:
                orders.remove(o)

        # 2) Manage existing open positions on this 5m bar
        for p in list(pos):
            if p["entry_ms"] == t5:
                continue  # already managed on fill bar above
            i5 = feat[p["coin"]][idx_key].get(t5)
            if i5 is None:
                continue
            bar = feat[p["coin"]][bar_key][i5]
            apply_fund(p, t5)
            manage_5m(p, bar, t5)
            a = accts[p["acct"]]
            if p["status"] == "open" and (t5 + exec_bar_ms - p["entry_ms"]) >= cfg["max_hold_h"] * 3600000:
                fill = float(bar["c"]) * (1 + cfg["min_taker_slip"])
                fee = fill * p["size_open"] * cfg["fee_taker"]
                pnl = (p["entry_px"] - fill) * p["size_open"] - fee
                a["eq"] += pnl; p["pnl"] += pnl; p["fees"] += fee; p["status"] = "closed"; p["exit"] = "FILL_TIMEOUT"
            if p["status"] == "closed":
                apply_fund(p, t5 + exec_bar_ms)
                a["eq"] += p["funding"]; p["pnl"] += p["funding"]
                trades.append({"acct": p["acct"], "coin": p["coin"], "entry_ms": p["entry_ms"], "exit_ms": t5 + exec_bar_ms,
                               "pnl": p["pnl"], "fees": p["fees"], "funding": p["funding"], "exit": p["exit"], "lev": p["lev"], "tp1": p["tp1_done"]})
                if p["exit"] in ("FILL_STOP", "LIQUIDATED"):
                    cooldown[(p["acct"], p["coin"])] = t5 + exec_bar_ms + cfg["cooldown_min"] * 60000
                pos.remove(p)
            if a["eq"] < cfg["blown_equity"]:
                a["blown"] = True

        # 3) MTM drawdown & 15m signal evaluation at close of every 15m bar
        close_ms = t5 + exec_bar_ms
        if close_ms % BAR15 != 0:
            continue
        t15 = close_ms - BAR15

        for an, a in accts.items():
            mtm = a["eq"]
            for p in pos:
                if p["acct"] == an:
                    i5 = feat[p["coin"]][idx_key].get(t5)
                    if i5 is not None:
                        mtm += (p["entry_px"] - float(feat[p["coin"]][bar_key][i5]["c"])) * p["size_open"] + p["funding"]
            a["peak"] = max(a["peak"], mtm)
            a["mdd"] = max(a["mdd"], 1 - mtm / a["peak"] if a["peak"] > 0 else 0)

        dt_cst = datetime.fromtimestamp(close_ms / 1000, CST)
        if not in_window(dt_cst):
            continue

        # Market-wide macro + ETF once per 15m bar
        if macro_mode in ("v1", "v1_req"):
            m_score, m_block = macro_v1(macro, close_ms / 1000)
        else:
            m_score, m_block = macro_v2(macro, close_ms / 1000)
        if m_block:
            continue
        if macro_mode in ("v1_req", "v2_req") and m_score < 1:
            continue

        e_score = 0
        if etf_mode == "v1" and flows:
            e_score = etf_score(flows, dt_cst.date().isoformat())
        elif etf_mode == "invert" and flows:
            e_score = -etf_score(flows, dt_cst.date().isoformat())

        # BTC 1h & 4h context for Trencher regime / SOL gate
        btc_f = feat["BTC"]
        btc_i15 = btc_f["idx15"].get(t15)
        btc_1h_htf = latest_htf(btc_f["c1h"], btc_f["e20_1h"], btc_f["e50_1h"], close_ms)
        btc_4h_ret = (btc_f["closes"][btc_i15] / btc_f["closes"][btc_i15 - 16] - 1) if (btc_i15 and btc_i15 >= 16) else 0.0

        for coin in coins:
            cf = feat[coin]
            i15 = cf["idx15"].get(t15)
            if i15 is None or i15 < 100:
                continue
            px = cf["closes"][i15]
            e20 = cf["e20"][i15]; e50 = cf["e50"][i15]
            mom1h = px / cf["closes"][i15 - 4] - 1
            c15_win = cf["c15"][i15 - 99:i15 + 1]
            a14 = atr_last(c15_win, 14)
            rsi15 = rsi_last(cf["closes"][i15 - 59:i15 + 1], 14)
            low24 = min(float(x["l"]) for x in c15_win[-96:])

            # Entry trigger
            if entry_mode == "v1_chase":
                trig = (px < e20 < e50) and (mom1h <= cfg["trigger_mom"])
            else:
                # Trencher 15m EMA20 Pullback / Failed Retest
                htf1 = latest_htf(cf["c1h"], cf["e20_1h"], cf["e50_1h"], close_ms)
                if not htf1:
                    continue
                c1h_c, c1h_e20, c1h_e50 = htf1
                bar15 = cf["c15"][i15]
                prev15 = cf["c15"][i15 - 1]
                bo, bh, bl, bc = float(bar15["o"]), float(bar15["h"]), float(bar15["l"]), float(bar15["c"])
                rng = bh - bl
                uwick = (bh - max(bo, bc)) / rng if rng > 0 else 0.0
                retest = (bh >= e20 * 0.999) and (bc < bo) and (bc < e20) and (uwick >= 0.30 or bc < float(prev15["l"]))
                anti_exh = ((e20 - bc) <= 1.5 * a14) and (mom1h > -0.02)
                trig = (c1h_e20 < c1h_e50) and (c1h_c < c1h_e50) and retest and anti_exh
            if not trig:
                continue

            # SOL-specific 4h trend gate
            if sol_gate and coin == "SOL":
                htf4 = latest_htf(cf["c4h"], cf["e20_4h"], cf["e50_4h"], close_ms)
                if not htf4:
                    continue
                c4_c, c4_e20, c4_e50 = htf4
                sol_4h_ret = px / cf["closes"][i15 - 16] - 1
                if not (c4_c < c4_e50 and abs(c4_e20 - c4_e50) / px >= 0.008 and (sol_4h_ret - btc_4h_ret) < 0):
                    continue

            # Squeeze Gate & Funding
            fund_h, prem, fz = funding_stats(cf["f_ts"], cf["f_rates"], cf["f_prems"], close_ms)
            if rsi15 <= cfg["squeeze_rsi_block"]:
                continue
            if prem <= cfg["squeeze_premium_block"]:
                continue
            if funding_z_mode:
                if fz <= -1.5:
                    continue
                f_score = 1 if fz >= 0.5 else 0
            else:
                if fund_h <= cfg["squeeze_funding_block"]:
                    continue
                f_score = 1 if fund_h > 0.0000125 else 0

            # Trencher BTC 1h regime + alt relative weakness
            tr_score = 0
            if trencher_regime:
                if btc_1h_htf and btc_1h_htf[0] < btc_1h_htf[1]:
                    tr_score += 1
                if coin != "BTC":
                    alt_4h_ret = px / cf["closes"][i15 - 16] - 1
                    if (alt_4h_ret - btc_4h_ret) < -0.005:
                        tr_score += 1

            # Liq Mapper
            dist = px / low24 - 1
            lq_score, tp2_lv = (1, low24) if (0.003 <= dist <= 0.03) else (0, None)
            if not use_liq_score:
                lq_score = 0

            score = m_score + e_score + f_score + lq_score + tr_score
            if score < cfg["min_score"]:
                continue

            stop_pct = min(max(cfg["stop_atr_mult"] * a14 / px, cfg["stop_min"]), cfg["stop_max"])
            pid += 1
            ci = info[coin]
            sk = session_date(dt_cst)

            for an, lev_req in cfg["accounts"].items():
                a = accts[an]
                a["sess"].setdefault(sk, a["eq"])
                mine = [p for p in pos + orders if p["acct"] == an]
                if a["blown"] or any(p["coin"] == coin for p in mine) or len(mine) >= cfg["max_open"]:
                    continue
                if cooldown.get((an, coin), 0) > close_ms:
                    continue
                if a["eq"] <= a["sess"][sk] * (1 - cfg["daily_loss_limit"]):
                    continue
                if a["eq"] - sum(p["margin"] for p in mine) < cfg["margin_frac"] * a["eq"]:
                    continue

                margin = cfg["margin_frac"] * a["eq"]
                lev = min(lev_req, ci["maxLeverage"])
                notional = margin * lev
                tlev = tier_max_lev(ci, notional)
                lev = min(lev, tlev)
                if liq_guard:
                    # Enforce stop_px <= liq_px * 0.995 -> (1 + stop_pct) <= 0.995 * (1 + (1/lev - l)/(1+l))
                    l_mm = 1.0 / (2 * tlev)
                    # Solve for max safe lev: (1/lev - l_mm)/(1+l_mm) >= (1 + stop_pct)/0.995 - 1
                    req_dist = (1.0 + stop_pct) / 0.995 - 1.0
                    max_safe_lev = math.floor(1.0 / (req_dist * (1.0 + l_mm) + l_mm))
                    lev = max(1, min(lev, max_safe_lev))
                notional = margin * lev
                size = round_sz(notional / px, ci["szDecimals"])
                if size * px < 10:
                    continue
                orders.append({
                    "id": f"A{pid}-{an}", "acct": an, "coin": coin, "lev": lev, "order_px": px,
                    "placed_ms": close_ms, "expires_ms": close_ms + cfg["order_ttl_min"] * 60000,
                    "size": size, "margin": margin, "stop_pct": stop_pct, "tp2_level": tp2_lv,
                    "status": "pending", "tier_lev": tlev,
                })

    def stats_for(acct, tr_list, mdd_override=None):
        tr = [x for x in tr_list if x["acct"] == acct]
        n = len(tr)
        w = [x for x in tr if x["pnl"] > 0]
        l = [x for x in tr if x["pnl"] <= 0]
        net = sum(x["pnl"] for x in tr)
        fees = sum(x["fees"] for x in tr)
        sw = sum(x["pnl"] for x in w)
        sl = abs(sum(x["pnl"] for x in l))
        pf = (sw / sl) if sl > 0 else (99.0 if sw > 0 else 0.0)
        lq = sum(1 for x in tr if x["exit"] == "LIQUIDATED")
        # Compute simple trade-by-trade DD for OOS slices if mdd_override is None
        if mdd_override is None:
            eq = cfg["start_balance"]; pk = eq; dd = 0.0
            for x in tr:
                eq += x["pnl"]; pk = max(pk, eq); dd = max(dd, 1 - eq / pk if pk > 0 else 0)
            mdd = dd
        else:
            mdd = mdd_override
        return {"n": n, "wr": (len(w) / n * 100) if n else 0.0, "net": net, "fees": fees, "pf": pf, "mdd": mdd * 100, "liqs": lq}

    mid_ms = start + (end - start) // 2
    t_h1 = [x for x in trades if x["entry_ms"] < mid_ms]
    t_h2 = [x for x in trades if x["entry_ms"] >= mid_ms]
    return {
        "full": {a: stats_for(a, trades, accts[a]["mdd"]) for a in accts},
        "h1": {a: stats_for(a, t_h1) for a in accts},
        "h2": {a: stats_for(a, t_h2) for a in accts},
    }

def main():
    t0 = time.time()
    start, end, data, info, macro, flows = load_all_data()
    feat = precompute(data)
    w0 = datetime.fromtimestamp(start / 1000, CST).strftime("%Y-%m-%d %H:%M CST")
    w1 = datetime.fromtimestamp(end / 1000, CST).strftime("%Y-%m-%d %H:%M CST")
    mid = datetime.fromtimestamp((start + end) / 2000, CST).strftime("%Y-%m-%d")
    print(f"Window: {w0} -> {w1} ({DAYS}d, OOS split @ {mid}) | loaded in {time.time()-t0:.1f}s")
    print("Bars:", {c: (len(data[c]["c15"]), len(data[c]["c5"]), len(data[c]["f"])) for c in COINS}, "ETF rows:", len(flows))

    variants = [
        ("V1_BASE",           {}),
        # Single-factor ablations
        ("A_LIQ_GUARD",       {"liq_guard": True}),
        ("B1_POST_TP1_TRAIL", {"trail_mode": "post_tp1"}),
        ("B2_BE_ONLY",        {"trail_mode": "be_only"}),
        ("C1_STOP_10",        {"stop_min": 0.010}),
        ("C2_STOP_12_ATR2",   {"stop_min": 0.012, "stop_atr_mult": 2.0, "stop_max": 0.025}),
        ("D1_NO_LOW24_CAP",   {"use_low24_cap": False}),
        ("D2_TP2_25R",        {"use_low24_cap": False, "tp2_r": 2.5}),
        ("E1_MACRO_V1_REQ",   {"macro_mode": "v1_req"}),
        ("E2_MACRO_V2",       {"macro_mode": "v2"}),
        ("E3_MACRO_V2_REQ",   {"macro_mode": "v2_req"}),
        ("F1_SKIP_18",        {"window_mode": "19_05"}),
        ("F2_WIN_19_0330",    {"window_mode": "19_0330"}),
        ("G1_DROP_SOL",       {"coins": ["BTC", "ETH", "XRP"]}),
        ("G2_BTC_ETH_ONLY",   {"coins": ["BTC", "ETH"]}),
        ("G3_SOL_GATE",       {"sol_gate": True}),
        ("H1_NO_ETF",         {"etf_mode": "off"}),
        ("H2_TRENCHER_REG",   {"etf_mode": "off", "trencher_regime": True}),
        ("H3_FUNDING_Z",      {"funding_z_mode": True}),
        ("H4_PULLBACK",       {"entry_mode": "pullback", "use_liq_score": False}),
        # Combined V2 candidates
        ("I1_CORE_CLEAN",     {"liq_guard": True, "trail_mode": "post_tp1", "stop_min": 0.010, "use_low24_cap": False,
                               "macro_mode": "v2", "window_mode": "19_0330", "coins": ["BTC", "ETH", "XRP"], "etf_mode": "off"}),
        ("I2_CORE_TRENCHER",  {"liq_guard": True, "trail_mode": "post_tp1", "stop_min": 0.010, "use_low24_cap": False,
                               "macro_mode": "v2", "window_mode": "19_0330", "coins": ["BTC", "ETH", "XRP"],
                               "etf_mode": "off", "trencher_regime": True, "funding_z_mode": True, "use_liq_score": False}),
        ("I3_PULLBACK_V2",    {"liq_guard": True, "trail_mode": "post_tp1", "stop_min": 0.010, "use_low24_cap": False,
                               "macro_mode": "v2", "window_mode": "19_0330", "coins": ["BTC", "ETH", "XRP"],
                               "etf_mode": "off", "trencher_regime": True, "funding_z_mode": True, "entry_mode": "pullback", "use_liq_score": False}),
        ("I4_PULLBACK_WIDE",  {"liq_guard": True, "trail_mode": "be_only", "stop_min": 0.012, "stop_atr_mult": 2.0, "stop_max": 0.025,
                               "use_low24_cap": False, "tp2_r": 2.5, "macro_mode": "v2", "window_mode": "19_0330",
                               "coins": ["BTC", "ETH", "XRP"], "etf_mode": "off", "trencher_regime": True, "funding_z_mode": True,
                               "entry_mode": "pullback", "use_liq_score": False}),
        ("I5_STRICT_MACRO",   {"liq_guard": True, "trail_mode": "post_tp1", "stop_min": 0.010, "use_low24_cap": False,
                               "macro_mode": "v2_req", "window_mode": "19_0330", "coins": ["BTC", "ETH", "XRP"],
                               "etf_mode": "off", "trencher_regime": True, "funding_z_mode": True, "use_liq_score": False}),
        ("I6_PULLBACK_SOLG",  {"liq_guard": True, "trail_mode": "post_tp1", "stop_min": 0.010, "use_low24_cap": False,
                               "macro_mode": "v2", "window_mode": "19_0330", "coins": ["BTC", "ETH", "SOL", "XRP"], "sol_gate": True,
                               "etf_mode": "off", "trencher_regime": True, "funding_z_mode": True, "entry_mode": "pullback", "use_liq_score": False}),
        ("I7_CORE_BE_ONLY",   {"liq_guard": True, "trail_mode": "be_only", "stop_min": 0.010, "use_low24_cap": False,
                               "macro_mode": "v2", "window_mode": "19_0330", "coins": ["BTC", "ETH", "XRP"], "etf_mode": "off"}),
        ("I8_TRENCHER_BE",    {"liq_guard": True, "trail_mode": "be_only", "stop_min": 0.010, "use_low24_cap": False,
                               "macro_mode": "v2", "window_mode": "19_0330", "coins": ["BTC", "ETH", "XRP"],
                               "etf_mode": "off", "trencher_regime": True, "funding_z_mode": True, "use_liq_score": False}),
    ]

    results = {}
    print("\n=== 5x FULL WINDOW (50d, 15m exec, H1=Oct28-Nov22 / H2=Nov22-Dec17) ===")
    print(f"{'Variant':<18} {'N':>4} {'WR%':>6} {'Net$':>8} {'Fees$':>6} {'PF':>5} {'MDD%':>6} | {'H1 Net$':>8} {'H1 PF':>6} | {'H2 Net$':>8} {'H2 PF':>6}")
    print("-" * 98)
    for name, opt in variants:
        r = run_sim(start, end, feat, info, macro, flows, opt, exec_tf="15m")
        results[name] = r
        f5, h1, h2 = r["full"]["5x"], r["h1"]["5x"], r["h2"]["5x"]
        print(f"{name:<18} {f5['n']:>4} {f5['wr']:>5.1f}% {f5['net']:>+8.2f} {f5['fees']:>6.2f} {f5['pf']:>5.2f} {f5['mdd']:>5.1f}% | {h1['net']:>+8.2f} {h1['pf']:>6.2f} | {h2['net']:>+8.2f} {h2['pf']:>6.2f}")

    print("\n=== 40x SHADOW FULL WINDOW (50d) ===")
    print(f"{'Variant':<18} {'N':>4} {'WR%':>6} {'Net$':>8} {'Fees$':>6} {'PF':>5} {'MDD%':>6} {'Liq':>3} | {'H1 Net$':>8} | {'H2 Net$':>8}")
    print("-" * 88)
    for name, _ in variants:
        r = results[name]
        f4, h1, h2 = r["full"]["40x"], r["h1"]["40x"], r["h2"]["40x"]
        print(f"{name:<18} {f4['n']:>4} {f4['wr']:>5.1f}% {f4['net']:>+8.2f} {f4['fees']:>6.2f} {f4['pf']:>5.2f} {f4['mdd']:>5.1f}% {f4['liqs']:>3} | {h1['net']:>+8.2f} | {h2['net']:>+8.2f}")

    # Also run 17d 5m high-res confirmation on V1_BASE and I1..I8
    start5 = max(int(data[c]["c5"][0]["t"]) for c in COINS)
    start5 = start5 - (start5 % BAR15) + BAR15
    print(f"\n=== 5m HIGH-RES CONFIRMATION ({datetime.fromtimestamp(start5/1000, CST).strftime('%Y-%m-%d')} -> {w1[:10]}) ===")
    print(f"{'Variant':<18} {'5x N':>4} {'5x WR':>6} {'5x NetUSD':>9} {'5x PF':>6} {'5x MDD':>7} | {'40x N':>5} {'40x NetUSD':>10} {'40x PF':>6} {'Liq':>3}")
    print("-" * 92)
    results_5m = {}
    for name, opt in variants:
        if name == "V1_BASE" or name.startswith("I"):
            r5 = run_sim(start5, end, feat, info, macro, flows, opt, exec_tf="5m")
            results_5m[name] = r5
            f5, f4 = r5["full"]["5x"], r5["full"]["40x"]
            print(f"{name:<18} {f5['n']:>4} {f5['wr']:>5.1f}% {f5['net']:>+9.2f} {f5['pf']:>6.2f} {f5['mdd']:>6.1f}% | {f4['n']:>5} {f4['net']:>+10.2f} {f4['pf']:>6.2f} {f4['liqs']:>3}")

    out_path = os.path.join(DIR, "ablation_v2_results.json")
    with open(out_path, "w") as f:
        json.dump({"window": [w0, w1], "oos_split": mid, "results_50d_15m": results, "results_17d_5m": results_5m}, f, indent=1)
    print(f"\nSaved -> {out_path} ({time.time()-t0:.1f}s total)")

if __name__ == "__main__":
    main()
