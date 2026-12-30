"""Durable, atomic persistence for a desk data dir. Crash-safe ordering:
state.json (which carries the not-yet-flushed journal rows) is saved BEFORE trades.csv is appended,
and rows carry a deterministic event_id so a replay after a crash never duplicates a row."""
from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime

from .config import CST
from .risk import session_date

COLS = ["ts_cst", "session", "account", "event", "pos_id", "coin", "side", "price", "size", "notional", "fee",
        "slippage_bps", "funding", "pnl", "equity", "price_source", "reason", "event_id"]
LIVE_DIR = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def atomic_write_text(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    dfd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def atomic_write_json(path, obj):
    atomic_write_text(path, json.dumps(obj, indent=1, default=str))


def event_id(e, seq=0):
    return "{}|{}|{}|{}|{:.10g}|{:.10g}|{}".format(e.get("pos_id", ""), e.get("acct", ""), e["event"], e.get("ts", 0),
                                                 float(e.get("price") or 0), float(e.get("size") or 0), seq)


def event_row(e, state):
    t = int(e.get("ts") or 0)
    dt = datetime.fromtimestamp(t / 1000, CST)
    acct = e.get("acct", "both")
    eq = e.get("equity_after")
    if eq is None and acct in state.get("accounts", {}):
        eq = state["accounts"][acct]["equity"]
    return {"ts_cst": dt.strftime("%Y-%m-%d %H:%M"), "session": session_date(dt), "account": acct,
            "event": e["event"], "pos_id": e.get("pos_id", ""), "coin": e.get("coin", ""),
            "side": "" if e["event"] in ("SIGNAL_GATED", "FUNDING", "ROLE_SKIPPED", "PASS_ERROR") else
                    ("sell" if e["event"] in ("FILL_ENTRY", "ORDER_PLACED", "ORDER_EXPIRED") else "buy"),
            "price": e.get("price", ""), "size": e.get("size", ""),
            "notional": (e.get("price") or 0) * (e.get("size") or 0) if e.get("price") else "",
            "fee": e.get("fee", ""), "slippage_bps": "{:.1f}".format((e.get("slip") or 0) * 1e4),
            "funding": e.get("funding", ""), "pnl": e.get("pnl", ""), "equity": "" if eq is None else eq,
            "price_source": e.get("src", "v2 engine"), "reason": e.get("why", ""), "event_id": e["event_id"]}


class Store:
    def __init__(self, data_dir, allow_live=False):
        self.dir = os.path.realpath(data_dir)
        if self.dir == LIVE_DIR and not allow_live:
            raise PermissionError("refusing to use the live Paper Desk dir without explicit cutover flag")
        os.makedirs(self.dir, exist_ok=True)
        self.state_p = os.path.join(self.dir, "state.json")
        self.trades_p = os.path.join(self.dir, "trades.csv")
        self.last_p = os.path.join(self.dir, "last_pass.json")
        self.daily_p = os.path.join(self.dir, "daily.md")
        self.equity_p = os.path.join(self.dir, "equity_log.jsonl")

    def load_state(self):
        if os.path.exists(self.state_p):
            with open(self.state_p) as f:
                return json.load(f)
        return None

    def existing_ids(self):
        if not os.path.exists(self.trades_p) or os.path.getsize(self.trades_p) == 0:
            return set()
        with open(self.trades_p, newline="") as f:
            rd = csv.reader(f, strict=True)
            header = next(rd)
            if header == COLS:
                return {row[-1] for row in rd if len(row) == len(COLS) and row[-1]}
            if header != COLS[:-1]:
                raise ValueError("Unrecognized trades.csv header. No rows appended.")
            # The v1 journal can already contain v2 rows with IDs in an
            # unnamed final column. Preserve them even on a crash retry.
            buf = io.StringIO(newline="")
            writer = csv.writer(buf)
            writer.writerow(COLS)
            seen = set()
            for row in rd:
                if len(row) == len(header):
                    row.append("")
                if len(row) != len(COLS):
                    raise ValueError(f"Unexpected trades.csv width at line {rd.line_num}")
                if row[-1]:
                    seen.add(row[-1])
                writer.writerow(row)
        atomic_write_text(self.trades_p, buf.getvalue())
        return seen

    def commit(self, state, events):
        """Buffer rows in state, save state atomically, then append rows not already in trades.csv."""
        pend = state.setdefault("pending_rows", [])
        counts = {}
        for e in events:
            base = event_id(e)
            seq = counts.get(base, 0)
            counts[base] = seq + 1
            e = dict(e)
            e["event_id"] = event_id(e, seq)
            pend.append(event_row(e, state))
        atomic_write_json(self.state_p, state)
        self.flush_rows(state)

    def flush_rows(self, state):
        pend = state.get("pending_rows") or []
        if not pend:
            return 0
        seen = self.existing_ids()
        new_file = not os.path.exists(self.trades_p) or os.path.getsize(self.trades_p) == 0
        n = 0
        with open(self.trades_p, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
            if new_file:
                w.writeheader()
            for r in pend:
                if r["event_id"] in seen:
                    continue
                rr = dict(r)
                for k in ("price", "size", "notional", "fee", "funding", "pnl", "equity"):
                    if isinstance(rr.get(k), float):
                        rr[k] = "{:.6g}".format(rr[k]) if k in ("price", "size") else "{:.4f}".format(rr[k])
                w.writerow(rr)
                seen.add(r["event_id"])
                n += 1
            f.flush()
            os.fsync(f.fileno())
        state["pending_rows"] = []
        atomic_write_json(self.state_p, state)
        return n

    def write_last_pass(self, report):
        atomic_write_json(self.last_p, report)

    def write_daily(self, text):
        atomic_write_text(self.daily_p, text)

    def append_equity(self, row):
        with open(self.equity_p, "a") as f:
            f.write(json.dumps(row) + "\n")
            f.flush()
            os.fsync(f.fileno())
