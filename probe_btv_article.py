"""
One-time check (29 Nov 2026), run on David's PC by probe-catchup.yml (check = btv-article): why bTV's article pages
give the catch-up "no headline/date". Opens bTV's sitemap once and ONE article page that GitHub doesn't have yet
(a single page load, as a browser - bTV is an as_browser outlet), and writes probe_btv_article.json: the answer's
status, where the headline and the date could be found, and the page's <head> (no scripts, no article text).
Changes nothing.
"""

import json
import re

import requests

import catchup
import collect
import headline_watch
from feeds import OUTLETS

OUT = "probe_btv_article.json"
btv = next(o for o in OUTLETS if o["name"] == "bTV Novinite")
headers = collect.BROWSER_HEADERS
report = {"outlet": btv["name"]}

known, sent = catchup.load_known()
report["github_list"] = "unreachable" if known is None else f"{len(known)} links"
sitemap = catchup._get(btv["catchup"]["sitemap"], headers, catchup.SITEMAP_BYTES)
if sitemap is None:
    report["sitemap"] = "refused or unreachable"
else:
    links = catchup.sitemap_links(sitemap)
    missing = [(l, t) for l, t in links if known is not None and l not in known]
    report["sitemap"] = f"{len(links)} links, {len(missing)} not on GitHub"
    report["missing_examples"] = [l for l, _ in missing[:5]]
    if missing:
        link, when = missing[0]
        report["opened"] = link
        report["sitemap_time"] = when.isoformat() if when else None
        try:
            r = requests.get(link, headers=headers, timeout=collect.TIMEOUT)
            page = r.text
            report["status"] = r.status_code
            report["final_url"] = r.url
            report["bytes"] = len(r.content)
            report["content_type"] = r.headers.get("content-type")
            report["server"] = r.headers.get("server")
            report["cloudflare_ray"] = bool(r.headers.get("cf-ray"))
            report["looks_like_challenge"] = bool(re.search(r"just a moment|cf-chl|challenge-platform|attention required", page, re.I))
            parts = headline_watch.page_parts(page)
            report["headline_parts"] = parts
            report["headline_chosen"] = headline_watch.page_headline(parts)
            m = catchup.PUBLISHED.search(page)
            report["date_found"] = (m.group(1) or m.group(2)) if m else None
            report["date_like_bits"] = sorted(set(re.findall(
                r'(?:article:published_time|datePublished|dateCreated|pubdate|published|<time[^>]*datetime)[^>]{0,80}', page, re.I)))[:10]
            report["has_h1"] = "<h1" in page.lower()
            a = catchup.read_article(link, btv, headers, when)
            report["catchup_result"] = "refused" if a is None else ("no headline/date" if a == "" else {k: a[k] for k in ("title", "published")})
            head = re.search(r"<head[^>]*>(.*?)</head>", page, re.S | re.I)
            head = head.group(1) if head else page[:8000]
            head = re.sub(r"<script\b.*?</script>", "<script>…</script>", head, flags=re.S | re.I)
            head = re.sub(r"<style\b.*?</style>", "<style>…</style>", head, flags=re.S | re.I)
            report["head"] = head[:8000]
        except requests.RequestException as e:
            report["error"] = f"{type(e).__name__}: {e}"

with open(OUT, "w", encoding="utf-8") as f:
    json.dump(report, f, ensure_ascii=False, indent=1)
print(json.dumps({k: v for k, v in report.items() if k != "head"}, ensure_ascii=False, indent=1))
