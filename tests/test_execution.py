"""Risk limits, passive execution, data quality and delayed paper passes."""
from datetime import datetime

import pytest

from helpers import INFO, T0, bar, open_short
from paper_desk import engine
from paper_desk.backtest import HistMarket
from paper_desk.config import BAR15_MS, CST, MIN_MS, ORIGINAL_V2
from paper_desk.live import LiveMarket, daily_text
from paper_desk.risk import entry_limit, size_order
from paper_desk.store import Store
from replay_v2 import quarter_hours


@pytest.mark.parametrize("acct,lev,budget", [("5x", 5, 0.75), ("40x", 40, 1.5)])
def test_stop_budget_includes_costs_and_lot_rounding(cfg, acct, lev, budget):
    def make(stop):
        return size_order(acct, lev, INFO, "BTC", 60000, stop, 150, T0, "P1", cfg)
    small, wide = make(.01), make(.02)
    assert 0 < wide["size"] < small["size"]
    for o in (small, wide):
        assert o["size"] * 1e5 / 2 == pytest.approx(round(o["size"] * 1e5 / 2))
        assert o["margin"] <= cfg.margin_frac * 150
        st = engine.new_state(cfg)
        engine.book(st, o, engine.fill_entry(o, T0, cfg), cfg)
        engine.manage_bar(st, o, bar(T0, 60000, o["stop"], 60000, 60000), cfg, cfg.hist_stop_slip)
        assert 0 < -o["realized"] <= o["planned_stop_loss"] <= budget
    assert size_order(acct, lev, INFO, "BTC", 60000, .02, 15, T0, "P2", cfg) is None


def test_improved_entry_is_never_below_ask(cfg):
    lv = {"close": 60000, "atr": 201}
    assert entry_limit(60001, lv, INFO, cfg) == 60101
    assert entry_limit(60200, lv, INFO, cfg) == 60200
    assert entry_limit(60001, lv, INFO, ORIGINAL_V2) == 60001


def test_fill_bar_low_before_entry_cannot_pay_a_profit(cfg):
    st = engine.new_state(cfg)
    o = size_order("5x", 5, INFO, "BTC", 100, .01, 150, T0, "P1", cfg)
    st["orders"].append(o)
    evs, _ = engine.process_order_bar(st, o, bar(T0, 98, 100.1, 97, 100), cfg)
    assert [e["event"] for e in evs] == ["FILL_ENTRY"]
    assert not o["tp1_done"] and o["low_since"] == o["entry_px"]


def test_passive_cover_requires_later_trade_through(cfg):
    st, p = open_short(cfg)
    t = T0 + 224 * MIN_MS
    assert not engine.manage_bar(st, p, bar(t, 100, 100.2, 99.5, 100), cfg, cfg.hist_stop_slip)
    bid = p["cover_limit"]
    assert 99.5 < bid < 100
    assert not engine.manage_bar(st, p, bar(t + MIN_MS, 100, 100.2, bid, 100), cfg, cfg.hist_stop_slip)
    e, = engine.manage_bar(st, p, bar(t + 2 * MIN_MS, 100, 100.2, 99.5, 100), cfg, cfg.hist_stop_slip)
    assert e["event"] == "FILL_TIMEOUT" and e["maker"]
    assert e["fee"] == pytest.approx(e["price"] * e["size"] * cfg.fee_maker)
    assert e["price"] == pytest.approx(bid * (1 + cfg.maker_slip))
    assert p["size_open"] == p["margin_locked"] == 0


def test_adverse_price_precedes_resting_cover_and_gap_can_liquidate(cfg):
    for gap in (True, False):
        st, p = open_short(cfg)
        p["cover_limit"] = 99.9
        op = p["liq_px"] + 1 if gap else 100
        e, = engine.manage_bar(st, p, bar(T0, op, max(op, p["stop"]), 98, 99), cfg, cfg.hist_stop_slip)
        assert e["event"] == ("LIQUIDATED" if gap else "FILL_STOP")


def test_preexisting_order_keeps_original_timeout_policy(cfg):
    st, p = open_short(ORIGINAL_V2)
    p.pop("passive_exit_min")
    engine.manage_bar(st, p, bar(T0 + 230 * MIN_MS, 100, 100, 99.9, 100), cfg, cfg.hist_stop_slip)
    assert "cover_limit" not in p


def test_no_retroactive_live_entry_or_missing_book_fallback(cfg, monkeypatch):
    d = int(datetime(2026, 12, 15, 21, tzinfo=CST).timestamp() * 1000)
    now = d + 5 * MIN_MS + 100
    st = engine.new_state(cfg)
    market = LiveMarket(None, None, cfg, now, st, {"BTC": INFO})
    stale = market.signal_ctx("BTC", d - BAR15_MS, {}, st)
    assert not stale["signal"]["trigger"]
    sig = dict(trigger=True, levels=dict(close=100, stop_pct=.01, atr=.1, rsi=50))
    monkeypatch.setattr("paper_desk.live.regime_and_trigger", lambda *args: sig)
    market.funding_hist_signal = lambda c: ([dict(time=d, fundingRate=.0001, premium=.001)], True)
    market.trades = lambda c: None
    market.book = lambda c: None
    ctx = market.signal_ctx("BTC", d, {}, st)
    _, rep = engine.evaluate_coin(st, "BTC", d, sig, ctx, {}, cfg)
    assert "No executable ask" in rep["blocks"] and not st["orders"]
    market.book = lambda c: dict(time=now + 30, levels=[[dict(px=99.9, sz=1)], [dict(px=100, sz=1)]])
    ctx = market.signal_ctx("BTC", d, {}, st)
    evs, _ = engine.evaluate_coin(st, "BTC", d, sig, ctx, {}, cfg)
    o = st["orders"][0]
    assert o["placed_ms"] == now + 30 == evs[0]["ts"]
    assert engine.first_eligible_bar(o) == d + 6 * MIN_MS
    assert engine.process_order_bar(st, o, bar(d + 5 * MIN_MS, 100, 102, 100, 100), cfg) == ([], None)


def test_duplicate_funding_and_future_rows(cfg):
    st, p = open_short(cfg)
    r = dict(time=T0 + 1, fundingRate=.0001)
    later = dict(time=T0 + 3, fundingRate=.0002)
    m = HistMarket({}, {}, {"BTC": [later, r, r]}, {}, {})
    rows, ok = m.funding_rows("BTC", T0, T0 + 2)
    assert ok and later not in rows
    engine.apply_funding(p, rows, T0 + 2)
    assert p["funding"] == pytest.approx(.0001 * p["entry_px"] * p["size"])


def test_replay_drops_incomplete_bars():
    minutes = [dict(t=i * MIN_MS, o=10, h=11, l=9, c=10) for i in range(30) if i != 1]
    assert [r["t"] for r in quarter_hours(minutes)] == [BAR15_MS]


def test_empty_shadow_can_write_daily_report(cfg, tmp_path):
    assert "Paper Desk daily log" in daily_text(engine.new_state(cfg), Store(str(tmp_path)))


def test_budget_starts_with_market_requests():
    from paper_desk.adapters.hyperliquid import HLClient
    now = [100.0]
    client = HLClient("test", budget_s=10, clock=lambda: now[0], transport=lambda *args: {"ok": True})
    now[0] += 120  # slow external data sources
    assert client.post({}) == {"ok": True}
    now[0] += 4
    assert client.budget_left() == 6


def test_rebound_needs_fresh_btc_hour(cfg):
    from paper_desk.signals import regime_and_trigger
    from realdata import synthetic_parity_data

    _, _, _, bars, _ = synthetic_parity_data()
    assert regime_and_trigger("ETH", bars, cfg)["trigger"]
    assert not regime_and_trigger("ETH", dict(bars, BTC=bars["BTC"][:-1]), cfg)["trigger"]
    missing = bars["BTC"][:-3] + bars["BTC"][-2:]
    assert not regime_and_trigger("ETH", dict(bars, BTC=missing), cfg)["trigger"]
    up = [dict(b, c=200 - float(b["c"])) for b in bars["BTC"]]
    assert not regime_and_trigger("ETH", dict(bars, BTC=up), cfg)["trigger"]


@pytest.mark.parametrize("close,fast,slow,ok", [(100,99,101,True), (99,99,101,False),
                                                 (101,99,101,False), (100,101,99,False)])
def test_rebound_band(close, fast, slow, ok):
    from paper_desk.signals import rebound_trigger
    assert rebound_trigger(dict(close=close, ema20=fast, ema50=slow)) is ok


def test_revised_entry_model_does_not_bypass_risk_gates(cfg):
    ts = int(datetime(2026, 12, 15, 21, tzinfo=CST).timestamp() * 1000)
    st = engine.new_state(cfg)
    sig = dict(trigger=True, levels=dict(close=100, stop_pct=.01, atr=.1, rsi=50))
    ctx = dict(macro=(1, False, "ok"), funding=(0, "crowded shorts", "blocked"), info=INFO, order_px=100)
    _, rep = engine.evaluate_coin(st, "BTC", ts, sig, ctx, {}, cfg)
    assert "Squeeze Gate: crowded shorts" in rep["blocks"] and not st["orders"]
    ctx["funding"] = (0, None, "")
    for coin in ("BTC", "ETH", "SOL"):
        engine.evaluate_coin(st, coin, ts, sig, ctx, {}, cfg)
    for acct in cfg.account_map:
        mine = [o for o in st["orders"] if o["acct"] == acct]
        assert [o["coin"] for o in mine] == ["BTC", "ETH"]
        assert all(o["entry_model"] == "rebound" for o in mine)
