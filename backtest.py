#!/usr/bin/env python3
"""Honest ~30-day BACKTEST of the Paper Desk rules on Hyperliquid historical 15m candles + fundingHistory.
Limitations: no historical order book (post-only fill = next bar trades through signal close; stop slippage fixed),
no historical news / whale prints / open interest (those roles OFF), macro + ETF flows use prior completed daily data.
Management on 15m bars with worst-case intrabar ordering (stop/liq before take-profit)."""
import json, sys, time, copy
from datetime import datetime
import desk_core as K
from desk_core import CFG, CST

DAYS = 30
BAR = 15 * 60000
STOP_SLIP_BT = 0.0003  # fixed 3 bp stop slippage (no historical book)

def load_data():
    now = int(time.time() * 1000); end = now - now % BAR
    start = end - DAYS * 86400000
    data = {}
    for c in CFG["whitelist"]:
        candles = K.hl_candles(c, "15m", start - 110 * BAR, end)
        candles = [x for x in candles if int(x["T"]) < end]
        fund = K.hl_funding(c, start - 2 * 3600000, end)
        data[c] = {"c": candles, "f": fund}
    info = K.meta_ctx()
    macro = {k: K.yahoo_daily(s) for k, s in (("nq", "^IXIC"), ("vix", "^VIX"), ("dxy", "DX-Y.NYB"))}
    try: flows = K.farside_btc_flows()
    except Exception as e: flows = []; print("ETF flows unavailable:", e)
    return start, end, data, info, macro, flows

def run(start, end, data, info, macro, flows, session_only=True, use_macro=True, use_etf=True):
    accts = {a: {"eq": CFG["start_balance"], "peak": CFG["start_balance"], "mdd": 0.0, "blown": False, "sess": {}} for a in CFG["accounts"]}
    pos, orders, trades, cooldown = [], [], [], {}
    gated = {"total": 0, "reasons": {}}; signals = 0; expired = 0; liqs = {a: 0 for a in accts}
    idx = {c: {int(x["t"]): i for i, x in enumerate(d["c"])} for c, d in data.items()}
    pid = 0
    for t in range(start, end, BAR):
        tc = datetime.fromtimestamp(t / 1000, CST)
        # 1) pending orders: fill if this bar trades through the resting ask
        for o in list(orders):
            i = idx[o["coin"]].get(t)
            if i is None: continue
            bar = data[o["coin"]]["c"][i]
            if float(bar["h"]) > o["order_px"]:
                e = K.fill_entry(o, t); accts[o["acct"]]["eq"] += e["pnl"]; o["pnl"] = e["pnl"]; o["fill_bar"] = t
                pos.append(o); orders.remove(o)
            elif t + BAR > o["expires_ms"]:
                orders.remove(o); expired += 1
        # 2) manage open positions on this bar (skip the fill bar itself)
        for p in list(pos):
            if p["fill_bar"] == t: continue
            i = idx[p["coin"]].get(t)
            if i is None: continue
            bar = data[p["coin"]]["c"][i]
            K.apply_funding(p, data[p["coin"]]["f"], t)
            a = accts[p["acct"]]
            evs = K.manage_candle(p, bar, STOP_SLIP_BT)
            for e in evs:
                a["eq"] += e["pnl"]; p["pnl"] += e["pnl"]
                if e["event"] == "LIQUIDATED": liqs[p["acct"]] += 1
            if p["status"] == "open" and t + BAR - p["entry_ms"] >= CFG["max_hold_h"] * 3600000:
                fill = float(bar["c"]) * (1 + CFG["min_taker_slip"]); fee = fill * p["size_open"] * CFG["fee_taker"]
                pnl = (p["entry_px"] - fill) * p["size_open"] - fee
                a["eq"] += pnl; p["pnl"] += pnl; p["status"] = "closed"; evs.append({"event": "FILL_TIMEOUT"})
            if p["status"] == "closed":
                a["eq"] += p["funding"]; p["pnl"] += p["funding"]
                ex = evs[-1]["event"] if evs else "?"
                trades.append({"acct": p["acct"], "coin": p["coin"], "entry_ms": p["entry_ms"], "exit_ms": t, "pnl": p["pnl"], "exit": ex,
                               "lev": p["lev"], "tp1": p["tp1_done"]})
                if ex in ("FILL_STOP", "LIQUIDATED"): cooldown[(p["acct"], p["coin"])] = t + BAR + CFG["cooldown_min"] * 60000
                pos.remove(p)
            if a["eq"] < CFG["blown_equity"]: a["blown"] = True
        # equity curve (MTM at bar close)
        for an, a in accts.items():
            mtm = a["eq"]
            for p in pos:
                if p["acct"] == an:
                    i = idx[p["coin"]].get(t)
                    if i is not None: mtm += (p["entry_px"] - float(data[p["coin"]]["c"][i]["c"])) * p["size_open"]
            a["peak"] = max(a["peak"], mtm); a["mdd"] = max(a["mdd"], 1 - mtm / a["peak"] if a["peak"] > 0 else 0)
        # 3) signals at close of bar t
        for coin, d in data.items():
            i = idx[coin].get(t)
            if i is None or i < 100: continue
            c15 = d["c"][i - 99:i + 1]
            lv = K.trigger_and_levels(c15)
            if not lv["trigger"]: continue
            signals += 1
            close_ms = t + BAR
            fr = [r for r in d["f"] if int(r["time"]) <= close_ms]
            fund_h = float(fr[-1]["fundingRate"]) if fr else 0.0; prem = float(fr[-1]["premium"]) if fr else 0.0
            score, blocks = 0, []
            if use_macro:
                ms, _ = K.macro_from_series(macro["nq"], macro["vix"], macro["dxy"], at_ts=close_ms / 1000)
                score += ms
                if ms < 0: blocks.append("macro risk-on")
            if use_etf and flows:
                es, _ = K.etf_score(flows, before_date=tc.date().isoformat()); score += es
            lq, tp2l, _ = K.liq_map(lv["close"], lv); score += lq
            fs, fb, _ = K.funding_check(fund_h, None, None, prem); score += fs
            if fb: blocks.append("squeeze: funding/premium")
            if lv["rsi"] <= CFG["squeeze_rsi_block"]: blocks.append("squeeze: rsi oversold")
            if session_only and not K.in_session(datetime.fromtimestamp(close_ms / 1000, CST)): blocks.append("outside session")
            if score < CFG["min_score"]: blocks.append("score too low")
            if blocks:
                gated["total"] += 1
                for b in blocks: gated["reasons"][b] = gated["reasons"].get(b, 0) + 1
                continue
            pid += 1
            for an, lev in CFG["accounts"].items():
                a = accts[an]
                sk = K.session_date(datetime.fromtimestamp(close_ms / 1000, CST)); a["sess"].setdefault(sk, a["eq"])
                mine = [p for p in pos + orders if p["acct"] == an]
                if a["blown"] or any(p["coin"] == coin for p in mine) or len(mine) >= CFG["max_open"]: continue
                if cooldown.get((an, coin), 0) > close_ms: continue
                if a["eq"] <= a["sess"][sk] * (1 - CFG["daily_loss_limit"]): continue
                if a["eq"] - sum(p["margin"] for p in mine) < CFG["margin_frac"] * a["eq"]: continue
                o = K.new_order(an, lev, info[coin], coin, lv["close"], lv, tp2l, a["eq"], close_ms, f"B{pid}-{an}")
                if o: o["pnl"] = 0.0; orders.append(o)
    res = {}
    for an, a in accts.items():
        tr = [x for x in trades if x["acct"] == an]
        w = [x for x in tr if x["pnl"] > 0]
        res[an] = {"trades": len(tr), "wins": len(w), "win_rate": len(w) / len(tr) if tr else 0, "final_equity": a["eq"],
                   "pnl": a["eq"] - CFG["start_balance"], "max_dd_mtm": a["mdd"], "biggest_loss": min([x["pnl"] for x in tr], default=0),
                   "liquidations": liqs[an], "blown": a["blown"],
                   "exits": {k: sum(1 for x in tr if x["exit"] == k) for k in ("FILL_STOP", "FILL_TP2", "FILL_TIMEOUT", "LIQUIDATED")},
                   "lev_used": sorted({x["lev"] for x in tr})}
    return {"signals": signals, "gated": gated, "expired_unfilled": expired, "accounts": res, "trades": trades}

if __name__ == "__main__":
    start, end, data, info, macro, flows = load_data()
    out = {"window_cst": [datetime.fromtimestamp(start / 1000, CST).strftime("%Y-%m-%d %H:%M"), datetime.fromtimestamp(end / 1000, CST).strftime("%Y-%m-%d %H:%M")],
           "hl_calls": K.CALLS["n"], "bars": {c: len(d["c"]) for c, d in data.items()}, "etf_rows": len(flows)}
    for name, kw in (("overnight_all_gates", {}), ("all_hours_all_gates", {"session_only": False}),
                     ("overnight_no_macro_etf", {"use_macro": False, "use_etf": False})):
        r = run(start, end, data, info, macro, flows, **kw); r.pop("trades") if name != "overnight_all_gates" else None
        out[name] = r
    json.dump(out, open("backtest_results.json", "w"), indent=1, default=str)
    for k in ("overnight_all_gates", "all_hours_all_gates", "overnight_no_macro_etf"):
        r = out[k]; print(k, "signals", r["signals"], "gated", r["gated"]["total"], "expired", r["expired_unfilled"])
        for a, v in r["accounts"].items(): print("  ", a, {x: (round(y, 3) if isinstance(y, float) else y) for x, y in v.items()})
        print("   gate reasons", r["gated"]["reasons"])
    print(out["window_cst"], out["hl_calls"], out["bars"], out["etf_rows"])
