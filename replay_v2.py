#!/usr/bin/env python3
"""Compare v2 paper profiles using archived Hyperliquid minutes. Never reads a wallet or writes desk state."""
from __future__ import annotations

import argparse
import gzip
import json
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from paper_desk import engine
from paper_desk.adapters.hyperliquid import HLClient
from paper_desk.backtest import HistMarket
from paper_desk.config import BAR15_MS, DEFAULT, HOUR_MS, MIN_MS, ORIGINAL_V2
from paper_desk.indicators import trigger_and_levels
from paper_desk.risk import account_mtm
from paper_desk.signals import entry_window_open, pullback_trigger, rebound_trigger

ROOT = Path(__file__).resolve().parent
ARCHIVE = ("https://huggingface.co/datasets/tessera-analytics/hyperliquid-ohlcv-1m/resolve/"
           "720695946c69e27381bf751fa06f0c07bba65ffd")
# The public archive does not cover XRP. Restrict both profiles to identical markets.
INFO = {c: dict(szDecimals=d, maxLeverage=lev) for c, d, lev in
        (("BTC", 5, 40), ("ETH", 4, 25), ("SOL", 2, 20))}
MONTHS = ("2026-08", "2026-09", "2026-10", "2026-11")
DEC_ARCHIVE = ("https://huggingface.co/datasets/JohnGavin/finance-data/resolve/"
               "492c2c4d82c448a11046136d2e765a04067df71e/hyperliquid/perp_1m")
FOLLOWUP_ARCHIVE = ("https://huggingface.co/datasets/JohnGavin/finance-data/resolve/"
                    "a4de8852c38d401e6b15a6430c9b03bda006864d/hyperliquid/perp_1m")
FOLLOWUP = ("followup", "2026-12-19", "2026-12-29")
WINDOWS = (("development", "2026-08-11", "2026-10-01"),
           ("selection", "2026-10-01", "2026-11-01"),
           ("selection", "2026-11-01", "2026-12-01"),
           ("holdout", "2026-12-01", "2026-12-19"))


def utc(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


def download(folder, followup=False):
    folder.mkdir(exist_ok=True, parents=True)
    for day in range(1, 29 if followup else 19):
        path = folder / f"{day:02}.parquet"
        if not path.exists():
            archive = FOLLOWUP_ARCHIVE if day > 18 else DEC_ARCHIVE
            url = f"{archive}/date=2026-12-{day:02}/part.parquet"
            with urllib.request.urlopen(url, timeout=90) as src:
                raw = src.read()
            if not raw.endswith(b"PAR1"):
                raise ValueError("Incomplete archive download")
            path.write_bytes(raw)
    for coin in INFO:
        for month in (() if followup else MONTHS):
            path = folder / f"ohlcv_1m_{coin}_{month}.csv.gz"
            if not path.exists():
                with urllib.request.urlopen(f"{ARCHIVE}/{path.name}", timeout=90) as src:
                    raw = src.read()
                gzip.decompress(raw)  # check integrity before caching
                path.write_bytes(raw)
        path = folder / f"{coin}_funding.json"
        if not path.exists():
            client = HLClient(DEFAULT.user_agent, budget_s=180)
            rows = client.funding(coin, utc("2026-07-24"), utc("2026-12-19") - 1)
            validate_funding(rows)
            path.write_text(json.dumps(rows))

    if followup:
        from paper_desk.adapters.macro import fetch_macro

        path = folder / "followup_macro.json"
        if not path.exists():
            series, sources = fetch_macro(DEFAULT.user_agent)
            followup_series(series)
            path.write_text(json.dumps(dict(series=series, sources=sources)))
        for coin in INFO:
            path = folder / f"{coin}_later.json"
            if not path.exists():
                rows = HLClient(DEFAULT.user_agent).funding(coin, utc(FOLLOWUP[1]), utc(FOLLOWUP[2]) - 1)
                validate_funding(rows, *FOLLOWUP[1:])
                path.write_text(json.dumps(rows))


def followup_series(series):
    """Require the relevant US sessions. Trim newer data before simulation."""
    from paper_desk.config import ET
    expected = [17, 18, 21, 22, 23, 24, 28]
    out = {}
    for key in ("nq", "vix", "vix3m", "dxy"):
        rows = [(t, v) for t, v in series.get(key, []) if utc("2026-12-17") <= t * 1000 < utc(FOLLOWUP[2])]
        if [datetime.fromtimestamp(t, ET).day for t, _ in rows] != expected:
            raise ValueError(f"Missing or duplicate follow-up macro sessions for {key}")
        out[key] = rows
    return out


def validate_funding(rows, start="2026-07-24", end="2026-12-19"):
    hours = [int(r["time"]) // HOUR_MS for r in rows]
    if hours != list(range(utc(start) // HOUR_MS, utc(end) // HOUR_MS)):
        raise ValueError("Missing, out-of-order or duplicate funding hours")


def quarter_hours(minutes):
    """Only aggregate complete UTC buckets. Never invent an intrabar path."""
    out, bucket = [], []
    for bar in minutes:
        if not bucket or bar["t"] // BAR15_MS != bucket[0]["t"] // BAR15_MS:
            bucket = []
        bucket.append(bar)
        if len(bucket) == 15:
            out.append(dict(t=bucket[0]["t"], o=bucket[0]["o"], c=bar["c"],
                            h=max(x["h"] for x in bucket), l=min(x["l"] for x in bucket)))
    return out


def load(folder, macro_path, followup=False):
    import pyarrow.parquet as pq

    minutes, bars, funding = {}, {}, {}
    december = {c: [] for c in INFO}
    for day in range(1, 29 if followup else 19):
        table = pq.read_table(folder / f"{day:02}.parquet",
                              columns=["time", "coin", "open", "high", "low", "close"],
                              filters=[("coin", "in", list(INFO)), ("traded", "=", True)])
        day_start = utc(f"2026-12-{day:02}")
        for row in table.to_pylist():
            ts = row["time"]
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            t = int(ts.timestamp() * 1000)
            if not day_start <= t < day_start + 24 * HOUR_MS:
                raise ValueError(f"Unexpected date in December archive day {day}")
            december[row["coin"]].append(dict(t=t, o=row["open"],
                                               h=row["high"], l=row["low"], c=row["close"]))
    for coin in INFO:
        rows = []
        for month in (() if followup else MONTHS):
            with gzip.open(folder / f"ohlcv_1m_{coin}_{month}.csv.gz", "rt") as f:
                if not next(f).startswith("time,coin,open,high,low,close,"):
                    raise ValueError("Unexpected archive format")
                for line in f:
                    when, symbol, op, hi, lo, cl, _ = line.split(",", 6)
                    t = utc(when)
                    o, h, l, c = map(float, (op, hi, lo, cl))
                    if (symbol != coin or not when.startswith(month) or t % MIN_MS
                            or (rows and t <= rows[-1]["t"]) or not 0 < l <= min(o, c) <= max(o, c) <= h):
                        raise ValueError(f"Invalid {coin} minute at {when}")
                    rows.append(dict(t=t, o=o, h=h, l=l, c=c))
        for b in sorted(december[coin], key=lambda x: x["t"]):
            if ((rows and b["t"] <= rows[-1]["t"]) or b["t"] % MIN_MS or not
                    0 < b["l"] <= min(b["o"], b["c"]) <= max(b["o"], b["c"]) <= b["h"]):
                raise ValueError(f"Invalid {coin} minute at {b['t']}")
            rows.append(b)
        minutes[coin], bars[coin] = rows, quarter_hours(rows)
        funding[coin] = json.loads((folder / f"{coin}_funding.json").read_text())
        validate_funding(funding[coin])
        if followup:
            later = json.loads((folder / f"{coin}_later.json").read_text())
            validate_funding(later, *FOLLOWUP[1:])
            funding[coin].extend(later)
    if followup:
        recent = json.loads((folder / "followup_macro.json").read_text())
        return minutes, bars, funding, followup_series(recent["series"]), INFO
    macro = json.loads(macro_path.read_text())["macro_cache"]
    series = {k: [x for x in macro[k] if x[0] >= utc("2026-07-01") / 1000]
              for k in ("nq", "vix", "vix3m", "dxy")}
    if any(not v or v[0][0] > utc("2026-08-07") / 1000 or v[-1][0] < utc("2026-12-18") / 1000
           for v in series.values()):
        raise ValueError("Use the macro cache from the initial repository snapshot")
    return minutes, bars, funding, series, INFO


class Replay(HistMarket):
    """Only skip impossible entries. All sizing, fills and P&L go through the shared engine."""

    def __init__(self, *args, delay_min=0):
        super().__init__(*args)
        self.prices = {c: {r["t"]: r["c"] for r in bars} for c, bars in self.c1.items()}
        self.delay_min = delay_min
        self.end = None

    def signal_ctx(self, coin, decision_ms, c15, state):
        if decision_ms == self.end or not entry_window_open(decision_ms, self.cfg)[0]:
            return None
        bars = c15[coin]
        lv = trigger_and_levels(bars[-400:], self.cfg)
        if not lv or not (rebound_trigger(lv) if self.cfg.entry_model == "rebound"
                          else pullback_trigger(bars, lv, self.cfg)[0]):
            return None
        ctx = super().signal_ctx(coin, decision_ms, c15, state)
        if self.delay_min and ctx:
            # Stress only eligibility. No future price is used to set the order.
            ctx["placed_ms"] = decision_ms + self.delay_min * MIN_MS
        return ctx


def run(market, cfg, start, end):
    state = engine.new_state(cfg)
    # Include the decision at start, exclude the one at end.
    state["v2_cursor_ms"] = start - MIN_MS
    market.cfg = cfg
    market.end = end
    peak = {acct: cfg.start_balance for acct, _ in cfg.accounts}
    dd = dict.fromkeys(peak, 0.0)
    gaps = set()
    marks = {}

    def observe(st, close):
        for order in st["positions"] + st["orders"]:
            coin = order["coin"]
            price = market.prices[coin].get(close - MIN_MS)
            if price is None:
                gaps.add((coin, close))
            else:
                marks[coin] = price
        for acct in peak:
            value = account_mtm(st, acct, marks)
            peak[acct] = max(value, peak[acct])
            dd[acct] = max(dd[acct], 1 - value / peak[acct])

    events = engine.drive(state, end, market, cfg, on_minute=observe)
    if state["positions"] or state["orders"]:
        raise ValueError("Replay ends with outstanding exposure. Extend the window to settle it.")
    results = {}
    for acct, a in state["accounts"].items():
        journal = [e for e in events if e["acct"] == acct]
        net = a["equity"] - cfg.start_balance
        trades = [p for p in state["closed"] if p["acct"] == acct]
        if (len(trades) != sum(e["event"] == "FILL_ENTRY" for e in journal)
                or abs(sum(p["realized"] for p in trades) - net) > 1e-7
                or abs(sum(e["pnl"] for e in journal) - net) > 1e-7):
            raise ValueError("Incomplete trade history or P&L mismatch")
        results[acct] = dict(trades=len(trades), wins=sum(p["realized"] > 0 for p in trades),
                             net=round(net, 4), fees=round(sum(p["fees"] for p in trades), 4),
                             funding=round(sum(p["funding"] for p in trades), 4),
                             max_dd_pct=round(100 * dd[acct], 3),
                             passive_covers=sum(bool(e.get("maker")) for e in journal),
                             expired=sum(e["event"] == "ORDER_EXPIRED" for e in journal))
    gated = [e for e in events if e["event"] == "SIGNAL_GATED" and e["acct"] == "both"]
    reasons = Counter()
    for e in gated:
        for block in e["why"].split(" || ")[0].split(" | "):
            reasons["Score" if block.startswith("Score ") else block.split(":")[0]] += 1
    return dict(missing_exposed_minutes=len(gaps), gated_signals=len(gated),
                gate_reasons=dict(reasons), accounts=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "cache" / "replay")
    parser.add_argument("--macro-state", type=Path, default=ROOT / "state.json")
    parser.add_argument("--fetch", action="store_true", help="download public archives and funding to cache")
    window = parser.add_mutually_exclusive_group()
    window.add_argument("--followup", action="store_true", help="new December 19–28 check with fresh accounts")
    window.add_argument("--split", action="store_true", help="reset accounts at each research window")
    parser.add_argument("--delay-min", type=int, choices=range(15), default=0,
                        help="delay order eligibility while keeping the same reference price")
    args = parser.parse_args()
    if args.fetch:
        download(args.data_dir, args.followup)
    market = Replay(*load(args.data_dir, args.macro_state, args.followup), delay_min=args.delay_min)
    profiles = {"original": ORIGINAL_V2,
                "execution_only": DEFAULT.with_(entry_model="pullback"),
                "original_sizing": DEFAULT.with_(risk_limits=(), max_open=3),
                "revised": DEFAULT,
                "double_slippage": DEFAULT.with_(maker_slip=2 * DEFAULT.maker_slip,
                                                  hist_stop_slip=2 * DEFAULT.hist_stop_slip,
                                                  min_taker_slip=2 * DEFAULT.min_taker_slip,
                                                  timeout_penalty_slip=2 * DEFAULT.timeout_penalty_slip)}
    windows = WINDOWS if args.split else (("continuous", WINDOWS[0][1], WINDOWS[-1][2]),)
    if args.followup:
        windows = (FOLLOWUP,)
    for name, left, right in windows:
        start, end = utc(left), utc(right)
        missing = {c: (end - start) // MIN_MS - sum(start <= t < end for t in prices)
                   for c, prices in market.prices.items()}
        print(json.dumps(dict(window=name, start=left, end_exclusive=right,
                              delay_min=args.delay_min, missing_minutes=missing)), flush=True)
        for label, cfg in profiles.items():
            result = run(market, cfg.with_(whitelist=tuple(INFO)), start, end)
            print(json.dumps(dict(profile=label, **result)), flush=True)


if __name__ == "__main__":
    main()
