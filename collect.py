"""
Collect new articles from every outlet in feeds.py and add them to the archive.

Each run:
  - reads every outlet's feed (or news sitemap), politely, respecting robots.txt,
  - adds articles it hasn't seen before to data/articles.json (the last KEEP_DAYS days),
  - copies every article into data/articles/YYYY-MM.json, which is never deleted,
  - records how each outlet did in data/outlet_status.json.

Sites marked gentle (BTA) are asked once per run; if they say "wait", we wait
as long as they ask before trying again. That waiting time is kept in data/state.json.

Run with:   python collect.py
"""

import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import feedparser
import requests

from feeds import OUTLETS
from versions import Index, collapse, merge
import link_check
import bot_sign
import read_back
from limits import within

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

USER_AGENT = "NewsReferenceBot/0.1 (+https://newsreference.bg)"
HEADERS = {"User-Agent": USER_AGENT}
# Used only for the outlets marked as_browser in feeds.py (BTA, bTV).
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml;q=0.9, text/html;q=0.8, */*;q=0.5",
    "Accept-Language": "bg-BG,bg;q=0.9,en;q=0.8",
}
TIMEOUT = 20
PAGE_SECONDS = 45      # the most one article page may take in total (limits.py)
# Time budget for one run (9 Nov 2026): GitHub stops a run after 30 minutes. After a long pause
# (e.g. hours without updates) there are hundreds of new articles; reading all their pages for photos
# would take too long, so after these many minutes we stop reading photo pages and skip the extras
# (older photos, deleted-articles check). Articles are still collected; photos come in later runs.
RUN_START = time.monotonic()
PHOTO_MINUTES = 8      # new articles' photo pages: only during the first 8 minutes of a run
EXTRAS_MINUTES = 11    # older photos and the deleted-articles check: only if we're not past 11 minutes


def minutes_spent():
    return (time.monotonic() - RUN_START) / 60
KEEP_DAYS = 7               # how long articles stay in the archive
DEFAULT_WAIT = 30 * 60      # if a site says "too many requests" without saying how long, wait 30 min

DATA = "data"
ARTICLES_FILE = os.path.join(DATA, "articles.json")      # last KEEP_DAYS days, used for grouping
MONTHS_DIR = os.path.join(DATA, "articles")              # every article ever collected, one file per month
STATUS_FILE = os.path.join(DATA, "outlet_status.json")
STATE_FILE = os.path.join(DATA, "state.json")

NOW = datetime.now(timezone.utc)

# Outlets marked "local" in feeds.py refuse GitHub's servers. On GitHub we don't ask them at all;
# we use what David's PC read for them (fetch_local.py), downloaded by the workflow into local_in/.
# On David's own PC (run_all.bat) they are read directly as usual.
# True only on GitHub's own servers (not on David's PC, which also runs GitHub jobs: "self-hosted")
ON_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") != "self-hosted"
LOCAL_FILE = os.path.join("local_in", "local_articles.json")
LOCAL_MAX_AGE = timedelta(minutes=75)   # older than this = the PC is probably off

# Photos: the feed's photo is often missing, a small crop or an icon. The photo the outlet itself picked
# for its article is announced at the top of the article page ("og:image", the one Facebook and Viber
# show in link previews). We read only the top of the page, once per new article, and remember the
# answer in page_images.json so we never ask twice. On David's PC the memory lives outside the project
# folder (NR_CACHE_DIR), because GitHub cleans the project folder before every run.
PAGE_IMAGES_FILE = os.path.join(os.environ.get("NR_CACHE_DIR") or DATA, "page_images.json")
PAGE_IMAGES_KEEP = 20000        # remember this many articles' photos
MAX_PAGE_READS = 20             # per outlet per run; the rest keep the feed photo
HEAD_BYTES = 250_000            # og:image is in the <head>; never read more than this
OG_TAG = re.compile(r"""<meta[^>]+(?:property|name)\s*=\s*["'](og:image(?::secure_url)?|twitter:image(?::src)?)["'][^>]*>""", re.I)
OG_CONTENT = re.compile(r"""content\s*=\s*["']([^"']+)["']""", re.I)
JUNK_IMAGE = re.compile(r"\.(svg|gif)(\?|$)|(?<![a-z0-9])(logo|icons?|avatar|placeholder|default|pixel|spacer|emoji)(?![a-z])", re.I)


def load_local_articles():
    data = load_json(LOCAL_FILE, None) if ON_GITHUB else None
    if not data:
        return None
    if NOW - datetime.fromisoformat(data["fetched_at"]) > LOCAL_MAX_AGE:
        return None
    return data


def from_local(outlet, local):
    """Articles for a 'local' outlet, as read by David's PC. Returns (articles, status, note)."""
    if local is None:
        return [], "waiting", "waiting for David's PC (it reads this outlet; the PC is off or hasn't run yet)"
    entry = local["outlets"].get(outlet["name"])
    if entry is None:
        return [], "waiting", "not in the PC's latest batch"
    return entry["articles"], entry["status"], ("via David's PC; " + entry["note"]).rstrip("; ")
_robots = {}


# ---------------------------------------------------------------- small helpers

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"   # write to a temp file first, so a crash never leaves a half-written file
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def clean_text(raw, limit=300):
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


# 23 Nov 2026: Club Z's feed turns every quotation mark into ";" (";Нова надежда;" where its own page says
# "Нова надежда"). A ";" that opens a word and the next ";" that closes one become quotes again; a real
# semicolon ("думи; други думи") has a space after it and stays.
SEMICOLON_QUOTES = re.compile(r'(^|[\s(\[–—/-]);([^;\s](?:[^;]*?[^;\s])?);(?=$|[\s,.:!?)\]–—/…-])')
SEMICOLON_OUTLETS = {o["name"] for o in OUTLETS if o.get("semicolon_quotes")}
QUOTES_REPAIR = "semicolon-quotes-2026-11-23"   # marker in state.json: the saved headlines were repaired


def fix_semicolon_quotes(title):
    return SEMICOLON_QUOTES.sub(r'\1"\2"', title) if title else title


def repair_semicolon_quotes():
    """Once: put the quotes back into the headlines we already saved from those outlets (the 7-day file, the
    monthly archive, the saved story days). Must run before the feeds are compared with what we have, or every
    repaired headline would look like a renamed article. Running it again changes nothing."""
    def fix_article(a):
        if a.get("outlet") not in SEMICOLON_OUTLETS:
            return 0
        n = 0
        for x in [a] + a.get("versions", []):
            new = fix_semicolon_quotes(x.get("title"))
            if new != x.get("title"):
                x["title"] = new
                n += 1
        return n

    changed = 0
    files = [ARTICLES_FILE] + [os.path.join(MONTHS_DIR, f) for f in sorted(os.listdir(MONTHS_DIR))
                               if f.endswith(".json")] if os.path.isdir(MONTHS_DIR) else [ARTICLES_FILE]
    for path in files:
        data = load_json(path, None)
        if data is None:
            continue
        arts = data["articles"] if isinstance(data, dict) else data
        n = sum(fix_article(a) for a in arts)
        if n:
            save_json(path, data)
            changed += n
    days_dir = os.path.join(DATA, "stories")
    for path in [os.path.join(DATA, "stories.json")] + ([os.path.join(days_dir, f) for f in sorted(os.listdir(days_dir))
                                                          if f.endswith(".json")] if os.path.isdir(days_dir) else []):
        data = load_json(path, None)
        if not data or "stories" not in data:
            continue
        n = 0
        for s in data["stories"]:
            broken = {a.get("title") for a in s.get("articles", []) if a.get("outlet") in SEMICOLON_OUTLETS}
            n += sum(fix_article(a) for a in s.get("articles", []))
            if s.get("headline") in broken:          # the story's headline is one of those outlets' headlines
                new = fix_semicolon_quotes(s["headline"])
                if new != s["headline"]:
                    s["headline"] = new
                    n += 1
        if n:
            save_json(path, data)
            changed += n
    print(f"Repaired {changed} saved headlines with ';' instead of quotes ({', '.join(sorted(SEMICOLON_OUTLETS))}).")


def parse_date(value):
    """Turn the many date formats feeds use into a UTC datetime (or None)."""
    if not value:
        return None
    value = value.strip()
    for parse in (lambda v: datetime.fromisoformat(v.replace("Z", "+00:00")),
                  parsedate_to_datetime):
        try:
            d = parse(value)
            if d.tzinfo is None:          # no timezone given: assume Bulgarian time
                d = d.replace(tzinfo=timezone(timedelta(hours=2)))
            return d.astimezone(timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


def allowed(url):
    parts = urlparse(url)
    site = f"{parts.scheme}://{parts.netloc}"
    if site not in _robots:
        rp = RobotFileParser()
        try:
            r = within(TIMEOUT + 10, requests.get, site + "/robots.txt", headers=HEADERS, timeout=TIMEOUT,
                       auth=bot_sign.AUTH)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except requests.RequestException:
            rp.parse([])
        _robots[site] = rp
    return _robots[site].can_fetch(USER_AGENT, url)


# ---------------------------------------------------------------- reading one outlet

def find_image(e):
    """The article's main photo, if the feed gives one. Feeds put it in different places."""
    for m in e.get("media_content", []):
        if m.get("url") and (m.get("medium") in (None, "image") or "image" in m.get("type", "image")):
            return m["url"]
    for m in e.get("media_thumbnail", []):
        if m.get("url"):
            return m["url"]
    for link in e.get("links", []):
        if link.get("rel") == "enclosure" and link.get("type", "").startswith("image") and link.get("href"):
            return link["href"]
    # last resort: the first picture inside the summary or content
    body = (e.get("summary") or "") + "".join(c.get("value", "") for c in e.get("content", []))
    m = re.search(r"<img[^>]+src=[\"']([^\"']+)", body)
    return html.unescape(m.group(1)) if m else ""


def good_image(url):
    """False for icons, logos, tracking pixels and other pictures that aren't an article photo."""
    if not url or not url.startswith(("http://", "https://")):
        return False
    filename = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]   # judge the file's name, not its folders
    return not JUNK_IMAGE.search(filename)


def page_image(url, headers):
    """Like _page_image, but never longer than PAGE_SECONDS in total (see limits.py)."""
    return within(PAGE_SECONDS, _page_image, url, headers)


def _page_image(url, headers):
    """The photo an article page announces for sharing (og:image), "" if it has none,
    or None if the page refused us or couldn't be reached (then we ask again another time)."""
    with requests.get(url, headers=headers, timeout=TIMEOUT, stream=True, auth=bot_sign.AUTH) as r:
        if r.status_code != 200:
            return None
        # Read until the photo tag has passed (some sites, like Novini.bg, put it far down the page,
        # after a "</head>" that isn't the real end of the head), but never more than HEAD_BYTES.
        raw = b""
        for chunk in r.iter_content(16384):
            raw += chunk
            if len(raw) > HEAD_BYTES:
                break
            if b"og:image" in raw and OG_TAG.search(raw.decode("utf-8", errors="ignore")):
                break     # the real <meta property="og:image" ...> tag has arrived (not just the words)
        enc = r.encoding if r.encoding and r.encoding.lower() not in ("iso-8859-1", "latin-1") else "utf-8"
    text = raw.decode(enc, errors="replace")
    found = {}
    for m in OG_TAG.finditer(text):
        c = OG_CONTENT.search(m.group(0))
        if c:
            found.setdefault(m.group(1).lower().split(":")[0], html.unescape(c.group(1)).strip())
    return found.get("og") or found.get("twitter") or ""


def crawl_delay(url):
    try:
        d = _robots.get(f"{urlparse(url).scheme}://{urlparse(url).netloc}")
        return max(1.0, float(d.crawl_delay(USER_AGENT) or 0)) if d else 1.0
    except (TypeError, ValueError):
        return 1.0


def add_page_images(outlet, articles, cache, known=()):
    """Give each new article the photo its own page announces. Old articles and ones we already
    asked about use the remembered answer; the feed's photo stays when the page has none."""
    if outlet.get("gentle") or outlet.get("page_images") is False:
        return 0
    if outlet.get("photos_on_pc") and ON_GITHUB:
        apply_page_images(articles, cache)   # the PC sends these photos (fetch_local.py)
        return 0
    headers = BROWSER_HEADERS if outlet.get("as_browser") else HEADERS
    oldest = NOW - timedelta(days=KEEP_DAYS)
    reads = failed = 0
    for a in articles:
        link = a.get("link")
        if not link:
            continue
        if link in cache:
            apply_page_images([a], cache)
            continue
        if reads >= MAX_PAGE_READS or failed >= 3 or not a.get("published") or minutes_spent() > PHOTO_MINUTES:
            continue
        when = datetime.fromisoformat(a["published"])
        if when < oldest:
            continue
        # an article we already have: only worth asking if it has no photo yet and is still on the front page
        if link in known and (a.get("image") or when < NOW - timedelta(hours=48)):
            continue
        img = ""
        if allowed(link):
            reads += 1
            try:
                img = page_image(link, headers)
            except requests.RequestException:
                img = None
            if img is not None:
                img = fix_image_url(img, link, outlet.get("domain", ""))
            time.sleep(crawl_delay(link))
        if img is None:
            failed += 1      # refused or unreachable: not remembered, so we try again next run;
            continue         # after 3 such pages we stop asking this outlet for this run
        cache[link] = img if good_image(img) else ""
        if cache[link]:
            if a.get("image") and a["image"] != cache[link]:
                a["image_feed"] = a["image"]
            a["image"] = cache[link]
    return reads


BACKFILL_PER_OUTLET = 40       # older articles whose photo we upgrade per outlet per run
BACKFILL_SECONDS = 360          # never spend more than 6 minutes on it per run


def backfill_page_images(cache):
    """Articles collected before we used page photos still have the feed's photo (or none).
    Each run, upgrade some of them: newest first, up to BACKFILL_PER_OUTLET per outlet, outlets side by
    side (each outlet still gets one request at a time, with its pause). Returns (pages read, still to do)."""
    from concurrent.futures import ThreadPoolExecutor
    by_name = {o["name"]: o for o in OUTLETS}
    todo = {}
    if os.path.isdir(MONTHS_DIR):
        for name in os.listdir(MONTHS_DIR):
            if not name.endswith(".json"):
                continue
            for a in load_json(os.path.join(MONTHS_DIR, name), []):
                o = by_name.get(a.get("outlet"))
                if (not o or o.get("gentle") or o.get("page_images") is False
                        or ((o.get("local") or o.get("photos_on_pc")) and ON_GITHUB)
                        or not a.get("link") or a["link"] in cache):
                    continue
                todo.setdefault(o["name"], []).append(a)
    for items in todo.values():
        items.sort(key=lambda a: a.get("published") or "", reverse=True)
    deadline = time.monotonic() + BACKFILL_SECONDS

    def work(name):
        outlet = by_name[name]
        headers = BROWSER_HEADERS if outlet.get("as_browser") else HEADERS
        reads = failed = 0
        for a in todo[name]:
            if reads >= BACKFILL_PER_OUTLET or failed >= 3 or time.monotonic() > deadline:
                break
            link = a["link"]
            if not allowed(link):
                cache[link] = ""
                continue
            reads += 1
            try:
                img = page_image(link, headers)
            except requests.RequestException:
                img = None
            time.sleep(crawl_delay(link))
            if img is None:
                failed += 1
                continue
            img = fix_image_url(img, link, outlet.get("domain", ""))
            cache[link] = img if good_image(img) else ""
        return reads

    with ThreadPoolExecutor(max_workers=12) as pool:
        done = sum(pool.map(work, list(todo)))
    left = sum(1 for items in todo.values() for a in items if a["link"] not in cache)
    return done, left


# Photos that only David's PC can fetch (21 Nov 2026): the PC sends photos only for the articles in the feed it
# reads at that moment, so articles collected while the PC was off (or whose batch arrived too late) stayed without
# a photo for good (Euronews BG: 15 of 136 in a week). GitHub now lists them here and the PC fetches them next run.
PHOTO_TODO_FILE = os.path.join(DATA, "photo_todo_local.json")
PHOTO_TODO_URL = "https://raw.githubusercontent.com/dvdtdrv/NewsReference/data/photo_todo_local.json"
PHOTO_TODO_PER_OUTLET = 40


def save_photo_todo(articles, cache):
    """GitHub side: the last 7 days' articles of the PC's outlets that have no photo and were never asked about."""
    pc = {o["name"] for o in OUTLETS if (o.get("local") or o.get("photos_on_pc"))
          and not o.get("gentle") and o.get("page_images") is not False}
    todo = {}
    for a in sorted(articles, key=lambda a: a.get("published") or "", reverse=True):
        if a.get("outlet") in pc and a.get("link") and not a.get("image") and a["link"] not in cache:
            items = todo.setdefault(a["outlet"], [])
            if len(items) < PHOTO_TODO_PER_OUTLET:
                items.append({"outlet": a["outlet"], "link": a["link"]})
    save_json(PHOTO_TODO_FILE, {"made": NOW.isoformat(), "links": [x for items in todo.values() for x in items]})


KNOWN_LOCAL_FILE = os.path.join(DATA, "known_local.json")


def save_known_local(articles):
    """GitHub side (23 Nov 2026): the links we already have of the outlets the PC catches up on (catchup.py),
    from the last KEEP_DAYS days, so the PC opens only the pages of articles we really missed."""
    names = {o["name"] for o in OUTLETS if o.get("catchup")}
    since = (NOW - timedelta(days=KEEP_DAYS)).isoformat()
    dates = {link: a["published"] for a in articles if a.get("outlet") in names and (a.get("published") or "") >= since
             for link in [a.get("link")] + [v.get("link") for v in a.get("versions", [])] if link}
    # "published": each link's date, so the PC knows where to stop reading bTV's section pages (catchup.py)
    save_json(KNOWN_LOCAL_FILE, {"made": NOW.isoformat(), "links": sorted(dates), "published": dates})


def fetch_photo_todo(cache, seconds=120):
    """PC side: fetch the photos GitHub listed. Returns {link: photo or ""}; "" = the page has no photo
    (so GitHub stops listing it). Pages that refuse us are left out and asked again next run."""
    by_name = {o["name"]: o for o in OUTLETS}
    try:
        todo = requests.get(PHOTO_TODO_URL, timeout=TIMEOUT).json().get("links", [])
    except (requests.RequestException, ValueError):
        return {}
    out, failed = {}, {}
    deadline = time.monotonic() + seconds
    for item in todo:
        o, link = by_name.get(item.get("outlet")), item.get("link")
        if not o or not link or time.monotonic() > deadline or failed.get(o["name"], 0) >= 3:
            continue
        if link in cache:                  # the PC already knows it (its batch reached GitHub too late)
            out[link] = cache[link]
            continue
        if not allowed(link):
            continue
        try:
            img = page_image(link, BROWSER_HEADERS if o.get("as_browser") else HEADERS)
        except requests.RequestException:
            img = None
        time.sleep(max(5, crawl_delay(link)))      # a home connection: be gentle (see link_check.PC_PAUSE)
        if img is None:
            failed[o["name"]] = failed.get(o["name"], 0) + 1
            continue
        img = fix_image_url(img, link, o.get("domain", ""))
        cache[link] = out[link] = img if good_image(img) else ""
    return out


def apply_page_images(articles, cache):
    """Put the remembered page photos on these articles. Returns how many changed."""
    changed = 0
    for a in articles:
        img = cache.get(a.get("link"))
        if img and a.get("image") != img:
            if a.get("image") and not a.get("image_feed"):
                a["image_feed"] = a["image"]   # spare, in case the page photo is later deleted
            a["image"] = img
            changed += 1
    return changed


def apply_page_images_to_months(cache):
    if not os.path.isdir(MONTHS_DIR):
        return
    for name in os.listdir(MONTHS_DIR):
        if name.endswith(".json"):
            path = os.path.join(MONTHS_DIR, name)
            items = load_json(path, [])
            if apply_page_images(items, cache):
                save_json(path, items)


PAGE_IMAGES_VERSION = 3   # bump to ask again every page that earlier gave no photo


def load_page_images():
    cache = load_json(PAGE_IMAGES_FILE, {})
    if cache.get("__version__") != PAGE_IMAGES_VERSION:
        cache = {k: v for k, v in cache.items() if v and not k.startswith("__")}
        cache["__version__"] = PAGE_IMAGES_VERSION
    return cache


def save_page_images(cache):
    items = [("__version__", PAGE_IMAGES_VERSION)] + [kv for kv in cache.items() if not kv[0].startswith("__")][-PAGE_IMAGES_KEEP:]
    os.makedirs(os.path.dirname(PAGE_IMAGES_FILE), exist_ok=True)
    save_json(PAGE_IMAGES_FILE, dict(items))


def fix_image_url(url, link, domain):
    """Make a photo address absolute, and repair 'https://clubz.bg147/...' (missing slash in Club Z's feed)."""
    if not url:
        return ""
    url = requests.utils.requote_uri(url.strip())   # spaces and Cyrillic letters in the address -> %20 etc.
    url = urljoin(link or (f"https://{domain}/" if domain else ""), url)
    if not domain:
        return url
    m = re.match(r"^(https?://(?:www\.)?" + re.escape(domain) + r")(?=[^/:?#])", url)
    return m.group(1) + "/" + url[m.end():] if m else url


def read_feed(content, outlet):
    feed = feedparser.parse(content)
    out = []
    for e in feed.entries:
        # Read the date ourselves first: some feeds (PIK) write "2026-10-31 17:00:00" with no
        # timezone, which feedparser treats as UTC; that's Bulgarian time, 2 hours off.
        when = parse_date(e.get("published") or e.get("updated"))
        t = e.get("published_parsed") or e.get("updated_parsed")
        if when is None and t:
            when = datetime(*t[:6], tzinfo=timezone.utc)
        out.append({
            "outlet": outlet["name"],
            "title": (fix_semicolon_quotes if outlet.get("semicolon_quotes") else str)(clean_text(e.get("title"))),
            "link": e.get("link") or e.get("id") or "",
            "summary": clean_text(e.get("summary")),
            "published": when.isoformat() if when else None,
            "image": (lambda u: u if good_image(u) else "")(fix_image_url(find_image(e), e.get("link"), outlet.get("domain", ""))),
            "raw_date": e.get("published") or e.get("updated") or "",
        })
    return out


def read_news_sitemap(text, outlet):
    """A news sitemap lists each new article as <url> with its address, date and headline."""
    out = []
    for block in re.findall(r"<url>(.*?)</url>", text, re.S):
        loc = re.search(r"<loc>\s*(.*?)\s*</loc>", block, re.S)
        title = re.search(r"<news:title>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</news:title>", block, re.S)
        date = re.search(r"<(?:news:publication_date|lastmod)>\s*(.*?)\s*</", block, re.S)
        if not (loc and title):
            continue
        d = parse_date(date.group(1)) if date else None
        img = re.search(r"<image:loc>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</image:loc>", block, re.S)
        out.append({
            "outlet": outlet["name"],
            "title": clean_text(title.group(1)),
            "link": html.unescape(loc.group(1)),
            "summary": "",
            "published": d.isoformat() if d else None,
            "image": html.unescape(img.group(1)) if img else "",
        })
    return out


def relative_time(text):
    """'преди 15 минути' / 'преди 2 часа' / 'преди 1 ден' / 'току-що' -> a UTC datetime, or None."""
    t = text.strip().lower()
    if "току-що" in t or "сега" in t:
        return NOW
    m = re.search(r"(\d+)\s*(секунд|минут|час|ден|дни)", t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    step = {"секунд": timedelta(seconds=1), "минут": timedelta(minutes=1), "час": timedelta(hours=1),
            "ден": timedelta(days=1), "дни": timedelta(days=1)}[unit]
    return NOW - n * step


def read_newsbg_page(text, outlet):
    """News.bg has no feed or sitemap, so we read its public "latest news" page (robots.txt allows it).
    Since its redesign (8 Dec 2026) each item is an <a class="cover ..."> (the top one) or <a class="card"> with the
    headline in its title element, a photo and an exact <time datetime="...">. Before, items were <div class="topic">
    with a relative time like "преди 2 часа" (still read, in case the old layout comes back)."""
    out = []
    for link, block in re.findall(r'<a\s+href="([^"]+)"\s+class="(?:card|cover\b[^"]*)">(.*?)</a>', text, re.S):
        title = re.search(r'class="(?:card|cover)__title[^"]*">(.*?)</h[23]>', block, re.S)
        when = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        img = re.search(r'<img src="([^"]+)"', block)
        d = parse_date(when.group(1)) if when else None
        if not title:
            continue
        out.append({
            "outlet": outlet["name"],
            "title": clean_text(re.sub(r"<[^>]+>", " ", title.group(1))),
            "link": html.unescape(link),
            "summary": "",
            "published": d.isoformat() if d else None,
            "image": html.unescape(img.group(1)) if img else "",
        })
    for block in re.findall(r'<div class="topic">(.*?)</li>', text, re.S):      # the layout before 8 Dec 2026
        link = re.search(r'<a href="([^"]+)" class="title">\s*(.*?)\s*</a>', block, re.S)
        when = re.search(r'<p class="time">\s*(.*?)\s*</p>', block, re.S)
        img = re.search(r'<img src="([^"]+)"', block)
        if not link:
            continue
        d = relative_time(html.unescape(when.group(1))) if when else None
        out.append({
            "outlet": outlet["name"],
            "title": clean_text(link.group(2)),
            "link": html.unescape(link.group(1)),
            "summary": "",
            "published": d.isoformat() if d else None,
            "image": html.unescape(img.group(1)) if img else "",
        })
    seen, unique = set(), []
    for a in out:
        if a["link"] not in seen:
            seen.add(a["link"]); unique.append(a)
    return unique


def fetch_outlet(outlet, state, cache=None, known=()):
    """Returns (articles, status_word, note). With a photo memory (cache), new articles also get
    the photo from their own page (see add_page_images)."""
    name = outlet["name"]
    wait_until = state.get("wait_until", {}).get(name)
    if wait_until and datetime.fromisoformat(wait_until) > NOW:
        return [], "waiting", f"asked us to wait until {wait_until[11:16]} UTC"

    url = outlet.get("feed") or outlet.get("sitemap") or outlet.get("page")
    if not allowed(url):
        return [], "blocked", "robots.txt disallows"
    try:
        r = within(90, requests.get, url, headers=BROWSER_HEADERS if outlet.get("as_browser") else HEADERS,
                   timeout=TIMEOUT, auth=bot_sign.AUTH)
    except requests.RequestException as e:
        return [], "error", f"could not connect ({type(e).__name__})"

    if r.status_code == 429:
        try:
            seconds = int(r.headers.get("Retry-After", DEFAULT_WAIT))
        except ValueError:
            seconds = DEFAULT_WAIT
        until = NOW + timedelta(seconds=max(seconds, 60))
        state.setdefault("wait_until", {})[name] = until.isoformat()
        return [], "waiting", f"too many requests; will retry after {until.isoformat()[11:16]} UTC"
    if r.status_code != 200:
        return [], "error", f"HTTP {r.status_code}"

    state.get("wait_until", {}).pop(name, None)
    if outlet.get("feed"):
        articles = read_feed(r.content, outlet)
    elif outlet.get("sitemap"):
        articles = read_news_sitemap(r.text, outlet)
    else:
        articles = read_newsbg_page(r.text, outlet)
    if not articles:
        return [], "error", "no articles found in the response"
    if cache is not None:
        add_page_images(outlet, articles, cache, known)
    return articles, "ok", ""


# ---------------------------------------------------------------- permanent archive

def save_monthly(articles):
    """Copy every article into data/articles/YYYY-MM.json, one file per month, kept forever.
    data/articles.json only holds the last KEEP_DAYS days (that's what grouping needs);
    the monthly files are the full history. Returns how many articles they hold in total."""
    os.makedirs(MONTHS_DIR, exist_ok=True)
    by_month = {}
    for a in articles:
        by_month.setdefault(a["published"][:7], []).append(a)
    for month, items in by_month.items():
        path = os.path.join(MONTHS_DIR, f"{month}.json")
        stored = load_json(path, [])
        index = {a["link"]: a for a in stored}
        changed = False
        for a in items:
            old = index.get(a["link"])
            if old is None:
                stored.append(a)
                index[a["link"]] = a
                changed = True
            else:
                if a.get("image") and old.get("image") != a["image"]:
                    old["image"] = a["image"]
                    changed = True
                if a.get("title") != old.get("title") or a.get("versions") != old.get("versions"):
                    old.update(title=a["title"], versions=a.get("versions", []))   # renamed, same link
                    changed = True
        # an outlet that renamed an article gives it a new link: keep one copy, the newest
        # (the recent archive's version wins), with the earlier headlines in "versions"
        merged = collapse(stored, prefer={a["link"] for a in items})
        if len(merged) != len(stored):
            stored, changed = merged, True
        if changed:
            stored.sort(key=lambda a: a["published"])
            save_json(path, stored)
    total = 0
    for name in os.listdir(MONTHS_DIR):
        if name.endswith(".json"):
            total += len(load_json(os.path.join(MONTHS_DIR, name), []))
    return total


# ---------------------------------------------------------------- main

def main():
    os.makedirs(DATA, exist_ok=True)
    state = load_json(STATE_FILE, {})
    if QUOTES_REPAIR not in state.get("repairs_done", []):
        repair_semicolon_quotes()
        state.setdefault("repairs_done", []).append(QUOTES_REPAIR)
    archive = load_json(ARTICLES_FILE, [])
    old_status = {s["outlet"]: s for s in load_json(STATUS_FILE, [])}

    # one article per story an outlet wrote, even if it renamed it (see versions.py)
    before = len(archive)
    archive = collapse(archive)
    if len(archive) < before:
        print(f"Merged {before - len(archive)} renamed articles into their earlier versions.")
    index = Index(archive)
    by_link = {a["link"]: a for a in archive}
    seen_links = {link for a in archive for link in [a["link"]] + [v["link"] for v in a.get("versions", [])]}
    seen_titles = {(a["outlet"], a["title"].lower()) for a in archive}
    oldest_allowed = NOW - timedelta(days=KEEP_DAYS)
    newest_allowed = NOW + timedelta(hours=6)   # ignore articles dated in the future

    status = []
    print(f"Collecting from {len(OUTLETS)} outlets...")
    print(f"Requests signed (Web Bot Auth): {'yes, key ' + bot_sign.AUTH.keyid[:10] + '...' if bot_sign.AUTH.key else 'no (no key)'}\n")
    local = load_local_articles()
    photos = load_page_images()
    if local and local.get("photos"):
        photos.update(local["photos"])   # photos David's PC found for outlets whose pages refuse GitHub
    for outlet in OUTLETS:
        if outlet.get("local") and ON_GITHUB:
            fetched, word, note = from_local(outlet, local)
        else:
            fetched, word, note = fetch_outlet(outlet, state, photos, seen_links)
            if word == "ok" and outlet.get("read_back"):
                # no update for a while: also read the outlet's longer list (read_back.py, 8 Dec 2026)
                back, back_note = read_back.read_back(outlet, old_status.get(outlet["name"], {}).get("last_ok"), NOW)
                fetched += back
                note = "; ".join(x for x in (note, back_note) if x)
        added = renamed = 0
        skipped = {"no link/title": 0, "no date": 0, "too old/future": 0}
        example_date = ""
        for a in fetched:
            if not a["link"] or not a["title"]:
                skipped["no link/title"] += 1
                continue
            if not a["published"]:
                skipped["no date"] += 1
                continue
            when = datetime.fromisoformat(a["published"])
            key = (a["outlet"], a["title"].lower())
            if when < oldest_allowed or when > newest_allowed:
                skipped["too old/future"] += 1
                example_date = example_date or f"e.g. date '{a.get('raw_date', '')}' read as {a['published'][:16]}"
                continue
            if a.get("catchup") and (a["link"] in seen_links or key in seen_titles):
                continue      # read back after a gap (catchup.py): only ever added, never counted as a rename
            if a["link"] in seen_links or key in seen_titles:
                old = by_link.get(a["link"])
                if old is not None and a.get("image") and old.get("image") != a["image"]:
                    old["image"] = a["image"]   # fill in (or repair) the photo of an article we already have
                if (old is not None and a["title"].strip() and a["title"].strip() != old["title"].strip()
                        and a["title"].strip() not in {v.get("title") for v in old.get("versions", [])}):
                    # same link, new headline: the outlet renamed the article without changing its link
                    # (a headline it used before is ignored, so a feed that flips between two never counts)
                    a["collected"] = NOW.isoformat()
                    a.pop("raw_date", None)
                    merge(old, a)
                    seen_titles.add(key)
                    renamed += 1
                continue
            a["collected"] = NOW.isoformat()
            a.pop("raw_date", None)
            earlier = index.find(a)
            if earlier is not None and a.pop("catchup", None):
                continue      # a read-back article that looks like one we have under another link: leave it
            a.pop("catchup", None)
            if earlier is not None:
                # the outlet renamed an article we already have: update it instead of adding a copy
                merge(earlier, a)
                index.add(earlier)
                by_link[earlier["link"]] = earlier
                seen_links.add(a["link"])
                seen_titles.add(key)
                renamed += 1
                continue
            archive.append(a)
            index.add(a)
            by_link[a["link"]] = a
            seen_links.add(a["link"])
            seen_titles.add(key)
            added += 1
        reasons = ", ".join(f"{n} skipped: {why}" for why, n in skipped.items() if n)
        if renamed:
            reasons = ", ".join(x for x in (f"{renamed} renamed (headline changed)", reasons) if x)
        note = "; ".join(x for x in (note, reasons, example_date) if x)

        prev = old_status.get(outlet["name"], {})
        status.append({
            "outlet": outlet["name"],
            "type": outlet["type"],
            "method": "feed" if outlet.get("feed") else ("sitemap" if outlet.get("sitemap") else "page"),
            "status": word,
            "added_this_run": added,
            "last_ok": NOW.isoformat() if word == "ok" else prev.get("last_ok"),
            "first_ok": prev.get("first_ok") or (NOW.isoformat() if word == "ok" else None),
            "note": note,
        })
        print(f"{word:<8} {outlet['name']:<14} +{added:<4} {note}")
        time.sleep(1)  # one outlet at a time, with a pause

    extras = minutes_spent() <= EXTRAS_MINUTES     # time left for the extras in this run?
    if extras:
        done, left = backfill_page_images(photos)
        print(f"\nPhotos: upgraded {done} older articles from their own pages; {left} still to do.")
    else:
        print(f"\nPhotos of older articles and the deleted-articles check skipped this run "
              f"({minutes_spent():.0f} min spent already); they continue next run.")
    apply_page_images(archive, photos)
    saved_forever = save_monthly(archive)
    apply_page_images_to_months(photos)

    # are older articles still online? (a few checks per article over 30 days, see link_check.py)
    if extras:
        checked, gone, renamed = link_check.run(
            OUTLETS, MONTHS_DIR, NOW, allowed, crawl_delay,
            lambda o: BROWSER_HEADERS if o.get("as_browser") else HEADERS,
            local if ON_GITHUB else None, archive)
        print(f"Deleted articles: checked {checked} links; {gone} newly found deleted; "
              f"{renamed} headline changes seen on the pages (headline_watch.py).")

    archive = [a for a in archive if datetime.fromisoformat(a["published"]) >= oldest_allowed]
    archive.sort(key=lambda a: a["published"], reverse=True)
    save_json(ARTICLES_FILE, archive)
    save_json(STATUS_FILE, status)
    save_json(STATE_FILE, state)
    save_page_images(photos)
    if ON_GITHUB:
        save_photo_todo(archive, photos)
        save_known_local(archive)

    ok = sum(1 for s in status if s["status"] == "ok")
    new = sum(s["added_this_run"] for s in status)
    with_photo = {}
    for a in archive:
        n = with_photo.setdefault(a["outlet"], [0, 0])
        n[0] += 1
        n[1] += bool(a.get("image"))
    print("\nPhotos per outlet: " + ", ".join(f"{o} {p}/{t}" for o, (t, p) in with_photo.items()))
    print(f"\n{ok} of {len(status)} outlets read. {new} new articles; last {KEEP_DAYS} days hold {len(archive)}.")
    print(f"Permanent archive (data\\articles\\): {saved_forever} articles in total.")


if __name__ == "__main__":
    main()
