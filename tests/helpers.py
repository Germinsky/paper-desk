from paper_desk import engine
from paper_desk.risk import size_order

INFO = {"szDecimals": 5, "maxLeverage": 40, "marginTable": None}
T0 = 1_797_000_000_000 - 1_797_000_000_000 % 900_000   # 15m aligned


def bar(t, o, h, l, c):
    return {"t": int(t), "T": int(t) + 59_999, "o": str(o), "h": str(h), "l": str(l), "c": str(c)}


def open_short(cfg, lev=5, px=100.0, stop_pct=0.01, strategy="v2", acct="5x", equity=150.0):
    st = engine.new_state(cfg)
    o = size_order(acct, lev, dict(INFO, maxLeverage=max(lev, 40)), "BTC", px, stop_pct, equity, T0, "P1-" + acct, cfg,
                   strategy=strategy)
    o["lev"] = lev
    st["orders"].append(o)
    e = engine.fill_entry(o, T0, cfg)
    engine.book(st, o, e, cfg)
    st["orders"].remove(o)
    st["positions"].append(o)
    return st, o
