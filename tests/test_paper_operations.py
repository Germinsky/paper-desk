"""Regression tests for the on-disk v1 journal, paper passes and the dashboard."""
import csv
import json
from pathlib import Path

import pytest

from helpers import INFO, T0, bar, open_short
from paper_desk import engine, live
from paper_desk.config import MIN_MS
from paper_desk.risk import size_order
from paper_desk.store import COLS, Store, event_id, event_row
from replay_v2 import followup_series, utc


def test_restart_deduplicates_v2_events_under_legacy_header(tmp_path):
    journal = Store(str(tmp_path))
    event = dict(event="FILL_STOP", ts=T0, acct="5x", coin="BTC", pos_id="P243-5x",
                 price=101.0, size=1.0, pnl=-1.0, why="a, b")
    event["event_id"] = event_id(event)
    state = {"pending_rows": [event_row(event, {})]}
    with open(journal.trades_p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLS[:-1])
        w.writerow(["legacy"] + [""] * (len(COLS) - 2))
        w.writerow([state["pending_rows"][0][k] for k in COLS])
    assert journal.flush_rows(state) == 0
    assert state["pending_rows"] == []
    assert journal.existing_ids() == {event["event_id"]}
    with open(journal.trades_p, newline="") as f:
        first, second = csv.DictReader(f)
    assert first["ts_cst"] == "legacy" and first["event_id"] == ""
    assert second["reason"] == "a, b" and second["event_id"] == event["event_id"]


def test_partial_expiry_minute_cannot_fill(cfg):
    state = engine.new_state(cfg)
    o = size_order("5x", 5, INFO, "BTC", 100, 0.01, 150, T0 + 2500, "P1", cfg)
    state["orders"].append(o)
    candle = bar(T0 + cfg.order_ttl_min * MIN_MS, 100, 100.5, 100, 100)
    assert engine.process_order_bar(state, o, candle, cfg) == ([], "expired")
    assert not state["positions"]


class FakeClient:
    calls = {"cache_hits": 0}

    def meta_ctx(self):
        return {"BTC": dict(INFO, markPx=101)}

    def funding(self, *args):
        return []

    def candles_raw(self, coin, iv, start, end):
        if iv == "15m":
            return [dict(bar(T0 - 15 * MIN_MS, 100, 101, 99, 100), T=T0 - 1)]
        if self.failure == "timeout":
            raise TimeoutError
        if self.failure == "behind":
            return [bar(T0 - MIN_MS, 100, 100, 100, 100)]
        return [bar(T0, 100, 102, 99, 101)]


@pytest.mark.parametrize("failure", ["timeout", "behind"])
def test_failed_execution_feed_never_skips_a_stop(tmp_path, cfg, monkeypatch, failure):
    monkeypatch.setattr(live, "fetch_macro", lambda *a: ({}, {}))
    monkeypatch.setattr(live, "fetch_news", lambda *a: ([], 2, [], False))
    cfg = cfg.with_(whitelist=("BTC",))
    state, p = open_short(cfg)
    state["v2_cursor_ms"] = T0
    store = Store(str(tmp_path))
    store.commit(state, [])
    client = FakeClient()
    client.failure = failure
    def run():
        return live.run_pass(str(tmp_path), cfg=cfg, now_ms=T0 + MIN_MS, client=client)
    assert run()["status"] == "error"
    assert store.load_state() == state
    assert not Path(store.last_p).exists()
    client.failure = None
    result = run()
    assert result["status"] == "ok"
    assert "FILL_STOP" in result["events"][0]
    assert not store.load_state()["positions"]
    assert not run()["events"]
    assert len(store.existing_ids()) == 1


def test_dashboard_writes_same_snapshot_in_both_directories(tmp_path, monkeypatch):
    import ui_build
    monkeypatch.setattr(ui_build, "DIR", str(tmp_path))
    monkeypatch.setattr(ui_build, "UI", str(tmp_path / "ui"))
    data = {"generated_ms": T0, "last_pass_ms": T0, "center": "flat"}
    for name in ("site", "ui"):
        (tmp_path / name).mkdir()
    ui_build.write_dashboard(data)
    for name in ("site", "ui"):
        output = tmp_path / name
        assert json.loads((output / "data.json").read_text()) == data
        html = (output / "index.html").read_text()
        assert json.dumps(data) in html
        assert "/*__DATA__*/null" not in html


def test_followup_requires_macro_coverage_and_excludes_future():
    times = [[utc(f"2026-12-{day}T14:30:00") // 1000, 100] for day in (17, 18, 21, 22, 23, 24, 28, 29)]
    series = dict.fromkeys(("nq", "vix", "vix3m", "dxy"), times)
    assert len(followup_series(series)["nq"]) == 7
    with pytest.raises(ValueError, match="vix"):
        followup_series(dict(series, vix=times[:-2]))


def test_partial_candles_are_not_reused_after_failed_refresh(tmp_path):
    from paper_desk.adapters.hyperliquid import CandleCache

    class Client:
        calls = {"cache_hits": 0}
        rows = [bar(T0, 100, 101, 99, 100)]

        def candles_raw(self, *args):
            return self.rows

    client = Client()
    cache = CandleCache(client, str(tmp_path))
    assert cache.candles("BTC", "1m", T0, T0 + 1000)
    client.rows = []
    assert not cache.candles("BTC", "1m", T0, T0 + MIN_MS)


def test_first_pass_observes_last_close_and_does_not_repeat(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(live, "fetch_macro", lambda *a: ({}, {}))
    monkeypatch.setattr(live, "fetch_news", lambda *a: ([], 2, [], False))
    cfg = cfg.with_(whitelist=("BTC",))
    now = T0 + 4 * MIN_MS
    client = FakeClient()
    for _ in range(2):
        result = live.run_pass(str(tmp_path), cfg=cfg, now_ms=now, client=client)
        assert result["status"] == "ok"
        assert result["signals"][0]["last_decision"]["decision_ms"] == T0
    assert Store(str(tmp_path)).load_state()["last_eval"] == {"BTC": T0 - 15 * MIN_MS}
