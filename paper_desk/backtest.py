"""Backtest on the SAME engine.drive() as live. In-memory data only (no network, no disk writes)."""
from __future__ import annotations

import bisect

from . import engine
from .config import BAR15_MS, DEFAULT, MIN_MS
from .models import normalize_state
from .signals import funding_oi_v2, funding_stats, macro_v2, regime_and_trigger


class HistMarket(engine.MarketView):
    """c1: {coin: [1m bars]}, c15: {coin: [15m bars]}, funding: {coin: [rows]}, macro: series dict,
    info: {coin: {szDecimals, maxLeverage, marginTable}}. Decisions use only bars closed by decision time."""
    def __init__(self, c1, c15, funding, macro, info, cfg=DEFAULT):
        self.c1, self.c15, self.f, self.macro, self.info_, self.cfg = c1, c15, funding, macro, info, cfg
        self.t1 = {c: [int(b["t"]) for b in v] for c, v in c1.items()}
        self.t15 = {c: [int(b["t"]) for b in v] for c, v in c15.items()}
        self.f = {c: sorted(v, key=lambda r: int(r["time"])) for c, v in funding.items()}
        self.ft = {c: [int(r["time"]) for r in v] for c, v in self.f.items()}
        self.lookback = 1300

    def bars_1m(self, coin, start_ms, end_ms):
        ts = self.t1.get(coin, [])
        return self.c1.get(coin, [])[bisect.bisect_left(ts, start_ms - MIN_MS):
                                     bisect.bisect_right(ts, end_ms - MIN_MS)]

    def bars_15m_closed(self, coin, upto_close_ms):
        ts = self.t15.get(coin, [])
        i = bisect.bisect_right(ts, upto_close_ms - BAR15_MS)
        return self.c15[coin][max(0, i - self.lookback):i]

    def funding_rows(self, coin, start_ms, end_ms):
        ts = self.ft.get(coin, [])
        return self.f.get(coin, [])[bisect.bisect_left(ts, start_ms):bisect.bisect_right(ts, end_ms)], True

    def info(self, coin):
        return self.info_.get(coin)

    def timeout_quote(self, coin, at_ms, size, last_close):
        return last_close, self.cfg.min_taker_slip + self.cfg.timeout_penalty_slip, "backtest: 1m close + penalty"

    def signal_ctx(self, coin, decision_ms, c15, state):
        info = self.info(coin)
        if not info:
            return None
        sig = regime_and_trigger(coin, c15, self.cfg)
        macro = macro_v2(self.macro or {}, decision_ms / 1000, self.cfg)
        i = bisect.bisect_right(self.ft.get(coin, []), decision_ms)
        recent = self.f.get(coin, [])[max(0, i - self.cfg.funding_z_window_h):i]
        fh, prem, z = funding_stats(recent, decision_ms, self.cfg)
        lv = sig.get("levels") or {}
        funding = funding_oi_v2(fh, prem, z, None, None, lv.get("rsi"), self.cfg)
        # whale/L2/CVD and news have no historical record: neutral (0), same for every run
        return {"signal": sig, "macro": macro, "funding": funding, "whale": None, "news": None,
                "order_px": float(lv.get("close") or 0), "info": info}


def run_backtest(start_ms, end_ms, market: HistMarket, cfg=DEFAULT, state=None, chunk_ms=None):
    """Run [start_ms, end_ms]. chunk_ms=None runs one shot (backtest); an int advances in chunks (live cadence)."""
    st = state if state is not None else engine.new_state(cfg)
    st = normalize_state(st, cfg)
    st["v2_cursor_ms"] = start_ms
    log = []
    if chunk_ms is None:
        engine.drive(st, end_ms, market, cfg, log)
    else:
        t = start_ms
        while t < end_ms:
            t = min(end_ms, t + chunk_ms)
            engine.drive(st, t, market, cfg, log)
    return st, log
