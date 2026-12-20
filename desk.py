#!/usr/bin/env python3
"""Paper Desk: one pass of a PAPER-TRADING ONLY short-bias crypto perps desk on live public Hyperliquid data.
No orders, no keys, no wallets, no money. Usage:
  python3 desk.py            # run one pass (idempotent, lock-protected)
  python3 desk.py --summary  # print last overnight session from trades.csv
  python3 desk.py --daily    # rebuild daily.md only
"""
import csv, fcntl, json, os, sys, time, traceback
from datetime import datetime, timezone
import desk_core as K
from desk_core import CFG, CST

DIR = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(DIR, "state.json")
TRADES = os.path.join(DIR, "trades.csv")
DAILY = os.path.join(DIR, "daily.md")
LASTRUN = os.path.join(DIR, "last_pass.json")
COLS = ["ts_cst", "session", "account", "event", "pos_id", "coin", "side", "price", "size", "notional", "fee",
        "slippage_bps", "funding", "pnl", "equity", "price_source", "reason"]

def now_ms(): return int(time.time() * 1000)
def cst(ms): return datetime.fromtimestamp(ms / 1000, CST)

def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {"created": cst(now_ms()).isoformat(), "next_id": 1,
            "accounts": {a: {"equity": CFG["start_balance"], "peak": CFG["start_balance"], "blown": False,
                             "session_start": {}} for a in CFG["accounts"]},
            "orders": [], "positions": [], "closed": [], "last_eval": {}, "last_oi": {}, "last_px": {},
            "cooldown": {}, "etf_cache": None, "macro_cache": None, "passes": 0}

def save_state(s):
    tmp = STATE + ".tmp"; json.dump(s, open(tmp, "w"), indent=1); os.replace(tmp, STATE)

def log(row):
    new = not os.path.exists(TRADES)
    with open(TRADES, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        if new: w.writeheader()
        r = {k: "" for k in COLS}; r.update(row)
        for k in ("price", "size", "notional", "fee", "funding", "pnl", "equity"):
            if isinstance(r[k], float): r[k] = f"{r[k]:.6g}" if k in ("price", "size") else f"{r[k]:.4f}"
        w.writerow(r)

def ev_row(p, e, s, src):
    a = s["accounts"][p["acct"]]
    t = e.get("ts", now_ms())
    return {"ts_cst": cst(t).strftime("%Y-%m-%d %H:%M"), "session": K.session_date(cst(t)), "account": p["acct"],
            "event": e["event"], "pos_id": p["id"], "coin": p["coin"], "side": "buy" if e["event"] != "FILL_ENTRY" else "sell",
            "price": e["price"], "size": e["size"], "notional": e["price"] * e["size"], "fee": e["fee"],
            "slippage_bps": f"{e['slip']*1e4:.1f}", "funding": e.get("funding", ""), "pnl": e["pnl"], "equity": a["equity"],
            "price_source": src, "reason": e.get("why", "")}

def book_pnl(s, p, e):
    a = s["accounts"][p["acct"]]
    a["equity"] += e["pnl"]; p["realized"] = p.get("realized", 0) + (e["pnl"] if e["event"] != "FILL_ENTRY" else 0)
    a["peak"] = max(a["peak"], a["equity"])
    if a["equity"] < CFG["blown_equity"]: a["blown"] = True

def close_out(s, p, reason_evt):
    """Book accrued funding as its own row and move position to closed."""
    a = s["accounts"][p["acct"]]
    xt = p.get("exit_ms", now_ms())
    if abs(p.get("funding", 0)) > 0:
        a["equity"] += p["funding"]
        log({"ts_cst": cst(xt).strftime("%Y-%m-%d %H:%M"), "session": K.session_date(cst(xt)), "account": p["acct"],
             "event": "FUNDING", "pos_id": p["id"], "coin": p["coin"], "funding": p["funding"], "pnl": p["funding"],
             "equity": a["equity"], "price_source": "HL fundingHistory", "reason": "net funding while open (short receives +)"})
    if reason_evt in ("FILL_STOP", "LIQUIDATED"):
        s["cooldown"][f"{p['acct']}:{p['coin']}"] = now_ms() + CFG["cooldown_min"] * 60000
    s["closed"].append({k: p[k] for k in ("id", "acct", "coin", "entry_px", "entry_ms", "size", "lev", "margin", "stop", "tp1", "tp2",
                                          "liq_px", "exit_ms", "realized", "funding") if k in p} | {"exit": reason_evt})
    s["closed"] = s["closed"][-200:]

def run_pass():
    t0 = time.time(); now = now_ms(); ncst = cst(now)
    s = load_state(); s["passes"] += 1
    report = {"pass_time_cst": ncst.strftime("%Y-%m-%d %H:%M:%S CST"), "roles": {}, "signals": [], "events": [], "skipped": []}
    def skip(role, why):
        report["skipped"].append(f"{role}: {why}")
        log({"ts_cst": ncst.strftime("%Y-%m-%d %H:%M"), "session": K.session_date(ncst), "account": "both", "event": "ROLE_SKIPPED",
             "reason": f"{role}: {why}"})

    # --- market data (1 call). If it fails, still manage open positions/orders on 1m candles; skip signals + MTM.
    try: info = K.meta_ctx()
    except Exception as e:
        info = None
        if not s["orders"] and not s["positions"]: raise      # nothing else this pass can do -> PASS_ERROR, no state change
        skip("Market data", f"metaAndAssetCtxs failed ({type(e).__name__}: {e}); signals and MTM skipped, positions still managed")
    books = {}
    def get_book(c):  # lazy: only fetched for coins with positions/orders or a live trigger (keeps passes cheap)
        if c not in books:
            try: books[c] = K.hl({"type": "l2Book", "coin": c})
            except Exception as e: books[c] = None; skip("Executor book", f"{c} l2Book failed {type(e).__name__}")
        return books[c]

    # --- manage pending orders + open positions on real 1m candles since last check
    coins_active = {o["coin"] for o in s["orders"]} | {p["coin"] for p in s["positions"]}
    for coin in coins_active:
        start = min([o["placed_ms"] for o in s["orders"] if o["coin"] == coin] +
                    [p.get("checked_ms", p["entry_ms"]) for p in s["positions"] if p["coin"] == coin])
        try: c1 = K.candles(coin, "1m", start - 60000, now)
        except Exception as e: skip("Stop Guard/TP Manager", f"{coin} 1m candles failed ({e}); positions unmanaged this pass"); continue
        c1 = [c for c in c1 if int(c["T"]) < now]  # closed candles only
        bk = get_book(coin)
        def stop_slip(p):
            if not bk: return CFG["min_taker_slip"] * 3
            asks = bk["levels"][1]; ref = float(asks[0]["px"])
            return max(CFG["min_taker_slip"], K.book_walk_slip(asks, p["size_open"], ref))
        # pending entries
        for o in [o for o in s["orders"] if o["coin"] == coin]:
            filled = False
            for c in c1:
                if int(c["t"]) < o["placed_ms"] - o["placed_ms"] % 60000 + 60000: continue
                if int(c["t"]) > o["expires_ms"]: break
                if float(c["h"]) > o["order_px"]:
                    e = K.fill_entry(o, int(c["t"]) + 60000); e["ts"] = int(c["t"]); e["why"] = f"1m high {c['h']} traded through resting ask {o['order_px']}"
                    book_pnl(s, o, e); log(ev_row(o, e, s, "post-only resting at fetched best ask; fill confirmed by 1m trade high"))
                    report["events"].append(f"{o['acct']} {coin} short FILLED @ {e['price']:.6g}")
                    o["checked_ms"] = int(c["t"]) + 60000
                    s["positions"].append(o); filled = True; break
            s["orders"].remove(o)
            if not filled:
                if now >= o["expires_ms"]:
                    log({"ts_cst": ncst.strftime("%Y-%m-%d %H:%M"), "session": K.session_date(ncst), "account": o["acct"], "event": "ORDER_EXPIRED",
                         "pos_id": o["id"], "coin": coin, "side": "sell", "price": o["order_px"], "size": o["size"],
                         "price_source": "1m candles", "reason": "post-only ask never traded through within TTL; no fill"})
                    report["events"].append(f"{o['acct']} {coin} order expired unfilled")
                else:
                    s["orders"].append(o)
        # open positions
        for p in [p for p in s["positions"] if p["coin"] == coin]:
            try: fr = K.hl_funding(coin, p["funding_until"] - 1, now)
            except Exception as e: fr = []; skip("Funding accrual", f"{coin}: {type(e).__name__}")
            for c in c1:
                if int(c["t"]) < p.get("checked_ms", p["entry_ms"]): continue
                K.apply_funding(p, fr, int(c["t"]))          # hourly funding on the size open before this minute
                evs = K.manage_candle(p, c, stop_slip(p))
                for e in evs:
                    book_pnl(s, p, e); p["exit_evt"] = e["event"]; p["exit_ms"] = e["ts"] + 60000
                    src = "1m candle trigger; stop slippage from live book walk" if e["event"] == "FILL_STOP" else "resting limit; 1m candle traded through"
                    if e["event"] == "LIQUIDATED": src = "1m candle high vs HL isolated liq price"
                    log(ev_row(p, e, s, src)); report["events"].append(f"{p['acct']} {coin} {e['event']} @ {e['price']:.6g} pnl {e['pnl']:+.2f}")
                p["checked_ms"] = int(c["t"]) + 60000
                if p["status"] == "closed": break
            if p["status"] == "open":
                K.apply_funding(p, fr, now)
            # max-hold timeout: market buy at the live book now
            if p["status"] == "open" and now - p["entry_ms"] >= CFG["max_hold_h"] * 3600000 and bk:
                asks = bk["levels"][1]; ref = float(asks[0]["px"])
                slip = max(CFG["min_taker_slip"], K.book_walk_slip(asks, p["size_open"], ref))
                fill = ref * (1 + slip); fee = fill * p["size_open"] * CFG["fee_taker"]
                e = {"event": "FILL_TIMEOUT", "price": fill, "size": p["size_open"], "fee": fee, "slip": slip,
                     "pnl": (p["entry_px"] - fill) * p["size_open"] - fee, "why": f"max hold {CFG['max_hold_h']}h"}
                book_pnl(s, p, e); log(ev_row(p, e, s, "live l2Book best ask + book walk"))
                p["status"] = "closed"; p["size_open"] = 0; p["exit_evt"] = "FILL_TIMEOUT"; p["exit_ms"] = now
                report["events"].append(f"{p['acct']} {coin} timeout cover @ {fill:.6g}")
            if p["status"] == "closed":
                close_out(s, p, p.get("exit_evt", "closed"))
                s["positions"].remove(p)

    # --- scouts (market-wide)
    macro = (0, "skipped")
    try:
        mc = s.get("macro_cache")
        if not mc or now - mc["ms"] > 3 * 3600000:
            mc = {"ms": now, "nq": K.yahoo_daily("^IXIC"), "vix": K.yahoo_daily("^VIX"), "dxy": K.yahoo_daily("DX-Y.NYB")}
            s["macro_cache"] = mc
        macro = K.macro_from_series(mc["nq"], mc["vix"], mc["dxy"])
    except Exception as e: skip("Macro Scout", f"Yahoo Finance unavailable ({type(e).__name__}); score 0")
    report["roles"]["Macro Scout"] = macro
    etf = (0, "skipped")
    try:
        ec = s.get("etf_cache")
        if not ec or now - ec["ms"] > 3 * 3600000:
            ec = {"ms": now, "flows": K.farside_btc_flows()[-10:]}; s["etf_cache"] = ec
        etf = K.etf_score(ec["flows"])
    except Exception as e: skip("ETF Flows", f"farside.co.uk unavailable ({type(e).__name__}); score 0")
    report["roles"]["ETF Flows"] = etf
    news_items, nerr = K.fetch_news()
    if nerr and not news_items: skip("News Filter", "all feeds failed: " + "; ".join(nerr))
    elif nerr: report["skipped"].append("News Filter partial: " + "; ".join(nerr))
    report["roles"]["News Filter"] = f"{len(news_items)} headlines in last 3h"

    # --- per-coin signal pipeline
    for coin in (CFG["whitelist"] if info else []):
        ci = info[coin]; px_mark = float(ci["markPx"])
        oi = float(ci["openInterest"]); prev_oi = s["last_oi"].get(coin); prev_px = s["last_px"].get(coin)
        oi_ch = (oi / prev_oi - 1) if prev_oi else None; px_ch = (px_mark / prev_px - 1) if prev_px else None
        s["last_oi"][coin] = oi; s["last_px"][coin] = px_mark
        ctx = {"mark": px_mark, "funding_h": float(ci["funding"]), "premium": float(ci["premium"] or 0),
               "oi": oi, "oi_ch": oi_ch, "px_ch": px_ch}
        report.setdefault("coin_ctx", {})[coin] = ctx
        try:
            c15 = K.candles(coin, "15m", now - 26 * 3600000, now)
            c15 = [c for c in c15 if int(c["T"]) < now]
        except Exception as e: skip("Signal", f"{coin} 15m candles failed ({type(e).__name__})"); continue
        if not c15: skip("Signal", f"{coin} 15m candles empty"); continue
        # Always record RSI + Squeeze Gate on this pass (even on an idempotent no-op) so the x402 snapshot has them.
        try:
            lv_gate = K.trigger_and_levels(c15)
            ctx["rsi"] = round(lv_gate["rsi"], 1)
        except Exception:
            lv_gate = None
        ctx["squeeze"] = K.squeeze_gate(float(ci["funding"]), float(ci["premium"] or 0), oi_ch, px_ch, None if not lv_gate else lv_gate["rsi"])
        last_t = int(c15[-1]["t"])
        if s["last_eval"].get(coin) == last_t:
            report["signals"].append(f"{coin}: 15m candle already evaluated (idempotent no-op)"); continue
        s["last_eval"][coin] = last_t
        lv = K.trigger_and_levels(c15)
        sig = {"coin": coin, "close": lv["close"], "trigger": lv["trigger"], "mom1h": round(lv["mom1h"], 5),
               "rsi": round(lv["rsi"], 1), "stop_pct": round(lv["stop_pct"], 4)}
        if not lv["trigger"]:
            sig["result"] = f"no short trigger (close {lv['close']:.6g}, ema20 {lv['ema20']:.6g}, ema50 {lv['ema50']:.6g}, 1h mom {lv['mom1h']:+.2%})"
            report["signals"].append(sig); continue
        score, blocks, notes = 0, [], []
        score += macro[0]; notes.append(f"macro {macro[0]:+d}")
        if macro[0] < 0: blocks.append("Macro Scout: risk-on tape")
        score += etf[0]; notes.append(f"etf {etf[0]:+d}")
        # Whale Watch: big taker prints + book imbalance (public proxy; no wallet labels)
        try:
            rt = K.hl({"type": "recentTrades", "coin": coin})
            thr = CFG["whale_min_notional"][coin]
            big_sell = sum(float(x["px"]) * float(x["sz"]) for x in rt if x["side"] == "A" and float(x["px"]) * float(x["sz"]) >= thr)
            big_buy = sum(float(x["px"]) * float(x["sz"]) for x in rt if x["side"] == "B" and float(x["px"]) * float(x["sz"]) >= thr)
            bk = get_book(coin); imb = 0
            if bk:
                mid = float(ci["midPx"]); bids = sum(float(l["sz"]) for l in bk["levels"][0] if float(l["px"]) >= mid * 0.995)
                asks = sum(float(l["sz"]) for l in bk["levels"][1] if float(l["px"]) <= mid * 1.005)
                imb = (asks - bids) / (asks + bids) if asks + bids else 0
            w = 1 if (big_sell > big_buy and big_sell > 0) or imb > 0.25 else (-1 if big_buy > 2 * max(big_sell, 1) else 0)
            score += max(w, 0); notes.append(f"whale {w:+d} (big sells ${big_sell:,.0f} vs buys ${big_buy:,.0f}, ask-bid depth imb {imb:+.2f})")
        except Exception as e: skip("Whale Watch", f"{coin} recentTrades failed ({type(e).__name__})")
        lq, tp2_level, lqd = K.liq_map(lv["close"], lv); score += lq; notes.append(f"liq {lq:+d} ({lqd})")
        fs, fblock, fd = K.funding_check(float(ci["funding"]), oi_ch, px_ch, float(ci["premium"])); score += fs
        notes.append(f"funding {fs:+d} ({fd})")
        if fblock: blocks.append("Squeeze Gate: " + fblock)
        if lv["rsi"] <= CFG["squeeze_rsi_block"]: blocks.append(f"Squeeze Gate: 15m RSI {lv['rsi']:.1f} oversold")
        nb, ns, nd = K.news_check(coin, news_items); score += ns; notes.append(f"news {ns:+d} ({nd})")
        if nb: blocks.append("News Filter: " + nd)
        if not K.in_session(ncst): blocks.append(f"Session: outside 18:00-05:00 CST entry window")
        if score < CFG["min_score"]: blocks.append(f"Score {score} < {CFG['min_score']}")
        sig.update({"score": score, "notes": notes, "blocks": blocks})
        if blocks:
            sig["result"] = "GATED"
            log({"ts_cst": ncst.strftime("%Y-%m-%d %H:%M"), "session": K.session_date(ncst), "account": "both", "event": "SIGNAL_GATED",
                 "coin": coin, "side": "sell", "price": lv["close"], "price_source": "15m close", "reason": " | ".join(blocks) + " || " + "; ".join(notes)})
            report["signals"].append(sig); continue
        # Leverage Sizer + Executor per account
        bk = get_book(coin)
        if not bk: skip("Executor", f"{coin} no live book; no order"); continue
        best_ask = float(bk["levels"][1][0]["px"])
        sig["result"] = "PASSED"; sig["orders"] = []
        for acct, lev_req in CFG["accounts"].items():
            a = s["accounts"][acct]
            why = None
            if a["blown"]: why = "account blown"
            elif any(p["coin"] == coin and p["acct"] == acct for p in s["positions"] + s["orders"]): why = "already in coin"
            elif len([1 for p in s["positions"] + s["orders"] if p["acct"] == acct]) >= CFG["max_open"]: why = "max open"
            elif s["cooldown"].get(f"{acct}:{coin}", 0) > now: why = "cooldown after stop"
            sess = K.session_date(ncst); a["session_start"].setdefault(sess, a["equity"])
            if not why and a["equity"] <= a["session_start"][sess] * (1 - CFG["daily_loss_limit"]): why = "daily loss limit hit"
            locked = sum(p["margin"] for p in s["positions"] + s["orders"] if p["acct"] == acct)
            if not why and a["equity"] - locked < CFG["margin_frac"] * a["equity"]: why = "insufficient free margin"
            o = None if why else K.new_order(acct, lev_req, ci, coin, best_ask, lv, tp2_level, a["equity"], now, f"P{s['next_id']}-{acct}")
            if o is None:
                why = why or "below HL $10 minimum"
                log({"ts_cst": ncst.strftime("%Y-%m-%d %H:%M"), "session": sess, "account": acct, "event": "SIGNAL_GATED", "coin": coin,
                     "side": "sell", "price": best_ask, "price_source": "live l2Book", "reason": f"Leverage Sizer/risk: {why}"})
                sig["orders"].append(f"{acct}: gated ({why})"); continue
            s["orders"].append(o)
            log({"ts_cst": ncst.strftime("%Y-%m-%d %H:%M"), "session": sess, "account": acct, "event": "ORDER_PLACED", "pos_id": o["id"],
                 "coin": coin, "side": "sell", "price": best_ask, "size": o["size"], "notional": best_ask * o["size"],
                 "equity": a["equity"], "price_source": "live l2Book best ask (post-only, simulated)",
                 "reason": f"lev {o['lev']}x margin ${o['margin']:.2f} stop {o['stop_pct']:.2%}; score {score}: " + "; ".join(notes)})
            sig["orders"].append(f"{acct}: post-only sell {o['size']} {coin} @ {best_ask} ({o['lev']}x, margin ${o['margin']:.2f})")
        s["next_id"] += 1
        report["signals"].append(sig)

    # --- mark-to-market drawdown tracking
    for acct, a in s["accounts"].items():
        if not info and any(p["acct"] == acct for p in s["positions"]):
            continue                                            # no live marks this pass; keep last MTM rather than guess
        mtm = a["equity"]
        for p in s["positions"]:
            if p["acct"] == acct: mtm += (p["entry_px"] - float(info[p["coin"]]["markPx"])) * p["size_open"] + p.get("funding", 0)
        a["mtm"] = mtm; a["peak_mtm"] = max(a.get("peak_mtm", CFG["start_balance"]), mtm)
        a["max_dd_mtm"] = max(a.get("max_dd_mtm", 0), 1 - mtm / a["peak_mtm"])
    s["last_pass_ms"] = now
    save_state(s)
    write_daily(s)
    report["accounts"] = {k: {"equity": round(v["equity"], 2), "mtm": round(v["mtm"], 2), "blown": v["blown"]} for k, v in s["accounts"].items()}
    report["open_positions"] = [{k: p[k] for k in ("id", "coin", "entry_px", "size_open", "stop", "tp1", "tp2", "liq_px", "lev")} for p in s["positions"]]
    report["pending_orders"] = [{k: o[k] for k in ("id", "coin", "order_px", "size", "lev")} for o in s["orders"]]
    report["hl_api_calls"] = K.CALLS["n"]; report["elapsed_s"] = round(time.time() - t0, 2)
    report["hl_http"] = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in K.CALLS.items()}
    json.dump(report, open(LASTRUN, "w"), indent=1, default=str)
    try:  # equity history for the dashboard (append-only, reporting only)
        with open(os.path.join(DIR, "equity_log.jsonl"), "a") as f:
            f.write(json.dumps({"ms": now, "ts_cst": ncst.strftime("%Y-%m-%d %H:%M"),
                                **{a: {"equity": round(v["equity"], 4), "mtm": round(v["mtm"], 4)} for a, v in s["accounts"].items()}}) + "\n")
    except Exception as e: print(f"equity log failed: {e}", file=sys.stderr)
    return report

def refresh_snapshot():
    """Rebuild the x402 data snapshot. Failures are printed and ignored; never affects the trading pass."""
    try:
        import subprocess
        snap = os.path.join(DIR, "x402", "snapshot.py")
        if not os.path.exists(snap):
            return
        r = subprocess.run([sys.executable, snap], cwd=os.path.join(DIR, "x402"), timeout=30, capture_output=True, text=True)
        if r.returncode != 0: print(f"x402 snapshot failed (ignored): {(r.stderr or r.stdout).strip()[-400:]}", file=sys.stderr)
    except Exception as e: print(f"x402 snapshot failed (ignored): {e}", file=sys.stderr)

def refresh_ui():
    """Rebuild ui/index.html in a subprocess. Any UI failure is printed and ignored; it never affects the trading pass."""
    try:
        import subprocess
        env = dict(os.environ, HL_BUDGET_S="15")   # UI chart is cosmetic: small HL retry budget so it can't hog the IP
        r = subprocess.run([sys.executable, os.path.join(DIR, "ui_build.py")], cwd=DIR, timeout=90, capture_output=True, text=True, env=env)
        if r.returncode != 0: print(f"UI build failed (ignored): {r.stderr.strip()[-400:]}", file=sys.stderr)
    except Exception as e: print(f"UI build failed (ignored): {e}", file=sys.stderr)
    refresh_snapshot()
    publish_ui()
    publish_x402()

def publish_ui():
    """Copy ui/index.html into site/ and redeploy the public Vercel page. Failures are printed and ignored."""
    try:
        import subprocess, shutil
        site = os.path.join(DIR, "site"); os.makedirs(site, exist_ok=True)
        shutil.copy(os.path.join(DIR, "ui", "index.html"), os.path.join(site, "index.html"))
        if os.path.exists(os.path.join(DIR, "ui", "data.json")):
            shutil.copy(os.path.join(DIR, "ui", "data.json"), os.path.join(site, "data.json"))
        vc = shutil.which("vercel") or os.path.expanduser("~/.local/bin/vercel")
        r = subprocess.run([vc, "deploy", "--prod", "--yes"], cwd=site, timeout=120, capture_output=True, text=True)
        if r.returncode != 0: print(f"UI publish failed (ignored): {(r.stderr or r.stdout).strip()[-300:]}", file=sys.stderr)
    except Exception as e: print(f"UI publish failed (ignored): {e}", file=sys.stderr)

def publish_x402():
    """Refresh the x402 snapshot and redeploy paper-desk-x402. Failures are printed and ignored; never affects the trading pass."""
    try:
        import subprocess, shutil
        xdir = os.path.join(DIR, "x402")
        snap = os.path.join(xdir, "snapshot.py")
        if os.path.exists(snap):
            r = subprocess.run([sys.executable, snap], cwd=xdir, timeout=30, capture_output=True, text=True)
            if r.returncode != 0:
                print(f"x402 snapshot failed (ignored): {(r.stderr or r.stdout).strip()[-400:]}", file=sys.stderr)
            else:
                print((r.stdout or "").strip()[-200:])
        else:
            print("x402 snapshot.py missing (ignored)", file=sys.stderr)
            return
        vc = shutil.which("vercel") or os.path.expanduser("~/.local/bin/vercel")
        r = subprocess.run([vc, "deploy", "--prod", "--yes"], cwd=xdir, timeout=180, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"x402 publish failed (ignored): {(r.stderr or r.stdout).strip()[-400:]}", file=sys.stderr)
        else:
            out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
            print("x402 publish:", out[-400:])
    except Exception as e:
        print(f"x402 publish failed (ignored): {e}", file=sys.stderr)

# ---------------------------------------------------------------- reporting
def read_rows():
    if not os.path.exists(TRADES): return []
    return list(csv.DictReader(open(TRADES)))

def session_stats(rows, acct):
    pnl_by_pos, liq, gated = {}, 0, 0
    eq = []
    for r in rows:
        if r["account"] == "both" and r["event"] == "SIGNAL_GATED": gated += 1
        if r["account"] != acct: continue
        if r["event"] == "SIGNAL_GATED": gated += 1
        if r["event"] == "LIQUIDATED": liq += 1
        if r["pnl"] and r["pos_id"]:
            pnl_by_pos[r["pos_id"]] = pnl_by_pos.get(r["pos_id"], 0) + float(r["pnl"])
        if r["equity"] and r["event"] not in ("ORDER_PLACED",): eq.append(float(r["equity"]))
    closed = {pid for r in rows if r["account"] == acct and r["event"] in ("FILL_STOP", "FILL_TP2", "FILL_TIMEOUT", "LIQUIDATED") for pid in [r["pos_id"]]}
    res = [pnl_by_pos[p] for p in closed if p in pnl_by_pos]
    wins = sum(1 for x in res if x > 0)
    peak, mdd = (eq[0] if eq else 0), 0.0
    for e in eq:
        peak = max(peak, e); mdd = max(mdd, (peak - e) / peak if peak else 0)
    return {"trades": len(res), "wins": wins, "losses": len(res) - wins, "win_rate": (wins / len(res)) if res else None,
            "pnl": sum(res), "max_dd": mdd, "biggest_loss": min([x for x in res if x < 0], default=0.0), "liquidations": liq, "gated": gated}

def write_daily(s=None):
    s = s or load_state()
    rows = read_rows()
    sessions = sorted({r["session"] for r in rows if r["session"]})
    out = ["# Paper Desk daily log (PAPER TRADING ONLY, simulated on live public Hyperliquid data)", "",
           f"Updated {cst(now_ms()).strftime('%Y-%m-%d %H:%M')} CST. Sessions run overnight; a session is keyed by the date the night started (noon cutoff).", ""]
    out.append("| account | equity now | MTM equity | max DD (MTM, all-time) | blown |"); out.append("|---|---|---|---|---|")
    for a, v in s["accounts"].items():
        out.append(f"| {a} | ${v['equity']:.2f} | ${v.get('mtm', v['equity']):.2f} | {v.get('max_dd_mtm', 0):.1%} | {v['blown']} |")
    out.append("")
    for d in reversed(sessions):
        rs = [r for r in rows if r["session"] == d]
        out.append(f"## Session {d}"); out.append("")
        out.append("| account | closed trades | W/L | win rate | net P&L | max DD | biggest loss | liquidations | gated signals |")
        out.append("|---|---|---|---|---|---|---|---|---|")
        for a in CFG["accounts"]:
            st = session_stats(rs, a)
            wr = f"{st['win_rate']:.0%}" if st["win_rate"] is not None else "n/a"
            out.append(f"| {a} | {st['trades']} | {st['wins']}/{st['losses']} | {wr} | ${st['pnl']:+.2f} | {st['max_dd']:.1%} | ${st['biggest_loss']:.2f} | {st['liquidations']} | {st['gated']} |")
        skipped = sorted({r["reason"].split(":")[0] for r in rs if r["event"] == "ROLE_SKIPPED"})
        out.append(""); out.append("Roles skipped this session: " + (", ".join(skipped) if skipped else "none"))
        fills = [r for r in rs if r["event"].startswith("FILL") or r["event"] in ("LIQUIDATED", "ORDER_PLACED", "ORDER_EXPIRED")]
        if fills:
            out.append(""); out.append("| time CST | acct | event | pos | coin | price | size | fee | P&L |"); out.append("|---|---|---|---|---|---|---|---|---|")
            for r in fills: out.append(f"| {r['ts_cst'][11:]} | {r['account']} | {r['event']} | {r['pos_id']} | {r['coin']} | {r['price']} | {r['size']} | {r['fee']} | {r['pnl']} |")
        out.append("")
    open(DAILY, "w").write("\n".join(out) + "\n")

def summary():
    rows = read_rows()
    if not rows: print("No trades.csv rows yet."); return
    s = load_state()
    sessions = sorted({r["session"] for r in rows if r["session"]})
    d = sessions[-1]
    rs = [r for r in rows if r["session"] == d]
    print(f"PAPER DESK summary for overnight session starting {d} (simulated, no real money)")
    for a in CFG["accounts"]:
        st = session_stats(rs, a); wr = f"{st['win_rate']:.0%}" if st["win_rate"] is not None else "n/a"
        print(f"  {a}: {st['trades']} closed trades, W/L {st['wins']}/{st['losses']} ({wr}), net P&L ${st['pnl']:+.2f}, "
              f"max DD {st['max_dd']:.1%}, biggest loss ${st['biggest_loss']:.2f}, liquidations {st['liquidations']}, "
              f"equity now ${s['accounts'][a]['equity']:.2f} (MTM ${s['accounts'][a].get('mtm', s['accounts'][a]['equity']):.2f})")
    print(f"  gated signals: {sum(1 for r in rs if r['event']=='SIGNAL_GATED')}, orders placed: {sum(1 for r in rs if r['event']=='ORDER_PLACED')}, "
          f"expired unfilled: {sum(1 for r in rs if r['event']=='ORDER_EXPIRED')}")
    sk = sorted({r["reason"].split(":")[0] for r in rs if r["event"] == "ROLE_SKIPPED"})
    print("  roles skipped: " + (", ".join(sk) if sk else "none"))
    print(f"  open positions: {len(s['positions'])}, pending orders: {len(s['orders'])}")
    for r in rs:
        if r["event"].startswith("FILL") or r["event"] == "LIQUIDATED":
            print(f"   {r['ts_cst']} {r['account']:>3} {r['event']:<12} {r['pos_id']:<8} {r['coin']:<4} px {r['price']:<10} pnl {r['pnl']}")

def main():
    if "--summary" in sys.argv: summary(); return
    if "--daily" in sys.argv: write_daily(); print("daily.md rebuilt"); return
    lock = open(os.path.join(DIR, ".desk.lock"), "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: print("another pass is running; exiting"); return
    try:
        r = run_pass(); print(json.dumps(r, indent=1, default=str))
    except Exception as e:
        traceback.print_exc()
        log({"ts_cst": cst(now_ms()).strftime("%Y-%m-%d %H:%M"), "session": K.session_date(cst(now_ms())), "account": "both",
             "event": "PASS_ERROR", "reason": f"{type(e).__name__}: {e}"})
        refresh_ui()
        sys.exit(1)
    refresh_ui()

if __name__ == "__main__": main()
