"""
Reading back after a gap, on GitHub (8 Dec 2026): the articles some GitHub outlets published while no update ran.

Their feeds list only the newest articles, so after a few hours without an update the oldest part of the gap is lost
(night of 7-8 Dec, 12 h without updates: Fakti 18 articles instead of ~119, Dnes.bg 9 instead of ~26).
For the outlets whose sites offer a list that reaches further back (checked 8 Dec, robots.txt allows each), feeds.py
names it as "read_back":
  {"sitemap": address}                - a Google News sitemap WITH headlines (Fakti, Mediapool, Actualno: 1-2 days),
                                        one extra request
  {"pages": address with {n}, "max": N} - the same list as the normal one, page n = 2, 3, ... (News.bg's "latest"
                                        page, Evrocom's feed), read until it reaches the time we last read the outlet
It works only when the outlet was last read more than GAP_MINUTES ago, so in the normal ~30-minute cycle it sends
no extra requests. Articles found this way are marked "catchup": collect.py only ADDS them, never treats them as
renamed versions of articles it already has (like the PC's catchup.py). Article pages are never opened here.
Not possible (8 Dec): Dnes.bg (only a 9.5 MB sitemap without headlines), Focus (no article list), BTA (feed only).
"""

import time
from datetime import datetime, timedelta

import requests

import bot_sign
import collect
from limits import within

GAP_MINUTES = 45        # last read longer ago than this: read back
MAX_HOURS = 48          # never further back than this (older articles don't reach their stories anyway)
SITEMAP_BYTES = 3_000_000
PAUSE = 3               # seconds between pages (or the outlet's crawl-delay, if longer)


def _get(url, limit):
    def read():
        with requests.get(url, headers=collect.HEADERS, timeout=collect.TIMEOUT, stream=True,
                          auth=bot_sign.AUTH) as r:
            if r.status_code != 200:
                return None
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) >= limit:
                    break
            return body
    try:
        return within(60, read)
    except Exception:
        return None


def _parse(outlet, body, kind):
    if kind == "sitemap":
        return collect.read_news_sitemap(body.decode("utf-8", errors="replace"), outlet)
    if outlet.get("page"):
        return collect.read_newsbg_page(body.decode("utf-8", errors="replace"), outlet)
    return collect.read_feed(body, outlet)


def read_back(outlet, last_ok, now):
    """(articles, note) published since `last_ok` that the outlet's longer list still shows; ([], "") if no gap."""
    cfg = outlet.get("read_back")
    if not cfg or not last_ok:
        return [], ""
    since = datetime.fromisoformat(last_ok)
    if now - since < timedelta(minutes=GAP_MINUTES):
        return [], ""
    since = max(since - timedelta(minutes=30), now - timedelta(hours=MAX_HOURS))   # a little overlap
    found, requests_made = [], 0
    if cfg.get("sitemap"):
        url = cfg["sitemap"]
        body = _get(url, SITEMAP_BYTES) if collect.allowed(url) else None
        requests_made = 1
        if body:
            found = _parse(outlet, body, "sitemap")
    else:
        collect.allowed(cfg["pages"].format(n=2))       # loads the outlet's robots.txt, so its crawl-delay is known
        pause = max(PAUSE, collect.crawl_delay(cfg["pages"].format(n=2)))
        for n in range(2, cfg.get("max", 8) + 1):
            url = cfg["pages"].format(n=n)
            if not collect.allowed(url):
                break
            time.sleep(pause)
            body = _get(url, SITEMAP_BYTES)
            requests_made += 1
            if body is None:
                break             # refused or unreachable: stop, try again next time
            page = _parse(outlet, body, "pages") if body else []
            if not page:
                break
            found += page
            dates = [datetime.fromisoformat(a["published"]) for a in page if a.get("published")]
            if not dates or min(dates) < since:
                break             # this page already reaches back to where we last read
    keep = [a for a in found if a.get("published") and datetime.fromisoformat(a["published"]) >= since]
    for a in keep:
        a["catchup"] = True
    hours = (now - since).total_seconds() / 3600
    return keep, f"read back {hours:.0f} h ({requests_made} request{'s' if requests_made != 1 else ''})"
