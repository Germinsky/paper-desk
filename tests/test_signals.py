"""I6_PULLBACK_SOLG entry window, macro v2, funding/OI v2, whale/L2/CVD v2, news v2, regime & trigger."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from paper_desk.config import CST
from paper_desk.models import BookSnapshot
from paper_desk.signals import (cvd_score, entry_window_open, funding_oi_v2, funding_stats, l2_skew, macro_v2,
                                news_check, pullback_trigger, regime_and_trigger)

ET = ZoneInfo("America/New_York")


def cst(h, m, day=15):
    return int(datetime(2026, 12, day, h, m, tzinfo=CST).timestamp() * 1000)


@pytest.mark.parametrize("h,m,ok", [(18, 59, False), (19, 0, True), (23, 45, True), (0, 0, True), (3, 15, True),
                                    (3, 30, False), (5, 0, False), (12, 0, False), (17, 45, False), (18, 30, False)])
def test_entry_window(cfg, h, m, ok):
    assert entry_window_open(cst(h, m), cfg)[0] is ok


def test_rollover_block_reason(cfg):
    assert "rollover" in entry_window_open(cst(18, 0), cfg)[1]


def _series(vals, last_day=16):
    out = []
    for i, v in enumerate(vals):
        d = last_day - (len(vals) - 1 - i)
        out.append((int(datetime(2026, 12, d, 9, 30, tzinfo=ET).timestamp()), v))
    return out


AT = datetime(2026, 12, 16, 20, 0, tzinfo=ET).timestamp()


def test_macro_nq_hard_veto(cfg):
    m = {"nq": _series([100, 101.2]), "vix": _series([18, 18]), "vix3m": _series([20, 20]), "dxy": _series([100, 100])}
    s, block, det = macro_v2(m, AT, cfg)
    assert s == -1 and block and "veto" in det


def test_macro_vol_crush_is_negative(cfg):
    m = {"nq": _series([100, 100]), "vix": _series([25, 23.5]), "vix3m": _series([22, 22]), "dxy": _series([100, 100])}
    s, block, _ = macro_v2(m, AT, cfg)
    assert s == -1 and block


def test_macro_vix_backwardation_and_dxy_positive(cfg):
    m = {"nq": _series([100, 99]), "vix": _series([21, 21.2]), "vix3m": _series([20, 20]), "dxy": _series([100, 100.4])}
    s, block, _ = macro_v2(m, AT, cfg)
    assert s == 1 and not block


def test_macro_requires_non_negative_and_asymmetric_dxy(cfg):
    m = {"nq": _series([100, 100]), "vix": _series([18, 18]), "vix3m": _series([20, 20]), "dxy": _series([100, 99.6])}
    s, block, _ = macro_v2(m, AT, cfg)
    assert s == -1 and block        # DXY <= -0.3% scores -1


def test_macro_ratio_095_rising(cfg):
    m = {"nq": _series([100, 99.4]), "vix": _series([19.0, 19.3]), "vix3m": _series([20, 20]), "dxy": _series([100, 100])}
    s, block, _ = macro_v2(m, AT, cfg)
    assert s == 1 and not block     # NQ -0.6% (+1) and VIX/VIX3M 0.965 rising (+1)


def frows(rates, prems=None):
    prems = prems or [0.0] * len(rates)
    return [{"time": i * 3_600_000, "fundingRate": str(r), "premium": None if p is None else str(p)}
            for i, (r, p) in enumerate(zip(rates, prems))]


def test_funding_z_and_premium_none(cfg):
    rates = [0.00001] * 167 + [0.00005]
    fh, prem, z = funding_stats(frows(rates, [None] * 168), 10**15, cfg)
    assert prem is None and z > 0.5
    s, blk, det = funding_oi_v2(fh, prem, z, None, None, 50, cfg)
    assert s == 1 and blk is None and "n/a" in det


def test_funding_premium_none_does_not_crash_block(cfg):
    s, blk, _ = funding_oi_v2(0.0, None, -2.0, None, None, 50, cfg)
    assert blk and "funding_z" in blk


def test_squeeze_blocks(cfg):
    assert funding_oi_v2(0, -0.0006, 0, None, None, 50, cfg)[1]
    assert funding_oi_v2(0, 0, 0, None, None, 25, cfg)[1]
    assert funding_oi_v2(-0.00001, 0, 0, 0.025, -0.01, 50, cfg)[1]
    assert not funding_oi_v2(-0.00001, 0, 0, 0.015, -0.01, 50, cfg)[1]
    assert funding_oi_v2(0, 0.0003, 0, None, None, 50, cfg)[0] == 1


def _book(bids, asks):
    return BookSnapshot(coin="BTC", time=0, bids=bids, asks=asks)


def test_l2_symmetric_band(cfg):
    # mid 100; band 0.5-1.0% => bids 99.0-99.5, asks 100.5-101.0
    assert l2_skew(_book([(99.3, 1.0), (99.9, 50.0)], [(100.7, 5.0)]), cfg) == 1     # thin bids
    assert l2_skew(_book([(99.3, 10.0)], [(100.7, 5.0), (100.1, 90)]), cfg) == -1    # heavy bids
    assert l2_skew(_book([(99.3, 5.0)], [(100.7, 5.0)]), cfg) == 0
    assert l2_skew(None, cfg) == 0


def test_cvd_normalized(cfg):
    now = 10_000_000
    sells = [{"time": now - 60_000, "px": "10", "sz": "9", "side": "A"}, {"time": now - 60_000, "px": "10", "sz": "1", "side": "B"}]
    assert cvd_score(sells, now)[0] == 1
    buys = [{"time": now - 60_000, "px": "10", "sz": "9", "side": "B"}, {"time": now - 60_000, "px": "10", "sz": "1", "side": "A"}]
    assert cvd_score(buys, now)[0] == -1


def test_news_word_boundary_and_awareness(cfg):
    now = cst(21, 0)
    items = [{"title": "Bank of Urbanastan adopts new rules", "time_ms": now - 1000}]   # 'ban' inside 'Bank', 'urban'
    assert news_check("BTC", items, now, cfg) == (False, 0, items and news_check("BTC", items, now, cfg)[2])
    assert news_check("BTC", [{"title": "Bitcoin ETF approval sparks rally", "time_ms": now - 1000}], now, cfg)[0] is True
    blk, sc, _ = news_check("ETH", [{"title": "Crypto exchange hack drains funds", "time_ms": now - 1000}], now, cfg)
    assert not blk and sc == 1
    assert news_check("SOL", [{"title": "Solana surge", "time_ms": now - 5 * 3_600_000}], now, cfg)[0] is False  # too old
    assert news_check("SOL", [{"title": "Absolute solitude", "time_ms": now}], now, cfg)[0] is False   # 'sol' substring


def _mk15(closes, start=0):
    out = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        out.append({"t": start + i * 900_000, "o": o, "h": max(o, c) * 1.0005, "l": min(o, c) * 0.9995, "c": c})
    return out


def test_regime_warmup_guard(cfg):
    r = regime_and_trigger("BTC", {"BTC": _mk15([100] * 50)}, cfg)
    assert not r["trigger"] and "warmup" in r["reasons"][0]


def test_regime_downtrend_without_pullback_no_trigger(cfg):
    closes = [200 - 0.2 * i for i in range(400)]
    r = regime_and_trigger("BTC", {"BTC": _mk15(closes)}, cfg)
    assert not r["trigger"]


def test_pullback_trigger_upper_wick(cfg):
    c15 = _mk15([100.0] * 60)
    c15[-1] = {"t": c15[-1]["t"], "o": 100.2, "h": 101.0, "l": 99.9, "c": 100.0}   # red, upper wick large
    lv = {"ema20": 100.5, "atr": 1.0, "mom1h": -0.001}
    ok, det = pullback_trigger(c15, lv, cfg)
    assert ok
    lv2 = {"ema20": 100.5, "atr": 0.1, "mom1h": -0.001}   # anti-exhaustion fails
    assert not pullback_trigger(c15, lv2, cfg)[0]
    lv3 = {"ema20": 100.5, "atr": 1.0, "mom1h": -0.03}    # 1h drop > 2% fails
    assert not pullback_trigger(c15, lv3, cfg)[0]
