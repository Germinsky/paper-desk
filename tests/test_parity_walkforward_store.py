"""Live/backtest parity on the shared engine, walk-forward purge gaps, store crash-safety, adapters, shadow guards."""
import copy
import csv
import math
import os
import random
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from helpers import INFO, T0

from paper_desk.backtest import HistMarket, run_backtest
from paper_desk.config import CST
from paper_desk.store import LIVE_DIR, Store
from paper_desk.walkforward import check_no_leakage, required_purge_ms, walk_forward_splits

M = 60_000
ET = ZoneInfo("America/New_York")


from realdata import ABL, real_data, synthetic_parity_data


def _macro():
    mk = lambda vals: [(int(datetime(2026, 12, 1 + i, 9, 30, tzinfo=ET).timestamp()), v) for i, v in enumerate(vals)]
    return {"nq": mk([100 - 0.3 * i for i in range(14)]),
            "vix": mk([20 + 0.2 * i for i in range(14)]),
            "vix3m": mk([19] * 14), "dxy": mk([100 + 0.1 * i for i in range(14)])}


INFO4 = {c: dict(INFO, szDecimals=3) for c in ("BTC", "ETH", "SOL", "XRP")}


def _sig(log):
    return [(e["event"], e.get("pos_id"), e.get("acct"), e.get("coin"), e.get("ts"), round(float(e.get("price") or 0), 10),
             round(float(e.get("size") or 0), 10), round(float(e.get("fee") or 0), 12), round(float(e.get("pnl") or 0), 12),
             e.get("funding")) for e in log]


@pytest.mark.parametrize("make_data", [synthetic_parity_data] + ([real_data] if (ABL / "BTC_15m_50d.json").exists() else []))
def test_live_backtest_parity(cfg, make_data):
    start, end, c1, c15, fund = make_data()
    mk = lambda: HistMarket(copy.deepcopy(c1), copy.deepcopy(c15), copy.deepcopy(fund), _macro(), INFO4, cfg)
    st_bt, log_bt = run_backtest(start, end, mk(), cfg)
    st_live, log_live = run_backtest(start, end, mk(), cfg, chunk_ms=30 * M)
    assert _sig(log_bt) == _sig(log_live)
    assert st_bt["accounts"] == st_live["accounts"]
    assert st_bt["closed"] == st_live["closed"]
    assert st_bt["cooldown"] == st_live["cooldown"]
    assert st_bt["positions"] == st_live["positions"] and st_bt["orders"] == st_live["orders"]
    st_odd, log_odd = run_backtest(start, end, mk(), cfg, chunk_ms=30 * M + 17_000)
    assert _sig(log_bt) == _sig(log_odd)
    assert len([e for e in log_bt if e["event"] == "FILL_ENTRY"]) > 0, "synthetic data should produce trades"


def test_walkforward_purge_gap(cfg):
    day = 86_400_000
    splits = walk_forward_splits(0, 50 * day, 15 * day, 5 * day, cfg)
    assert splits
    for s in splits:
        assert check_no_leakage(s, cfg)
        assert s["test"][0] - s["train"][1] >= required_purge_ms(cfg)
    assert required_purge_ms(cfg) == int(4 * 3_600_000 + 30 * M + 15 * M)
    with pytest.raises(ValueError):
        walk_forward_splits(0, 50 * day, 15 * day, 5 * day, cfg, purge_ms=3_600_000)


def _rows(s):
    with open(s.trades_p, newline="") as f:
        return list(csv.DictReader(f))


def test_store_refuses_live_dir_and_dedups_crash_replay(tmp_path):
    with pytest.raises(PermissionError):
        Store(LIVE_DIR)
    s = Store(str(tmp_path))
    st = {"accounts": {"5x": {"equity": 150.0}}, "pending_rows": []}
    ev = [{"event": "FILL_ENTRY", "pos_id": "P1-5x", "acct": "5x", "coin": "BTC", "ts": T0, "price": 100.0, "size": 1.0,
           "fee": 0.01, "slip": 0.0001, "pnl": -0.01}]
    s.commit(st, ev)
    assert len(_rows(s)) == 1
    # crash after the append but before pending_rows was cleared -> replay must not duplicate
    st2 = s.load_state()
    st2["pending_rows"] = [dict(r) for r in _rows(s)]
    s.flush_rows(st2)
    assert len(_rows(s)) == 1


def test_store_atomic_state(tmp_path):
    s = Store(str(tmp_path))
    s.commit({"accounts": {}, "x": 1}, [])
    assert s.load_state()["x"] == 1
    assert not [p for p in os.listdir(tmp_path) if p.endswith(".tmp")]


def test_candle_cache_gap_tolerant(tmp_path):
    from paper_desk.adapters.hyperliquid import CandleCache

    class C:
        def __init__(s):
            s.n = 0
            s.calls = {"cache_hits": 0}

        def candles_raw(s, coin, iv, a, b):
            s.n += 1
            ts = list(range(a - a % M, b + 1, M))
            if s.n == 2 and len(ts) > 3:
                ts = ts[:2] + ts[3:]
            return [{"t": t, "T": t + M - 1, "o": 1, "h": 1, "l": 1, "c": 1} for t in ts]
    cc = CandleCache(C(), str(tmp_path))
    cc.candles("BTC", "1m", 0, 10 * M)
    b = cc.candles("BTC", "1m", 0, 20 * M)
    assert [x["t"] for x in b] == list(range(0, 21 * M, M))


FEED = (b"<rss><channel><item><title>Fed holds</title><pubDate>Wed, 9 Dec 2026 19:00:00 GMT</pubDate></item>"
        b"<item><title>No tz</title><pubDate>Wed, 09 Dec 2026 19:00:00</pubDate></item></channel></rss>")


def test_news_parse_aware_and_skip_rule():
    from paper_desk.adapters.news import fetch_news, parse_feed
    items = parse_feed(FEED, "x")
    assert len(items) == 2 and all(i["time"].endswith("+00:00") for i in items)

    def getter(u, ua):
        if "bad" in u:
            raise OSError("down")
        return FEED
    _, ok, errs, skipped = fetch_news(["https://bad1/x", "https://bad2/x", "https://good/x"], "ua", getter=getter)
    assert ok == 1 and skipped
    _, ok, errs, skipped = fetch_news(["https://bad1/x", "https://good/x", "https://good2/x"], "ua", getter=getter)
    assert ok == 2 and not skipped


def test_cboe_csv_parse():
    from paper_desk.adapters.macro import parse_cboe_csv
    s = parse_cboe_csv("DATE,OPEN,HIGH,LOW,CLOSE\n12/15/2026,23.7,25.5,22.8,25.4\n12/16/2026,24.4,25.3,23.2,23.77\n")
    assert [v for _, v in s] == [25.4, 23.77]
    assert parse_cboe_csv("DATE,VVIX\n12/16/2026,99.89\n")[0][1] == 99.89


def test_shadow_cli_refuses_live_dir():
    r = subprocess.run([sys.executable, os.path.join(LIVE_DIR, "desk_v2.py"), "--shadow", "--data-dir", LIVE_DIR],
                       capture_output=True, text=True)
    assert r.returncode == 2 and "refusing" in r.stderr
