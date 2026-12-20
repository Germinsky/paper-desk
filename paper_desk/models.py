"""Dataclasses for v2 with dict round-trips compatible with the v1 state.json schema.

The live state stays a plain dict (v1 keys preserved) so ui_build.py and x402/snapshot.py keep
reading it unchanged; these classes are typed views over those dicts."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field, fields


class _Dict:
    def to_dict(self) -> dict:
        return {f.name: copy.deepcopy(getattr(self, f.name)) for f in fields(self)}

    @classmethod
    def from_dict(cls, d: dict):
        names = {f.name for f in fields(cls)}
        obj = cls(**{k: copy.deepcopy(v) for k, v in d.items() if k in names})
        extra = {k: copy.deepcopy(v) for k, v in d.items() if k not in names}
        if extra:
            obj.extra = extra  # type: ignore[attr-defined]
        return obj


@dataclass
class Bar(_Dict):
    t: int
    o: float
    h: float
    l: float
    c: float
    T: int | None = None
    v: float | None = None

    @classmethod
    def from_hl(cls, d: dict) -> "Bar":
        return cls(t=int(d["t"]), o=float(d["o"]), h=float(d["h"]), l=float(d["l"]), c=float(d["c"]),
                   T=int(d["T"]) if d.get("T") is not None else None,
                   v=float(d["v"]) if d.get("v") is not None else None)


@dataclass
class BookSnapshot(_Dict):
    coin: str
    time: int
    bids: list = field(default_factory=list)   # [(px, sz)] best first
    asks: list = field(default_factory=list)

    @classmethod
    def from_hl(cls, coin: str, d: dict | None) -> "BookSnapshot | None":
        if not d or not d.get("levels") or len(d["levels"]) < 2 or not d["levels"][0] or not d["levels"][1]:
            return None  # non-empty book check
        lv = lambda side: [(float(x["px"]), float(x["sz"])) for x in side]
        return cls(coin=coin, time=int(d.get("time", 0)), bids=lv(d["levels"][0]), asks=lv(d["levels"][1]))

    @property
    def mid(self) -> float:
        return (self.bids[0][0] + self.asks[0][0]) / 2.0


@dataclass
class FundingRate(_Dict):
    coin: str
    time: int
    fundingRate: float
    premium: float | None = None

    @classmethod
    def from_hl(cls, d: dict) -> "FundingRate":
        p = d.get("premium")
        return cls(coin=d.get("coin", ""), time=int(d["time"]), fundingRate=float(d["fundingRate"]),
                   premium=None if p in (None, "") else float(p))


@dataclass
class MacroSnapshot(_Dict):
    score: int
    block: bool
    detail: str
    asof: str | None = None
    sources: dict = field(default_factory=dict)


@dataclass
class NewsItem(_Dict):
    title: str
    time: str          # ISO, timezone-aware
    src: str
    time_ms: int = 0


@dataclass
class Order(_Dict):
    id: str
    acct: str
    coin: str
    lev: float
    order_px: float
    placed_ms: int
    expires_ms: int
    size: float
    margin: float
    stop_pct: float
    tier_lev: float
    status: str = "pending"
    tp2_level: float | None = None
    strategy: str = "v2"


@dataclass
class Position(_Dict):
    id: str
    acct: str
    coin: str
    lev: float
    entry_px: float
    entry_ms: int
    size: float
    size_open: float
    margin: float
    stop_pct: float
    stop: float
    tp1: float
    tp2: float
    liq_px: float
    tier_lev: float
    tp1_done: bool = False
    status: str = "open"
    fees: float = 0.0
    realized: float = 0.0
    funding: float = 0.0
    funding_until: int = 0
    strategy: str = "v2"


@dataclass
class AccountState(_Dict):
    equity: float
    peak: float
    blown: bool = False
    session_start: dict = field(default_factory=dict)
    mtm: float | None = None
    peak_mtm: float | None = None
    max_dd_mtm: float = 0.0


@dataclass
class FillEvent(_Dict):
    event: str
    price: float
    size: float
    fee: float
    slip: float
    pnl: float
    ts: int
    why: str = ""
    pos_id: str = ""
    acct: str = ""
    coin: str = ""
    funding: float | None = None

    def event_id(self) -> str:
        return f"{self.pos_id}|{self.acct}|{self.event}|{self.ts}|{self.price:.10g}|{self.size:.10g}"


@dataclass
class DeskState(_Dict):
    created: str
    next_id: int = 1
    accounts: dict = field(default_factory=dict)
    orders: list = field(default_factory=list)
    positions: list = field(default_factory=list)
    closed: list = field(default_factory=list)
    last_eval: dict = field(default_factory=dict)
    last_oi: dict = field(default_factory=dict)
    last_px: dict = field(default_factory=dict)
    cooldown: dict = field(default_factory=dict)
    etf_cache: dict | None = None
    macro_cache: dict | None = None
    passes: int = 0
    last_pass_ms: int | None = None


V1_STATE_KEYS = ("created", "next_id", "accounts", "orders", "positions", "closed", "last_eval", "last_oi",
                 "last_px", "cooldown", "etf_cache", "macro_cache", "passes", "last_pass_ms")


def normalize_state(s: dict, cfg) -> dict:
    """Fill missing v1 keys; tag positions/orders that came from v1 as legacy (managed with v1 rules)."""
    s = copy.deepcopy(s)
    s.setdefault("next_id", 1)
    s.setdefault("accounts", {a: {"equity": cfg.start_balance, "peak": cfg.start_balance, "blown": False,
                                  "session_start": {}} for a, _ in cfg.accounts})
    for k in ("orders", "positions", "closed"):
        s.setdefault(k, [])
    for k in ("last_eval", "last_oi", "last_px", "cooldown"):
        s.setdefault(k, {})
    s.setdefault("passes", 0)
    for p in s["positions"] + s["orders"]:
        p.setdefault("strategy", "v1_legacy")
    for p in s["positions"]:
        p.setdefault("margin_locked", p.get("margin", 0.0))
        p.setdefault("margin_initial", p.get("margin", 0.0))
    return s
