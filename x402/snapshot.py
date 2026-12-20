#!/usr/bin/env python3
"""Build a static data.json snapshot for Paper Desk x402 endpoints
from the desk's real files. Never invents fills or numbers; missing
fields are null with a reason. PAPER / SIMULATED only.
"""
from __future__ import annotations
import csv, json, os, sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DESK = HERE.parent
sys.path.insert(0, str(DESK))
import desk_core as K  # noqa: E402

DISCLAIMER = (
    "Paper/simulated data from a paper-trading desk, not financial advice. "
    "Not a live trading signal. Numbers are only as complete as the last desk pass."
)
COINS = list(K.CFG["whitelist"])
OUT = HERE / "data" / "data.json"
SOURCES = {
    "last_pass": DESK / "last_pass.json",
    "state": DESK / "state.json",
    "trades": DESK / "trades.csv",
    "equity_log": DESK / "equity_log.jsonl",
}


def load_json(path: Path, default):
    if not path.exists():
        return default, f"{path.name} not found"
    try:
        return json.loads(path.read_text()), None
    except Exception as e:
        return default, f"{path.name} could not be parsed ({type(e).__name__})"


def iso_from_cst_label(label: str | None):
    """'2026-11-21 20:38:18 CST' or '2026-11-21 20:38' -> aware ISO, or None."""
    if not label:
        return None
    s = label.replace(" CST", "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=K.CST)
            return dt.isoformat()
        except ValueError:
            continue
    return None


def file_meta(path: Path):
    if not path.exists():
        return {"path": str(path), "present": False, "mtime": None}
    st = path.stat()
    return {
        "path": str(path),
        "present": True,
        "mtime": datetime.fromtimestamp(st.st_mtime, K.CST).isoformat(),
        "bytes": st.st_size,
    }


def missing(reason: str):
    return {"value": None, "reason": reason}


def macro_components(mc: dict | None, at_ts=None):
    if not mc or not mc.get("nq") or not mc.get("vix"):
        return None, "macro_cache missing or incomplete in state.json"
    nq, vix, dxy = mc.get("nq") or [], mc.get("vix") or [], mc.get("dxy") or []
    score, detail = K.macro_from_series(nq, vix, dxy, at_ts=at_ts)

    def last_chg(series):
        if not series or len(series) < 2:
            return None, None, None
        # same completed-bar rule as macro_from_series
        s = [x for x in series if at_ts is None or x[0] + 86400 <= at_ts]
        if len(s) < 2:
            return None, None, None
        ch = s[-1][1] / s[-2][1] - 1
        asof = datetime.fromtimestamp(s[-1][0], K.CST).strftime("%Y-%m-%d")
        return s[-1][1], ch, asof

    nq_lv, nq_ch, nq_asof = last_chg(nq)
    vix_lv, vix_ch, vix_asof = last_chg(vix)
    dxy_lv, dxy_ch, dxy_asof = last_chg(dxy)
    components = {
        "nasdaq": {
            "symbol": "^IXIC",
            "close": nq_lv,
            "change": nq_ch,
            "as_of": nq_asof,
            "points": (1 if (nq_ch is not None and nq_ch <= -0.005) else (-1 if (nq_ch is not None and nq_ch >= 0.005) else 0)) if nq_ch is not None else None,
        },
        "vix": {
            "symbol": "^VIX",
            "close": vix_lv,
            "change": vix_ch,
            "as_of": vix_asof,
            "points": (1 if (vix_lv is not None and (vix_lv >= 20 or (vix_ch is not None and vix_ch >= 0.05))) else (-1 if (vix_lv is not None and vix_lv < 15 and vix_ch is not None and vix_ch < 0) else 0)) if vix_lv is not None else None,
        },
        "dollar": {
            "symbol": "DX-Y.NYB",
            "close": dxy_lv,
            "change": dxy_ch,
            "as_of": dxy_asof,
            "points": (1 if (dxy_ch is not None and dxy_ch >= 0.003) else 0) if dxy_ch is not None else None,
        },
    }
    return {
        "score": score,
        "detail": detail,
        "components": components,
        "cache_ms": mc.get("ms"),
    }, None


def etf_block(ec: dict | None):
    if not ec or not ec.get("flows"):
        return None, "etf_cache missing or empty in state.json"
    score, detail = K.etf_score(ec["flows"])
    flows = [{"date": d, "net_musd": v} for d, v in ec["flows"]]
    last = flows[-1] if flows else None
    return {
        "score": score,
        "detail": detail,
        "last_day": last,
        "recent": flows,
        "cache_ms": ec.get("ms"),
    }, None


def coin_block(coin: str, ctx: dict | None, signals):
    if not ctx:
        return {
            "coin": coin,
            "mark": None, "funding_h": None, "premium": None, "oi": None,
            "oi_change": None, "px_change": None, "rsi": None,
            "squeeze": None,
            "missing_reason": f"{coin} not present in last_pass.json coin_ctx",
        }
    rsi = ctx.get("rsi")
    rsi_reason = None
    if rsi is None:
        rsi_reason = (
            "RSI is only stored when the desk evaluates 15m candles on a pass; "
            "this snapshot's last_pass.json has no rsi for this coin (often an "
            "idempotent no-op before the desk hook landed). Unchecked, not invented."
        )
    if ctx.get("squeeze"):
        squeeze = ctx["squeeze"]
    else:
        squeeze = K.squeeze_gate(ctx.get("funding_h"), ctx.get("premium"), ctx.get("oi_ch"), ctx.get("px_ch"), rsi)
    # Attach any last-pass signal notes for this coin (trigger eval), never as a trade signal product
    sig = None
    for item in signals or []:
        if isinstance(item, dict) and item.get("coin") == coin:
            sig = {k: item[k] for k in item if k in ("result", "rsi", "trigger", "score", "blocks", "notes")}
            break
    return {
        "coin": coin,
        "mark": ctx.get("mark"),
        "funding_h": ctx.get("funding_h"),
        "premium": ctx.get("premium"),
        "oi": ctx.get("oi"),
        "oi_change": ctx.get("oi_ch") if ctx.get("oi_ch") is not None else None,
        "oi_change_reason": None if ctx.get("oi_ch") is not None else "no previous-pass OI in last_pass.json",
        "px_change": ctx.get("px_ch") if ctx.get("px_ch") is not None else None,
        "rsi": rsi,
        "rsi_reason": rsi_reason,
        "squeeze": squeeze,
        "last_eval": sig,
    }


def parse_trades(path: Path):
    if not path.exists():
        return [], "trades.csv not found"
    rows = list(csv.DictReader(path.open()))
    return rows, None


def track_from_rows(rows, state):
    accounts = {}
    fills, gated, skipped = [], [], []
    close_events = {"FILL_STOP", "FILL_TP1", "FILL_TP2", "FILL_TIMEOUT", "LIQUIDATED", "FILL_ENTRY"}
    realized_events = {"FILL_STOP", "FILL_TP2", "FILL_TIMEOUT", "LIQUIDATED"}  # position-closing
    for acct in ("5x", "40x"):
        a = (state.get("accounts") or {}).get(acct) or {}
        pnl_by_pos = {}
        closed = set()
        liq = 0
        for r in rows:
            if r.get("account") != acct:
                continue
            ev = r.get("event") or ""
            if ev == "LIQUIDATED":
                liq += 1
            if ev in realized_events and r.get("pos_id"):
                closed.add(r["pos_id"])
            if r.get("pnl") and r.get("pos_id"):
                try:
                    pnl_by_pos[r["pos_id"]] = pnl_by_pos.get(r["pos_id"], 0.0) + float(r["pnl"])
                except ValueError:
                    pass
        results = [pnl_by_pos[p] for p in closed if p in pnl_by_pos]
        wins = sum(1 for x in results if x > 0)
        losses = sum(1 for x in results if x <= 0)
        n = len(results)
        equity = a.get("equity")
        start = K.CFG["start_balance"]
        pnl = None if equity is None else round(equity - start, 4)
        max_dd = a.get("max_dd_mtm")
        accounts[acct] = {
            "label": "paper/simulated",
            "leverage": 5 if acct == "5x" else "up to 40 (capped by asset max)",
            "starting_equity": start,
            "equity": a.get("equity"),
            "mtm": a.get("mtm"),
            "peak": a.get("peak"),
            "max_drawdown": max_dd,
            "blown": a.get("blown", False),
            "closed_trades": n,
            "wins": wins,
            "losses": losses,
            "win_rate": None if n == 0 else round(wins / n, 4),
            "win_rate_reason": "no closed paper trades yet" if n == 0 else None,
            "pnl": pnl,
            "liquidations": liq,
        }
    for r in rows:
        ev = r.get("event") or ""
        rec = {k: (r.get(k) or None) for k in
               ("ts_cst", "session", "account", "event", "pos_id", "coin", "side", "price",
                "size", "notional", "fee", "slippage_bps", "funding", "pnl", "equity",
                "price_source", "reason")}
        if ev in close_events or ev == "ORDER_PLACED":
            fills.append(rec)
        elif ev == "SIGNAL_GATED":
            gated.append({"ts_cst": rec["ts_cst"], "account": rec["account"], "coin": rec["coin"],
                          "price": rec["price"], "reason": rec["reason"]})
        elif ev == "ROLE_SKIPPED":
            skipped.append({"ts_cst": rec["ts_cst"], "reason": rec["reason"]})
    return {
        "label": "paper/simulated, not a live track record of real money",
        "fills": fills,
        "gated_signals": gated,
        "skipped_roles": skipped,
        "by_account": accounts,
        "open_positions": state.get("positions") or [],
        "pending_orders": state.get("orders") or [],
        "passes": state.get("passes"),
    }


def equity_points(path: Path):
    if not path.exists():
        return [], "equity_log.jsonl not found"
    pts = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            pts.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return pts, None


def build():
    lp, lp_err = load_json(SOURCES["last_pass"], {})
    state, st_err = load_json(SOURCES["state"], {})
    rows, tr_err = parse_trades(SOURCES["trades"])
    eq, eq_err = equity_points(SOURCES["equity_log"])

    as_of_cst = lp.get("pass_time_cst") if isinstance(lp, dict) else None
    as_of = iso_from_cst_label(as_of_cst)
    if not as_of and state.get("last_pass_ms"):
        as_of = datetime.fromtimestamp(state["last_pass_ms"] / 1000, K.CST).isoformat()
        as_of_cst = datetime.fromtimestamp(state["last_pass_ms"] / 1000, K.CST).strftime("%Y-%m-%d %H:%M:%S CST")

    source_errors = {k: v for k, v in (("last_pass", lp_err), ("state", st_err), ("trades", tr_err), ("equity_log", eq_err)) if v}

    signals = lp.get("signals") if isinstance(lp, dict) else []
    ctxs = (lp.get("coin_ctx") or {}) if isinstance(lp, dict) else {}
    coins = {c: coin_block(c, ctxs.get(c), signals) for c in COINS}

    macro, macro_err = macro_components(state.get("macro_cache") if isinstance(state, dict) else None)
    if macro is None:
        # fall back to last_pass role tuple [score, detail]
        role = (lp.get("roles") or {}).get("Macro Scout") if isinstance(lp, dict) else None
        if isinstance(role, (list, tuple)) and len(role) >= 2:
            macro = {"score": role[0], "detail": role[1], "components": None, "components_reason": "recomputed components unavailable; showing last_pass role only"}
            macro_err = None
        else:
            macro = {"score": None, "detail": None, "components": None, "reason": macro_err}

    etf, etf_err = etf_block(state.get("etf_cache") if isinstance(state, dict) else None)
    if etf is None:
        role = (lp.get("roles") or {}).get("ETF Flows") if isinstance(lp, dict) else None
        if isinstance(role, (list, tuple)) and len(role) >= 2:
            etf = {"score": role[0], "detail": role[1], "last_day": None, "recent": None, "reason": "etf_cache unavailable; showing last_pass role only"}
            etf_err = None
        else:
            etf = {"score": None, "detail": None, "last_day": None, "reason": etf_err}

    mscore = macro.get("score") if isinstance(macro, dict) else None
    escore = etf.get("score") if isinstance(etf, dict) else None
    combined = {
        "score": None if mscore is None or escore is None else mscore + escore,
        "components": {"macro": mscore, "etf_flows": escore},
        "reason": None if mscore is not None and escore is not None else "one or more components missing",
    }

    track = track_from_rows(rows, state if isinstance(state, dict) else {})

    generated = datetime.now(K.CST).isoformat()
    snap = {
        "as_of": as_of,
        "as_of_cst": as_of_cst,
        "generated_at": generated,
        "disclaimer": DISCLAIMER,
        "paper": True,
        "simulated": True,
        "not_financial_advice": True,
        "source_files": {k: file_meta(p) for k, p in SOURCES.items()},
        "source_errors": source_errors,
        "coins": coins,
        "macro": macro,
        "etf": etf,
        "combined_risk_score": combined,
        "track": track,
        "equity_log": eq,
        "last_pass_roles": (lp.get("roles") if isinstance(lp, dict) else None),
        "last_pass_accounts": (lp.get("accounts") if isinstance(lp, dict) else None),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snap, indent=2, default=str) + "\n")
    tmp.replace(OUT)
    print(f"wrote {OUT} as_of={as_of_cst}")
    return snap


if __name__ == "__main__":
    build()
