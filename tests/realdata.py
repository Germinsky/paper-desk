import json
from pathlib import Path

ABL = Path(__file__).resolve().parents[1] / "cache" / "ablation"
COINS = ("BTC", "ETH", "SOL", "XRP")
M = 60_000


def _split5m_to_1m(b5):
    """Deterministic 1m path through each real 5m candle: O -> first extreme -> second extreme -> C.
    Up bars go O-L-H-C, down bars O-H-L-C. Test fixture only."""
    out = []
    for b in b5:
        o, h, l, c = (float(b[k]) for k in "ohlc")
        first, second = (l, h) if c >= o else (h, l)
        pts = [o, (o + first) / 2, first, second, (second + c) / 2, c]
        for k in range(5):
            po, pc = pts[k], pts[k + 1]
            t = int(b["t"]) + k * M
            out.append(dict(t=t, T=t + M - 1, o=po, h=max(po, pc), l=min(po, pc), c=pc))
    return out


def real_data():
    ld = lambda c, kind: sorted(json.load(open(ABL / (c + kind))), key=lambda b: int(b["t"]))
    c15 = dict((c, ld(c, "_15m_50d.json")) for c in COINS)
    c5 = dict((c, ld(c, "_5m_50d.json")) for c in COINS)
    fund = dict((c, json.load(open(ABL / (c + "_funding_50d.json")))) for c in COINS)
    start5 = max(int(c5[c][0]["t"]) for c in COINS)
    start = start5 - start5 % 900_000 + 900_000
    end = min(int(c15[c][-1]["t"]) for c in COINS) + 900_000
    c1 = dict((c, _split5m_to_1m([x for x in c5[c] if int(x["t"]) >= start - 900_000])) for c in COINS)
    return start, end, c1, c15, fund


def synthetic_parity_data():
    """A downtrend, pullback rejection, entry, funding and timeout. Only for engine parity."""
    from datetime import datetime
    from paper_desk.config import CST, BAR15_MS, HOUR_MS

    decision = int(datetime(2026, 12, 15, 21, tzinfo=CST).timestamp() * 1000)
    bars = []
    for i in range(400):
        px = 104 - i * 0.01 + (0.08 if i % 2 == 0 else -0.08)
        bars.append(dict(t=decision - (400 - i) * BAR15_MS, o=px, h=px + 0.02, l=px - 0.02, c=px))
    bars[-1].update(o=100.18, h=100.4, l=99.94, c=100.14)
    end = decision + 245 * M
    minutes = [dict(t=t, o=100.1, h=100.3, l=100.0, c=100.1) for t in range(decision, end, M)]
    funding = [dict(time=decision + i * HOUR_MS, fundingRate=0.00001, premium=0.0003)
               for i in range(-48, 5)]
    return (decision - BAR15_MS, end, {c: minutes for c in COINS},
            {c: bars for c in COINS}, {c: funding for c in COINS})
