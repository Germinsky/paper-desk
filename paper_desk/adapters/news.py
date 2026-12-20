"""News Filter v2: verified RSS 2.0 feeds, 10-minute cache, clean User-Agent, timezone-aware datetimes."""
from __future__ import annotations

import json
import os
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime


def _get(url, ua, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def parse_feed(raw: bytes, src: str):
    root = ET.fromstring(raw)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        pd = (it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date") or "").strip()
        if not title or not pd:
            continue
        try:
            dt = parsedate_to_datetime(pd)
        except Exception:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
        out.append({"title": title, "time": dt.isoformat(), "time_ms": int(dt.timestamp() * 1000), "src": src})
    return out


def fetch_news(feeds, ua, cache_path=None, cache_s=600, now_s=None, getter=_get):
    """Returns (items, feeds_ok, errors, skipped). skipped=True only if fewer than 2 feeds succeed."""
    now_s = time.time() if now_s is None else now_s
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path) as f:
                c = json.load(f)
            if now_s - c["s"] <= cache_s:
                return c["items"], c["ok"], c["errors"], c["ok"] < 2
        except Exception:
            pass
    items, ok, errors = [], 0, []
    for u in feeds:
        src = u.split("/")[2]
        try:
            items += parse_feed(getter(u, ua), src)
            ok += 1
        except Exception as e:
            errors.append("{}: {}".format(src, type(e).__name__))
    if cache_path:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            tmp = cache_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"s": now_s, "items": items, "ok": ok, "errors": errors}, f)
            os.replace(tmp, cache_path)
        except Exception:
            pass
    return items, ok, errors, ok < 2
