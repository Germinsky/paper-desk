"""Live/shadow pass runner: lock -> fetch read-only data -> drive the shared engine -> persist -> unlock.
UI/x402 deploys are never run from here unless live cutover explicitly asks (and only AFTER the lock is released)."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import time
import traceback
from datetime import datetime

from . import engine
from .adapters.hyperliquid import CandleCache, HLClient, HLUnavailable
from .adapters.macro import fetch_macro
from .adapters.news import fetch_news
from .config import BAR15_MS, CST, DEFAULT, MIN_MS
from .models import BookSnapshot, normalize_state
from .risk import account_mtm
from .signals import (entry_window_open, funding_oi_v2, funding_stats, macro_v2, news_check, regime_and_trigger,
                      whale_score)
from .store import Store, atomic_write_json


def cst_str(ms):
    return datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d %H:%M:%S CST")


def book_walk_slip(levels, size, ref_px):
    rem, cost = size, 0.0
    for lv in levels:
        take = min(rem, float(lv["sz"]))
        cost += take * float(lv["px"])
        rem -= take
        if rem <= 1e-12:
            break
    if rem > 1e-12:
        return 0.01
    return abs((cost / size) / ref_px - 1)


class LiveMarket(engine.MarketView):
    def __init__(self, client, cache, cfg, now_ms, state, info):
        self.c, self.cache, self.cfg, self.now = client, cache, cfg, now_ms
        self.state, self.info_ = state, info
        self.notes, self.skipped = [], []
        self._b1, self._b15, self._fund, self._books, self._trades = {}, {}, {}, {}, {}
        self.macro = None
        self.news = None

    def bars_1m(self, coin, start_ms, end_ms):
        if coin not in self._b1:
            try:
                bars = self.cache.candles(coin, "1m", start_ms, end_ms, keep_ms=2 * 86400000)
            except Exception as e:
                raise HLUnavailable(f"{coin} execution candles unavailable, retry pass") from e
            closed = [b for b in bars if int(b["T"]) < end_ms]
            last = end_ms - end_ms % MIN_MS - MIN_MS
            if not closed or int(closed[-1]["t"]) != last:
                raise HLUnavailable(f"{coin} execution feed behind, retry pass")
            gaps = CandleCache.gaps([int(b["t"]) for b in closed], MIN_MS)
            if gaps:
                self.notes.append(f"{coin} execution history has {len(gaps)} gaps. No fills assumed in gaps.")
            self._b1[coin] = closed
        return self._b1[coin]

    def bars_15m_closed(self, coin, upto_close_ms):
        if coin not in self._b15:
            try:
                raw = self.cache.candles(coin, "15m", self.now - 14 * 86400000, self.now, keep_ms=14 * 86400000)
            except Exception as e:
                raw = []
                self.skipped.append("{} 15m candles failed ({})".format(coin, type(e).__name__))
            self._b15[coin] = sorted([b for b in raw if int(b["T"]) < self.now], key=lambda b: int(b["t"]))
        return [b for b in self._b15[coin] if int(b["t"]) + BAR15_MS <= upto_close_ms]

    def funding_rows(self, coin, start_ms, end_ms):
        if coin not in self._fund:
            try:
                self._fund[coin] = (self.c.funding(coin, max(0, start_ms - 1), end_ms), True)
            except Exception as e:
                self._fund[coin] = ([], False)
                self.skipped.append("Funding accrual: {} fundingHistory failed ({})".format(coin, type(e).__name__))
        return self._fund[coin]

    def funding_hist_signal(self, coin):
        key = ("sig", coin)
        if key not in self._fund:
            try:
                self._fund[key] = (self.c.funding(coin, self.now - 8 * 86400000, self.now), True)
            except Exception as e:
                self._fund[key] = ([], False)
                self.skipped.append("Funding/OI: {} fundingHistory failed ({})".format(coin, type(e).__name__))
        return self._fund[key]

    def book(self, coin):
        if coin not in self._books:
            try:
                self._books[coin] = self.c.book(coin)
            except Exception as e:
                self._books[coin] = None
                self.skipped.append("{} l2Book failed ({})".format(coin, type(e).__name__))
        return self._books[coin]

    def trades(self, coin):
        if coin not in self._trades:
            try:
                self._trades[coin] = self.c.recent_trades(coin)
            except Exception:
                self._trades[coin] = None
        return self._trades[coin]

    def info(self, coin):
        return (self.info_ or {}).get(coin)

    def timeout_quote(self, coin, at_ms, size, last_close):
        if self.now - at_ms <= 2 * MIN_MS:
            bk = self.book(coin)
            if bk:
                asks = bk["levels"][1]
                ref = float(asks[0]["px"])
                return ref, max(self.cfg.min_taker_slip, book_walk_slip(asks, size, ref)), "live l2Book best ask + book walk"
            return last_close, self.cfg.min_taker_slip + self.cfg.timeout_penalty_slip, "book unavailable: last 1m close + penalty"
        return last_close, self.cfg.min_taker_slip + self.cfg.timeout_penalty_slip, "historical timeout: 1m close + penalty"

    def load_macro(self, store_dir):
        cache_p = os.path.join(store_dir, "macro_v2_cache.json")
        cached = None
        try:
            with open(cache_p) as f:
                cached = json.load(f)
        except Exception:
            pass
        if cached and self.now - cached["ms"] < 3600000:
            self.macro = cached
            return
        series, sources = fetch_macro(self.cfg.user_agent)
        if len(series.get("nq") or []) >= 2 and len(series.get("vix") or []) >= 2:
            self.macro = {"ms": self.now, "series": series, "sources": sources}
            atomic_write_json(cache_p, self.macro)
        elif cached:
            self.macro = cached
            self.notes.append("macro refresh failed; using cached series")
        else:
            self.macro = {"ms": self.now, "series": series, "sources": sources}
            self.skipped.append("Macro Scout: no macro data")

    def load_news(self, store_dir):
        items, ok, errs, skipped = fetch_news(self.cfg.news_feeds, self.cfg.user_agent,
                                              os.path.join(store_dir, "news_cache.json"), self.cfg.news_cache_s,
                                              self.now / 1000)
        self.news = {"items": items, "ok": ok, "errors": errs, "skipped": skipped}
        if skipped:
            self.skipped.append("News Filter: only {}/{} feeds succeeded: {}".format(ok, len(self.cfg.news_feeds), "; ".join(errs)))

    def signal_ctx(self, coin, decision_ms, c15, state):
        info = self.info(coin)
        if not info:
            return None
        # A late pass may manage past fills but cannot create orders in the past.
        if self.now - decision_ms >= BAR15_MS:
            return {"signal": {"trigger": False, "reasons": ["stale decision on catch-up"]}}
        sig = regime_and_trigger(coin, c15, self.cfg)
        if not sig.get("trigger"):
            return {"signal": sig}
        series = (self.macro or {}).get("series") or {}
        macro = macro_v2(series, decision_ms / 1000, self.cfg)
        rows, ok = self.funding_hist_signal(coin)
        fh, prem, z = funding_stats(rows, decision_ms, self.cfg)
        lv = sig.get("levels") or {}
        oi = float(info.get("openInterest") or 0)
        prev_oi = state.get("last_oi", {}).get(coin)
        prev_px = state.get("last_px", {}).get(coin)
        mk = float(info.get("markPx") or 0)
        oi_ch = oi / prev_oi - 1 if prev_oi else None
        px_ch = mk / prev_px - 1 if prev_px else None
        if prem is None and info.get("premium") not in (None, ""):
            prem = float(info["premium"])
        funding = funding_oi_v2(fh, prem, z, oi_ch, px_ch, lv.get("rsi"), self.cfg)
        news = None
        px, placed_ms = None, self.now
        tr = self.trades(coin)
        bk = BookSnapshot.from_hl(coin, self.book(coin))
        if bk and bk.time < self.now - MIN_MS:
            self.skipped.append(f"Executor: stale {coin} order book")
            bk = None
        whale = whale_score(coin, tr or [], bk, self.now, self.cfg) if tr is not None else (0, "whale n/a")
        if self.news and not self.news["skipped"]:
            news = news_check(coin, self.news["items"], self.now, self.cfg)
        if bk and bk.bids[0][0] > 0 and bk.asks[0][0] > bk.bids[0][0]:
            px = bk.asks[0][0]
            placed_ms = max(placed_ms, bk.time)
        return {"signal": sig, "macro": macro, "funding": funding, "whale": whale, "news": news,
                "order_px": px, "placed_ms": placed_ms, "info": info}


def daily_text(state, store):
    """Rebuild the session log from this data dir's trades.csv, in the v1 layout.

    v2 used to replace daily.md with a short stub, which dropped the session
    history the morning summary reads.
    """
    import desk as v1
    saved = (v1.STATE, v1.TRADES, v1.DAILY)
    captured = {}
    real_open = open

    def fake_open(path, mode="r", *a, **k):
        if os.path.realpath(path) == os.path.realpath(store.daily_p) and "w" in mode:
            class Buf:
                def write(self, text):
                    captured["text"] = text
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    return False
            return Buf()
        return real_open(path, mode, *a, **k)

    v1.STATE = store.state_p
    v1.TRADES = store.trades_p
    v1.DAILY = store.daily_p
    v1.open = fake_open
    try:
        v1.write_daily(state)
    finally:
        v1.STATE, v1.TRADES, v1.DAILY = saved
        if hasattr(v1, "open"):
            del v1.open
    text = captured.get("text")
    if not text or ("## Session " not in text and os.path.exists(store.trades_p)
                    and os.path.getsize(store.trades_p) > 0):
        raise RuntimeError("daily rebuild produced no session blocks")
    return text


def run_pass(data_dir, *, shadow=True, seed_from=None, now_ms=None, cfg=DEFAULT, allow_live=False, client=None):
    data_dir = os.path.realpath(data_dir)
    store = Store(data_dir, allow_live=allow_live and not shadow)
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    lock = open(os.path.join(data_dir, ".desk.lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return {"status": "locked", "detail": "another pass holds the lock"}
    try:
        if seed_from and not os.path.exists(store.state_p):
            shutil.copyfile(seed_from, os.path.join(data_dir, "seed_state.json"))
            with open(seed_from) as f:
                atomic_write_json(store.state_p, json.load(f))
        state = store.load_state()
        if state is None:
            state = engine.new_state(cfg, cst_str(now_ms))
        state = normalize_state(state, cfg)
        store.flush_rows(state)
        loaded = {"positions": [p["id"] for p in state["positions"]], "orders": [o["id"] for o in state["orders"]]}
        state["passes"] = state.get("passes", 0) + 1
        client = client or HLClient(cfg.user_agent)
        cache = CandleCache(client, os.path.join(data_dir, "cache"))
        report = {"engine": "desk_v2", "entry_model": cfg.entry_model,
                  "risk_limits": dict(cfg.risk_limits), "max_open": cfg.max_open,
                  "mode": "shadow" if shadow else "live", "pass_time_cst": cst_str(now_ms),
                  "loaded": loaded, "roles": {}, "signals": [], "events": [], "skipped": [], "notes": []}
        mv = LiveMarket(client, cache, cfg, now_ms, state, None)
        mv.load_macro(data_dir)
        mv.load_news(data_dir)
        try:
            info = mv.info_ = client.meta_ctx()
        except Exception as e:
            info = None
            report["skipped"].append("Market data: metaAndAssetCtxs failed ({})".format(type(e).__name__))
        if not info and not (state["positions"] or state["orders"]):
            raise HLUnavailable("Market data unavailable, retry pass")
        if state.get("v2_cursor_ms") is None:
            # Start a new journal at the most recent completed decision.
            # Any order still rests from observation time, never retroactively.
            state["v2_cursor_ms"] = state.get("last_pass_ms") or now_ms - now_ms % BAR15_MS - MIN_MS
        cursor0 = state["v2_cursor_ms"]
        events = engine.drive(state, now_ms, mv, cfg, [])
        if info:
            for coin in cfg.whitelist:
                if coin in info:
                    state.setdefault("last_oi", {})[coin] = float(info[coin].get("openInterest") or 0)
                    state.setdefault("last_px", {})[coin] = float(info[coin].get("markPx") or 0)
        marks = {c: float(info[c]["markPx"]) for c in cfg.whitelist if info and c in info}
        for acct, a in state["accounts"].items():
            if all(p["coin"] in marks for p in state["positions"] if p["acct"] == acct):
                mtm = account_mtm(state, acct, marks)
                a["mtm"] = mtm
                a["peak_mtm"] = max(a.get("peak_mtm", cfg.start_balance), mtm)
                a["max_dd_mtm"] = max(a.get("max_dd_mtm", 0), 1 - mtm / a["peak_mtm"])
        state["last_pass_ms"] = now_ms
        state["engine_version"] = "v2"
        if mv.macro and mv.macro.get("series"):
            s_ = mv.macro["series"]
            state["macro_cache"] = {"ms": mv.macro["ms"], "nq": s_.get("nq", []), "vix": s_.get("vix", []),
                                    "dxy": s_.get("dxy", []), "vix3m": s_.get("vix3m", []), "vvix": s_.get("vvix", []),
                                    "sources": mv.macro.get("sources")}
        store.commit(state, events)
        m = macro_v2((mv.macro or {}).get("series") or {}, now_ms / 1000, cfg)
        win_ok, win_det = entry_window_open(now_ms, cfg)
        report["roles"]["Macro Scout v2"] = [m[0], m[2], "BLOCK" if m[1] else "PASS"]
        report["roles"]["Macro sources"] = (mv.macro or {}).get("sources")
        report["roles"]["Entry window"] = ["OPEN" if win_ok else "CLOSED", win_det]
        report["roles"]["News Filter v2"] = "{} feeds ok, {} headlines total{}".format(
            mv.news["ok"], len(mv.news["items"]), " (ROLE_SKIPPED)" if mv.news["skipped"] else "")
        report["roles"]["ETF Flows"] = "dropped in v2"
        c15_by = {c: mv.bars_15m_closed(c, now_ms) for c in cfg.whitelist}
        for coin in cfg.whitelist:
            rt = regime_and_trigger(coin, c15_by, cfg) if c15_by[coin] else {"trigger": False, "reasons": ["no 15m data"]}
            report["signals"].append({"coin": coin, "regime_trigger_now": rt["trigger"], "why_not": rt["reasons"],
                                      "last_decision": state.get("v2_last_signals", {}).get(coin)})
        report["events"] = ["{} {} {} {} @ {:.6g} pnl {:+.4f}".format(e.get("acct", ""), e.get("coin", ""), e["event"],
                                                                   e.get("pos_id", ""), float(e.get("price") or 0),
                                                                   float(e.get("pnl") or 0)) for e in events]
        report["skipped"] += mv.skipped
        report["notes"] += mv.notes
        report["cursor_from_cst"] = cst_str(cursor0)
        report["open_positions"] = [{k: p.get(k) for k in ("id", "coin", "acct", "entry_px", "size_open", "stop", "tp1",
                                                           "tp2", "liq_px", "lev", "strategy", "funding", "tp1_done")}
                                    for p in state["positions"]]
        report["pending_orders"] = [{k: o.get(k) for k in ("id", "coin", "acct", "order_px", "size", "lev")} for o in state["orders"]]
        report["accounts"] = {k: {"equity": round(v["equity"], 4), "mtm": round(v.get("mtm", v["equity"]), 4)}
                              for k, v in state["accounts"].items()}
        report["hl_http"] = client.calls
        latest = now_ms - now_ms % BAR15_MS - BAR15_MS
        complete = all(c in marks and bars and int(bars[-1]["t"]) == latest for c, bars in c15_by.items())
        report["status"] = "ok" if complete else "degraded"
        store.write_last_pass(report)
        store.write_daily(daily_text(state, store))
        store.append_equity({"ms": now_ms, "ts_cst": cst_str(now_ms)[:16],
                             **{a: {"equity": round(v["equity"], 4), "mtm": round(v.get("mtm", v["equity"]), 4)}
                                for a, v in state["accounts"].items()}})
        return report
    except HLUnavailable as e:
        # Never persist an execution cursor past an outage. Retry from the
        # previous durable state so fills, stops and expiries are rechecked.
        return {"status": "error", "detail": str(e)}
    except Exception as e:
        traceback.print_exc()
        return {"status": "error", "detail": "{}: {}".format(type(e).__name__, e)}
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
