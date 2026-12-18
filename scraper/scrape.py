#!/usr/bin/env python3
"""Scrape The Station Cinema "What's On" page into films.json (standard library only)."""
import json
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

URL = "https://www.stationcinema.com/whatson"
BASE = "https://www.stationcinema.com"
OUT = "films.json"
DEBUG_OUT = "debug_page.html"
LONDON = ZoneInfo("Europe/London")

MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
TAB_RE = re.compile(
    r"^(today|tomorrow|(mon|tue|wed|thu|fri|sat|sun) (\d{1,2}) "
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))$",
    re.I,
)
TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
RUNTIME_RE = re.compile(r"Running time:\s*(\d+)\s*min", re.I)
EVENT_RE = re.compile(r"/event/(\d+)")
HEADINGS = {"h1", "h2", "h3", "h4"}


def fetch(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; PersonalListingsPage/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        charset = (r.headers.get_content_charset() or "cp1252").lower()
    if charset in ("iso-8859-1", "latin-1", "latin1"):
        charset = "cp1252"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("cp1252", errors="replace")


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.films = []
        self.pre_texts = []
        self.cur = None
        self.poster = None
        self.in_title = False
        self.title_buf = []
        self.title_href = None
        self.a_href = None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "a":
            self.a_href = a.get("href")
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
            elif re.search(r"/(customFilmImages|filmimages)/", src):
                self.poster = urljoin(BASE, src)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a":
            self.a_href = None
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
                    "runtime": None,
                    "times": [],
                }
                self.poster = None
                self.films.append(self.cur)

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
        m = RUNTIME_RE.search(t)
        if m:
            self.cur["runtime"] = int(m.group(1))
            return
        m = TIME_RE.match(t)
        if m:
            href = self.a_href or ""
            self.cur["times"].append(
                {
                    "time": f"{int(m.group(1)):02d}:{m.group(2)}",
                    "url": urljoin(BASE, href) if "perfCode" in href else None,
                }
            )


def parse_tabs(labels, today):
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


def split_days(films):
    groups, prev = [], None
    for f in films:
        key = f["title"].casefold()
        new_day = (
            prev is None
            or key <= prev
            or any(g["id"] == f["id"] for g in groups[-1])
        )
        if new_day:
            groups.append([])
        groups[-1].append(f)
        prev = key
    return groups


def build(html, today):
    p = Page()
    p.feed(html)
    p.close()
    if not p.films:
        raise ValueError("No films found - the page layout may have changed.")

    labels = [t for t in p.pre_texts if TAB_RE.match(t)]
    half = len(labels) // 2
    if labels and len(labels) % 2 == 0 and labels[:half] == labels[half:]:
        labels = labels[:half]
    dates = parse_tabs(labels, today)
    groups = split_days(p.films)
    if len(groups) != len(dates):
        raise ValueError(
            f"Found {len(groups)} day-groups of films but {len(dates)} date tabs; "
            "cannot safely assign dates."
        )

    days = []
    for d, films in zip(dates, groups):
        out = []
        for f in films:
            f = dict(f)
            f["times"] = sorted(f["times"], key=lambda t: t["time"])
            out.append(f)
        days.append({"date": d.isoformat(), "films": out})
    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": URL,
        "days": days,
    }


def main():
    html = None
    try:
        if "--file" in sys.argv:
            with open(sys.argv[sys.argv.index("--file") + 1], encoding="utf-8") as fh:
                html = fh.read()
        else:
            html = fetch(URL)
        data = build(html, datetime.now(LONDON).date())
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        if html:
            with open(DEBUG_OUT, "w", encoding="utf-8") as fh:
                fh.write(html)
            print(f"Saved raw page to {DEBUG_OUT}", file=sys.stderr)
        sys.exit(1)

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    n = sum(len(d["films"]) for d in data["days"])
    print(f"Wrote {OUT}: {len(data['days'])} days, {n} film listings")


if __name__ == "__main__":
    main()
