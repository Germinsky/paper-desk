"""Paper profiles and leverage safety invariants."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from zoneinfo import ZoneInfo

CST = ZoneInfo("America/Chicago")
ET = ZoneInfo("America/New_York")

MIN_MS = 60_000
BAR15_MS = 15 * MIN_MS
HOUR_MS = 3_600_000
H4_MS = 4 * HOUR_MS
DAY_MS = 86_400_000


def liq_distance_short(lev: float, tier_lev: float) -> float:
    """Fractional distance from entry to the HL isolated short liquidation price."""
    l = 1.0 / (2.0 * tier_lev)
    return (1.0 / lev - l) / (1.0 + l)


def liq_price_short(entry: float, lev: float, tier_lev: float) -> float:
    return entry * (1.0 + liq_distance_short(lev, tier_lev))


@dataclass(frozen=True)
class Config:
    whitelist: tuple = ("BTC", "ETH", "SOL", "XRP")
    start_balance: float = 150.0
    accounts: tuple = (("5x", 5), ("40x", 40))
    margin_frac: float = 0.20
    max_open: int = 2
    # Planned stop loss as a fraction of equity. Margin/leverage remain upper bounds.
    risk_limits: tuple = (("5x", 0.005), ("40x", 0.010))
    entry_improvement_atr: float = 0.5
    passive_exit_min: int = 15
    entry_model: str = "rebound"
    fee_maker: float = 0.00015
    fee_taker: float = 0.00045
    maker_slip: float = 0.0001
    min_taker_slip: float = 0.0002
    hist_stop_slip: float = 0.0003          # fixed slip for stops triggered on past candles (no historical book)
    timeout_penalty_slip: float = 0.0010    # extra slip when the book is unavailable at timeout
    min_order_value: float = 10.0
    # stops / targets (I6)
    stop_min: float = 0.010
    stop_max: float = 0.020
    stop_atr_mult: float = 1.5
    stop_liq_buf: float = 0.005 / 0.995     # ablation guard: stop_px <= liq_px * 0.995
    tp1_r: float = 1.0
    tp1_frac: float = 0.5
    tp2_r: float = 2.0
    trail_before_tp1: bool = False
    max_hold_h: float = 4.0
    order_ttl_min: int = 30
    cooldown_min: int = 60
    daily_loss_limit: float = 0.10
    blown_equity: float = 10.0
    # entry window (CST minutes of day); window wraps midnight
    entry_start_min: int = 19 * 60
    entry_end_min: int = 3 * 60 + 30
    rollover_block: tuple = (17 * 60 + 45, 19 * 60)
    # funding / squeeze v2
    funding_z_window_h: int = 168
    funding_z_min_rows: int = 24
    funding_z_pos: float = 0.5
    funding_z_block: float = -1.5
    premium_pos: float = 0.0002
    premium_block: float = -0.0005
    squeeze_rsi_block: float = 25.0
    squeeze_oi_jump: float = 0.02
    # regime / trigger
    alt_rel_weak: float = -0.005
    sol_sep_min: float = 0.008
    retest_touch: float = 0.999
    retest_wick: float = 0.30
    anti_exh_atr: float = 1.5
    anti_exh_1h: float = -0.02
    min_score: int = 1
    # macro v2
    macro_nq_veto: float = 0.01
    # whale v2
    whale_min_notional: tuple = (("BTC", 100000.0), ("ETH", 50000.0), ("SOL", 25000.0), ("XRP", 25000.0))
    l2_band: tuple = (0.005, 0.010)
    l2_bid_thin: float = 0.7
    l2_bid_heavy: float = 1.8
    # news v2
    news_feeds: tuple = (
        "https://cointelegraph.com/rss",
        "https://decrypt.co/feed",
        "https://www.theblock.co/rss.xml",
        "https://www.dlnews.com/arc/outboundfeeds/rss/",
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
        "https://www.federalreserve.gov/feeds/press_monetary.xml",
    )
    news_cache_s: int = 600
    news_max_age_h: float = 3.0
    news_min_feeds_ok: int = 2
    user_agent: str = "PaperDesk/2.0 (paper-trading research; read-only public data)"

    @property
    def account_map(self) -> dict:
        return dict(self.accounts)

    @property
    def whale_thresholds(self) -> dict:
        return dict(self.whale_min_notional)

    def with_(self, **kw) -> "Config":
        names = {f.name for f in fields(self)}
        bad = set(kw) - names
        if bad:
            raise KeyError(bad)
        return Config(**{**{f.name: getattr(self, f.name) for f in fields(self)}, **kw})


DEFAULT = Config()
ORIGINAL_V2 = DEFAULT.with_(entry_model="pullback", max_open=3, risk_limits=(),
                            entry_improvement_atr=0, passive_exit_min=0)


def max_safe_leverage(stop_pct: float, tier_lev: float, buf: float) -> int:
    """Largest integer leverage where stop_px*(1+buf) < liq_px for a short."""
    l = 1.0 / (2.0 * tier_lev)
    req = (1.0 + stop_pct) * (1.0 + buf) - 1.0
    if req <= 0:
        return 10**6
    lev = math.floor(1.0 / (req * (1.0 + l) + l) + 1e-9)
    # guard the strict inequality against float rounding
    while lev > 1 and not stop_is_safe(stop_pct, lev, tier_lev, buf):
        lev -= 1
    return max(1, lev)


def stop_is_safe(stop_pct: float, lev: float, tier_lev: float, buf: float) -> bool:
    return (1.0 + stop_pct) * (1.0 + buf) < 1.0 + liq_distance_short(lev, tier_lev)


def effective_leverage(lev_req: float, asset_max_lev: float, tier_lev: float, stop_pct: float,
                       buf: float = DEFAULT.stop_liq_buf) -> int:
    """Requested leverage capped by asset max, tier max and the stop-before-liquidation guard."""
    lev = int(min(lev_req, asset_max_lev, tier_lev))
    return max(1, min(lev, max_safe_leverage(stop_pct, tier_lev, buf)))
