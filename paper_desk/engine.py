"""Pure state-transition engine shared by live, shadow and backtest.

Zero network, zero wall clock, zero disk I/O: every function takes explicit timestamps and data.
The engine works on the v1 state.json dict schema (plus a few v2 keys) and returns journal events;
callers persist those events (store.py) and the state.

Timeline convention (identical in live and backtest):
  * execution bars are 1m candles keyed by open time t; a bar is processed once it has closed.
  * a 15m signal bar opening at T is evaluated at decision time T + 15m (its close).
  * an order placed at D can fill only on full minutes inside [D, D + TTL].
  * legacy (v1) positions/orders carried over at cutover keep v1 management rules.
"""
from __future__ import annotations

import math

from .config import BAR15_MS, HOUR_MS, MIN_MS, liq_price_short
from .risk import (cooldown_until, daily_loss_hit, entry_limit, in_cooldown, locked_margin,
                   price_tick, size_order)
from .signals import entry_window_open


def new_state(cfg, created=""):
    return {"created": created, "next_id": 1,
            "accounts": {a: {"equity": cfg.start_balance, "peak": cfg.start_balance, "blown": False,
                             "session_start": {}} for a, _ in cfg.accounts},
            "orders": [], "positions": [], "closed": [], "last_eval": {}, "last_oi": {}, "last_px": {},
            "cooldown": {}, "etf_cache": None, "macro_cache": None, "passes": 0}


def is_legacy(p) -> bool:
    return p.get("strategy", "v1_legacy") != "v2"


# ------------------------------------------------------------------ booking
def book(state, p, e, cfg):
    a = state["accounts"][p["acct"]]
    a["equity"] += e["pnl"]
    if e["event"] != "FILL_ENTRY":
        p["realized"] = p.get("realized", 0.0) + e["pnl"]
    a["peak"] = max(a.get("peak", a["equity"]), a["equity"])
    if a["equity"] < cfg.blown_equity:
        a["blown"] = True
    e.setdefault("pos_id", p["id"])
    e.setdefault("acct", p["acct"])
    e.setdefault("coin", p["coin"])
    e["equity_after"] = a["equity"]
    return e


# ------------------------------------------------------------------ entries
def fill_entry(o, fill_bar_t, cfg):
    """Post-only sell fills at its resting price minus the maker haircut."""
    entry = o["order_px"] * (1 - cfg.maker_slip)
    notional = entry * o["size"]
    R = entry * o["stop_pct"]
    fee = notional * cfg.fee_maker
    o.update({"status": "open", "entry_px": entry, "entry_ms": fill_bar_t, "size_open": o["size"],
              "notional": notional, "stop": entry * (1 + o["stop_pct"]),
              "tp1": entry - cfg.tp1_r * R, "tp2": entry - cfg.tp2_r * R,   # full 2R: no low24 cap in v2
              "tp1_done": False, "low_since": entry,
              "liq_px": liq_price_short(entry, o["lev"], o["tier_lev"]),
              "fees": fee, "realized": -fee, "funding": 0.0, "funding_until": fill_bar_t,
              "margin_locked": o["margin"], "margin_initial": o["margin"], "checked_ms": fill_bar_t})
    if is_legacy(o) and o.get("tp2_level") and entry - o["tp2_level"] >= 1.5 * R:
        o["tp2"] = max(o["tp2"], o["tp2_level"] * 1.001)   # v1 liquidation-mapper cap, legacy orders only
    return {"event": "FILL_ENTRY", "price": entry, "size": o["size"], "fee": fee, "slip": cfg.maker_slip,
            "pnl": -fee, "ts": fill_bar_t, "why": "1m high traded through resting ask {:.6g}".format(o["order_px"])}


def first_eligible_bar(o) -> int:
    """First 1m bar that can fill the order: the first full minute starting at/after placement."""
    pm = o["placed_ms"]
    return pm if pm % MIN_MS == 0 else pm - pm % MIN_MS + MIN_MS


def manage_bar(state, p, bar, cfg, stop_slip):
    """Process one closed candle for an open short. Adverse (liq/stop) is checked before favourable (TP)."""
    ev = []
    o, h, l = float(bar["o"]), float(bar["h"]), float(bar["l"])
    t = int(bar["t"])
    legacy = is_legacy(p)
    adverse = min(p["stop"], p["liq_px"])
    if h >= adverse:
        if p["liq_px"] <= p["stop"] or o >= p["liq_px"]:
            locked = p.get("margin_locked", p["margin"] * p["size_open"] / p["size"])
            loss = -locked
            if not legacy and p.get("funding", 0.0) < 0:
                # isolated margin caps the TOTAL loss, including negative funding accrued while open
                loss = -max(0.0, locked + p["funding"])
                p["funding_forgiven"] = p["funding"]
            ev.append({"event": "LIQUIDATED", "price": p["liq_px"], "size": p["size_open"], "fee": 0.0, "slip": 0.0,
                       "pnl": loss, "ts": t,
                       "why": "high {:.6g} >= liq {:.6g} (isolated margin lost)".format(h, p["liq_px"])})
        else:
            fill = max(p["stop"], o) * (1 + stop_slip)
            fee = fill * p["size_open"] * cfg.fee_taker
            p["fees"] = p.get("fees", 0.0) + fee
            pnl = (p["entry_px"] - fill) * p["size_open"] - fee
            ev.append({"event": "FILL_STOP", "price": fill, "size": p["size_open"], "fee": fee, "slip": stop_slip,
                       "pnl": pnl, "ts": t, "why": "high {:.6g} >= stop {:.6g}".format(h, p["stop"])})
        p["size_open"] = 0.0
        p["status"] = "closed"
        p["exit_evt"] = ev[-1]["event"]
        p["exit_ms"] = t + MIN_MS
        p["margin_locked"] = 0.0
        for e in ev:
            book(state, p, e, cfg)
        return ev
    # This limit was posted at a prior close. The whole remainder is covered
    # before any lower target. A mere touch does not qualify as a maker fill.
    if "cover_limit" in p and l < p["cover_limit"]:
        return timeout_close(state, p, t + MIN_MS, p["cover_limit"], cfg.maker_slip,
                             cfg, "resting cover traded through", maker=True)
    if not p["tp1_done"] and l < p["tp1"]:
        sz = round(p["size"] * cfg.tp1_frac, 8)
        fill = p["tp1"] * (1 + cfg.maker_slip)
        fee = fill * sz * cfg.fee_maker
        p["fees"] = p.get("fees", 0.0) + fee
        pnl = (p["entry_px"] - fill) * sz - fee
        p["size_open"] = round(p["size_open"] - sz, 8)
        p["tp1_done"] = True
        p["stop"] = min(p["stop"], p["entry_px"])
        if not legacy:   # TP1 releases the closed fraction of isolated margin
            p["margin_locked"] = p.get("margin_locked", p["margin"]) * (p["size_open"] / p["size"])
        ev.append({"event": "FILL_TP1", "price": fill, "size": sz, "fee": fee, "slip": cfg.maker_slip, "pnl": pnl,
                   "ts": t, "why": "low {:.6g} < tp1 {:.6g}; stop -> breakeven".format(l, p["tp1"])})
    if p["tp1_done"] and l < p["tp2"] and p["size_open"] > 0:
        sz = p["size_open"]
        fill = p["tp2"] * (1 + cfg.maker_slip)
        fee = fill * sz * cfg.fee_maker
        p["fees"] = p.get("fees", 0.0) + fee
        pnl = (p["entry_px"] - fill) * sz - fee
        p["size_open"] = 0.0
        p["status"] = "closed"
        p["exit_evt"] = "FILL_TP2"
        p["exit_ms"] = t + MIN_MS
        p["margin_locked"] = 0.0
        ev.append({"event": "FILL_TP2", "price": fill, "size": sz, "fee": fee, "slip": cfg.maker_slip, "pnl": pnl,
                   "ts": t, "why": "low {:.6g} < tp2 {:.6g}".format(l, p["tp2"])})
    else:
        p["low_since"] = min(p.get("low_since", p["entry_px"]), l)
        if legacy or cfg.trail_before_tp1 or p["tp1_done"]:   # v2: fixed stop until TP1
            p["stop"] = min(p["stop"], p["low_since"] * (1 + p["stop_pct"]))
    p["checked_ms"] = t + MIN_MS
    lead = p.get("passive_exit_min", 0) * MIN_MS
    left = p["entry_ms"] + cfg.max_hold_h * HOUR_MS - p["checked_ms"]
    if p["status"] == "open" and 0 < left <= lead and "cover_limit" not in p:
        # One reduce-only bid just below the last trade, never on this candle.
        px = float(bar["c"])
        tick = price_tick(px, p["sz_decimals"])
        bid = round((math.ceil(px / tick - 1e-9) - 1) * tick, 6)
        if bid > (p["tp2"] if p["tp1_done"] else p["tp1"]):
            p["cover_limit"] = bid
    for e in ev:
        book(state, p, e, cfg)
    return ev


def process_order_bar(state, o, bar, cfg):
    """Check one closed 1m bar for pending order o. Returns (events, outcome): 'filled', 'expired' or None.
    On fill the entry bar itself is managed (no fill-bar blindspot)."""
    t = int(bar["t"])
    if t < first_eligible_bar(o):
        return [], None
    if t + MIN_MS > o["expires_ms"]:
        return [], "expired"
    if float(bar["h"]) > o["order_px"]:
        e = fill_entry(o, t, cfg)
        book(state, o, e, cfg)
        if o in state["orders"]:
            state["orders"].remove(o)
        state["positions"].append(o)
        evs = [e]
        # If the ask was crossed intrabar the low might predate the fill.
        # Only the close proves a subsequent drop. Keep the full adverse high.
        if float(bar["o"]) <= o["order_px"]:
            bar = dict(bar, l=min(o["entry_px"], float(bar["c"])))
        evs += manage_bar(state, o, bar, cfg, cfg.hist_stop_slip)
        if o["status"] == "closed":
            evs += close_position(state, o, cfg)
        return evs, "filled"
    return [], None


# ------------------------------------------------------------------ funding
def apply_funding(p, rows, upto_ms, fetch_ok=True):
    """Accrue hourly funding for rows with funding_until < t <= upto_ms (a short receives positive funding).
    funding_until advances ONLY to the max timestamp of rows actually processed; a failed or empty
    fetch never moves the cursor, so a transient API failure cannot skip an hour."""
    if not fetch_ok or not rows:
        return 0.0
    amt, seen_max = 0.0, None
    for r in sorted(rows, key=lambda r: int(r["time"])):
        t = int(r["time"])
        if t > upto_ms:
            break
        if t <= p["funding_until"] or t == seen_max:
            continue
        amt += float(r["fundingRate"]) * p["size_open"] * p["entry_px"]
        seen_max = t
    if seen_max is not None:
        p["funding_until"] = seen_max
        p["funding"] = p.get("funding", 0.0) + amt
    return amt


# ------------------------------------------------------------------ timeouts
def timeout_due(p, at_ms, cfg) -> bool:
    return p["status"] == "open" and at_ms - p["entry_ms"] >= cfg.max_hold_h * HOUR_MS


def timeout_close(state, p, at_ms, ref_px, slip, cfg, src, *, maker=False):
    fill = ref_px * (1 + slip)
    fee = fill * p["size_open"] * (cfg.fee_maker if maker else cfg.fee_taker)
    p["fees"] = p.get("fees", 0.0) + fee
    e = {"event": "FILL_TIMEOUT", "price": fill, "size": p["size_open"], "fee": fee, "slip": slip,
         "pnl": (p["entry_px"] - fill) * p["size_open"] - fee, "ts": at_ms,
         "why": "max hold {:g}h ({})".format(cfg.max_hold_h, src), "maker": maker}
    book(state, p, e, cfg)
    p["status"] = "closed"
    p["size_open"] = 0.0
    p["exit_evt"] = "FILL_TIMEOUT"
    p["exit_ms"] = at_ms
    p["margin_locked"] = 0.0
    return [e]


def close_position(state, p, cfg):
    """Settle funding at close, set cooldown from exit_ms, move to the closed list."""
    evs = []
    a = state["accounts"][p["acct"]]
    xt = p.get("exit_ms")
    f = p.get("funding", 0.0)
    if p.get("exit_evt") == "LIQUIDATED" and f < 0 and not is_legacy(p):
        f = 0.0   # already capped by isolated margin in manage_bar
    if abs(f) > 0:
        a["equity"] += f
        p["realized"] = p.get("realized", 0.0) + f
        evs.append({"event": "FUNDING", "price": 0.0, "size": 0.0, "fee": 0.0, "slip": 0.0, "pnl": f, "funding": f,
                    "ts": xt, "pos_id": p["id"], "acct": p["acct"], "coin": p["coin"],
                    "why": "net funding while open (short receives +)"})
    if p.get("exit_evt") in ("FILL_STOP", "LIQUIDATED"):
        state.setdefault("cooldown", {})["{}:{}".format(p["acct"], p["coin"])] = cooldown_until(xt, cfg)
    rec = {k: p[k] for k in ("id", "acct", "coin", "entry_px", "entry_ms", "size", "lev", "margin", "stop", "tp1", "tp2",
                             "liq_px", "exit_ms", "realized", "funding", "fees", "strategy", "entry_model",
                             "planned_stop_loss") if k in p}
    rec["exit"] = p.get("exit_evt", "closed")
    state["closed"].append(rec)
    state["closed"] = state["closed"][-200:]
    if p in state["positions"]:
        state["positions"].remove(p)
    if a["equity"] < cfg.blown_equity:
        a["blown"] = True
    return evs


# ------------------------------------------------------------------ signal decisions
def evaluate_coin(state, coin, decision_ms, sig, ctx, marks, cfg):
    """Decide entries for one coin at one 15m decision time.
    sig: signals.regime_and_trigger output. ctx: macro (score, block, detail); funding (score, block, detail);
    whale (score, detail) or None; news (block, score, detail) or None; order_px; info (asset meta)."""
    rep = {"coin": coin, "decision_ms": decision_ms, "notes": [], "blocks": []}
    lv = sig.get("levels")
    if lv:
        rep.update({"close": lv["close"], "stop_pct": round(lv["stop_pct"], 5),
                    "rsi": None if lv["rsi"] is None else round(lv["rsi"], 1)})
    rep["trigger"] = bool(sig.get("trigger"))
    if not sig.get("trigger"):
        rep["result"] = "no trigger: " + "; ".join(sig.get("reasons") or [])
        return [], rep
    blocks, notes, score = rep["blocks"], rep["notes"], 0
    placed_ms = max(decision_ms, ctx.get("placed_ms", decision_ms))
    ok_win, wdet = entry_window_open(decision_ms, cfg)
    if not ok_win:
        blocks.append("Session: " + wdet)
    if placed_ms - decision_ms >= BAR15_MS or not entry_window_open(placed_ms, cfg)[0]:
        blocks.append("Signal expired before placement")
    if ctx.get("order_px") is None:
        blocks.append("No executable ask")
    m_score, m_block, m_det = ctx["macro"]
    score += m_score
    notes.append("macro {:+d} ({})".format(m_score, m_det))
    if m_block or m_score < 0:
        blocks.append("Macro Scout: risk-on tape")
    f_score, f_block, f_det = ctx["funding"]
    score += f_score
    notes.append("funding {:+d} ({})".format(f_score, f_det))
    if f_block:
        blocks.append("Squeeze Gate: " + f_block)
    if ctx.get("whale") is not None:
        w, wdet2 = ctx["whale"]
        score += w          # keeps -1 (v1 used max(w, 0))
        notes.append(wdet2)
    if ctx.get("news") is not None:
        nb, ns, nd = ctx["news"]
        score += ns
        notes.append("news {:+d} ({})".format(ns, nd))
        if nb:
            blocks.append("News Filter: " + nd)
    rep["score"] = score
    if score < cfg.min_score:
        blocks.append("Score {} < {}".format(score, cfg.min_score))
    if blocks:
        rep["result"] = "GATED"
        return [{"event": "SIGNAL_GATED", "price": lv["close"], "size": 0.0, "fee": 0.0, "slip": 0.0, "pnl": 0.0,
                 "ts": decision_ms, "acct": "both", "coin": coin, "pos_id": "",
                 "why": " | ".join(blocks) + " || " + "; ".join(notes)}], rep
    rep["result"] = "PASSED"
    rep["orders"] = []
    evs = []
    info = ctx["info"]
    px = entry_limit(ctx["order_px"], lv, info, cfg)
    nid = state["next_id"]
    for acct, lev_req in cfg.accounts:
        a = state["accounts"][acct]
        mine = [x for x in state["positions"] + state["orders"] if x["acct"] == acct]
        why = None
        if a.get("blown"): why = "account blown"
        elif any(x["coin"] == coin for x in mine): why = "already in coin"
        elif len(mine) >= cfg.max_open: why = "max open"
        elif in_cooldown(state, acct, coin, placed_ms): why = "cooldown after stop"
        elif daily_loss_hit(state, acct, placed_ms, marks, cfg): why = "daily loss limit hit"
        o = None if why else size_order(acct, lev_req, info, coin, px, lv["stop_pct"], a["equity"], placed_ms,
                                        "P{}-{}".format(nid, acct), cfg)
        if o and o["margin"] > a["equity"] - locked_margin(state, acct):
            o, why = None, "insufficient free margin"
        if o is None:
            why = why or "below HL $10 minimum"
            rep["orders"].append("{}: gated ({})".format(acct, why))
            evs.append({"event": "SIGNAL_GATED", "price": px, "size": 0.0, "fee": 0.0, "slip": 0.0, "pnl": 0.0,
                        "ts": decision_ms, "acct": acct, "coin": coin, "pos_id": "",
                        "why": "Leverage Sizer/risk: " + why})
            continue
        state["orders"].append(o)
        rep["orders"].append("{}: post-only sell {} {} @ {} ({}x, margin {:.2f})".format(
            acct, o["size"], coin, px, o["lev"], o["margin"]))
        evs.append({"event": "ORDER_PLACED", "price": px, "size": o["size"], "fee": 0.0, "slip": 0.0, "pnl": 0.0,
                    "ts": placed_ms, "acct": acct, "coin": coin, "pos_id": o["id"],
                    "why": "lev {}x (requested {}x) margin {:.2f} stop {:.2%}; score {}: ".format(
                        o["lev"], lev_req, o["margin"], o["stop_pct"], score) + "; ".join(notes)})
    state["next_id"] = nid + 1
    return evs, rep


def unseen_signal_bars(last_eval_t, closed_15m, max_catchup=8):
    """Open times of closed 15m bars not yet evaluated (t > last_eval), oldest first, capped."""
    ts = sorted(int(c["t"]) for c in closed_15m)
    if not ts:
        return []
    if last_eval_t is None:
        return ts[-1:]
    return [t for t in ts if t > last_eval_t][-max_catchup:]


# ------------------------------------------------------------------ timeline driver (shared)
class MarketView:
    """Data access protocol used by drive(). Implementations: live adapters, in-memory backtest data."""
    def bars_1m(self, coin, start_ms, end_ms): raise NotImplementedError
    def bars_15m_closed(self, coin, upto_close_ms): raise NotImplementedError
    def funding_rows(self, coin, start_ms, end_ms): raise NotImplementedError   # (rows, ok)
    def signal_ctx(self, coin, decision_ms, c15_by_coin, state): raise NotImplementedError
    def timeout_quote(self, coin, at_ms, size, last_close): raise NotImplementedError  # (ref_px, slip, src)
    def info(self, coin): raise NotImplementedError


def _bars_index(bars):
    return {int(b["t"]): b for b in bars}


def drive(state, until_ms, mv: MarketView, cfg, log=None, *, on_minute=None):
    """Advance the desk from its cursor to until_ms (exclusive of bars not yet closed at until_ms).
    Processes 1m execution bars minute by minute and evaluates every 15m decision time crossed.
    Returns the list of journal events in order."""
    log = log if log is not None else []
    until_ms = int(until_ms)
    cursor = state.get("v2_cursor_ms")
    if cursor is None:
        cursor = state.get("last_pass_ms") or until_ms
    cursor = int(cursor)
    coins = list(cfg.whitelist)

    # preload 1m bars for coins that have or may get activity; cheap dict lookups afterwards
    start_fetch = cursor - 2 * MIN_MS
    bars = {}
    fund = {}

    def get_bars(coin):
        if coin not in bars:
            bars[coin] = _bars_index(mv.bars_1m(coin, start_fetch, until_ms) or [])
        return bars[coin]

    def get_funding(coin, frm):
        rows, ok = mv.funding_rows(coin, frm, until_ms)
        return rows or [], ok

    # We step over minute CLOSES: a bar opening at t closes at t + 1m. Process bars with cursor < close <= until.
    t = cursor - cursor % MIN_MS
    while t + MIN_MS <= until_ms:
        close = t + MIN_MS
        if close <= cursor:
            t += MIN_MS
            continue
        # 1) pending orders on this bar
        for o in list(state["orders"]):
            b = get_bars(o["coin"]).get(t)
            if b is None:
                continue
            evs, outcome = process_order_bar(state, o, b, cfg)
            log.extend(evs)

        # 2) open positions on this bar
        for p in list(state["positions"]):
            if p.get("checked_ms", p["entry_ms"]) > t:
                continue
            b = get_bars(p["coin"]).get(t)
            if b is None:
                continue
            rows, ok = _funding_cache(fund, get_funding, p)
            apply_funding(p, rows, t, ok)
            log.extend(manage_bar(state, p, b, cfg, cfg.hist_stop_slip))
            if p["status"] == "open" and timeout_due(p, close, cfg):
                rows, ok = _funding_cache(fund, get_funding, p)
                apply_funding(p, rows, close, ok)      # hour-boundary timeout accrues the :00 funding
                ref, slip, src = mv.timeout_quote(p["coin"], close, p["size_open"], float(b["c"]))
                log.extend(timeout_close(state, p, close, ref, slip, cfg, src))
            if p["status"] == "closed":
                rows, ok = _funding_cache(fund, get_funding, p)
                apply_funding(p, rows, p["exit_ms"], ok)
                log.extend(close_position(state, p, cfg))
        # 3) expire orders whose TTL ended at this close
        for o in list(state["orders"]):
            if close >= o["expires_ms"]:
                state["orders"].remove(o)
                log.append(_expired_evt(o))
        # 4) 15m decision at this close
        if close % BAR15_MS == 0:
            _decide(state, close, mv, cfg, log)
        state["v2_cursor_ms"] = close
        if on_minute is not None:
            on_minute(state, close)
        t += MIN_MS
    # funding up to until_ms for still-open positions (reporting/MTM consistency)
    for p in state["positions"]:
        rows, ok = _funding_cache(fund, get_funding, p)
        apply_funding(p, rows, until_ms, ok)
    if until_ms > state.get("v2_cursor_ms", 0):
        state["v2_cursor_ms"] = max(state.get("v2_cursor_ms", 0), until_ms - until_ms % MIN_MS)
    return log


def _funding_cache(fund, get_funding, p):
    key = (p["coin"], p["id"])
    if key not in fund or not fund[key][1]:
        fund[key] = get_funding(p["coin"], p["funding_until"] - 1)
    return fund[key]


def _expired_evt(o):
    return {"event": "ORDER_EXPIRED", "price": o["order_px"], "size": o["size"], "fee": 0.0, "slip": 0.0,
            "pnl": 0.0, "ts": o["expires_ms"], "pos_id": o["id"], "acct": o["acct"], "coin": o["coin"],
            "why": "post-only ask never traded through within TTL; no fill"}


def _decide(state, close_ms, mv, cfg, log):
    t15 = close_ms - BAR15_MS
    c15 = {}
    for coin in cfg.whitelist:
        c15[coin] = mv.bars_15m_closed(coin, close_ms) or []
    marks = {}
    for coin in cfg.whitelist:
        if c15[coin]:
            marks[coin] = float(c15[coin][-1]["c"])
    from .risk import anchor_sessions
    anchor_sessions(state, close_ms, marks)
    for coin in cfg.whitelist:
        bars = c15[coin]
        if not bars or int(bars[-1]["t"]) != t15:
            continue   # this coin's bar is missing: leave it unseen so a later pass evaluates it
        last = state["last_eval"].get(coin)
        if last is not None and t15 <= last:
            continue
        state["last_eval"][coin] = t15
        ctx = mv.signal_ctx(coin, close_ms, c15, state)
        if ctx is None:
            continue
        evs, rep = evaluate_coin(state, coin, close_ms, ctx["signal"], ctx, marks, cfg)
        log.extend(evs)
        state.setdefault("v2_last_signals", {})[coin] = rep
