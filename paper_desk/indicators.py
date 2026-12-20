"""Pure indicators. Same formulas as v1 desk_core / ablation_v2, with warmup guards."""
from __future__ import annotations

from .config import BAR15_MS


def ema(vals, n):
    """EMA seeded with the first value (v1 convention)."""
    if not vals:
        return []
    k = 2.0 / (n + 1)
    e = float(vals[0])
    out = []
    for v in vals:
        e = float(v) * k + e * (1 - k)
        out.append(e)
    return out


def ema_last(vals, n):
    s = ema(vals, n)
    return s[-1] if s else None


def rsi(closes, n=14):
    """Wilder RSI. Returns None during warmup (<= n closes) instead of v1's silent 50.0."""
    closes = [float(c) for c in closes]
    if len(closes) <= n:
        return None
    g = l = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        g += max(d, 0.0)
        l += max(-d, 0.0)
    g /= n
    l /= n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        g = (g * (n - 1) + max(d, 0.0)) / n
        l = (l * (n - 1) + max(-d, 0.0)) / n
    return 100.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l)


def atr(bars, n=14):
    """Simple mean of the last n true ranges (v1 convention). None if fewer than 2 bars."""
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = float(bars[i]["h"]), float(bars[i]["l"]), float(bars[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    trs = trs[-n:]
    return sum(trs) / len(trs) if trs else None


def returns(closes, k):
    """Return over the last k bars: close[-1]/close[-1-k] - 1. None if not enough data."""
    if len(closes) <= k or k <= 0:
        return None
    a, b = float(closes[-1 - k]), float(closes[-1])
    return b / a - 1.0 if a else None


def aggregate(c15, mult_ms):
    """Aggregate 15m candles into COMPLETE higher-TF candles only (1h needs 4, 4h needs 16)."""
    buckets = {}
    for b in c15:
        t = int(b["t"])
        bt = t - (t % mult_ms)
        o, h, l, c = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])
        x = buckets.get(bt)
        if x is None:
            buckets[bt] = {"t": bt, "T": bt + mult_ms - 1, "o": o, "h": h, "l": l, "c": c, "n": 1}
        else:
            x["h"] = max(x["h"], h)
            x["l"] = min(x["l"], l)
            x["c"] = c
            x["n"] += 1
    need = mult_ms // BAR15_MS
    return [buckets[k] for k in sorted(buckets) if buckets[k]["n"] == need]


def htf_features(c15, mult_ms):
    """(close, ema20, ema50) of the last complete higher-TF candle, or None on warmup (< 50 HTF bars)."""
    h = aggregate(c15, mult_ms)
    if len(h) < 50:
        return None
    closes = [x["c"] for x in h]
    return h[-1]["c"], ema_last(closes, 20), ema_last(closes, 50)


def trigger_and_levels(c15, cfg):
    """15m context for the last CLOSED bar in c15: EMAs, ATR stop, RSI, 1h momentum."""
    if len(c15) < 50:
        return None
    closes = [float(x["c"]) for x in c15]
    px = closes[-1]
    a = atr(c15[-100:], 14) or 0.0
    stop_pct = min(max(cfg.stop_atr_mult * a / px, cfg.stop_min), cfg.stop_max)
    return {
        "close": px,
        "ema20": ema_last(closes, 20),
        "ema50": ema_last(closes, 50),
        "mom1h": returns(closes, 4),
        "ret4h": returns(closes, 16),
        "rsi": rsi(closes[-60:], 14),
        "atr": a,
        "stop_pct": stop_pct,
        "low24": min(float(x["l"]) for x in c15[-96:]),
    }
