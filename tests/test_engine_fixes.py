"""P0/P1/P2 engine fixes: funding cursor, liquidation cap, TP1 margin release, TTL, fees, timeouts."""
from helpers import INFO, T0, bar, open_short

from paper_desk import engine
from paper_desk.risk import size_order

H = 3_600_000


def rows(*pairs):
    return [{"time": t, "fundingRate": str(r), "coin": "BTC"} for t, r in pairs]


def test_funding_failed_fetch_does_not_advance_cursor(cfg):
    st, p = open_short(cfg)
    fu = p["funding_until"]
    assert engine.apply_funding(p, [], T0 + 2 * H, fetch_ok=False) == 0.0
    assert p["funding_until"] == fu
    assert engine.apply_funding(p, [], T0 + 2 * H, fetch_ok=True) == 0.0
    assert p["funding_until"] == fu
    amt = engine.apply_funding(p, rows((T0 + H, 0.0001)), T0 + 2 * H, True)
    assert amt > 0 and p["funding_until"] == T0 + H


def test_funding_cursor_only_to_processed_rows(cfg):
    st, p = open_short(cfg)
    engine.apply_funding(p, rows((T0 + H, 0.0001), (T0 + 5 * H, 0.0001)), T0 + 2 * H)
    assert p["funding_until"] == T0 + H       # not upto_ms
    engine.apply_funding(p, rows((T0 + H, 0.0001), (T0 + 2 * H, 0.0001)), T0 + 3 * H)
    assert abs(p["funding"] - 2 * 0.0001 * p["size"] * p["entry_px"]) < 1e-12   # no double count


def test_gap_through_liquidation_caps_loss_at_isolated_margin(cfg):
    st, p = open_short(cfg, lev=40, stop_pct=0.02, strategy="v1_legacy")
    p["strategy"] = "v2"   # v2-managed position whose liq sits inside the stop (gap-through)
    p["funding"] = -0.5
    locked = p["margin_locked"]
    eq0 = st["accounts"]["5x"]["equity"]
    evs = engine.manage_bar(st, p, bar(T0 + 60_000, 100, p["liq_px"] * 1.05, 100, p["liq_px"]), cfg, 0.0003)
    assert evs[0]["event"] == "LIQUIDATED"
    evs2 = engine.close_position(st, p, cfg)
    assert not [e for e in evs2 if e["event"] == "FUNDING"]
    total = st["accounts"]["5x"]["equity"] - eq0
    assert total >= -locked - 1e-9
    assert abs(total + (locked - 0.5)) < 1e-9


def test_tp1_releases_half_margin_and_moves_stop_to_be(cfg):
    st, p = open_short(cfg)
    m0 = p["margin_locked"]
    engine.manage_bar(st, p, bar(T0 + 60_000, 100, 100.0, p["tp1"] - 0.01, p["tp1"]), cfg, 0.0003)
    assert p["tp1_done"]
    assert abs(p["margin_locked"] - m0 * 0.5) < 1e-9
    assert p["stop"] <= p["entry_px"]


def test_exact_30m_ttl(cfg):
    st = engine.new_state(cfg)
    o = size_order("5x", 5, INFO, "BTC", 100.0, 0.01, 150.0, T0, "P1-5x", cfg)
    st["orders"].append(o)
    # bar opening exactly at expiry may not fill
    evs, outcome = engine.process_order_bar(st, o, bar(o["expires_ms"], 100, 101, 100, 100), cfg)
    assert outcome == "expired" and o["status"] == "pending"
    evs, outcome = engine.process_order_bar(st, o, bar(o["expires_ms"] - 60_000, 100, 100.5, 100, 100), cfg)
    assert outcome == "filled"


def test_fees_tracked_across_entry_tp1_tp2(cfg):
    st, p = open_short(cfg)
    f_entry = p["fees"]
    engine.manage_bar(st, p, bar(T0 + 60_000, 100, 100.0, p["tp1"] - 0.001, 99.0), cfg, 0.0003)
    f_tp1 = p["fees"]
    assert f_tp1 > f_entry
    engine.manage_bar(st, p, bar(T0 + 120_000, 99.0, 99.0, p["tp2"] - 0.001, p["tp2"]), cfg, 0.0003)
    assert p["exit_evt"] == "FILL_TP2" and p["fees"] > f_tp1


def test_funding_in_realized_at_close(cfg):
    st, p = open_short(cfg)
    engine.apply_funding(p, rows((T0 + H, 0.0002)), T0 + H)
    engine.manage_bar(st, p, bar(T0 + H, 100, 100, p["tp1"] - 0.001, 99), cfg, 0.0003)
    engine.manage_bar(st, p, bar(T0 + H + 60_000, 99, 99, p["tp2"] - 0.001, 97), cfg, 0.0003)
    before = p["realized"]
    engine.close_position(st, p, cfg)
    rec = st["closed"][-1]
    assert abs(rec["realized"] - (before + rec["funding"])) < 1e-12 and rec["funding"] > 0


def test_legacy_v1_position_keeps_v1_trailing(cfg):
    st, p = open_short(cfg, strategy="v1_legacy", stop_pct=0.008)
    s0 = p["stop"]
    engine.manage_bar(st, p, bar(T0 + 60_000, 100, 100.0, 99.5, 99.6), cfg, 0.0003)
    assert p["stop"] < s0          # v1 trailed from minute 1; carried-over P243 keeps its own rules


class _MV(engine.MarketView):
    def __init__(s, bars, timeout_book=None):
        s.bars, s.tb = bars, timeout_book
    def bars_1m(s, coin, a, b): return s.bars.get(coin, [])
    def bars_15m_closed(s, coin, u): return []
    def funding_rows(s, coin, a, b): return rows((T0 + 4 * H, 0.0001)), True
    def timeout_quote(s, coin, at, size, last): return last, 0.0012, "fallback"
    def info(s, coin): return INFO


def test_timeout_at_hour_boundary_accrues_funding_and_falls_back(cfg):
    st, p = open_short(cfg)
    p["checked_ms"] = T0 + 60_000
    bars = [bar(T0 + k * 60_000, 100, 100.1, 99.9, 100.0) for k in range(1, 4 * 60 + 2)]
    st["v2_cursor_ms"] = T0 + 60_000
    log = engine.drive(st, T0 + 4 * H + 60_000, _MV({"BTC": bars}), cfg, [])
    to = [e for e in log if e["event"] == "FILL_TIMEOUT"]
    assert len(to) == 1 and to[0]["ts"] == T0 + 4 * H
    f = [e for e in log if e["event"] == "FUNDING"]
    assert f and f[0]["funding"] > 0          # :00 funding at the 4h boundary accrued
    assert st["positions"] == []
