"""Macro Scout v2 data: CBOE free daily CSVs (VIX, VIX3M, VVIX) with Yahoo fallback, Yahoo for NQ and DXY.
Returns [(ts_seconds, close)] series; closed-bar filtering happens in signals.macro_v2."""
from __future__ import annotations

import csv
import io
import json
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CBOE = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}?interval=1d&range=6mo"


def _get(url, ua, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0" if "yahoo.com" in url else ua})
    with urllib.request.urlopen(req, timeout=timeout) as r:   # follows the CBOE 307 redirect
        return r.read()


def parse_cboe_csv(text: str):
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return []
    hdr = [h.strip().upper() for h in rows[0]]
    ci = hdr.index("CLOSE") if "CLOSE" in hdr else 1
    out = []
    for r in rows[1:]:
        try:
            d = datetime.strptime(r[0].strip(), "%m/%d/%Y")
            v = float(r[ci])
        except (ValueError, IndexError):
            continue
        ts = int(datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET).timestamp())
        out.append((ts, v))
    return out


def parse_yahoo(raw: bytes):
    r = json.loads(raw)["chart"]["result"][0]
    return [(int(t), float(c)) for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if c is not None]


def fetch_macro(ua, getter=_get):
    """Returns (series dict, sources dict). Never raises for a single failed source."""
    series, sources = {}, {}
    for key, cboe_name, ysym in (("vix", "VIX", "^VIX"), ("vix3m", "VIX3M", "^VIX3M"), ("vvix", "VVIX", "^VVIX")):
        try:
            s = parse_cboe_csv(getter(CBOE.format(cboe_name), ua).decode("utf-8", "ignore"))
            if len(s) >= 2:
                series[key], sources[key] = s, "CBOE " + cboe_name
                continue
            raise ValueError("short CBOE series")
        except Exception as e:
            sources[key] = "CBOE failed ({})".format(type(e).__name__)
        try:
            series[key] = parse_yahoo(getter(YAHOO.format(urllib.request.quote(ysym)), ua))
            sources[key] += "; Yahoo fallback"
        except Exception as e:
            series[key] = []
            sources[key] += "; Yahoo failed ({})".format(type(e).__name__)
    for key, ysym in (("nq", "^IXIC"), ("dxy", "DX-Y.NYB")):
        try:
            series[key], sources[key] = parse_yahoo(getter(YAHOO.format(urllib.request.quote(ysym)), ua)), "Yahoo " + ysym
        except Exception as e:
            series[key], sources[key] = [], "Yahoo failed ({})".format(type(e).__name__)
    return series, sources
