"""
One-time check (14 Dec 2026), run on David's PC by probe-catchup.yml (check = bta): does BTA's feed answer David's
home connection? Since 8 Dec it shows GitHub's servers Cloudflare's "prove you're human" check (HTTP 403).
Sends exactly ONE request, the same one collect.py would send (BTA's feed only, as a browser: BTA is an as_browser
outlet), and writes probe_bta.json: the answer's status, whether Cloudflare challenged it, how many articles the
feed lists and the newest one's time. Changes nothing.
"""

import json

import requests

import collect
from feeds import OUTLETS

OUT = "probe_bta.json"
bta = next(o for o in OUTLETS if o["name"] == "BTA")
report = {"outlet": "BTA", "url": bta["feed"]}
try:
    r = requests.get(bta["feed"], headers=collect.BROWSER_HEADERS, timeout=collect.TIMEOUT)
    report["status"] = r.status_code
    report["cloudflare_challenge"] = r.headers.get("cf-mitigated") == "challenge"
    report["content_type"] = r.headers.get("content-type")
    if r.status_code == 200:
        articles = collect.read_feed(r.content, bta)
        report["articles_in_feed"] = len(articles)
        times = sorted(a["published"] for a in articles if a.get("published"))
        report["newest"] = times[-1] if times else None
        report["oldest"] = times[0] if times else None
except requests.RequestException as e:
    report["error"] = type(e).__name__
print(json.dumps(report, ensure_ascii=False, indent=1))
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(report, f, ensure_ascii=False, indent=1)
