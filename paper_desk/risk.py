"""Sizing, stops, leverage guard, cooldowns and session loss limits."""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from .config import CST, MIN_MS, effective_leverage, liq_price_short


def round_sz(sz: float, dec: int) -> float:
    f = 10 ** dec
    return math.floor(sz * f + 1e-9) / f


def tier_max_lev(info: dict, notional: float) -> float:
    t = info.get("marginTable")
    best = info["maxLeverage"]
    if t:
        for tier in t["marginTiers"]:
            if notional >= float(tier["lowerBound"]):
                best = min(info["maxLeverage"], tier["maxLeverage"])
    return best


def stop_pct_for(atr15: float, px: float, cfg) -> float:
    return min(max(cfg.stop_atr_mult * atr15 / px, cfg.stop_min), cfg.stop_max)


def price_tick(px, sz_decimals):
    """Perp price precision: five significant figures, up to 6 - szDecimals places, integers OK."""
    return 10.0 ** min(0, max(math.floor(math.log10(px)) - 4, int(sz_decimals) - 6))


def entry_limit(ask, levels, info, cfg):
    """Sell no lower than the current ask and the signal close plus the entry buffer."""
    if not cfg.entry_improvement_atr:
        return ask
    px = max(ask, levels["close"] + cfg.entry_improvement_atr * levels.get("atr", 0.0))
    tick = price_tick(px, info["szDecimals"])
    return round(math.ceil(px / tick - 1e-9) * tick, 6)


def stop_cost(stop_pct, cfg):
    """Conservative planned loss per dollar of notional, before gaps and funding."""
    return ((1 + stop_pct) * (1 + cfg.hist_stop_slip) * (1 + cfg.fee_taker)
            - 1 + cfg.fee_maker + cfg.maker_slip)


def size_order(acct, lev_req, info, coin, px, stop_pct, equity, ts_ms, pid, cfg, strategy="v2"):
    """Post-only short resting at px. Margin is the ACTUAL isolated margin of the rounded size."""
    margin_target = cfg.margin_frac * equity
    lev0 = min(lev_req, info["maxLeverage"])
    tier = tier_max_lev(info, margin_target * lev0)
    lev0 = min(lev0, tier)
    if strategy == "v2":
        lev = effective_leverage(lev0, info["maxLeverage"], tier, stop_pct, cfg.stop_liq_buf)
    else:
        lev = lev0
    dec = int(info["szDecimals"])
    target = margin_target * lev
    limit = dict(cfg.risk_limits).get(acct) if strategy == "v2" else None
    if limit is not None:
        target = min(target, equity * limit / stop_cost(stop_pct, cfg))
    # For a half exit both legs must fit the lot increment.
    lots = 2 if limit is not None and cfg.tp1_frac == 0.5 else 1
    size = round_sz(target / (px * lots), dec) * lots
    if size <= 0 or size * px < cfg.min_order_value:
        return None
    margin = size * px / lev            # rounded-size margin accounting
    return {"id": pid, "acct": acct, "coin": coin, "lev": lev, "lev_requested": lev_req, "order_px": px,
            "placed_ms": ts_ms, "expires_ms": ts_ms + cfg.order_ttl_min * MIN_MS, "size": size,
            "sz_decimals": dec, "passive_exit_min": cfg.passive_exit_min if strategy == "v2" else 0,
            "entry_model": cfg.entry_model if strategy == "v2" else "legacy",
            "planned_stop_loss": size * px * stop_cost(stop_pct, cfg),
            "margin": margin, "stop_pct": stop_pct, "tp2_level": None, "status": "pending",
            "tier_lev": tier, "strategy": strategy}


def cooldown_until(exit_ms: int, cfg) -> int:
    """Cooldown anchored to the exit time of the stopped/liquidated trade (v1 used the pass time)."""
    return int(exit_ms) + cfg.cooldown_min * 60_000


def in_cooldown(state: dict, acct: str, coin: str, at_ms: int) -> bool:
    return state.get("cooldown", {}).get(f"{acct}:{coin}", 0) > at_ms


def session_date(dt_cst: datetime) -> str:
    return (dt_cst - timedelta(hours=12)).date().isoformat()


def session_key(ms: int) -> str:
    return session_date(datetime.fromtimestamp(ms / 1000, CST))


def account_mtm(state: dict, acct: str, marks: dict) -> float:
    a = state["accounts"][acct]
    mtm = a["equity"]
    for p in state["positions"]:
        if p["acct"] != acct:
            continue
        mk = marks.get(p["coin"])
        if mk is None:
            continue
        mtm += (p["entry_px"] - float(mk)) * p["size_open"] + p.get("funding", 0.0)
    return mtm


def anchor_sessions(state: dict, at_ms: int, marks: dict) -> None:
    """Anchor each account's session start MTM at the first pass of the session (not the first signal)."""
    sk = session_key(at_ms)
    anchors = state.setdefault("session_start_mtm", {})
    for acct in state["accounts"]:
        anchors.setdefault(acct, {})
        if sk not in anchors[acct]:
            anchors[acct][sk] = account_mtm(state, acct, marks)
        state["accounts"][acct].setdefault("session_start", {}).setdefault(sk, state["accounts"][acct]["equity"])


def daily_loss_hit(state: dict, acct: str, at_ms: int, marks: dict, cfg) -> bool:
    sk = session_key(at_ms)
    start = state.get("session_start_mtm", {}).get(acct, {}).get(sk)
    if start is None:
        start = state["accounts"][acct].get("session_start", {}).get(sk, state["accounts"][acct]["equity"])
    return account_mtm(state, acct, marks) <= start * (1 - cfg.daily_loss_limit)


def locked_margin(state: dict, acct: str) -> float:
    return sum(p.get("margin_locked", p["margin"]) for p in state["positions"] if p["acct"] == acct) + \
        sum(o["margin"] for o in state["orders"] if o["acct"] == acct)


__all__ = ["round_sz", "tier_max_lev", "stop_pct_for", "size_order", "cooldown_until", "in_cooldown",
           "session_date", "session_key", "account_mtm", "anchor_sessions", "daily_loss_hit", "locked_margin",
           "liq_price_short"]
