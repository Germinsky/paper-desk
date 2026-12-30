"""Instance-scoped Hyperliquid public info client. Read-only, no keys, never places orders."""
from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request

HL_INFO = "https://api.hyperliquid.xyz/info"
IV_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}


class HLUnavailable(Exception):
    """HL request gave up (retries exhausted or per-run time budget spent)."""


class HLClient:
    """Throttled, retrying client with a PER-RUN time budget (no import-time clock)."""

    def __init__(self, user_agent, min_gap_s=0.7, budget_s=55.0, transport=None, clock=time.time, sleep=time.sleep):
        self.ua = user_agent
        self.min_gap_s = min_gap_s
        self.budget_s = budget_s
        self.clock = clock
        self.sleep = sleep
        self.transport = transport or self._http
        self.t0 = None  # start the HL budget on the first request, after macro/news I/O
        self.last = 0.0
        self.calls = {"n": 0, "ok": 0, "retries": 0, "r429": 0, "r5xx": 0, "net": 0, "failed": 0, "cache_hits": 0}

    def budget_left(self):
        if self.t0 is None:
            return self.budget_s
        return self.budget_s - (self.clock() - self.t0)

    def _http(self, payload, timeout):
        req = urllib.request.Request(HL_INFO, data=json.dumps(payload).encode(),
                                     headers={"User-Agent": self.ua, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def post(self, payload, timeout=12, backoff=(2, 4, 8, 16)):
        if self.t0 is None:
            self.t0 = self.clock()
        last = None
        for k in range(len(backoff) + 1):
            left = self.budget_left()
            if left < 2:
                raise HLUnavailable("HL time budget spent ({:.0f}s); last error: {}".format(self.budget_s, last))
            gap = self.min_gap_s - (self.clock() - self.last)
            if gap > 0:
                self.sleep(gap)
            self.calls["n"] += 1
            self.last = self.clock()
            retry_after = None
            try:
                out = self.transport(payload, max(3, min(timeout, left - 1)))
                self.calls["ok"] += 1
                return out
            except urllib.error.HTTPError as e:
                last = "HTTP {}".format(e.code)
                if e.code == 429:
                    self.calls["r429"] += 1
                elif 500 <= e.code < 600:
                    self.calls["r5xx"] += 1
                else:
                    self.calls["failed"] += 1
                    raise
                try:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    retry_after = float(ra) if ra else None
                except (TypeError, ValueError):
                    retry_after = None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
                last = "{}: {}".format(type(e).__name__, getattr(e, "reason", e))
                self.calls["net"] += 1
            if k == len(backoff):
                break
            delay = max(retry_after or 0, backoff[k] * random.uniform(0.75, 1.25))
            if delay > self.budget_left() - 3:
                break
            self.calls["retries"] += 1
            self.sleep(delay)
        self.calls["failed"] += 1
        raise HLUnavailable("{} gave up ({})".format(payload.get("type"), last))

    # ---- typed helpers
    def meta_ctx(self):
        m, ctxs = self.post({"type": "metaAndAssetCtxs"})
        tables = {t[0]: t[1] for t in m.get("marginTables", [])}
        return {a["name"]: {"szDecimals": a["szDecimals"], "maxLeverage": a["maxLeverage"],
                            "marginTable": tables.get(a.get("marginTableId")), **c}
                for a, c in zip(m["universe"], ctxs)}

    def candles_raw(self, coin, interval, start_ms, end_ms):
        return self.post({"type": "candleSnapshot",
                          "req": {"coin": coin, "interval": interval, "startTime": int(start_ms), "endTime": int(end_ms)}})

    def funding(self, coin, start_ms, end_ms=None):
        out, s = [], int(start_ms)
        while True:
            p = {"type": "fundingHistory", "coin": coin, "startTime": s}
            if end_ms:
                p["endTime"] = int(end_ms)
            chunk = self.post(p)
            if not chunk:
                break
            out += chunk
            if len(chunk) < 500:
                break
            s = int(chunk[-1]["time"]) + 1
        return out

    def book(self, coin):
        """l2Book or None when either side is empty."""
        d = self.post({"type": "l2Book", "coin": coin})
        if not d or len(d.get("levels") or []) < 2 or not d["levels"][0] or not d["levels"][1]:
            return None
        return d

    def recent_trades(self, coin):
        return self.post({"type": "recentTrades", "coin": coin}) or []


class CandleCache:
    """On-disk candle cache keyed per coin/interval, tolerant of gaps (a gap triggers a full refetch of the
    requested window and the gap is reported rather than silently bridged)."""

    def __init__(self, client: HLClient, cache_dir: str):
        self.client = client
        self.dir = cache_dir

    def _path(self, coin, iv):
        return os.path.join(self.dir, "{}_{}.json".format(coin, iv))

    def _load(self, coin, iv):
        try:
            with open(self._path(coin, iv)) as f:
                return {int(c["t"]): c for c in json.load(f).get("bars", [])}
        except Exception:
            return {}

    def _save(self, coin, iv, bars):
        os.makedirs(self.dir, exist_ok=True)
        p = self._path(coin, iv)
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"coin": coin, "interval": iv, "bars": [bars[t] for t in sorted(bars)]}, f)
        os.replace(tmp, p)

    @staticmethod
    def gaps(bars_sorted, iv_ms):
        return [(a, b) for a, b in zip(bars_sorted, bars_sorted[1:]) if b - a != iv_ms]

    def candles(self, coin, interval, start_ms, end_ms, keep_ms=None):
        iv = IV_MS[interval]
        start_ms, end_ms = int(start_ms), int(end_ms)
        bars = self._load(coin, interval)
        lo = start_ms - start_ms % iv
        in_win = sorted(t for t in bars if lo <= t <= end_ms)
        usable = bool(in_win) and in_win[0] <= lo and not self.gaps(in_win, iv)
        if usable:
            fetch_from = in_win[-1]
            self.client.calls["cache_hits"] += 1
        else:
            fetch_from = lo
        new = self.client.candles_raw(coin, interval, fetch_from, end_ms) or []
        for c in new:
            bars[int(c["t"])] = c
        in_win = sorted(t for t in bars if lo <= t <= end_ms)
        if usable and self.gaps(in_win, iv):
            new = self.client.candles_raw(coin, interval, lo, end_ms) or []
            for c in new:
                bars[int(c["t"])] = c
        if keep_ms:
            cut = end_ms - keep_ms
            bars = {t: c for t, c in bars.items() if t >= min(cut, lo)}
        # An unfinished candle may change before close. It cannot be a fill
        # source if a subsequent refresh returns an empty or partial result.
        self._save(coin, interval, {t: c for t, c in bars.items() if t + iv <= end_ms})
        return [bars[t] for t in sorted(bars) if lo <= t <= end_ms]
