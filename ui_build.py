#!/usr/bin/env python3
"""Paper Desk dashboard generator (PAPER TRADING ONLY).
Reads state.json, trades.csv, last_pass.json, equity_log.jsonl and fresh public Hyperliquid 1m candles,
then writes ui/index.html (self-contained, data embedded, auto-refresh 60s).

  python3 ui_build.py                  # rebuild ui/index.html from real desk data
  python3 ui_build.py --png            # ... and screenshot it to ui/dashboard.png
  python3 ui_build.py --sample         # render SYNTHETIC preview(s) to ui/preview-sample*.png (never touches real files)

Rule: nothing here invents fills, P&L or role readings. Missing data shows as 'no data' / 'idle' / empty states.
"""
import copy, csv, json, os, re, subprocess, sys, time
from datetime import datetime, timedelta
DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
import desk_core as K
from desk_core import CFG, CST

UI = os.path.join(DIR, "ui")
OUT = os.path.join(UI, "index.html")
TEMPLATE = os.path.join(UI, "template.html")
FILL_EVENTS = ("FILL_ENTRY", "FILL_TP1", "FILL_TP2", "FILL_TIMEOUT", "FILL_STOP", "LIQUIDATED")
CLOSE_EVENTS = ("FILL_TP2", "FILL_TIMEOUT", "FILL_STOP", "LIQUIDATED")

def now_ms(): return int(time.time() * 1000)
def cst(ms): return datetime.fromtimestamp(ms / 1000, CST)
def jload(p, default):
    try: return json.load(open(p))
    except Exception: return default
def fnum(x):
    try: return float(x)
    except Exception: return None
def row_ms(r):
    try: return int(datetime.strptime(r["ts_cst"], "%Y-%m-%d %H:%M").replace(tzinfo=CST).timestamp() * 1000)
    except Exception: return None
def fmt_px(x):
    if x is None: return "n/a"
    a = abs(x)
    return f"{x:,.1f}" if a >= 1000 else f"{x:,.2f}" if a >= 100 else f"{x:.3f}" if a >= 10 else f"{x:.4f}" if a >= 1 else f"{x:.5f}"

def session_window(t):
    """Overnight window (18:00 -> 05:00 CST) the given time belongs to (noon cutoff, same as the desk)."""
    d = (t - timedelta(hours=12)).date()
    start = datetime(d.year, d.month, d.day, 18, 0, tzinfo=CST)
    return start, start + timedelta(hours=11)

# ------------------------------------------------------------------ data assembly
def collect():
    st = jload(os.path.join(DIR, "state.json"), {})
    lp = jload(os.path.join(DIR, "last_pass.json"), {})
    rows = list(csv.DictReader(open(os.path.join(DIR, "trades.csv")))) if os.path.exists(os.path.join(DIR, "trades.csv")) else []
    eq = []
    p = os.path.join(DIR, "equity_log.jsonl")
    if os.path.exists(p):
        for line in open(p):
            try: eq.append(json.loads(line))
            except Exception: pass
    return st, lp, rows, eq

def acct_stats(rows, acct):
    pnl, closed = {}, set()
    for r in rows:
        if r["account"] != acct or not r["pos_id"]: continue
        if r["pnl"]: pnl[r["pos_id"]] = pnl.get(r["pos_id"], 0) + float(r["pnl"])
        if r["event"] in CLOSE_EVENTS: closed.add(r["pos_id"])
    res = [pnl.get(x, 0) for x in closed]
    w = sum(1 for x in res if x > 0)
    return {"trades": len(res), "wins": w, "losses": len(res) - w}, pnl

def build_data(st, lp, rows, eq, candles_fn=None):
    tnow = now_ms(); ncst = cst(tnow)
    ws, we = session_window(ncst)
    accts = st.get("accounts", {})
    lev_main = CFG["accounts"].get("5x", 5)
    D = {"generated_ms": tnow, "generated_cst": ncst.strftime("%Y-%m-%d %H:%M:%S"),
         "session": {"start_ms": int(ws.timestamp() * 1000), "end_ms": int(we.timestamp() * 1000),
                     "label": f"{ws.strftime('%b')} {ws.day}, 18:00 → 05:00"},
         "last_pass_ms": st.get("last_pass_ms"), "last_pass_cst": lp.get("pass_time_cst"),
         "start_balance": CFG["start_balance"], "lev_main": lev_main, "sample": False}
    pos_lookup = {}
    for p in st.get("positions", []) + st.get("closed", []) + st.get("orders", []): pos_lookup[p["id"]] = p
    pnl_by_pos = {}
    for a in ("5x", "40x"):
        v = accts.get(a, {})
        sa, pp = acct_stats(rows, a); pnl_by_pos.update(pp)
        mtm = v.get("mtm", v.get("equity"))
        D[a] = {"equity": v.get("equity"), "mtm": mtm, "blown": v.get("blown", False),
                "mult": (mtm / CFG["start_balance"]) if mtm is not None else None, **sa}

    # ---- chart coin + position overlay
    def mine(p): return p.get("acct") == "5x"
    open5 = [p for p in st.get("positions", []) if mine(p)]
    pend5 = [o for o in st.get("orders", []) if mine(o)]
    closed5 = [p for p in st.get("closed", []) if mine(p)]
    fill_rows = [r for r in rows if r["event"] in FILL_EVENTS]
    coin = (open5[-1]["coin"] if open5 else pend5[-1]["coin"] if pend5 else
            closed5[-1]["coin"] if closed5 else fill_rows[-1]["coin"] if fill_rows else "BTC")
    D["coin"] = coin
    candles, cerr = [], None
    try:
        raw = (candles_fn or (lambda c: K.candles(c, "1m", tnow - 90 * 60000, tnow)))(coin)
        candles = [[int(c["t"]), float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]), float(c["v"])] for c in raw]
    except Exception as e:
        cerr = f"Hyperliquid candleSnapshot failed ({type(e).__name__})"
    D["candles"], D["candles_error"] = candles, cerr
    last_px = candles[-1][4] if candles else (st.get("last_px", {}) or {}).get(coin)
    D["last_px"] = last_px

    pos = None
    def shadow_line(pid_main, c):
        sh = [p for p in st.get("positions", []) if p.get("acct") == "40x" and p["coin"] == c]
        if sh and last_px:
            p = sh[-1]; pn = p.get("realized", 0) + (p["entry_px"] - last_px) * p["size_open"] + p.get("funding", 0)
            return {"lev": p["lev"], "pnl": pn, "roe": pn / p["margin"] if p.get("margin") else None, "state": "open",
                    "entry": p["entry_px"], "size_open": p["size_open"], "realized": p.get("realized", 0), "funding": p.get("funding", 0),
                    "margin": p.get("margin")}
        return None
    if open5:
        p = open5[-1]
        mark = last_px if (last_px and coin == p["coin"]) else p["entry_px"]
        pn = p.get("realized", 0) + (p["entry_px"] - mark) * p["size_open"] + p.get("funding", 0)
        pos = {"state": "open", "id": p["id"], "coin": p["coin"], "lev": p["lev"], "entry": p["entry_px"], "entry_ms": p["entry_ms"],
               "sl": p.get("stop"), "tp1": p.get("tp1"), "tp2": p.get("tp2"), "tp1_done": p.get("tp1_done"), "liq": p.get("liq_px"),
               "pnl": pn, "roe": pn / p["margin"] if p.get("margin") else None, "shadow": shadow_line(p["id"], p["coin"]),
               "size_open": p["size_open"], "realized": p.get("realized", 0), "funding": p.get("funding", 0), "margin": p.get("margin"),
               "mark_used": mark}
    elif pend5:
        o = pend5[-1]
        pos = {"state": "pending", "id": o["id"], "coin": o["coin"], "lev": o["lev"], "order_px": o["order_px"], "placed_ms": o["placed_ms"]}
    elif closed5 and candles:
        p = closed5[-1]
        if p["coin"] == coin and p.get("exit_ms", 0) >= candles[0][0] - 60 * 60000:
            pn = pnl_by_pos.get(p["id"])
            exit_px = None
            for r in rows:
                if r["pos_id"] == p["id"] and r["event"] in CLOSE_EVENTS: exit_px = fnum(r["price"])
            pos = {"state": "closed", "id": p["id"], "coin": p["coin"], "lev": p.get("lev"), "entry": p.get("entry_px"),
                   "entry_ms": p.get("entry_ms"), "exit_ms": p.get("exit_ms"), "exit_px": exit_px, "exit": p.get("exit"),
                   "sl": p.get("stop"), "tp1": p.get("tp1"), "tp2": p.get("tp2"),
                   "pnl": pn, "roe": (pn / p["margin"]) if (pn is not None and p.get("margin")) else None}
    D["position"] = pos

    # ---- center status
    if open5: D["center"] = f"short {open5[-1]['coin']} {open5[-1]['lev']}x"
    elif pend5: D["center"] = f"order resting {pend5[-1]['coin']}"
    elif pos and pos["state"] == "closed":
        D["center"] = {"FILL_STOP": "stopped", "LIQUIDATED": "liquidated"}.get(pos.get("exit"), "covered") + f" {pos['coin']}"
    else: D["center"] = "flat · watching " + " ".join(CFG["whitelist"])

    # ---- roles
    D["roles"], D["online"] = roles_from(st, lp, rows, coin)

    # ---- fills + gated
    fills = []
    for r in rows:
        if r["event"] not in FILL_EVENTS: continue
        p = pos_lookup.get(r["pos_id"], {})
        tag = {"FILL_ENTRY": "SHORT", "FILL_TP1": "TP1", "FILL_TP2": "COVER", "FILL_TIMEOUT": "COVER",
               "FILL_STOP": "STOP", "LIQUIDATED": "LIQ"}[r["event"]]
        if r["event"] == "FILL_ENTRY":
            lev = p.get("lev") or CFG["accounts"].get(r["account"])
            right = f"${float(r['notional']):.2f} · {lev}x" if r.get("notional") else f"{lev}x"
            val = None
        else:
            val = fnum(r["pnl"]); right = None
        fills.append({"ms": row_ms(r), "time": r["ts_cst"][11:16], "tag": tag, "coin": r["coin"], "acct": r["account"],
                      "right": right, "pnl": val, "px": fnum(r["price"]), "id": r["pos_id"]})
    gated = []
    for r in rows:
        if r["event"] != "SIGNAL_GATED": continue
        reason = r["reason"].split(" || ")[0]
        gated.append({"ms": row_ms(r), "time": r["ts_cst"][5:16], "coin": r["coin"], "acct": r["account"], "reason": reason,
                      "px": fnum(r["price"])})
    D["fills"] = fills[-60:]
    D["gated"] = gated[-60:]
    D["n_fills_5x"] = sum(1 for f in fills if f["acct"] == "5x")
    D["n_fills_40x"] = sum(1 for f in fills if f["acct"] == "40x")
    D["n_blocked"] = len({(g["time"], g["coin"]) for g in gated})
    D["skips"] = [{"time": r["ts_cst"][5:16], "reason": r["reason"]} for r in rows if r["event"] == "ROLE_SKIPPED"][-8:]

    # ---- equity
    pts = [{"ms": e["ms"], "x5": e.get("5x", {}).get("mtm"), "x40": e.get("40x", {}).get("mtm")} for e in eq
           if D["session"]["start_ms"] - 3600000 <= e["ms"] <= D["session"]["end_ms"] + 3600000]
    if not pts and st.get("last_pass_ms") and D["session"]["start_ms"] - 3600000 <= st["last_pass_ms"]:
        pts = [{"ms": st["last_pass_ms"], "x5": D["5x"]["mtm"], "x40": D["40x"]["mtm"], "from_state": True}]
    D["equity"] = pts
    D["trades_lines"] = len(rows) + 1 if rows else 0
    D["replay"] = replay_payload(D, st, rows, pnl_by_pos, tnow, candles_fn is not None)
    return D

def replay_payload(D, st, rows, pnl_by_pos, tnow, offline):
    """Logged session for the REPLAY NIGHT time-lapse: 5x positions with fills this session + real 1m candles per traded coin."""
    s0, s1 = D["session"]["start_ms"], D["session"]["end_ms"]
    sess_fills = [f for f in D["fills"] if f.get("ms") and s0 - 3600000 <= f["ms"] <= s1 + 3600000]
    out = {"fills": len(sess_fills), "positions": [], "candles": {}, "start_ms": s0, "end_ms": min(s1, tnow)}
    if not sess_fills: return out
    lookup = {p["id"]: p for p in st.get("positions", []) + st.get("closed", [])}
    for pid in dict.fromkeys(f["id"] for f in sess_fills if f["acct"] == "5x"):
        p = lookup.get(pid, {}); ent = next((f for f in sess_fills if f["id"] == pid and f["tag"] == "SHORT"), None)
        ex = next((f for f in sess_fills if f["id"] == pid and f["tag"] in ("COVER", "STOP", "LIQ")), None)
        if not ent: continue
        out["positions"].append({"id": pid, "coin": ent["coin"], "lev": p.get("lev"), "entry_ms": ent["ms"], "entry": p.get("entry_px", ent["px"]),
                                 "exit_ms": ex["ms"] if ex else None, "exit_px": ex["px"] if ex else None,
                                 "exit": {"COVER": "FILL_TP2", "STOP": "FILL_STOP", "LIQ": "LIQUIDATED"}.get(ex["tag"]) if ex else None,
                                 "sl": p.get("stop"), "tp1": p.get("tp1"), "tp2": p.get("tp2"), "margin": p.get("margin"),
                                 "size": p.get("size"), "pnl": pnl_by_pos.get(pid) if ex else None})
    if offline: return out
    for coin in dict.fromkeys(f["coin"] for f in sess_fills):
        try:
            raw = K.candles(coin, "1m", max(s0 - 90 * 60000, min(f["ms"] for f in sess_fills) - 90 * 60000), min(s1, tnow))
            out["candles"][coin] = [[int(c["t"]), float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]), float(c["v"])] for c in raw]
        except Exception: pass
    return out

def parse_macro(txt):
    m = re.search(r"NQ ([+-]?[\d.]+)%.*?VIX ([\d.]+)", txt or "")
    return f"Nasdaq {float(m.group(1)):+.1f}% · VIX {float(m.group(2)):.1f}" if m else None

def kfmt(s):
    v = float(str(s).replace(",", ""))
    return f"${v/1e6:.1f}M" if v >= 1e6 else f"${v/1e3:.0f}k" if v >= 1e3 else f"${v:.0f}"

def roles_from(st, lp, rows, coin):
    R = lp.get("roles", {}) or {}
    skipped_raw = lp.get("skipped", []) or []
    sk = set()
    for s in skipped_raw:
        name = s.split(":")[0]
        if name.startswith("Executor"): sk.add("Executor")
        elif name.startswith("Stop Guard"): sk |= {"Stop Guard", "TP Manager"}
        elif name.startswith("Funding"): sk.add("Funding Watch")
        elif name == "Signal": sk |= {"Liq Mapper", "Squeeze Gate"}
        elif name.startswith("News Filter partial"): pass
        else: sk.add(name)
    sigs = [s for s in (lp.get("signals") or []) if isinstance(s, dict)]
    trig = [s for s in sigs if s.get("notes")]
    ctx = (lp.get("coin_ctx") or {})
    out = {}
    def put(k, reading, state, detail=""): out[k] = {"reading": reading, "state": state, "detail": detail}

    m = R.get("Macro Scout v2", R.get("Macro Scout"))
    if isinstance(m, list) and m[1] != "skipped":
        put("Macro Scout", parse_macro(m[1]) or m[1][:40], "online", f"score {m[0]:+d} · {m[1]}")
    else: put("Macro Scout", "no data", "skipped" if "Macro Scout" in sk else "idle")

    e = R.get("ETF Flows")
    if isinstance(e, list) and e[1] != "skipped":
        mm = re.search(r"(\d{4}-\d{2}-(\d{2})): ([+-]?[\d.]+)M", e[1])
        rd = (f"{'-' if float(mm.group(3)) < 0 else '+'}${abs(float(mm.group(3))):.1f}M · {datetime.strptime(mm.group(1), '%Y-%m-%d').strftime('%b %d')}"
              if mm else e[1][:40])
        put("ETF Flows", rd, "online", f"score {e[0]:+d} · {e[1]}")
    else: put("ETF Flows", "no data", "skipped" if "ETF Flows" in sk else "idle")

    n = R.get("News Filter v2", R.get("News Filter"))
    if n and "News Filter" not in sk:
        nb = [s for s in trig if any(x.startswith("news") for x in s["notes"])]
        put("News Filter", n.replace(" in last 3h", " · last 3h"), "online", "; ".join(x for s in nb for x in s["notes"] if x.startswith("news")))
    else: put("News Filter", "no data", "skipped" if "News Filter" in sk else "idle")

    c = ctx.get(coin) or (ctx.get("BTC") and ctx["BTC"])
    cc = coin if ctx.get(coin) else "BTC"
    if c:
        oi = f"OI {c['oi_ch']*100:+.1f}%" if c.get("oi_ch") is not None else "OI chg n/a"
        put("Funding Watch", f"{cc} {c['funding_h']*100:+.4f}%/h · {oi}", "online",
            f"funding per hour; premium {c['premium']*100:+.3f}%; OI change vs previous pass")
    else: put("Funding Watch", "no data", "skipped" if "Funding Watch" in sk else "idle")

    def from_notes(prefix):
        for s in reversed(trig):
            for x in s["notes"]:
                if x.startswith(prefix): return s["coin"], x
        return None, None
    co, x = from_notes("liq")
    if x:
        mm = re.search(r"at 24h low ([\d.]+) \(([\d.]+)% below", x) or re.search(r"24h low ([\d.]+) is ([\d.-]+)% below", x)
        put("Liq Mapper", f"{co} 24h low {float(mm.group(1)):.6g} · -{mm.group(2)}%" if mm else x[:40], "online", x)
    else: put("Liq Mapper", "idle · no trigger", "skipped" if "Liq Mapper" in sk else "idle", "runs only on a short trigger")
    co, x = from_notes("whale")
    if x:
        mm = re.search(r"big sells \$([\d,]+) vs buys \$([\d,]+)", x)
        put("Whale Watch", f"{co} sold {kfmt(mm.group(1))} · bought {kfmt(mm.group(2))}" if mm else x[:40], "online", x)
    else: put("Whale Watch", "idle · no trigger", "skipped" if "Whale Watch" in sk else "idle", "runs only on a short trigger")

    sq = None
    for s in reversed(trig):
        b = [y for y in s.get("blocks", []) if y.startswith("Squeeze Gate")]
        sq = (s["coin"], ("BLOCK " + b[0].split(": ", 1)[1][:30]) if b else "PASS", s); break
    if sq: put("Squeeze Gate", f"{sq[0]} {sq[1]} · RSI {sq[2].get('rsi')}", "online", "; ".join(sq[2].get("blocks", [])))
    else:
        rs = [f"{s['coin']} {s['rsi']:.0f}" for s in sigs if s.get("rsi") is not None]
        put("Squeeze Gate", ("idle · RSI " + " ".join(rs[:2])) if rs else "idle · no trigger",
            "skipped" if "Squeeze Gate" in sk else "idle", "gate runs only on a short trigger; RSI shown is from this pass")

    pos5 = [p for p in st.get("positions", []) if p.get("acct") == "5x"]
    ords = st.get("orders", [])
    passed = [s for s in sigs if s.get("result") == "PASSED"]
    if lp.get("risk_limits"):
        budget = lp["risk_limits"].get("5x")
        put("Leverage Sizer", f"{budget:.1%} risk · {lp['max_open']} slots", "online" if passed else "idle",
            "Planned stop loss per new 5x trade including estimated costs. Gaps can exceed it.")
    elif passed:
        put("Leverage Sizer", f"{CFG['margin_frac']:.0%} · {CFG['accounts']['5x']}x ({passed[-1]['coin']})", "online", "; ".join(passed[-1].get("orders", [])))
    else: put("Leverage Sizer", f"idle · {CFG['margin_frac']:.0%} · {CFG['accounts']['5x']}x / 40x", "idle", "configured sizing; no passed signal this pass")
    evs = lp.get("events") or []
    if "Executor" in sk: put("Executor", "book fetch failed", "skipped", "; ".join(skipped_raw))
    elif ords or any("FILLED" in x for x in evs):
        put("Executor", f"{len(ords)} resting · post-only", "online", "; ".join(evs))
    else: put("Executor", "idle · no orders", "idle", "post-only, rests at fetched best ask")
    if pos5:
        p = pos5[-1]
        put("TP Manager", f"TP1 {fmt_px(p['tp1'])}{' ✓' if p.get('tp1_done') else ''} · TP2 {fmt_px(p['tp2'])}", "online" if "TP Manager" not in sk else "skipped")
        put("Stop Guard", f"SL {fmt_px(p['stop'])} · trail on", "online" if "Stop Guard" not in sk else "skipped")
    else:
        put("TP Manager", "idle · no position", "idle"); put("Stop Guard", "idle · no position", "idle")
    n_lines = (len(rows) + 1) if rows else 0
    put("Scribe", f"line #{n_lines} · pass {(lp.get('pass_time_cst') or '')[11:16] or 'n/a'}", "online" if lp else "idle")

    # who acted last: most recent meaningful event in the log
    last = None
    for r in reversed(rows):
        if r["event"] in FILL_EVENTS + ("ORDER_PLACED", "SIGNAL_GATED", "ORDER_EXPIRED"): last = r; break
    act = "Scribe"
    if last:
        ev = last["event"]
        if ev in ("FILL_ENTRY", "ORDER_PLACED", "ORDER_EXPIRED"): act = "Executor"
        elif ev in ("FILL_TP1", "FILL_TP2", "FILL_TIMEOUT"): act = "TP Manager"
        elif ev in ("FILL_STOP", "LIQUIDATED"): act = "Stop Guard"
        elif ev == "SIGNAL_GATED":
            rs = last["reason"]
            act = next((k for k in ("Squeeze Gate", "News Filter", "Macro Scout", "Leverage Sizer") if rs.startswith(k)), "Squeeze Gate")
        lt = row_ms(last); lpms = st.get("last_pass_ms") or 0
        if lt and lt < lpms - 35 * 60000: act = "Scribe"   # stale: nothing happened in the latest pass
    for k in out: out[k]["active"] = (k == act)
    online = sum(1 for v in out.values() if v["state"] == "online")
    return out, online

# ------------------------------------------------------------------ html
def render(D, out_path):
    tpl = open(TEMPLATE).read()
    blob = json.dumps(D, default=str).replace("</", "<\\/")
    html = tpl.replace("/*__DATA__*/null", blob)
    tmp = out_path + ".tmp"; open(tmp, "w").write(html); os.replace(tmp, out_path)

def screenshot(html_path, png_path, w=1080, h=1440):
    chrome = next((c for c in ("google-chrome", "chromium", "chromium-browser") if subprocess.run(["which", c], capture_output=True).returncode == 0), None)
    if not chrome: raise RuntimeError("no headless chrome found")
    subprocess.run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", f"--window-size={w},{h}",
                    "--force-device-scale-factor=1", "--virtual-time-budget=4000", f"--screenshot={png_path}", "file://" + html_path + "?static=1"],
                   check=True, capture_output=True, timeout=60)

# ------------------------------------------------------------------ synthetic preview (never written to real files)
def sample_data(D):
    S = copy.deepcopy(D); S["sample"] = True
    c = S["candles"]
    if len(c) < 40: raise RuntimeError("need real candles to anchor the synthetic preview")
    coin = S["coin"]
    i0 = max(range(len(c) - 45, len(c) - 15), key=lambda i: c[i][2])
    i1 = min(range(i0 + 3, len(c) - 2), key=lambda i: c[i][3])
    entry = c[i0][4]; slp = 0.0025      # synthetic, tighter than the real 0.6% floor so overlays are easy to inspect
    sl, tp1, tp2 = entry * (1 + slp), entry * (1 - slp), entry * (1 - 2 * slp)
    exitp = c[i1][4]
    margin = 30.0; size = margin * 5 / entry; pnl = (entry - exitp) * size
    S["position"] = {"state": "closed", "id": "SAMPLE", "coin": coin, "lev": 5, "entry": entry, "entry_ms": c[i0][0],
                     "exit_ms": c[i1][0], "exit_px": exitp, "exit": "FILL_TP2", "sl": sl, "tp1": tp1, "tp2": tp2,
                     "pnl": pnl, "roe": pnl / margin}
    S["center"] = f"covered {coin} (SAMPLE)"
    S["5x"].update({"equity": 187.42, "mtm": 187.42, "mult": 187.42 / 150, "trades": 6, "wins": 4, "losses": 2})
    S["40x"].update({"equity": 96.10, "mtm": 96.10, "mult": 96.10 / 150})
    t = S["session"]["start_ms"]
    S["equity"] = [{"ms": t + k * 1800000, "x5": 150 + k * 2.4 + (3 if k % 3 == 0 else -1.5), "x40": 150 + k * 6 * (1 if k % 4 else -2.2)} for k in range(0, 14)]
    S["equity"][-1].update({"x5": 187.42, "x40": 96.10})
    hm = lambda ms: cst(ms).strftime("%H:%M")
    S["fills"] = [
        {"ms": c[i1][0], "time": hm(c[i1][0]), "tag": "COVER", "coin": coin, "acct": "5x", "pnl": round(pnl, 2)},
        {"ms": c[i0][0], "time": hm(c[i0][0]), "tag": "SHORT", "coin": coin, "acct": "5x", "right": "20% · 5x"},
        {"ms": c[i0][0] - 900000, "time": hm(c[i0][0] - 900000), "tag": "STOP", "coin": "ETH", "acct": "5x", "pnl": -4.12},
        {"ms": c[i0][0] - 1800000, "time": hm(c[i0][0] - 1800000), "tag": "SHORT", "coin": "ETH", "acct": "5x", "right": "20% · 5x"},
        {"ms": c[i0][0] - 2400000, "time": hm(c[i0][0] - 2400000), "tag": "COVER", "coin": "SOL", "acct": "5x", "pnl": 6.31}][::-1]
    S["gated"] = [{"ms": c[i0][0] - 1200000, "time": cst(c[i0][0] - 1200000).strftime("%m-%d %H:%M"), "coin": "XRP", "acct": "both",
                   "reason": "Squeeze Gate: 15m RSI 22.4 oversold (SAMPLE)"}]
    S["n_fills_5x"], S["n_blocked"] = 5, 1
    ex = {"Macro Scout": "Nasdaq -1.2% · VIX 24.0", "ETF Flows": "-$212.0M · Nov 20", "News Filter": "3 headlines · last 3h",
          "Funding Watch": f"{coin} fund +0.0021% · OI +1.10%", "Liq Mapper": f"{coin} 24h low · 1.4% below",
          "Whale Watch": f"{coin} sold $412k · bought $90k", "Squeeze Gate": f"{coin} PASS · RSI 38.2",
          "Leverage Sizer": "20% · 5x", "Executor": "filled · post-only", "TP Manager": "TP1 ✓ · TP2 hit",
          "Stop Guard": "SL → breakeven · trail on", "Scribe": "line #42"}
    for k, v in S["roles"].items(): v.update({"reading": ex[k] + "", "state": "online", "active": k == "TP Manager"})
    S["online"] = 12
    # synthetic replay payload (for checking the REPLAY animation; anchored on real candles)
    S["replay"] = {"fills": len(S["fills"]), "start_ms": S["fills"][0]["ms"] - 20 * 60000, "end_ms": c[-1][0] + 60000,
                   "candles": {coin: c, "ETH": c, "SOL": c}, "positions": [dict(S["position"], size=size, margin=margin)]}
    S["equity"] = [{"ms": c[0][0] + k * (c[-1][0] - c[0][0]) // 12, "x5": 150 + k * 3.1 - (4 if k == 5 else 0), "x40": 150 + k * 5 * (1 if k % 4 else -2)} for k in range(13)]
    S["equity"][-1].update({"x5": 187.42, "x40": 96.10})
    S2 = copy.deepcopy(S)
    S2["position"] = {"state": "open", "id": "SAMPLE2", "coin": coin, "lev": 5, "entry": entry, "entry_ms": c[i0][0],
                      "sl": sl, "tp1": tp1, "tp2": tp2, "pnl": (entry - c[-1][4]) * size, "roe": (entry - c[-1][4]) * size / margin,
                      "shadow": {"lev": 40, "pnl": (entry - c[-1][4]) * size * 8, "roe": (entry - c[-1][4]) * size * 8 / margin}}
    S2["center"] = f"short {coin} 5x (SAMPLE)"
    for k, v in S2["roles"].items(): v["active"] = k == "Executor"
    S2["roles"]["TP Manager"]["reading"] = f"TP1 {fmt_px(tp1)} · TP2 {fmt_px(tp2)}"
    S2["roles"]["Stop Guard"]["reading"] = f"SL {fmt_px(sl)} · trail on"
    S2["fills"] = [f for f in S2["fills"] if not (f["tag"] == "COVER" and f["coin"] == coin)]; S2["n_fills_5x"] = len(S2["fills"])
    return S, S2

def main():
    st, lp, rows, eq = collect()
    D = build_data(st, lp, rows, eq)
    os.makedirs(UI, exist_ok=True)
    if "--sample" in sys.argv:
        S, S2 = sample_data(D)
        for data, name in ((S, "preview-sample.png"), (S2, "preview-sample-open.png")):
            tmp = f"/tmp/paperdesk-{name}.html"; render(data, tmp)
            screenshot(tmp, os.path.join(UI, name)); print("wrote", os.path.join(UI, name))
        return
    write_dashboard(D)
    if "--png" in sys.argv:
        screenshot(OUT, os.path.join(UI, "dashboard.png")); print("wrote", os.path.join(UI, "dashboard.png"))

def write_dashboard(D):
    """Keep both standalone pages in sync with their adjacent JSON snapshots."""
    blob = json.dumps(D, default=str)
    for d in (UI, os.path.join(DIR, "site")):
        if os.path.isdir(d):
            render(D, os.path.join(d, "index.html"))
            tmp = os.path.join(d, "data.json.tmp"); open(tmp, "w").write(blob); os.replace(tmp, os.path.join(d, "data.json"))

if __name__ == "__main__": main()
