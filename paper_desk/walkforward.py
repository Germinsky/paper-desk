"""Purged / embargoed rolling walk-forward splits."""
from __future__ import annotations

from .config import BAR15_MS, DEFAULT, HOUR_MS


def required_purge_ms(cfg=DEFAULT) -> int:
    """purge >= max hold + order TTL + one 15m signal bar."""
    return int(cfg.max_hold_h * HOUR_MS + cfg.order_ttl_min * 60_000 + BAR15_MS)


def walk_forward_splits(start_ms, end_ms, train_ms, test_ms, cfg=DEFAULT, purge_ms=None, embargo_ms=0, step_ms=None):
    """Yield dicts {train: (a, b), test: (c, d)} with c - b >= purge (>= required) and embargo after test."""
    req = required_purge_ms(cfg)
    purge_ms = req if purge_ms is None else purge_ms
    if purge_ms < req:
        raise ValueError("purge {} < required {}".format(purge_ms, req))
    step_ms = step_ms or test_ms
    out = []
    a = start_ms
    while True:
        b = a + train_ms
        c = b + purge_ms
        d = c + test_ms
        if d > end_ms:
            break
        out.append({"train": (a, b), "purge": (b, c), "test": (c, d)})
        a += step_ms + embargo_ms
    return out


def check_no_leakage(split, cfg=DEFAULT) -> bool:
    (a, b), (c, d) = split["train"], split["test"]
    return c - b >= required_purge_ms(cfg) and a < b <= c < d
