import json

ABL = "/workspace/paper-desk/cache/ablation/"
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
    ld = lambda c, kind: sorted(json.load(open(ABL + c + kind)), key=lambda b: int(b["t"]))
    c15 = dict((c, ld(c, "_15m_50d.json")) for c in COINS)
    c5 = dict((c, ld(c, "_5m_50d.json")) for c in COINS)
    fund = dict((c, json.load(open(ABL + c + "_funding_50d.json"))) for c in COINS)
    start5 = max(int(c5[c][0]["t"]) for c in COINS)
    start = start5 - start5 % 900_000 + 900_000
    end = min(int(c15[c][-1]["t"]) for c in COINS) + 900_000
    c1 = dict((c, _split5m_to_1m([x for x in c5[c] if int(x["t"]) >= start - 900_000])) for c in COINS)
    return start, end, c1, c15, fund
