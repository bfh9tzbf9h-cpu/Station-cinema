#!/usr/bin/env python3
"""Scrape The Station Cinema "What's On" page into films.json.

Standard library only, so it runs anywhere with Python 3.9+.

Usage:
    python scraper/scrape.py              # fetch the live page
    python scraper/scrape.py --file x.html  # parse a saved copy (for testing)
"""
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import qr

URL = "https://www.stationcinema.com/whatson"
BASE = "https://www.stationcinema.com"
OUT = "films.json"
DEBUG_OUT = "debug_page.html"
LONDON = ZoneInfo("Europe/London")

# Extras (best effort - if any of this fails the listings are still saved)
DETAIL_DAYS = 3   # fetch descriptions for films showing in the next N listed days
SCREEN_DAYS = 2   # look up screen numbers for showings in the next N listed days
PAUSE = 0.4       # seconds between requests, to be polite to the sites
BUDGET = 240      # give up on extras after this many seconds

MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
TAB_RE = re.compile(
    r"^(today|tomorrow|(mon|tue|wed|thu|fri|sat|sun) (\d{1,2}) "
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))$",
    re.I,
)
TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?:\s*\(?(?:senior|live|12a as live)\)?)?$", re.I)
MINS_RE = re.compile(r"(\d+)\s*min", re.I)
EVENT_RE = re.compile(r"event/(\d+)")  # real links are relative: href="event/105952"
TAB_FIND_RE = re.compile(
    r"\b(Today|Tomorrow|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w* \d{1,2} "
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*)\b",
    re.I,
)
HEADINGS = {"h1", "h2", "h3", "h4"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
        "param", "source", "track", "wbr"}


def decode(raw, charset):
    """UTF-8 if it is valid UTF-8, otherwise Windows-1252 (fixes curly quotes etc.)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    cs = (charset or "cp1252").lower()
    if cs in ("iso-8859-1", "latin-1", "latin1", "utf-8", "utf8"):
        cs = "cp1252"
    try:
        return raw.decode(cs, errors="replace")
    except LookupError:
        return raw.decode("cp1252", errors="replace")


def fetch(url, timeout=30):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-GB,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        charset = r.headers.get_content_charset()
    return decode(raw, charset)


def fetch_bytes(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


POSTER_DIR = "posters"


def download_posters(data, fetcher=None):
    """Save each listed film's poster (original quality) into posters/ and delete the rest."""
    fetcher = fetcher or fetch_bytes
    os.makedirs(POSTER_DIR, exist_ok=True)
    keep = set()
    got = {}
    for day in data["days"]:
        for f in day["films"]:
            url = f.get("poster")
            if not url:
                continue
            if url not in got:
                ext = os.path.splitext(url.split("?")[0])[1].lower()
                if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                    ext = ".jpg"
                name = re.sub(r"[^A-Za-z0-9_-]", "", str(f["id"])) or "film"
                rel = f"{POSTER_DIR}/{name}{ext}"
                path = rel
                if not os.path.exists(path):
                    try:
                        blob = fetcher(url)
                        if 500 < len(blob) < 5_000_000:
                            with open(path, "wb") as fh:
                                fh.write(blob)
                        else:
                            print(f"Poster skipped (odd size): {url}")
                    except Exception as e:
                        print(f"Poster not saved ({url}): {e}")
                got[url] = rel if os.path.exists(path) else None
            if got[url]:
                f["poster_local"] = got[url]
                keep.add(os.path.basename(got[url]))
    for fn in os.listdir(POSTER_DIR):
        if fn not in keep:
            try:
                os.remove(os.path.join(POSTER_DIR, fn))
            except OSError:
                pass
    print(f"Posters: {len(keep)} saved locally")


TIME_SAMPLES = []  # debugging: showtimes without a booking link


class Page(HTMLParser):
    """Walks the page in order and collects one record per film block."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.films = []
        self.pre_texts = []  # visible text seen before the first film (day tabs live here)
        self.cur = None
        self.poster = None
        self.in_title = False
        self.title_buf = []
        self.title_href = None
        self.a_href = None
        self.skip = 0
        self.want_rt = False
        self.stack = []  # open elements as (tag, unique id), used to find day containers
        self.n = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag not in VOID:
            self.n += 1
            self.stack.append((tag, self.n))
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "a":
            self.a_href = a.get("href")
            self.a_attrs = " ".join(str(v) for v in a.values() if v)
            if self.in_title:
                self.title_href = self.a_href
        elif tag in HEADINGS:
            self.in_title = True
            self.title_buf = []
            self.title_href = None
        elif tag == "img":
            src = a.get("src") or a.get("data-src") or ""
            if "/ratings/" in src:
                if self.cur is not None and not self.cur["rating"]:
                    self.cur["rating"] = (a.get("alt") or "").strip()
                    self.cur["rating_img"] = urljoin(BASE, src)
            elif re.search(r"/(customFilmImages|filmimages)/", src):
                self.poster = urljoin(BASE, src)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a":
            self.a_href = None
            self.a_attrs = ""
        elif tag in HEADINGS and self.in_title:
            self.in_title = False
            title = "".join(self.title_buf).strip()
            m = EVENT_RE.search(self.title_href or "")
            if title and m:
                self.cur = {
                    "id": m.group(1),
                    "title": title,
                    "url": urljoin(BASE, self.title_href),
                    "poster": self.poster,
                    "rating": "",
                    "rating_img": "",
                    "runtime": None,
                    "times": [],
                    "path": tuple(i for _, i in self.stack),
                }
                self.poster = None
                self.want_rt = False
                self.films.append(self.cur)
        # close the matching open element (tolerates sloppy HTML)
        for k in range(len(self.stack) - 1, -1, -1):
            if self.stack[k][0] == tag:
                del self.stack[k:]
                break

    def handle_data(self, data):
        if self.skip:
            return
        t = data.strip()
        if not t:
            return
        if self.in_title:
            self.title_buf.append(data)
            return
        if self.cur is None:
            self.pre_texts.append(t)
            return
        if "running time" in t.lower():
            m = MINS_RE.search(t)
            if m:
                self.cur["runtime"] = int(m.group(1))
            else:
                self.want_rt = True  # the number is in the next text node
            return
        if self.want_rt:
            m = MINS_RE.search(t)
            if m:
                self.cur["runtime"] = int(m.group(1))
                self.want_rt = False
                return
        m = TIME_RE.match(t)
        if m:
            href = self.a_href or ""
            link = None
            if re.search(r"perfcode|admit-one", href, re.I):
                link = urljoin(BASE, href)
            else:
                # look in the other attributes of the link (data-href, onclick ...)
                m2 = re.search(r"https?://[^\s'\"<>]*(?:perfcode|admit-one)[^\s'\"<>]*", self.a_attrs, re.I)
                if m2:
                    link = m2.group(0)
            if link is None and len(TIME_SAMPLES) < 4:
                TIME_SAMPLES.append((t, href, self.a_attrs[:150]))
            self.cur["times"].append(
                {
                    "time": f"{int(m.group(1)):02d}:{m.group(2)}",
                    "url": link,
                }
            )


def parse_tabs(labels, today):
    """Turn ['Tomorrow', 'Sun 20 Dec', ...] into real dates."""
    dates, year, prev = [], today.year, today
    for lab in labels:
        low = lab.lower()
        if low == "today":
            d = today
        elif low == "tomorrow":
            d = today + timedelta(days=1)
        else:
            m = TAB_RE.match(lab)
            day, mon = int(m.group(3)), MONTHS[m.group(4).lower()]
            d = date(year, mon, day)
            if d < prev:
                year += 1
                d = date(year, mon, day)
            if d.strftime("%a").lower() != m.group(2).lower():
                raise ValueError(f"Weekday mismatch for tab '{lab}' (computed {d})")
        dates.append(d)
        prev = d
    return dates


def common_len(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def split_days(films):
    """Group films by day using the page structure. Two films from the same day
    share the same day container, so they have the deepest shared ancestry;
    a shallower overlap means the next film belongs to a different day."""
    lcas = [common_len(films[i]["path"], films[i + 1]["path"]) for i in range(len(films) - 1)]
    top = max(lcas) if lcas else 0
    groups = [[films[0]]]
    for f, l in zip(films[1:], lcas):
        if l < top:
            groups.append([])
        groups[-1].append(f)
    return groups, lcas


def build(html, today):
    p = Page()
    p.feed(html)
    p.close()
    if not p.films:
        raise ValueError("No films found - the page layout may have changed.")

    # Day tabs: scan the text before the first film (tolerates labels split across tags).
    joined = " ".join(p.pre_texts)
    labels = [re.sub(r"\s+", " ", m.group(1)).strip() for m in TAB_FIND_RE.finditer(joined)]
    labels = [  # normalise e.g. "Sunday 20 December" -> "Sun 20 Dec"
        l if l.lower() in ("today", "tomorrow") else re.sub(r"^(\w{3})\w* (\d{1,2}) (\w{3})\w*$", r"\1 \2 \3", l)
        for l in labels
    ]
    half = len(labels) // 2
    if labels and len(labels) % 2 == 0 and labels[:half] == labels[half:]:
        labels = labels[:half]  # tab list duplicated (e.g. mobile + desktop)
    if not labels:
        raise ValueError("No date tabs found. Text before first film: " + repr(p.pre_texts[-40:])[:900])
    dates = parse_tabs(labels, today)
    groups, lcas = split_days(p.films)
    if len(groups) != len(dates):
        raise ValueError(
            f"Found {len(groups)} day-groups of films but {len(dates)} date tabs; "
            f"cannot safely assign dates. Tabs: {labels[:6]}... "
            f"Films per group: {[len(g) for g in groups]} "
            f"Overlap depths: {sorted(Counter(lcas).items())}"
        )

    days = []
    for d, films in zip(dates, groups):
        out = []
        for f in films:
            f = dict(f)
            f.pop("path", None)
            f["times"] = sorted(f["times"], key=lambda t: t["time"])
            out.append(f)
        days.append({"date": d.isoformat(), "films": out})
    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": URL,
        "days": days,
    }


BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "br",
              "section", "article", "tr", "td", "table", "main", "aside", "blockquote"}
JUNK_RE = re.compile(
    r"watch trailer|book (now|tickets)|cookies?\b|privacy policy|terms (and|&) conditions|"
    r"newsletter|all rights reserved|copyright",
    re.I,
)
SCREEN_RE = re.compile(r"\bscreen\s*(?:no\.?\s*)?(\d|one|two|three)\b", re.I)
SCREEN_WORDS = {"one": 1, "two": 2, "three": 3}


class EventPage(HTMLParser):
    """Splits a film page into blocks of visible text (one per paragraph/div/heading)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.buf, self.skip, self.meta = [], [], 0, {}

    def _flush(self):
        t = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        if t:
            self.blocks.append(t)
        self.buf = []

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            a = dict(attrs)
            k = (a.get("property") or a.get("name") or "").lower()
            if k in ("og:description", "description") and a.get("content"):
                self.meta.setdefault(k, a["content"])
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)

    def close(self):
        super().close()
        self._flush()


def clip(text, n):
    text = text.strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    k = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if k > n * 0.5:
        return cut[: k + 1]
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + "..."


def extract_description(html):
    """The synopsis sits after the 'Running time' and genre lines on a film page."""
    p = EventPage()
    p.feed(html)
    p.close()
    blocks = p.blocks
    start = next((i for i, b in enumerate(blocks) if "running time" in b.lower()), None)
    cands = blocks[start + 1:] if start is not None else blocks
    desc = ""
    for i, b in enumerate(cands):
        if len(b) >= 80 and not JUNK_RE.search(b):
            desc = b
            nxt = cands[i + 1] if i + 1 < len(cands) else ""
            if len(desc) < 220 and len(nxt) >= 80 and not JUNK_RE.search(nxt):
                desc += " " + nxt
            break
    if not desc:
        for k in ("og:description", "description"):
            m = re.sub(r"\s+", " ", p.meta.get(k, "")).strip()
            if len(m) >= 60:
                desc = m
                break
    return clip(desc, 650)


def extract_screen(html):
    """Look for 'Screen 2' (or 'Screen Two') on a booking page."""
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"<[^>]+>", " ", body)
    m = SCREEN_RE.search(text) or re.search(r"Screen\s?(\d)\b", html)
    if not m:
        return None
    v = m.group(1).lower()
    n = SCREEN_WORDS.get(v) or int(v)
    return n if 1 <= n <= 9 else None


TRAILER_RE = re.compile(r"""event_trailer-link["']\s*>\s*<a[^>]*?showTrailer\(\s*['"]\s*([A-Za-z0-9_-]{11})\s*['"]""")


def extract_trailer(html):
    """YouTube id from the film's own "Watch trailer" button."""
    m = TRAILER_RE.search(html)
    return m.group(1) if m else ""


def enrich(data, prev):
    """Add 'description' to each film and 'screen' to each showing (best effort)."""
    start = time.time()
    prev_desc, prev_screen = {}, {}
    for d in (prev or {}).get("days", []):
        for f in d.get("films", []):
            if f.get("description"):
                prev_desc[f["id"]] = f["description"]
            for t in f.get("times", []):
                if t.get("url") and t.get("screen"):
                    prev_screen[t["url"]] = t["screen"]

    # --- descriptions: one request per film (not per showing)
    films = {}
    for d in data["days"][:DETAIL_DAYS]:
        for f in d["films"]:
            films.setdefault(f["id"], f["url"])
    prev_trail = {f["id"]: f["trailer"] for d in (prev or {}).get("days", [])
                  for f in d.get("films", []) if f.get("trailer")}
    desc, trail, first_html = {}, {}, None
    for fid, url in films.items():
        if time.time() - start > BUDGET:
            print("Time budget reached; skipping remaining descriptions")
            break
        try:
            html = fetch(url, 20)
            first_html = first_html or html
            trail[fid] = extract_trailer(html)
            text = extract_description(html)
            if text:
                desc[fid] = text
        except Exception as e:
            print(f"  could not read {url}: {e}")
        time.sleep(PAUSE)
    print(f"Descriptions found: {len(desc)}/{len(films)}")
    if films and not desc and first_html:
        p = EventPage()
        p.feed(first_html)
        p.close()
        print("  Sample of text blocks on a film page (for debugging):")
        for b in p.blocks[:30]:
            print("   |", b[:110])

    for d in data["days"]:
        for f in d["films"]:
            f["description"] = desc.get(f["id"]) or prev_desc.get(f["id"], "")
            # a page we read with no trailer button means there is no trailer now
            vid = trail[f["id"]] if f["id"] in trail else prev_trail.get(f["id"], "")
            if vid:
                f["trailer"] = vid
                f["qr"] = qr.svg_path("https://youtu.be/" + vid)
            for t in f["times"]:
                t["screen"] = None  # screen numbers are not available on the cinema site


PERF_RE = re.compile(r"perfcode=(\d+)", re.I)
SPECIAL_PAGES = {"live": "/whatson/live", "senior": "/whatson/senior"}


def perf(url):
    m = PERF_RE.search(url or "")
    return m.group(1) if m else None


class BookingLinks(HTMLParser):
    """Booking codes from every link on a page, however the page is laid out."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.codes = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.codes.update(PERF_RE.findall(" ".join(v for _, v in attrs if v)))


def mark_special(data, prev, fetcher=None):
    """Tag senior screenings and live events using the site's own category pages.
    Only showtimes listed against a film count, matched by booking code."""
    fetcher = fetcher or fetch
    old = {"live": set(), "senior": set()}
    for d in (prev or {}).get("days", []):
        for f in d.get("films", []):
            for t in f.get("times", []):
                if f.get("live"):
                    old["live"].add(perf(t.get("url")))
                if t.get("senior"):
                    old["senior"].add(perf(t.get("url")))
    codes = {}
    for name, path in SPECIAL_PAGES.items():
        try:
            links = BookingLinks()
            links.feed(fetcher(BASE + path))
            links.close()
            codes[name] = links.codes
            print(f"  {path}: {len(links.codes)} booking links")
            time.sleep(PAUSE)
        except Exception as e:  # page unreachable: keep what we knew
            print(f"  could not read {path}: {e}")
            codes[name] = old[name] - {None}
    for d in data["days"]:
        for f in d["films"]:
            f["live"] = any(perf(t["url"]) in codes["live"] for t in f["times"])
            for t in f["times"]:
                t["senior"] = perf(t["url"]) in codes["senior"]
    print(f"Live showings found: {len(codes['live'])}; senior showings found: {len(codes['senior'])}")


def diagnose(html):
    """Print a short description of what the server actually sent (for debugging)."""
    flat = re.sub(r"\s+", " ", html)
    title = re.search(r"<title[^>]*>(.*?)</title>", flat, re.I)
    print("--- DIAGNOSTICS ---", file=sys.stderr)
    print(f"length={len(html)} title={title.group(1)[:80] if title else None}", file=sys.stderr)
    print(
        f"count: /event/={flat.count('/event/')} 'Running time'={flat.count('Running time')} "
        f"<h2={flat.lower().count('<h2')} perfCode={flat.count('perfCode')} "
        f"customFilmImages={flat.count('customFilmImages')}",
        file=sys.stderr,
    )
    i = flat.find("Running time")
    if i < 0:
        i = flat.find("/event/")
    if i >= 0:
        print("excerpt:", flat[max(0, i - 500): i + 300], file=sys.stderr)
    else:
        text = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", flat))
        print("page text:", re.sub(r"\s+", " ", text)[:600], file=sys.stderr)


def mark_new(data, prev, today):
    """Give every film a first_seen date so the page can show a NEW badge for a week.
    Films already in the previous films.json keep their date (or count as old if it had none);
    films that were not there before get today's date. The very first run marks nothing as new."""
    seen = {}
    for d in (prev or {}).get("days", []):
        for f in d.get("films", []):
            seen.setdefault(f.get("id"), f.get("first_seen") or "2000-01-01")
    first_run = not seen
    for d in data["days"]:
        for f in d["films"]:
            if f["id"] in seen:
                f["first_seen"] = seen[f["id"]]
            else:
                f["first_seen"] = "2000-01-01" if first_run else today
    new = {f["title"] for d in data["days"] for f in d["films"] if f["first_seen"] == today}
    print(f"New films this run: {len(new)}" + (": " + ", ".join(sorted(new)) if new else ""))


def main():
    html = None
    try:
        if "--file" in sys.argv:
            with open(sys.argv[sys.argv.index("--file") + 1], encoding="utf-8") as fh:
                html = fh.read()
        else:
            html = fetch(URL)
        data = build(html, datetime.now(LONDON).date())
        if "--file" not in sys.argv:  # extras need the internet
            prev = None
            try:
                with open(OUT, encoding="utf-8") as fh:
                    prev = json.load(fh)
            except Exception:
                pass
            try:
                enrich(data, prev)
            except Exception as e:  # never lose the listings because of the extras
                print(f"Extras skipped: {e}")
            try:
                mark_special(data, prev)
            except Exception as e:
                print(f"Category marking skipped: {e}")
            try:
                download_posters(data)
            except Exception as e:
                print(f"Poster download skipped: {e}")
            try:
                mark_new(data, prev, datetime.now(LONDON).date().isoformat())
            except Exception as e:
                print(f"New-film marking skipped: {e}")
    except Exception as e:  # fail loudly; never overwrite good data with bad
        print(f"ERROR: {e}", file=sys.stderr)
        if html:
            with open(DEBUG_OUT, "w", encoding="utf-8") as fh:
                fh.write(html)
            print(f"Saved raw page to {DEBUG_OUT}", file=sys.stderr)
            diagnose(html)
        sys.exit(1)

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    n = sum(len(d["films"]) for d in data["days"])
    print(f"Wrote {OUT}: {len(data['days'])} days, {n} film listings")


if __name__ == "__main__":
    main()
