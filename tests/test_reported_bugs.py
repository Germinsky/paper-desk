"""The 6 bugs Paper Desk reported, as regression tests."""
from datetime import datetime
from zoneinfo import ZoneInfo

from helpers import INFO, T0, bar, open_short

from paper_desk import engine
from paper_desk.config import CST, liq_distance_short, stop_is_safe
from paper_desk.risk import cooldown_until, size_order
from paper_desk.signals import closed_daily_bars, whale_score

ET = ZoneInfo("America/New_York")


def test_bug1_40x_stop_always_before_liquidation(cfg):
    for stop_pct in (0.01, 0.015, 0.02):
        o = size_order("40x", 40, INFO, "BTC", 45000.0, stop_pct, 150.0, T0, "P1-40x", cfg)
        assert o["lev"] < 40
        assert stop_is_safe(stop_pct, o["lev"], o["tier_lev"], cfg.stop_liq_buf)
        engine.fill_entry(o, T0, cfg)
        assert o["stop"] * (1 + cfg.stop_liq_buf) < o["liq_px"]
    assert 0.012 < liq_distance_short(40, 40) < 0.0125   # v1: 40x liq only ~1.23% away


def test_bug1_5x_not_capped(cfg):
    o = size_order("5x", 5, INFO, "BTC", 45000.0, 0.02, 150.0, T0, "P1-5x", cfg)
    assert o["lev"] == 5


def _night():
    return int(datetime(2026, 12, 15, 21, 0, tzinfo=CST).timestamp() * 1000)


def test_bug2_whale_negative_score_kept(cfg):
    trades = [{"time": T0 - 60_000, "px": "100", "sz": "2000", "side": "B"}]   # big buyer
    w, det = whale_score("BTC", trades, None, T0, cfg)
    assert w == -1
    st = engine.new_state(cfg)
    sig = {"trigger": True, "levels": {"close": 100.0, "stop_pct": 0.01, "rsi": 50.0}}
    ctx = {"macro": (1, False, ""), "funding": (0, None, ""), "whale": (-1, det), "news": None,
           "order_px": 100.0, "info": INFO}
    evs, rep = engine.evaluate_coin(st, "BTC", _night(), sig, ctx, {}, cfg)
    assert rep["score"] == 0 and rep["result"] == "GATED"


def test_bug3_cooldown_anchored_to_exit_ms(cfg):
    st, p = open_short(cfg)
    engine.manage_bar(st, p, bar(T0 + 600_000, 100, 101.5, 99.9, 101), cfg, 0.0003)
    assert p["status"] == "closed" and p["exit_evt"] == "FILL_STOP"
    engine.close_position(st, p, cfg)
    assert st["cooldown"]["5x:BTC"] == p["exit_ms"] + 60 * 60_000
    assert cooldown_until(p["exit_ms"], cfg) == p["exit_ms"] + 3_600_000


def test_bug4_entry_candle_is_managed(cfg):
    st = engine.new_state(cfg)
    o = size_order("5x", 5, INFO, "BTC", 100.0, 0.01, 150.0, T0, "P1-5x", cfg)
    st["orders"].append(o)
    evs, outcome = engine.process_order_bar(st, o, bar(T0, 99.9, 101.5, 99.8, 100.2), cfg)
    assert outcome == "filled"
    assert [e["event"] for e in evs] == ["FILL_ENTRY", "FILL_STOP"]
    assert st["positions"] == []


def test_bug4_historical_stop_uses_fixed_slip(cfg):
    st, p = open_short(cfg)
    evs = engine.manage_bar(st, p, bar(T0 + 60_000, 100, 101.2, 99.9, 101), cfg, cfg.hist_stop_slip)
    assert evs[0]["event"] == "FILL_STOP"
    assert abs(evs[0]["price"] - p["stop"] * (1 + cfg.hist_stop_slip)) < 1e-9


def test_bug5_macro_drops_unclosed_today_bar_before_1615_et(cfg):
    def d(day):
        return int(datetime(2026, 12, day, 9, 30, tzinfo=ET).timestamp())
    series = [(d(14), 100.0), (d(15), 101.0), (d(16), 99.0)]
    noon = datetime(2026, 12, 16, 12, 0, tzinfo=ET).timestamp()
    evening = datetime(2026, 12, 16, 17, 0, tzinfo=ET).timestamp()
    assert [v for _, v in closed_daily_bars(series, noon)] == [100.0, 101.0]
    assert [v for _, v in closed_daily_bars(series, evening)] == [100.0, 101.0, 99.0]


def test_bug6_no_trailing_before_tp1_and_full_2r_tp2(cfg):
    st, p = open_short(cfg, stop_pct=0.01)
    stop0 = p["stop"]
    R = p["entry_px"] * 0.01
    assert abs((p["entry_px"] - p["tp2"]) / R - 2.0) < 1e-9
    engine.manage_bar(st, p, bar(T0 + 60_000, 100, 100.2, 99.3, 99.5), cfg, 0.0003)
    assert p["stop"] == stop0 and not p["tp1_done"]


def test_bug6_trailing_after_tp1(cfg):
    st, p = open_short(cfg, stop_pct=0.01)
    engine.manage_bar(st, p, bar(T0 + 60_000, 100, 100.1, 98.9, 99.0), cfg, 0.0003)
    assert p["tp1_done"]
    assert p["stop"] <= p["entry_px"]
    before = p["stop"]
    engine.manage_bar(st, p, bar(T0 + 120_000, 99.0, 99.0, 98.2, 98.3), cfg, 0.0003)
    assert p["status"] == "closed" or p["stop"] < before
