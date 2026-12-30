"""Pure rebound and original pullback signals plus the live-only whale/L2/CVD and news filters.
No network, no clock: callers pass timestamps and already-fetched data."""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta

from .config import BAR15_MS, CST, ET, HOUR_MS, H4_MS
from .indicators import htf_features, trigger_and_levels


# ------------------------------------------------------------------ entry window
def entry_window_open(ms: int, cfg) -> tuple[bool, str]:
    d = datetime.fromtimestamp(ms / 1000, CST)
    hm = d.hour * 60 + d.minute
    a, b = cfg.rollover_block
    if a <= hm < b:
        return False, f"rollover block {a // 60:02d}:{a % 60:02d}-{b // 60:02d}:{b % 60:02d} CST"
    ok = hm >= cfg.entry_start_min or hm < cfg.entry_end_min
    s, e = cfg.entry_start_min, cfg.entry_end_min
    win = f"{s // 60:02d}:{s % 60:02d}-{e // 60:02d}:{e % 60:02d} CST"
    return ok, ("inside " if ok else "outside ") + win


# ------------------------------------------------------------------ macro v2
def closed_daily_bars(series, at_s: float):
    """Strictly closed US daily bars: a bar dated ET 'today' counts only from 16:15 ET."""
    dt_et = datetime.fromtimestamp(at_s, ET)
    cutoff = dt_et.date()
    if (dt_et.hour, dt_et.minute) < (16, 15):
        cutoff -= timedelta(days=1)
    return [(ts, v) for ts, v in series if datetime.fromtimestamp(ts, ET).date() <= cutoff]


def macro_v2(macro: dict, at_s: float, cfg) -> tuple[int, bool, str]:
    """Returns (score, block, detail). block when score < 0 (incl. hard NQ >= +1% veto)."""
    nq = closed_daily_bars(macro.get("nq") or [], at_s)
    vix = closed_daily_bars(macro.get("vix") or [], at_s)
    vix3m = closed_daily_bars(macro.get("vix3m") or [], at_s)
    dxy = closed_daily_bars(macro.get("dxy") or [], at_s)
    if len(nq) < 2 or len(vix) < 2:
        return 0, False, "insufficient macro history"
    nq_ch = nq[-1][1] / nq[-2][1] - 1
    vix_lv = vix[-1][1]
    vix_ch = vix[-1][1] / vix[-2][1] - 1
    ratio = (vix_lv / vix3m[-1][1]) if vix3m and vix3m[-1][1] else 0.90
    dxy_ch = (dxy[-1][1] / dxy[-2][1] - 1) if len(dxy) >= 2 else 0.0
    asof = datetime.fromtimestamp(nq[-1][0], ET).date().isoformat()
    base = f"NQ {nq_ch:+.2%}, VIX {vix_lv:.2f} ({vix_ch:+.1%}), VIX/VIX3M {ratio:.3f}, DXY {dxy_ch:+.2%} (closed daily {asof})"
    if nq_ch >= cfg.macro_nq_veto:
        return -1, True, base + "; hard veto NQ >= +1.0%"
    pts = 0
    if nq_ch <= -0.005: pts += 1
    if nq_ch >= 0.005: pts -= 1
    if vix_ch <= -0.05:
        pts -= 1
    elif vix_ch >= 0.05 or ratio >= 1.0 or (ratio >= 0.95 and vix_ch > 0):
        pts += 1
    elif vix_lv < 15 and vix_ch < 0:
        pts -= 1
    if dxy_ch >= 0.003: pts += 1
    if dxy_ch <= -0.003: pts -= 1
    score = 1 if pts >= 2 else (-1 if pts <= -1 else 0)
    return score, score < 0, base + f"; pts={pts}"


# ------------------------------------------------------------------ funding / OI v2
def funding_stats(rows, close_ms: int, cfg):
    """(funding_h, premium_or_None, z) from HL fundingHistory rows with time <= close_ms."""
    rows = sorted((r for r in rows if int(r["time"]) <= close_ms), key=lambda r: int(r["time"]))
    if not rows:
        return None, None, 0.0
    last = rows[-1]
    cur = float(last["fundingRate"])
    p = last.get("premium")
    prem = None if p in (None, "") else float(p)
    win = [float(r["fundingRate"]) for r in rows[-cfg.funding_z_window_h:]]
    if len(win) < cfg.funding_z_min_rows:
        return cur, prem, 0.0
    mean = sum(win) / len(win)
    std = math.sqrt(sum((x - mean) ** 2 for x in win) / len(win))
    z = (cur - mean) / std if std > 1e-12 else 0.0
    return cur, prem, z


def funding_oi_v2(funding_h, premium, z, oi_ch, px_ch, rsi15, cfg):
    """(score, block_reason or None, detail). premium None is unknown: never blocks or boosts."""
    blocks = []
    if rsi15 is not None and rsi15 <= cfg.squeeze_rsi_block:
        blocks.append(f"15m RSI {rsi15:.1f} <= {cfg.squeeze_rsi_block:g}")
    if premium is not None and premium <= cfg.premium_block:
        blocks.append(f"premium {premium * 100:+.3f}% <= {cfg.premium_block * 100:.2f}%")
    if z <= cfg.funding_z_block:
        blocks.append(f"funding_z {z:+.2f} <= {cfg.funding_z_block:g}")
    if (oi_ch is not None and oi_ch > cfg.squeeze_oi_jump and px_ch is not None and px_ch < 0
            and funding_h is not None and funding_h < 0):
        blocks.append(f"OI {oi_ch:+.1%} into falling price with negative funding")
    score = 1 if (z >= cfg.funding_z_pos or (premium is not None and premium > cfg.premium_pos)) else 0
    ptxt = "n/a" if premium is None else f"{premium * 100:+.3f}%"
    ftxt = "n/a" if funding_h is None else f"{funding_h * 100:+.4f}%/h"
    return score, ("; ".join(blocks) if blocks else None), f"funding {ftxt}, z {z:+.2f}, premium {ptxt}"


# ------------------------------------------------------------------ regime & trigger
def pullback_trigger(c15, lv, cfg) -> tuple[bool, str]:
    bar, prev = c15[-1], c15[-2]
    bo, bh, bl, bc = (float(bar[k]) for k in "ohlc")
    rng = bh - bl
    uwick = (bh - max(bo, bc)) / rng if rng > 0 else 0.0
    e20 = lv["ema20"]
    retest = bh >= e20 * cfg.retest_touch and bc < bo and bc < e20 and (uwick >= cfg.retest_wick or bc < float(prev["l"]))
    anti = (e20 - bc) <= cfg.anti_exh_atr * lv["atr"] and lv["mom1h"] is not None and lv["mom1h"] > cfg.anti_exh_1h
    return retest and anti, f"retest={retest} (upper wick {uwick:.2f}), anti_exhaustion={anti}"


def rebound_trigger(lv):
    """Sell into a rebound inside a declining 15m EMA band."""
    return lv["ema20"] < lv["close"] < lv["ema50"]


def regime_and_trigger(coin, c15_by_coin, cfg):
    """Evaluate the selected paper model on closed 15m bars."""
    c15 = c15_by_coin.get(coin) or []
    btc15 = c15_by_coin.get("BTC") or []
    reasons = []
    if len(c15) < 101 or len(btc15) < 101:
        return {"trigger": False, "reasons": ["warmup: <101 closed 15m bars"], "levels": None}
    lv = trigger_and_levels(c15[-400:], cfg)
    if int(btc15[-1]["t"]) != int(c15[-1]["t"]):
        return {"trigger": False, "reasons": ["stale BTC candle"], "levels": lv}
    if cfg.entry_model == "rebound":
        if not rebound_trigger(lv):
            return {"trigger": False, "reasons": ["15m close outside EMA20 < close < EMA50"], "levels": lv}
        decision = int(c15[-1]["t"]) + BAR15_MS
        last_hour = decision - decision % HOUR_MS - HOUR_MS
        if not {last_hour + i * BAR15_MS for i in range(4)}.issubset(
                {int(b["t"]) for b in btc15[-7:]}):
            return {"trigger": False, "reasons": ["incomplete BTC hour"], "levels": lv}
        b1 = htf_features(btc15[-1200:], HOUR_MS)
        if b1 is None:
            return {"trigger": False, "reasons": ["warmup: <50 closed 1h bars"], "levels": lv}
        if b1[0] >= b1[1]:
            reasons.append("BTC 1h close >= BTC 1h EMA20")
        return {"trigger": not reasons, "reasons": reasons, "levels": lv,
                "btc_1h": {"close": b1[0], "ema20": b1[1]}}
    if cfg.entry_model != "pullback":
        raise ValueError(f"Unknown entry model {cfg.entry_model!r}")
    b1 = htf_features(btc15[-1200:], HOUR_MS)
    c1 = htf_features(c15[-1200:], HOUR_MS)
    if b1 is None or c1 is None:
        return {"trigger": False, "reasons": ["warmup: <50 closed 1h bars"], "levels": lv}
    btc_ok = b1[0] < b1[1]
    coin_ok = c1[1] < c1[2] and c1[0] < c1[2]
    if not btc_ok: reasons.append("BTC 1h close >= BTC 1h EMA20")
    if not coin_ok: reasons.append("coin 1h EMA20/EMA50 trend not down")
    bcloses = [float(x["c"]) for x in btc15]
    btc_ret4 = bcloses[-1] / bcloses[-17] - 1
    alt_ok = True
    if coin != "BTC":
        r4 = lv["ret4h"]
        alt_ok = r4 is not None and r4 < btc_ret4 + cfg.alt_rel_weak
        if not alt_ok: reasons.append("alt not weaker than BTC by 0.5% over 4h")
    sol_ok = True
    if coin == "SOL":
        c4 = htf_features(c15[-3200:], H4_MS)
        r4 = lv["ret4h"]
        sol_ok = (c4 is not None and r4 is not None and c4[0] < c4[2]
                  and abs(c4[1] - c4[2]) / lv["close"] >= cfg.sol_sep_min and (r4 - btc_ret4) < 0)
        if not sol_ok: reasons.append("SOL 4h gate failed")
    pb, pdetail = pullback_trigger(c15, lv, cfg)
    if not pb: reasons.append("no 15m EMA20 pullback rejection (" + pdetail + ")")
    trig = btc_ok and coin_ok and alt_ok and sol_ok and pb
    return {"trigger": trig, "reasons": reasons, "levels": lv, "pullback": pdetail,
            "btc_1h": {"close": b1[0], "ema20": b1[1]}, "coin_1h": {"close": c1[0], "ema20": c1[1], "ema50": c1[2]}}


# ------------------------------------------------------------------ whale / L2 / CVD v2
def l2_skew(book, cfg) -> int:
    """Depth in the 0.5%-1.0% band from mid. Thin bids -> +1 (supports short), heavy bids -> -1."""
    if book is None:
        return 0
    mid = book.mid
    lo, hi = cfg.l2_band
    bids = sum(sz for px, sz in book.bids if mid * (1 - hi) <= px <= mid * (1 - lo))
    asks = sum(sz for px, sz in book.asks if mid * (1 + lo) <= px <= mid * (1 + hi))
    if asks <= 0 and bids <= 0:
        return 0
    if bids < cfg.l2_bid_thin * asks:
        return 1
    if bids > cfg.l2_bid_heavy * asks:
        return -1
    return 0


def cvd_score(trades, now_ms: int) -> tuple[int, str]:
    """Normalized taker CVD over 5m and 15m: (buy - sell)/(buy + sell). Sellers dominant -> +1."""
    def cvd(win_ms):
        b = s = 0.0
        for t in trades or []:
            if now_ms - win_ms <= int(t["time"]) <= now_ms:
                n = float(t["px"]) * float(t["sz"])
                if t["side"] == "B": b += n
                else: s += n
        return ((b - s) / (b + s) if b + s else 0.0), b + s
    c5, _ = cvd(5 * 60_000)
    c15, n15 = cvd(15 * 60_000)
    v = 0
    if n15 > 0 and c5 <= -0.2 and c15 <= -0.2: v = 1
    elif n15 > 0 and c5 >= 0.2 and c15 >= 0.2: v = -1
    return v, f"CVD5m {c5:+.2f}, CVD15m {c15:+.2f}"


def whale_score(coin, trades, book, now_ms, cfg) -> tuple[int, str]:
    thr = cfg.whale_thresholds.get(coin, 25000.0)
    recent = [t for t in trades or [] if now_ms - 15 * 60_000 <= int(t["time"]) <= now_ms]
    big_sell = sum(float(x["px"]) * float(x["sz"]) for x in recent if x["side"] == "A" and float(x["px"]) * float(x["sz"]) >= thr)
    big_buy = sum(float(x["px"]) * float(x["sz"]) for x in recent if x["side"] == "B" and float(x["px"]) * float(x["sz"]) >= thr)
    wv = 1 if (big_sell > big_buy and big_sell > 0) else (-1 if big_buy > 2 * max(big_sell, 1) else 0)
    l2v = l2_skew(book, cfg)
    cv, cdet = cvd_score(trades, now_ms)
    w = max(-1, min(1, wv + l2v + cv))
    det = "whale {:+d} (prints {:+d}: sells {:.0f} vs buys {:.0f} USD; L2 {:+d}; {} -> {:+d})".format(
        w, wv, big_sell, big_buy, l2v, cdet, cv)
    return w, det


# ------------------------------------------------------------------ news v2
COIN_PATTERNS = {
    "BTC": [r"bitcoin", r"btc"],
    "ETH": [r"ether", r"ethereum", r"eth"],
    "SOL": [r"solana", r"sol"],
    "XRP": [r"xrp", r"ripple"],
}
MARKET_PATTERNS = [r"crypto", r"cryptos", r"cryptocurrency", r"cryptocurrencies", r"digital assets?"]
BULL_PATTERNS = [r"approve[sd]?", r"approval", r"surge[sd]?", r"soar(?:s|ed|ing)?", r"rally", r"rallies", r"rallied",
                 r"jump(?:s|ed)?", r"record high", r"all-time high", r"ath", r"inflows?", r"rate cuts?",
                 r"partnership", r"adopt(?:s|ed|ion)?", r"buys", r"bought", r"reserves?", r"pump(?:s|ed)?",
                 r"rebound(?:s|ed)?", r"short squeeze"]
BEAR_PATTERNS = [r"hack(?:s|ed|ers)?", r"exploits?", r"exploited", r"outflows?", r"sues", r"sued", r"lawsuits?",
                 r"crash(?:es|ed)?", r"plunge[sd]?", r"liquidat(?:e|es|ed|ion|ions)", r"ban(?:s|ned)?", r"sell-?off",
                 r"dump(?:s|ed)?", r"tumble[sd]?", r"slump(?:s|ed)?", r"fraud", r"insolven(?:t|cy)",
                 r"bankrupt(?:cy)?", r"drop(?:s|ped)?", r"falls?", r"slides?"]


def _rx(pats):
    return re.compile(r"\b(?:" + "|".join(pats) + r")\b", re.I)


_COIN_RX = {c: _rx(p + MARKET_PATTERNS) for c, p in COIN_PATTERNS.items()}
_BULL_RX = _rx(BULL_PATTERNS)
_BEAR_RX = _rx(BEAR_PATTERNS)


def news_check(coin, items, now_ms, cfg) -> tuple[bool, int, str]:
    """(block, score, detail); word-boundary matching on headlines from the last news_max_age_h."""
    bull, bear, n = [], [], 0
    for it in items:
        if not (now_ms - cfg.news_max_age_h * HOUR_MS <= it["time_ms"] <= now_ms + 5 * 60_000):
            continue
        n += 1
        t = it["title"]
        if not _COIN_RX[coin].search(t):
            continue
        if _BULL_RX.search(t): bull.append(t)
        elif _BEAR_RX.search(t): bear.append(t)
    if bull:
        return True, 0, "bullish headline: " + bull[0][:90]
    if bear:
        return False, 1, "bearish headline: " + bear[0][:90]
    return False, 0, f"{n} headlines in {cfg.news_max_age_h:g}h, none decisive for {coin}"
