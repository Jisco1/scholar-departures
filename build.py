#!/usr/bin/env python3
"""
Build the DegreeStep website into _site/.

Standard library only, so it runs the same on a laptop and in GitHub Actions:

    python build.py                 # build _site/
    python build.py --preview-ads   # also draw placeholder ad bays (local design review only)

The build refuses to finish if the data is malformed (a bad link, an unknown
funding type, an impossible deadline) or if any page links to a page that does
not exist. data/data.json is edited by a weekly bot, so every value from it is
validated here and HTML-escaped on the way out.
"""

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
CONTENT = ROOT / "content"
DATA = ROOT / "data"
OUT = ROOT / "_site"

CONFIG = json.loads((ROOT / "site.json").read_text(encoding="utf-8"))
SITE = CONFIG["name"]
BASE = CONFIG["base_url"].rstrip("/") + "/"
TODAY = dt.date.today()
# Bing Webmaster Tools ownership check (9 Oct 2026): it reads this tag on the home page; removing it unverifies the site
BING_SITE_AUTH = "3AB2C31D0CAC546EF960DE446F493EF4"

TYPES = ["Tuition-Free", "Full Scholarship", "Need-Based Aid", "Merit", "Low Tuition", "Fee Waiver", "Tuition Waiver"]
TYPE_COLORS = {"Tuition-Free": "#7FD1AE", "Full Scholarship": "#B3A1E8", "Need-Based Aid": "#7EB8E8",
               "Merit": "#E3C892", "Low Tuition": "#6FC7C0", "Fee Waiver": "#E8919E", "Tuition Waiver": "#EDA56F"}
LEVELS = ["Bachelor's", "Master's", "PhD"]
REGIONS = ["Europe", "USA", "Canada", "Asia", "Africa", "Oceania", "Global"]
# One spelling per country, so search, filters and grouping never split a country in two (the update robot
# once filed Bowdoin under "USA" while every other US school said "United States").
COUNTRY_NAMES = {"USA": "United States", "US": "United States", "U.S.": "United States", "U.S.A.": "United States",
                 "United States of America": "United States", "UK": "United Kingdom", "U.K.": "United Kingdom",
                 "Great Britain": "United Kingdom", "Britain": "United Kingdom", "Czech Republic": "Czechia",
                 "Turkey": "Türkiye", "Turkiye": "Türkiye", "Holland": "Netherlands", "The Netherlands": "Netherlands"}
FIELDS = ["Engineering & Tech", "Computer Science", "Natural Sciences", "Medicine & Health",
          "Business & Economics", "Social Sciences & Law", "Arts & Humanities", "Agriculture & Environment"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
HORIZON_DAYS = 120
PER_PAGE_ALL = 6    # must match PER_PAGE_ALL in src/assets/app.js
PER_PAGE_DIR = 10   # must match PER_PAGE_DIR in src/assets/app.js
PAST_CLASS = ' class="past"'
URL_RE = re.compile(r"^https://[^\s\"'<>]+$")

NONCE = secrets.token_urlsafe(18)  # new every build, so data written before a build can never know it
CSP = ("script-src 'nonce-%s' 'strict-dynamic' https: 'unsafe-inline'; object-src 'none'; "
       "base-uri 'none'; form-action 'self'; upgrade-insecure-requests" % NONCE)

ERRORS = []


def fail(msg):
    ERRORS.append(msg)


# Bing Webmaster Tools flags a <title> over 70 characters and a description outside 25-160 as errors, and both
# engines cut longer text off in results. A page whose headline or lede runs longer carries a meta_title /
# meta_description written for search; the visible h1 and lede stay as they are.
TITLE_MAX, DESC_MIN, DESC_MAX = 70, 25, 160


def search_title(own, fallback, where):
    title = own or fallback
    if len(title) > TITLE_MAX:
        fail(f"{where}: the search title is {len(title)} characters; give it a meta_title of {TITLE_MAX} or fewer")
    return title


def search_description(own, fallback, where):
    """A written meta_description must fit as it is; a generated one is clipped to fit."""
    desc = own or clip(fallback)
    if not DESC_MIN <= len(desc) <= DESC_MAX:
        fail(f"{where}: the search description is {len(desc)} characters; give it a meta_description of "
             f"{DESC_MIN} to {DESC_MAX}")
    return desc


def clip(text, limit=DESC_MAX):
    """Cut generated text to fit a search result: at the last full sentence that fits, else at a word."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    stop = head.rfind(". ")
    if stop >= DESC_MIN:
        return head[:stop + 1]
    return head[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def e(value):
    return html.escape("" if value is None else str(value), quote=True)


def slugify(text):
    text = text.lower()
    for a, b in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("é", "e"), ("è", "e"), ("ı", "i"), ("ş", "s"), ("ç", "c"), ("ğ", "g"), ("ß", "ss")):
        text = text.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:70]


def domain(url):
    host = urlsplit(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


# ---------------------------------------------------------------- data

def load_routes():
    routes = json.loads((DATA / "data.json").read_text(encoding="utf-8"))
    base = len(routes)
    # new routes approved from the monthly refresh arrive one file each, so several
    # proposals can be merged in any order; the next refresh folds them into data.json
    incoming = sorted((DATA / "incoming").glob("*.json"))
    routes += [json.loads(p.read_text(encoding="utf-8")) for p in incoming]
    seen = set()
    for i, r in enumerate(routes):
        where = (f"data.json entry {i}" if i < base else f"data/incoming/{incoming[i - base].name}") + f" ({r.get('name', '?')})"
        for key in ("name", "flag", "country", "region", "funding", "deadline", "link", "kind", "scope"):
            if not isinstance(r.get(key), str) or not r[key].strip():
                fail(f"{where}: missing text field '{key}'")
        if isinstance(r.get("country"), str):
            r["country"] = COUNTRY_NAMES.get(r["country"].strip(), r["country"].strip())
        for key in ("name", "country", "funding", "deadline"):
            v = r.get(key) or ""
            if len(v) > 400 or re.search(r"[<>\x00-\x1f]", v):
                fail(f"{where}: '{key}' is too long or contains markup/control characters")
        for key in ("link", "check_url"):
            if r.get(key) and not URL_RE.match(r[key]):
                fail(f"{where}: '{key}' must be a plain https:// URL, got {r[key]!r}")
        if r.get("region") not in REGIONS:
            fail(f"{where}: unknown region {r.get('region')!r}")
        if r.get("kind") not in ("school", "program"):
            fail(f"{where}: kind must be school or program")
        if r.get("scope") not in ("all", "limited"):
            fail(f"{where}: scope must be all or limited")
        for key, allowed in (("types", TYPES), ("levels", LEVELS), ("fields", FIELDS)):
            vals = r.get(key)
            if not isinstance(vals, list) or not vals or any(v not in allowed for v in vals):
                fail(f"{where}: '{key}' must be a non-empty list drawn from {allowed}")
        if not r.get("rolling") and not r.get("tbc") and not r.get("varies"):
            dls = r.get("deadlines")
            if not isinstance(dls, list) or not dls:
                fail(f"{where}: needs deadlines (or rolling, tbc or varies: true)")
            else:
                for dl in dls:
                    try:
                        dt.date(int(dl.get("y", 2024)), int(dl["m"]), int(dl["d"]))  # 2024 is a leap year
                    except Exception:
                        fail(f"{where}: impossible deadline {dl!r}")
        for dl in r.get("deadlines") or []:
            if dl.get("for") is not None and (not isinstance(dl["for"], str) or len(dl["for"]) > 90 or re.search(r"[<>\x00-\x1f]", dl["for"])):
                fail(f"{where}: a deadline's 'for' must be a short plain label")
        if r.get("only_at") is not None and not re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$", str(r["only_at"])):
            fail(f"{where}: 'only_at' must be the website host of the one university the award is for")
        if r.get("depends") is not None and (not isinstance(r["depends"], str) or len(r["depends"]) > 120 or re.search(r"[<>\x00-\x1f]", r["depends"])):
            fail(f"{where}: 'depends' must be a short plain phrase")
        if r.get("opens"):
            try:
                dt.date(int(r["opens"]["y"]), int(r["opens"]["m"]), int(r["opens"]["d"]))
            except Exception:
                fail(f"{where}: opens must be a real date with its year, got {r['opens']!r}")
        if r.get("last_verified"):
            try:
                dt.date.fromisoformat(r["last_verified"])
            except ValueError:
                fail(f"{where}: last_verified must be YYYY-MM-DD")
        r["slug"] = r.get("slug") or slugify(r.get("name", f"route-{i}"))
        if not re.match(r"^[a-z0-9-]{2,70}$", r["slug"]):
            fail(f"{where}: bad slug {r['slug']!r}")
        if r["slug"] in seen:
            fail(f"{where}: duplicate slug {r['slug']}")
        seen.add(r["slug"])
        settle_deadlines(r, where)
    return routes


def settle_deadlines(route, where="", today=TODAY):
    """Only dates the official page confirmed for the coming round count, so every deadline carries its year.
    A date without one is never projected forward, and once every confirmed date has passed the route says
    its next call is not yet announced until someone checks the official page again."""
    def closed_parts():
        if route.get("deadline"):
            route["deadline"] = " · ".join(mark_closed(part, today) for part in route["deadline"].split(" · "))

    if route.get("rolling") or route.get("tbc") or route.get("varies"):
        route["deadlines"], route["rounds"] = [], []
        route.pop("opens", None)
        closed_parts()
        return
    ahead, gone = [], []
    for dl in route.get("deadlines") or []:
        if "y" not in dl:
            print(f"  ! {where}: deadline {dl!r} has no year, so it is not shown as a date", file=sys.stderr)
            continue
        try:
            when = dt.date(int(dl["y"]), int(dl["m"]), int(dl["d"]))
        except (KeyError, TypeError, ValueError):
            continue  # already reported as an impossible deadline
        if when >= today:
            item = {"y": when.year, "m": when.month, "d": when.day}
            if dl.get("for"):
                item["for"] = dl["for"]
            if dl.get("restricted"):
                item["restricted"] = True  # only some applicants can use it, so it is listed but never the countdown
            ahead.append(item)
        elif not re.search(r"reference|document|interview|fee-waiver", dl.get("for") or "", re.I):
            gone.append(when)
    ahead.sort(key=lambda x: (x["y"], x["m"], x["d"]))
    route["rounds"] = ahead
    ahead = [x for x in ahead if not x.get("restricted")]
    route["deadlines"] = ahead
    if ahead:
        closed_parts()
    try:
        opens = opens_date(route)
    except (KeyError, TypeError, ValueError):
        opens = None  # already reported
        route.pop("opens", None)
    if not ahead:
        route["tbc"] = True
        route.pop("opens", None)
        if gone:
            route["closed_on"] = max(gone)
            if not re.search(r"\bclosed\b", route.get("deadline") or ""):
                route["deadline"] = f"Last round closed {fmt_date(max(gone))}"
    elif opens and opens <= today:
        route.pop("opens")


def opens_date(route):
    o = route.get("opens")
    return dt.date(int(o["y"]), int(o["m"]), int(o["d"])) if o else None


def load_schools(route_names):
    schools = json.loads((DATA / "schools.json").read_text(encoding="utf-8"))
    for i, s in enumerate(schools):
        where = f"schools.json entry {i} ({s.get('name', '?')})"
        for key in ("name", "country", "city", "region"):
            v = s.get(key)
            if not isinstance(v, str) or not v.strip() or re.search(r"[<>\x00-\x1f]", v):
                fail(f"{where}: bad '{key}'")
        if not URL_RE.match(s.get("link") or ""):
            fail(f"{where}: link must be a plain https:// URL")
        if s.get("atlasName") and s["atlasName"] not in route_names:
            fail(f"{where}: atlasName {s['atlasName']!r} matches no route")
    return schools


def next_deadline(route, today=TODAY):
    """The next confirmed deadline. "closed" here means confirmed, but more than HORIZON_DAYS away."""
    if route.get("rolling"):
        return None, None, "rolling"
    if route.get("varies"):
        return None, None, "varies"
    if route.get("tbc") or not route.get("deadlines"):
        return None, None, "tbc"
    best = min(dt.date(int(dl["y"]), int(dl["m"]), int(dl["d"])) for dl in route["deadlines"])
    days = (best - today).days
    return best, days, ("approaching" if days <= HORIZON_DAYS else "closed")


def round_note(route):
    """A date closes one round, not the school: which round it is, and the next one after it. Empty when dates have no round."""
    dls = sorted(route.get("deadlines") or [], key=lambda x: (x["y"], x["m"], x["d"]))
    if route.get("rolling") or route.get("tbc") or route.get("varies") or not dls or not dls[0].get("for"):
        return ""
    first = dls[0]["for"][0].upper() + dls[0]["for"][1:]
    if len(dls) == 1:
        return first
    then = dls[1]
    when = fmt_date(dt.date(int(then["y"]), int(then["m"]), int(then["d"])), False)
    return f'{first} · then {then["for"] + " " if then.get("for") else ""}{when}'


def fmt_date(d, year=True):
    return f"{d.strftime('%b')} {d.day}, {d.year}" if year else f"{d.strftime('%b')} {d.day}"


def status_chip(route):
    nd, days, status = next_deadline(route)
    approx = "≈ " if route.get("approx") else ""
    opens = opens_date(route)
    if status == "rolling":
        text = "Rolling · open year-round"
    elif status == "tbc":
        return '<span class="chip closed">Next call not yet announced</span>'
    elif status == "varies":
        return '<span class="chip closed">Deadline varies</span>'
    elif opens:
        text = f"Opens {fmt_date(opens, False)} · due {fmt_date(nd)}"
    elif status == "approaching":
        text = f"Due {approx}in {days} day{'s' if days != 1 else ''}"
    else:
        text = f"Next deadline {approx}{fmt_date(nd)}"
    attrs = f' data-dl="{e(json.dumps(route.get("deadlines") or []))}"'
    if opens:
        attrs += f' data-opens="{opens.isoformat()}"'
    if route.get("rolling"):
        attrs += ' data-rolling="1"'
    if route.get("approx"):
        attrs += ' data-approx="1"'
    return f'<span class="chip {status}"{attrs}>{e(text)}</span>'


# ---------------------------------------------------------------- dates that have passed

_MONTH = {m: i % 12 + 1 for i, m in enumerate(
    "January February March April May June July August September October November December "
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
_MONTH["Sept"] = 9
_M = "(?:" + "|".join(sorted(_MONTH, key=len, reverse=True)) + r")\.?"
_DAY = "(?:(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,? )?"
_DATE = rf"{_DAY}(?:\d{{1,2}} {_M},? 20\d\d|{_M} \d{{1,2}},? 20\d\d)"
_CLOCK = (r"(?:(?:\d{1,2}[:.]\d\d(?::\d\d)?|\d{1,2})(?: ?(?:[ap]\.?m\.?|[AP]M))?(?: noon)?"
          r"(?: \(?(?:GMT|UTC|CET|CEST|EET|ET|BST|HKT)(?:[+-]\d+)?\)?| (?:UK|Hong Kong|Beijing|Japan|Italian|Paris|Swiss|Eastern|Pacific|Kigali|Korean|Helsinki|Belgian|Florence|Central European)(?: [Tt]ime)?)?)")
_AFTER = rf"(?:,? \(?(?:at )?{_CLOCK}\)?)?"
_ONE_DATE = re.compile(rf"(\d{{1,2}}) ({_M}),? (20\d\d)|({_M}) (\d{{1,2}}),? (20\d\d)")
_SPAN = re.compile(rf"(?<!ran )(?<!were open )\b(?:between|from) [^.;]{{1,45}}? (?:and|to|until) (?:{_CLOCK},? (?:on )?)?({_DATE}){_AFTER}")
_RANGE = re.compile(rf",? \d{{1,2}} {_M}(?: 20\d\d)? (?:to|–) ({_DATE})(?: \([^)]*\))?")
_NAMED = re.compile(rf"\b(deadline)(?:: ({_DATE})[^.;]*| \(({_DATE})[^)]*\))")
_BY = re.compile(rf"\b(by|before|until) (?:{_CLOCK},? (?:on )?)?({_DATE}){_AFTER}")
_OPENS = re.compile(rf"\b(open|opens)( on)? ({_DATE})")
_AHEAD = re.compile(r"\b(?:apply|submit|due|deadline|closes?|must|call|round|application|applications)\b", re.I)
_BEHIND = re.compile(r"\b(?:closed|opened|was|were|had|ended|ran|since|passed|missed|goes live|joined|stopped|took|verified|reviewed|updated)\b", re.I)
_NOT_A_DEADLINE = re.compile(r"\b(?:after|from|since|opens?|interview\w*|result\w*|decision\w*|notif\w*|invit\w*|announce\w*)\b"
                             r"(?:(?!\b(?:to|until|and|closes?)\b)[^,;.()])*$", re.I)


def _read_date(m):
    day, month, year = (m[1], m[2], m[3]) if m[1] else (m[5], m[4], m[6])
    try:
        return dt.date(int(year), _MONTH[month.rstrip(".")], int(day))
    except ValueError:
        return None


def dates_in(text):
    return [d for d in map(_read_date, _ONE_DATE.finditer(text)) if d]


def settle_text(text, today=TODAY):
    """Text written while a round was open, once a date in it has passed: "by 1 December 2026" becomes "by the
    deadline" and "opens on" becomes "opened on". Dates still ahead are left exactly as they were."""
    gone = lambda d: all(x < today for x in dates_in(d))
    text = _SPAN.sub(lambda m: "while applications are open" if gone(m[1]) else m[0], text)
    text = _RANGE.sub(lambda m: "" if gone(m[1]) else m[0], text)
    text = _NAMED.sub(lambda m: m[1] if gone(m[2] or m[3]) else m[0], text)
    text = _BY.sub(lambda m: f"{m[1]} the deadline" if gone(m[2]) else m[0], text)
    return _OPENS.sub(lambda m: f"opened{m[2] or ''} {m[3]}" if gone(m[3]) else m[0], text)


def stale_sentences(text, today=TODAY):
    """Sentences that still send the reader to a date that has passed."""
    out = []
    for s in re.split(r"(?<=[.!?])(?<![ap]\.m\.) +(?=\S)", text):
        ds = [_read_date(m) for m in _ONE_DATE.finditer(s) if not _NOT_A_DEADLINE.search(s[:m.start()])]
        ds = [d for d in ds if d]
        if ds and all(d < today for d in ds + dates_in(s)) and _AHEAD.search(s) and not _BEHIND.search(s):
            out.append(s)
    return out


_TIME_AFTER = re.compile(_AFTER + r"(?: (?:CET|GMT|UTC|EET))?")


def mark_closed(text, today=TODAY):
    """For text that has to stay as written: the last passed deadline in a sentence is followed by "(now closed)"."""
    for s in stale_sentences(text, today):
        last = [m for m in _ONE_DATE.finditer(s) if not _NOT_A_DEADLINE.search(s[:m.start()])][-1]
        end = _TIME_AFTER.match(s, last.end()).end()
        inside = s[:end].count("(") > s[:end].count(")")
        text = text.replace(s, s[:end] + (", now closed" if inside else " (now closed)") + s[end:])
    return text


def settle_doc(value, keys=("body", "faq", "sections", "glance", "lede", "summary", "why", "picks")):
    """Guides, subjects, country guides and news name dates in running text too: mark the ones that have closed."""
    if isinstance(value, str):
        return "".join(x if x.startswith("<") else mark_closed(x) for x in re.split(r"(<[^>]*>)", value))
    if isinstance(value, list):
        return [settle_doc(x, None) for x in value]
    if isinstance(value, dict):
        return {k: settle_doc(v, None) if keys is None or k in keys else v for k, v in value.items()}
    return value


def without_stale(text, today=TODAY):
    for s in stale_sentences(text, today):
        text = text.replace(s, "")
    text = re.sub(r" {2,}", " ", text).strip()
    return re.sub(r"[;,:]$", ".", text)


def long_date(d):
    return f"{d.day} {d.strftime('%B')} {d.year}"


WRITEUP_LISTS = ("eligibility", "how_to_apply", "documents", "watch_out", "covers")


def settle_writeup(n, r, today=TODAY):
    """A route's write-up on the day of the build: nobody is told to apply by a day that has gone. When every round
    has closed the page says when; when only some have, the ones that closed are marked."""
    n = dict(n)
    closed = r.get("closed_on")

    def opened(t):
        return _OPENS.sub(lambda m: f"opened{m[2] or ''} {m[3]}" if all(x < today for x in dates_in(m[3])) else m[0], t)

    fix = (lambda t: mark_closed(settle_text(t, today), today)) if closed else (lambda t: mark_closed(opened(t), today))
    for key in WRITEUP_LISTS:
        if n.get(key):
            n[key] = [fix(x) for x in n[key] if not (closed and x.startswith("The deadline") and not without_stale(x, today))]
    if n.get("costs"):
        n["costs"] = [[fix(a), fix(b)] for a, b in n["costs"]]
    n["sections"] = [{k: fix(v) if isinstance(v, str) else [fix(x) for x in v] if isinstance(v, list)
                      else {"head": v["head"], "rows": [[fix(c) for c in row] for row in v["rows"]]}
                      for k, v in s.items()} for s in n.get("sections") or []]
    when = long_date(closed) if closed else ""
    faq = []
    for x in n.get("faq") or []:
        if closed and stale_sentences(x["a"], today):
            x = dict(x, a=(without_stale(x["a"], today) + f" The last round closed on {when}, and the next has not been announced.").strip())
        faq.append(dict(x, a=fix(x["a"])))
    n["faq"] = faq
    if n.get("summary"):
        body = without_stale(n["summary"], today) if closed else fix(n["summary"])
        n["summary"] = body if not closed or re.search(r"\bclosed\b", body) else f"{body} The last round closed on {when}."
    if n.get("meta_description"):
        own = opened(n["meta_description"])
        body = without_stale(own, today)
        if body != own:
            tail = f" Last round closed {when}." if closed else ""
            lead = without_stale(n.get("summary") or r["funding"], today).split(" The last round closed on ")[0]
            own = (body if 70 <= len(body) <= DESC_MAX - len(tail) else clip(lead, DESC_MAX - len(tail))) + tail
        n["meta_description"] = own if len(own) <= DESC_MAX else clip(own)
    if n.get("meta_title") and any(d < today for d in dates_in(n["meta_title"])):
        n["meta_title"] = re.sub(rf"[,:]? (?:deadline|due|apply by|closes) {_DATE}", "", n["meta_title"])
    return n


# ---------------------------------------------------------------- content

FRONT = re.compile(r"^\s*<!--\s*(\{.*?\})\s*-->\s*", re.S)


def load_html_docs(folder):
    docs = []
    for path in sorted((CONTENT / folder).glob("*.html")):
        raw = path.read_text(encoding="utf-8")
        m = FRONT.match(raw)
        if not m:
            fail(f"{path.name}: missing <!--{{json front matter}}-->")
            continue
        meta = json.loads(m.group(1))
        meta["slug"] = path.stem
        meta["body"] = raw[m.end():]
        for key in ("title", "description"):
            if not meta.get(key):
                fail(f"{path.name}: front matter needs '{key}'")
        docs.append(meta)
    return docs


def load_json_docs(folder):
    out = {}
    for path in sorted((CONTENT / folder).glob("*.json")):
        out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return out


# ---------------------------------------------------------------- who can apply, by nationality

ELIGIBILITY = {}  # filled in main(): data/eligibility.json
NAT_PAGES = []  # filled in main(): data/nationality_pages.json
TERRITORIES = {"Anguilla", "Bermuda", "British Virgin Islands", "Cayman Islands", "Cook Islands", "Falkland Islands", "Gibraltar",
               "Greenland", "Hong Kong", "Macao", "Montserrat", "Saint Helena", "Tokelau", "Turks and Caicos Islands"}


def load_eligibility(slugs):
    doc = json.loads((DATA / "eligibility.json").read_text(encoding="utf-8"))
    names = doc.get("countries") or []
    known = set(names)
    if len(known) != len(names):
        fail("eligibility.json: a country appears twice in 'countries'")

    def check(where, xs):
        for x in xs:
            if x not in known:
                fail(f"eligibility.json: {where} names {x!r}, which is not in 'countries'")

    for key, g in doc.get("groups", {}).items():
        check(f"group {key}", g.get("countries", []))
    for key, lst in doc.get("lists", {}).items():
        check(f"list {key}", lst.get("countries", []))
        for f in ("name", "source", "as_of", "note"):
            if not lst.get(f):
                fail(f"eligibility.json: list {key} has no '{f}'")
        if lst.get("source") and not URL_RE.match(lst["source"]):
            fail(f"eligibility.json: list {key} source must be a plain https:// URL")
    for slug, rule in doc.get("routes", {}).items():
        where = f"eligibility.json: route {slug}"
        if slug not in slugs:
            continue  # the update robot can retire a route; its rule simply stops mattering
        shapes = [k for k in ("all", "groups", "list", "check") if k in rule]
        if len(shapes) != 1:
            fail(f"{where} needs exactly one of all, groups, list or check")
            continue
        check(where, rule.get("except", []))
        for g in rule.get("except_groups", []) + rule.get("groups", []):
            if g not in doc.get("groups", {}):
                fail(f"{where} names an unknown group {g!r}")
        if "list" in rule and rule["list"] not in doc.get("lists", {}):
            fail(f"{where} names an unknown list {rule['list']!r}")
    return doc


def who_can_apply(slug):
    """('all', excluded names, rule), ('only', included names, rule) or ('check', set(), rule). The update robot adds
    routes without a rule, and those read as check-your-country until someone writes one."""
    rule = ELIGIBILITY.get("routes", {}).get(slug) or {"check": ""}
    groups = ELIGIBILITY.get("groups", {})
    if "check" in rule:
        return "check", set(), rule
    if "all" in rule:
        out = set(rule.get("except", []))
        for g in rule.get("except_groups", []):
            out |= set(groups[g]["countries"])
        return "all", out, rule
    inc = set()
    for g in rule.get("groups", []):
        inc |= set(groups[g]["countries"])
    if "list" in rule:
        inc |= set(ELIGIBILITY["lists"][rule["list"]]["countries"])
    return "only", inc, rule


def nationality_html(slug):
    """The route page's answer to "can someone from my country apply?", with the full list when there is one."""
    kind, names, rule = who_can_apply(slug)
    order = ELIGIBILITY.get("countries", [])
    groups = ELIGIBILITY.get("groups", {})
    head = "<h3>Which nationalities can apply</h3>"

    def the(name):
        return f"the {name}" if name.startswith("United ") or name in ("Netherlands", "Philippines") else name
    if kind == "check":
        why = rule.get("check") or "Read who can apply above, and confirm your country on the official page."
        return f'<div class="nat-box">{head}<p>{e(why)}</p></div>'
    if kind == "all":
        if not names:
            return f'<div class="nat-box">{head}<p>Every nationality can apply.</p></div>'
        left_out = [groups[g]["name"] for g in rule.get("except_groups", [])] + [the(x) for x in rule.get("except", [])]
        return f'<div class="nat-box">{head}<p>Every nationality except citizens of {e(and_list(left_out))}.</p></div>'
    listed = ", ".join(sorted(names, key=order.index))
    if "list" in rule:
        lst = ELIGIBILITY["lists"][rule["list"]]
        places = "countries and territories" if names & TERRITORIES else "countries"
        lead = (f"Citizens of {len(names)} {places} can apply. {e(lst['note'])} "
                f'<a href="{e(lst["source"])}" target="_blank" rel="noopener">Official list</a>, as of '
                f"{e(fmt_date(dt.date.fromisoformat(lst['as_of'])))}.")
    else:
        lead = f"Only citizens of {e(and_list([groups[g]['name'] for g in rule['groups']]))} can apply."
    return (f'<div class="nat-box">{head}<p>{lead}</p>'
            f'<details><summary>See all {len(names)}</summary><p class="nat-list">{e(listed)}</p></details></div>')


LINK_MD = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def write_section(s, root):
    """One of a write-up's own sections: a heading, then any of paragraphs, a table, a list and closing paragraphs.
    **Bold** marks the word a list item is about."""
    say = lambda x: re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", inline(x, root))
    paras = lambda key: "".join(f"<p>{say(x)}</p>" for x in s.get(key) or [])
    out = f'<h2>{e(s["h"])}</h2>' + paras("p")
    if s.get("table"):
        wide = "" if len(s["table"]["head"]) > 3 else " fit"
        out += (f'<div class="table-wrap{wide}"><table><tr>' + "".join(f"<th>{e(x)}</th>" for x in s["table"]["head"]) + "</tr>"
                + "".join("<tr>" + "".join(f"<td>{say(c)}</td>" for c in row) + "</tr>" for row in s["table"]["rows"]) + "</table></div>")
    if s.get("ul"):
        out += "<ul>" + "".join(f"<li>{say(x)}</li>" for x in s["ul"]) + "</ul>"
    return out + paras("after")


def section_problem(s):
    """What is wrong with a section in a write-up, or None."""
    if not isinstance(s, dict) or not isinstance(s.get("h"), str) or not s["h"].strip():
        return "needs a heading 'h'"
    if set(s) - {"h", "p", "table", "ul", "after"} or not set(s) & {"p", "table", "ul"}:
        return "takes 'p', 'table', 'ul' and 'after' under its heading"
    for key in ("p", "ul", "after"):
        if key in s and not (isinstance(s[key], list) and s[key] and all(isinstance(x, str) and x.strip() for x in s[key])):
            return f"'{key}' must be a list of text"
    if "table" in s:
        head, rows = s["table"].get("head"), s["table"].get("rows")
        if not head or not rows or any(len(row) != len(head) or not all(isinstance(c, str) and c.strip() for c in row) for row in rows):
            return "every table row needs one cell of text for each heading"
    return None


def inline(text, root):
    """Escape plain text from route notes, then allow [label](url) links only."""
    out, pos = [], 0
    for m in LINK_MD.finditer(text):
        out.append(e(text[pos:m.start()]))
        label, url = m.group(1), m.group(2)
        if url.startswith("{{root}}"):
            out.append(f'<a href="{e(root + url[8:])}">{e(label)}</a>')
        elif URL_RE.match(url):
            out.append(f'<a href="{e(url)}" rel="noopener" target="_blank">{e(label)}</a>')
        else:
            fail(f"route note link not allowed: {url}")
            out.append(e(label))
        pos = m.end()
    out.append(e(text[pos:]))
    return "".join(out).replace("**", "")


def words(html_text):
    return len(re.sub(r"<[^>]+>", " ", html_text).split())


# ---------------------------------------------------------------- page shell

ASSET_VERSIONS = {}


def asset(root, name):
    return f"{root}assets/{name}?v={ASSET_VERSIONS.get(name, '0')}"


MENU_GUIDES = []     # filled in main(): the featured guides, shown in the menu under short labels
MENU_COUNTRIES = []  # filled in main(): (slug, name) for every country guide
AUTHOR = {}          # filled in main(): content/author.html, the person named on every guide


def load_author():
    """content/author.html: the person behind the guides. Their page lives at about/<slug>/."""
    path = CONTENT / "author.html"
    raw = path.read_text(encoding="utf-8")
    m = FRONT.match(raw)
    if not m:
        fail("author.html: missing <!--{json front matter}-->")
        return {}
    meta = json.loads(m.group(1))
    for key in ("name", "slug", "role", "description", "updated"):
        if not isinstance(meta.get(key), str) or not meta[key].strip() or re.search(r"[<>]", meta[key]):
            fail(f"author.html: front matter needs plain-text '{key}'")
    if not re.match(r"^[a-z0-9-]+$", meta.get("slug", "")):
        fail("author.html: 'slug' must be lowercase letters, digits and hyphens")
    meta["body"] = raw[m.end():]
    meta["path"] = f"about/{meta.get('slug', '')}/"
    return meta


def author_link(root):
    return f'<a href="{root}{AUTHOR["path"]}">{e(AUTHOR["name"])}</a>'


def author_ld():
    return {"@type": "Person", "name": AUTHOR["name"], "url": BASE + AUTHOR["path"]}
MENU_ICON = '<span class="menu-icon" aria-hidden="true"><i></i><i></i><i></i></span>'
# Light is the first theme; this button beside Menu moves on to dark (black and blue), then lime (charcoal and lime),
# then back to light (shown once the script runs)
THEME_TOGGLE = ('<button type="button" class="theme-toggle" aria-label="Switch to dark theme" title="Switch to dark theme" hidden>'
                '<svg class="ico-moon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
                'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>'
                '<svg class="ico-alt" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
                'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/>'
                '<path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/></svg>'
                '<svg class="ico-sun" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
                'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/>'
                '<path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg></button>')
# runs before the first paint so a saved dark choice never flashes light
# Dark when the visitor chose it with the toggle, or, with no choice saved, when their phone or computer is in dark mode;
# lime only when the visitor chose it.
THEME_BOOT = ("try{var t=localStorage.getItem('sd-theme');if(t==='dark'||(!t&&window.matchMedia&&"
              "matchMedia('(prefers-color-scheme: dark)').matches)){document.documentElement.removeAttribute('data-theme');"
              "document.querySelector('meta[name=theme-color]').setAttribute('content','#080808')}"
              "else if(t==='lime'){document.documentElement.setAttribute('data-theme','lime');"
              "document.querySelector('meta[name=theme-color]').setAttribute('content','#0F1012')}}catch(e){}")


APP_STORE_ID = (CONFIG.get("app_store") or {}).get("id", "")
APP_STORE_URL = f"https://apps.apple.com/app/id{APP_STORE_ID}"
# Apple's own badge, from its marketing tools: its artwork may not be redrawn, so the page loads it from Apple
APP_STORE_BADGE = "https://tools.applemediaservices.com/api/badges/download-on-the-app-store/black/en-us?size=250x83"


def app_badge():
    return (f'<a class="appstore-badge" href="{e(APP_STORE_URL)}" target="_blank" rel="noopener">'
            f'<img src="{e(APP_STORE_BADGE)}" width="162" height="54" alt="Download on the App Store" loading="lazy"></a>')


def app_rank():
    """The app's best chart position, with the day it was reached, from site.json (app_store.chart)."""
    chart = (CONFIG.get("app_store") or {}).get("chart") or {}
    if not chart.get("rank"):
        return ""
    try:
        day = dt.date.fromisoformat(chart.get("as_of", ""))
    except ValueError:
        fail(f"site.json app_store.chart.as_of must be a date like 2026-11-08, got {chart.get('as_of')!r}")
    if not chart.get("text"):
        fail("site.json app_store.chart needs text as well as a rank")
    return (f'<p class="app-rank"><strong>{e(chart["rank"])}</strong> {e(chart["text"])} '
            f'<span>· {fmt_date(day)}</span></p>')


def app_phones(root):
    """The app's own screens, rising in steps. They are cropped above anything with a date, so no countdown here can go out of date."""
    return f"""<div class="lp-phone lp-phone-explore"><img src="{asset(root, "app-screen-explore.jpg")}" width="480" height="339" alt="The app's Explore screen, with search and filters for subject, level and funder" loading="lazy"></div>
    <div class="lp-phone lp-phone-today"><img src="{asset(root, "app-screen-today.jpg")}" width="500" height="511" alt="The app's Today screen" loading="lazy"></div>
    <div class="lp-phone lp-phone-detail"><img src="{asset(root, "app-screen-detail.jpg")}" width="600" height="596" alt="A scholarship page in the app" loading="lazy"></div>"""


def app_promo(root, heading, lede, level="h2"):
    """The full-width download panel that opens the app page: the phones stand at the foot of a night photograph."""
    return f"""<section class="lp-app" aria-label="The DegreeStep iPhone app">
<img class="lp-app-photo" src="{asset(root, "hero-graduation-960.jpg")}" width="960" height="640" alt="" loading="lazy" decoding="async">
<div class="lp-app-shade" aria-hidden="true"></div>
<div class="wrap lp-app-grid">
  <div class="lp-app-text">
    <p class="eyebrow-s">Free on the App Store</p>
    <{level} class="lp-app-title">{heading}</{level}>
    <p class="lede">{e(lede)}</p>
    {app_rank()}
    <div class="lp-app-get">{app_badge()}<span class="lp-app-note">For iPhone, iOS 17 or later</span></div>
  </div>
  <div class="lp-app-steps">
    {app_phones(root)}
  </div>
</div>
</section>"""


def build_app_page():
    root = "../"
    features = [
        ("Funded routes, filtered for you", "Browse fully funded scholarships and tuition-free universities. Add your nationality in Settings and the app shows only what citizens of your country can apply for."),
        ("Every deadline, soonest first", "Deadlines sit in date order with a countdown. Rounds that are further off show when the next one opens."),
        ("A working timeline", "Eight steps counted back from a scholarship's deadline, from research to submission. Add them to your Calendar in one tap, each with an alert on the day."),
        ("Alerts for new opportunities", "Turn on alerts in Settings to hear about new scholarships, funded PhD positions and research news."),
        ("The details that matter", "What each scholarship pays, who can apply, the study levels it covers, how to apply and what to watch out for, with a link to the official page."),
        ("10,000 universities in one search", "Search universities in about 200 countries by name, city or country, and go straight to each school's own admissions pages."),
        ("Paid PhD positions, news and guides", "Browse salaried PhD posts and fellowships with a deadline ahead, and read research news and practical guides inside the app."),
        ("On your Home Screen", "The DegreeStep widget shows the deadlines closing soonest."),
    ]
    items = "".join(f'<div class="lp-app-feature"><h2>{e(h)}</h2><p>{e(t)}</p></div>' for h, t in features)
    body = app_promo(root, "Every scholarship deadline, <em>in your pocket</em>",
                     "Fully funded scholarships, tuition-free universities and paid PhD positions, with a countdown and a working timeline for every deadline.",
                     level="h1") + f"""
<div class="wrap">
  <div class="lp-app-features">{items}</div>
  {ad_bay("article")}
  <div class="lp-app-foot">
    <p>The app is free and shows ads. You do not need an account, and your nationality and saved list stay on your phone. It needs an iPhone with iOS 17 or later.</p>
    {app_badge()}
  </div>
</div>"""
    LASTMOD["app/"] = "2026-11-08"
    ld = [breadcrumb_ld([("", "Home"), ("app/", "iPhone app")]),
          {"@context": "https://schema.org", "@type": "MobileApplication", "name": SITE, "operatingSystem": "iOS 17 or later",
           "applicationCategory": "EducationalApplication", "downloadUrl": APP_STORE_URL, "installUrl": APP_STORE_URL, "url": BASE + "app/",
           "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"}}]
    write("app/", page("app/", "DegreeStep iPhone app: scholarship deadlines, free download",
                       "Download the free DegreeStep iPhone app: funded scholarships filtered for your nationality, deadline countdowns and a working timeline.",
                       body, root=root, nav="app/", body_class="landing app-page", jsonld=ld,
                       extra_head=f'<link rel="stylesheet" href="{asset(root, "landing.css")}">\n'))


def menu_html(root, here):
    """The single Menu button and its panel: one short list, with Countries, Guides and About as drop-downs."""
    def link(href, label):
        cur = ' aria-current="page"' if href == here else ""
        return f'<li><a href="{root + href if href else root or "./"}"{cur}>{e(label)}</a></li>'

    def drop(label, items):
        opened = " open" if any(h == here for h, _ in items) or any(here.startswith(h) for h, _ in items[-1:]) else ""
        return (f'<li><details class="menu-sub"{opened}><summary>{label}</summary><ul>'
                + "".join(link(h, t) for h, t in items) + "</ul></details></li>")

    countries = [(f"countries/{slug}/", name) for slug, name in MENU_COUNTRIES] + [("countries/", "All countries \u2192")]
    guides = [(f"guides/{g['slug']}/", g.get("menu") or g["title"]) for g in MENU_GUIDES] + [("guides/", "All guides \u2192")]
    about = [("about/", "About us"), ("editorial-policy/", "How we verify"), ("updates/", "What's new"), ("partners/", "Partners"), ("contact/", "Contact")]
    return ('<details class="menu"><summary class="menu-btn">' + MENU_ICON + '<span class="menu-label">Menu</span></summary>'
            '<div class="menu-panel"><nav aria-label="Main"><ul class="menu-list">'
            + link("", "Home") + link("scholarships/", "Scholarship board") + link("routes/", "Funded routes")
            + link("deadlines/", "Deadlines") + link("positions/", "Funded positions") + link("news/", "Research news")
            + link("scholarships/#directory", "Schools directory") + link("subjects/", "Funding by subject")
            + link("no-application-fee/", "No application fee") + link(PASSPORT_PATH, "Passport index")
            + link("app/", "iPhone app")
            + drop("Countries", countries) + drop("Guides", guides) + drop("About", about)
            + "</ul></nav></div></details>")

def brand_logo():
    """The approved DegreeStep logo: the diamond with its carved steps and caped figure, and the name starting at the
    top step on the diamond's ground line. The letters are outlines, so no font is needed. Diamond and name take the
    text colour (navy on the light theme, white on the dark one); the head stays brass."""
    svg = (SRC / "assets" / "logo-lockup.svg").read_text(encoding="utf-8")
    view_box = re.search(r'viewBox="([^"]+)"', svg).group(1)
    body, head, word = re.findall(r' d="([^"]+)"', svg)
    return (f'<svg class="brand-logo" viewBox="{view_box}" role="img" aria-label="{SITE}">'
            f'<path fill="currentColor" fill-rule="evenodd" d="{body}"/><path fill="#D7A94C" d="{head}"/>'
            f'<path fill="currentColor" d="{word}"/></svg>')


BRAND_LOGO = brand_logo()
DIRECTORY_SIZE = 0  # set in main() once the world list is loaded
NOINDEX = set()  # pages written with noindex, left out of the sitemap
NL = "\n"
SHARE_ICON = ('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
              'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/>'
              '<circle cx="18" cy="19" r="3"/><path d="m8.6 13.5 6.8 4M15.4 6.5l-6.8 4"/></svg>')


def share_box(path, title, text, noun="page"):
    """One Share button: the phone's own share sheet where there is one (site.js), otherwise a short list.
    The links are plain share URLs, so no third-party script ever loads."""
    url = BASE + path
    q = lambda s: quote(s, safe="")
    body = text + NL + NL + url
    links = [("WhatsApp", f"https://wa.me/?text={q(text + NL + url)}"),
             ("Facebook", f"https://www.facebook.com/sharer/sharer.php?u={q(url)}"),
             ("X", f"https://x.com/intent/post?text={q(text)}&url={q(url)}"),
             ("LinkedIn", f"https://www.linkedin.com/sharing/share-offsite/?url={q(url)}"),
             ("Telegram", f"https://t.me/share/url?url={q(url)}&text={q(text)}")]
    items = "".join(f'<li><a href="{e(h)}" target="_blank" rel="noopener noreferrer">{label}</a></li>' for label, h in links)
    items += f'<li><a href="{e("mailto:?subject=" + q(title) + "&body=" + q(body))}">Email</a></li>'
    items += '<li><button type="button" data-share-copy hidden>Copy link</button></li>'
    return (f'<details class="share" data-share data-url="{e(url)}" data-title="{e(title)}" data-text="{e(text)}">'
            f'<summary class="share-btn">{SHARE_ICON}<span>Share</span></summary>'
            f'<div class="share-panel"><p class="share-h">Share this {noun}</p><ul>{items}</ul></div></details>')


def and_list(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


EXT = ('<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
       'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>')


# Visitors in these places are not counted with cookies until they agree in the consent message
CONSENT_REGIONS = ("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO GB CH").split()


def analytics_tag():
    """The visitor counter, on every page once site.json has a measurement ID. It loads before the ad tag so the
    consent defaults are set first."""
    mid = (CONFIG.get("analytics") or {}).get("id", "").strip()
    if not mid:
        return ""
    if not re.match(r"^G-[A-Z0-9]{4,16}$", mid):
        fail(f"site.json analytics.id must look like G-ABC123DEF4, got {mid!r}")
        return ""
    return (f'<script async nonce="{NONCE}" src="https://www.googletagmanager.com/gtag/js?id={mid}"></script>\n'
            f'<script nonce="{NONCE}">window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments)}}'
            f"gtag('consent','default',{{ad_storage:'denied',ad_user_data:'denied',ad_personalization:'denied',analytics_storage:'denied',"
            f"region:{json.dumps(CONSENT_REGIONS)},wait_for_update:500}});"
            f"gtag('js',new Date());gtag('config','{mid}');</script>\n")


def adsense_client():
    c = (CONFIG.get("adsense") or {}).get("client", "").strip()
    if c and not re.match(r"^ca-pub-\d{10,20}$", c):
        fail(f"site.json adsense.client must look like ca-pub-1234567890123456, got {c!r}")
        return ""
    return c


def ad_bay(kind, wide=False):
    """One labelled ad bay, or nothing when AdSense is not configured."""
    client = adsense_client()
    slot = ((CONFIG.get("adsense") or {}).get("slots") or {}).get(kind, "").strip()
    cls = "ad-bay" + (" wide" if wide else "")
    if client and slot:
        if not re.match(r"^\d{6,20}$", slot):
            fail(f"site.json adsense slot '{kind}' must be digits, got {slot!r}")
            return ""
        fmt = 'data-ad-format="auto" data-full-width-responsive="true"' if kind != "rail" else 'data-ad-format="vertical"'
        return (f'<aside class="{cls}" aria-label="Advertisements"><div class="ad-label">Advertisements</div>'
                f'<ins class="ad-fill" data-sd-ad style="display:block" data-ad-client="{e(client)}" '
                f'data-ad-slot="{e(slot)}" {fmt}></ins></aside>')
    if ARGS.preview_ads:
        size = "300 × 600 · desktop only, scrolls with the page" if kind == "rail" else "responsive · holds its height, collapses if unfilled"
        return (f'<aside class="{cls} preview" aria-label="Advertisements"><div class="ad-label">Advertisements</div>'
                f'<div class="ad-fill">Ad space ({e(kind)})<br>{e(size)}</div></aside>')
    return ""


def ezoic_head():
    """Ezoic's scripts, top of <head> as its docs require: the consent scripts first and not delayed, then the
    header script. Early connections cut the wait for the two consent scripts; analytics loads async."""
    if not (CONFIG.get("ezoic") or {}).get("enabled"):
        return ""
    n = NONCE
    return ('<link rel="preconnect" href="https://cmp.gatekeeperconsent.com">\n'
            '<link rel="preconnect" href="https://the.gatekeeperconsent.com">\n'
            f'<script data-cfasync="false" nonce="{n}" src="https://cmp.gatekeeperconsent.com/min.js"></script>\n'
            f'<script data-cfasync="false" nonce="{n}" src="https://the.gatekeeperconsent.com/cmp.min.js"></script>\n'
            f'<script async nonce="{n}" src="https://www.ezojs.com/ezoic/sa.min.js"></script>\n'
            f'<script nonce="{n}">window.ezstandalone=window.ezstandalone||{{}};ezstandalone.cmd=ezstandalone.cmd||[];</script>\n'
            f'<script async nonce="{n}" src="https://ezoicanalytics.com/analytics.js"></script>\n')


def ezoic_ads_txt():
    """Ezoic's ads.txt lines for this domain, fetched by the deploy build only (never by local builds or tests, so
    they stay offline). Ezoic answers 404 until it has set the site up; then ads.txt simply carries no Ezoic lines."""
    url = (CONFIG.get("ezoic") or {}).get("ads_txt", "")
    if not (CONFIG.get("ezoic") or {}).get("enabled") or not url or not os.environ.get("DEGREESTEP_DEPLOY"):
        return []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DegreeStepBuild/1.0 (https://degreestep.com)"})
        with urllib.request.urlopen(req, timeout=20) as r:
            text = r.read(500_000).decode("utf-8", "replace")
    except Exception as err:  # a missing or slow list must never stop a deploy
        print(f"note: no Ezoic ads.txt list yet ({err})")
        return []
    ok = re.compile(r"^([a-z0-9.-]+\.[a-z]{2,}, *[A-Za-z0-9._-]+, *(DIRECT|RESELLER)(, *[A-Za-z0-9]+)?|[A-Z]+=[^<>\s]+)$", re.I)
    return [ln.strip() for ln in text.splitlines() if ok.match(ln.strip())]


def page(path, title, description, body, *, root, nav=None, body_class="", jsonld=None, extra_head="",
         scripts=(), og_type="website", noindex=False, ads=True, og_image=None, og_photo=None, lang="en"):
    canonical = BASE + path
    branded = f"{title} · {SITE}"
    full_title = title if title.endswith(SITE) or title.startswith(SITE) or len(branded) > TITLE_MAX else branded
    client = adsense_client() if ads else ""
    head_ezoic = ezoic_head() if ads else ""
    head_ads = ""
    if client:
        head_ads = (f'<meta name="google-adsense-account" content="{e(client)}">\n'
                    f'<script async nonce="{NONCE}" crossorigin="anonymous" '
                    f'src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={e(client)}"></script>\n')
    ld = ""
    for block in (jsonld or []):
        ld += '<script type="application/ld+json">' + json.dumps(block, ensure_ascii=False).replace("</", "<\\/") + "</script>\n"
    nav_html = menu_html(root, path)
    privacy_btn = ('<li><button type="button" class="linkish" data-privacy-choices hidden>Privacy choices</button></li>'
                   if adsense_client() else "")
    script_tags = "".join(f'<script nonce="{NONCE}" src="{src}"></script>\n' for src in
                          [asset(root, "site.js")] + list(scripts))
    return f"""<!DOCTYPE html>
<html lang="{lang}" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<meta name="referrer" content="strict-origin-when-cross-origin">
{head_ezoic}<title>{e(full_title)}</title>
<meta name="description" content="{e(description)}">
<link rel="canonical" href="{e(canonical)}">
{'<meta name="robots" content="noindex">' if noindex else '<meta name="robots" content="max-image-preview:large">'}{f'<meta name="msvalidate.01" content="{BING_SITE_AUTH}">' if path == "" else ''}
<meta name="theme-color" content="#F3F5F9">
<meta name="apple-itunes-app" content="app-id={e(APP_STORE_ID)}">
<script nonce="{NONCE}">{THEME_BOOT}</script>
<meta property="og:site_name" content="{e(SITE)}">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:type" content="{og_type}">
<meta property="og:url" content="{e(canonical)}">
<meta property="og:image" content="{e(og_image or BASE + 'assets/og.jpg')}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="{root}assets/favicon.svg" type="image/svg+xml">
<link rel="icon" href="{root}assets/favicon-32.png" sizes="32x32" type="image/png">
<link rel="apple-touch-icon" href="{root}assets/apple-touch-icon.png">
<link rel="stylesheet" href="{asset(root, 'site.css')}">
{extra_head}{analytics_tag()}{head_ads}{ld}</head>
<body class="{body_class}">
<a class="skip" href="#main">Skip to content</a>
<header class="topbar"><div class="wrap">
  <a class="brand" href="{root or './'}" aria-label="{e(SITE)} home">{BRAND_LOGO}</a>
  <div class="top-actions">{THEME_TOGGLE}{lang_button(path, root, lang)}{nav_html}<a class="adv-btn" href="{root}advertise/">Advertise</a></div>
</div></header>
<main id="main">
{body}
{photo_credit(og_photo) if og_image and og_photo else ''}</main>
<footer class="sitefoot"><div class="wrap">
  <div class="foot-grid">
    <div class="foot-brand">
      <a class="brand" href="{root or './'}">{BRAND_LOGO}</a>
      <p>Independent listings of tuition-free universities and fully funded scholarships. We are not affiliated with any university or scholarship provider.</p>
    </div>
    <div><h2>Explore</h2><ul>
      <li><a href="{root}scholarships/">Scholarship board</a></li><li><a href="{root}routes/">All funded routes</a></li>
      <li><a href="{root}deadlines/">Deadline calendar</a></li><li><a href="{root}positions/">Funded positions</a></li>
      <li><a href="{root}news/">Research news</a></li>
      <li><a href="{root}updates/">What's new</a></li><li><a href="{root}partners/">Partners</a></li>
      <li><a href="{root}countries/">Countries</a></li><li><a href="{root}for/">By nationality</a></li><li><a href="{root}{PASSPORT_PATH}">Passport index</a></li><li><a href="{root}guides/">Guides</a></li>
      <li><a href="{root}app/">iPhone app</a></li></ul></div>
    <div><h2>About</h2><ul>
      <li><a href="{root}about/">About us</a></li><li><a href="{root}editorial-policy/">How we verify</a></li>
      <li><a href="{root}contact/">Contact &amp; corrections</a></li><li><a href="{root}advertise/">Advertise</a></li>
      <li><a href="{root}embed/">Add to your website</a></li></ul></div>
    <div><h2>Legal</h2><ul>
      <li><a href="{root}privacy/">Privacy policy</a></li><li><a href="{root}terms/">Terms of use</a></li>{privacy_btn}</ul></div>
  </div>
  <div class="foot-legal"><span>© {TODAY.year} {e(SITE)}. Always confirm details on the official page before you apply.</span><span>Data last checked {e(LAST_CHECK)}</span></div>
</div></footer>
{script_tags}</body>
</html>
"""


LASTMOD = {}  # path -> the date the page's content last changed, for the sitemap
DATES = {}    # newest date in each section, filled in main()


def latest(*dates):
    """The newest of several ISO dates, ignoring blanks."""
    return max((d for d in dates if isinstance(d, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", d)), default=None)


def share_image(key):
    """The page's own 1200 x 630 share picture, made by tools/share_cards.py; None keeps the site-wide one."""
    name = f"share-{key}.jpg"
    return BASE + "assets/" + name if (SRC / "assets" / name).exists() else None


_PHOTO_FILES = {}


def photo_sources():
    """data/route_photos.json and data/share_photos.json, read and checked once."""
    if not _PHOTO_FILES:
        for name in ("route_photos", "share_photos"):
            path = DATA / f"{name}.json"
            _PHOTO_FILES[name] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        route_photos, shares = _PHOTO_FILES["route_photos"], _PHOTO_FILES["share_photos"]
        for group in ("institutions", "guides", "countries"):
            for key, ph in (shares.get(group) or {}).items():
                where = f"share_photos.json: {group} / {key}"
                if "route" in ph:
                    if ph["route"] not in route_photos:
                        fail(f"{where}: route_photos.json has no photo for {ph['route']!r}")
                    continue
                if not str(ph.get("commons", "")).startswith("File:"):
                    fail(f"{where}: 'commons' must be a Wikimedia Commons file name starting File:")
                if not IMAGE_LICENCE.match(ph.get("license") or ""):
                    fail(f"{where}: licence {ph.get('license')!r} is not one we may use (CC0, public domain, CC BY or CC BY-SA)")
                if not isinstance(ph.get("credit"), str) or not ph["credit"].strip() or re.search(r"[<>\x00-\x1f]", ph["credit"]):
                    fail(f"{where}: credit must be plain text")
                for key2 in ("source_url", "license_url"):
                    if (key2 == "source_url" or ph.get(key2)) and not URL_RE.match(ph.get(key2) or ""):
                        fail(f"{where}: '{key2}' must be a plain https:// URL")
    return _PHOTO_FILES["route_photos"], _PHOTO_FILES["share_photos"]


def share_photo(kind, slug, institution=None):
    """A page's share picture and the photo it was cut from, so the page can credit it. A scholarship uses its own
    photo; a guide, a country guide or a position (by its institution) uses data/share_photos.json. (None, None)
    keeps the site-wide picture, until tools/share_cards.py has made the page its own."""
    route_photos, shares = photo_sources()
    if kind == "route":
        ph = route_photos.get(slug)
    else:
        group = {"guide": "guides", "country": "countries", "position": "institutions"}[kind]
        ph = (shares.get(group) or {}).get(institution if kind == "position" else slug)
        if ph and "route" in ph:
            ph = route_photos.get(ph["route"])
    img = share_image(f"{kind}-{slug}")
    return (img, ph) if img and ph else (None, None)


def photo_credit(ph):
    """The credit line for the photo a page shows when it is shared."""
    who = f'<a href="{e(ph["source_url"])}" target="_blank" rel="noopener">{e(ph["credit"])}</a>'
    lic = (f'<a href="{e(ph["license_url"])}" target="_blank" rel="noopener">{e(ph["license"])}</a>'
           if ph.get("license_url") else e(ph["license"]))
    return f'<p class="photo-credit wrap">Photo shown when this page is shared: {who} ({lic}), via Wikimedia Commons.</p>'


def write(path, text):
    target = OUT / path / "index.html" if (path == "" or path.endswith("/")) else OUT / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    PAGES.append(path)


def crumbs(root, items):
    parts = [f'<a href="{root or "./"}">Home</a>']
    for href, label in items:
        parts.append('<span aria-hidden="true">›</span>')
        parts.append(f'<a href="{root}{href}">{e(label)}</a>' if href else f"<span>{e(label)}</span>")
    return '<nav class="crumbs" aria-label="Breadcrumb">' + "".join(parts) + "</nav>"


def breadcrumb_ld(items):
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": name, "item": BASE + href}
                                for i, (href, name) in enumerate(items)]}


def tags_html(types):
    return '<div class="tags">' + "".join(
        f'<span class="tag" style="--tc:{TYPE_COLORS[t]}">{e(t)}</span>' for t in types) + "</div>"


def route_row(r, root, extra=""):
    return (f'<a class="row" href="{root}routes/{r["slug"]}/"><div><div class="row-name">{e(r["name"])}</div>'
            f'<div class="row-meta">{e(r["flag"])} {e(r["country"])} · {e(" · ".join(r["levels"]))} · {e(", ".join(r["types"]))}</div>'
            + (f'<div class="row-meta row-round">{e(round_note(r))}</div>' if round_note(r) else "")
            + (f'<div class="row-meta row-who">{e(extra)}</div>' if extra else "") +
            f'</div><div class="row-side">{status_chip(r)}<span class="row-arrow">Details →</span></div></a>')


# ---------------------------------------------------------------- sponsored spots

SPONSOR_PLACES = ("home", "board", "country")
SPONSOR_MAX_DAYS = 31
SPONSORS = []  # filled by main() from data/sponsored.json


def load_sponsored(routes, directory):
    """data/sponsored.json: paid spots, always in a box marked Sponsored. Any advertiser can book one: a funded route
    we list ('route'), a school in the directory ('school'), or anyone else by 'name' and 'url'."""
    path = DATA / "sponsored.json"
    if not path.exists():
        return []
    by_route = {r["slug"]: r for r in routes}
    by_school = {d["slug"]: d for d in directory}
    out = []
    for i, s in enumerate(json.loads(path.read_text(encoding="utf-8")).get("entries") or []):
        where = f"data/sponsored.json entry {i + 1}"
        given = [k for k in ("route", "school", "url") if s.get(k)]
        if len(given) != 1:
            fail(f"{where}: give one of 'route', 'school' or 'url'")
            continue
        if given == ["route"] and s["route"] not in by_route:
            fail(f"{where}: route {s['route']!r} is not a live route")
            continue
        if given == ["school"] and s["school"] not in by_school:
            fail(f"{where}: school {s['school']!r} is not in the schools directory")
            continue
        if given == ["url"]:
            if not URL_RE.match(s["url"]) or not s["url"].startswith("https://"):
                fail(f"{where}: 'url' must be a plain https:// address")
                continue
            if any(not isinstance(s.get(k, ""), str) or re.search(r"[<>]", s.get(k, "")) for k in ("name", "text", "country")) \
                    or not str(s.get("name", "")).strip():
                fail(f"{where}: an advert by 'url' needs a plain-text 'name' ('text' and 'country' optional)")
                continue
        try:
            start, end = dt.date.fromisoformat(s["start"]), dt.date.fromisoformat(s["end"])
        except (KeyError, TypeError, ValueError):
            fail(f"{where}: 'start' and 'end' must be dates like 2026-12-01")
            continue
        if not 0 <= (end - start).days <= SPONSOR_MAX_DAYS:
            fail(f"{where}: a spot runs for at most {SPONSOR_MAX_DAYS} days and must end on or after its start")
        places = s.get("placements") or list(SPONSOR_PLACES)
        if not isinstance(places, list) or any(p not in SPONSOR_PLACES for p in places):
            fail(f"{where}: 'placements' must list some of {', '.join(SPONSOR_PLACES)}")
            continue
        if given == ["route"]:
            item = {"route": by_route[s["route"]], "country": by_route[s["route"]]["country"]}
        elif given == ["school"]:
            item = {"school": by_school[s["school"]], "country": by_school[s["school"]]["country"]}
        else:
            item = {"url": s["url"], "name": s["name"].strip(), "text": s.get("text", "").strip(), "country": s.get("country", "")}
        out.append(dict(item, start=start, end=end, placements=places))
    return out


def sponsored_row(s, root):
    if "route" in s:
        return route_row(s["route"], root)
    if "school" in s:
        d = s["school"]
        where = " · ".join(x for x in (d.get("city", ""), d["country"]) if x)
        return (f'<a class="row" href="{root}school/?s={quote(d["slug"])}"><div><div class="row-name">{e(d["name"])}</div>'
                f'<div class="row-meta">{e(d.get("flag", ""))} {e(where)}</div></div>'
                f'<div class="row-side"><span class="row-arrow">Details →</span></div></a>')
    meta = s["text"] or s["country"]
    return (f'<a class="row" href="{e(s["url"])}" target="_blank" rel="sponsored noopener"><div><div class="row-name">{e(s["name"])}</div>'
            + (f'<div class="row-meta">{e(meta)}</div>' if meta else "") +
            '</div><div class="row-side"><span class="row-arrow">Visit →</span></div></a>')


def sponsored_box(place, root, country=None):
    """The labelled box for one placement, or nothing when no spot is running today."""
    live = [s for s in SPONSORS if s["start"] <= TODAY <= s["end"] and place in s["placements"]
            and (country is None or (s["country"] and slugify(s["country"]) == country))]
    if not live:
        return ""
    return ('<aside class="sponsored" aria-label="Sponsored"><p class="sponsored-label">Sponsored</p>'
            f'<div class="rows">{"".join(sponsored_row(s, root) for s in live)}</div></aside>')


# ---------------------------------------------------------------- pages

def build_board(routes, schools, directory, pages=()):
    """The scholarships page: search, the filter pane, deadlines by month and the schools directory."""
    root = "../"
    tpl = (SRC / "board.html").read_text(encoding="utf-8")
    config_json = json.dumps({"root": root, "directorySize": DIRECTORY_SIZE, "pages": list(pages), "premium": {
        "gumroadProductId": (CONFIG.get("premium") or {}).get("gumroad_product_id", ""),
        "purchaseUrl": (CONFIG.get("premium") or {}).get("purchase_url", "")}}).replace("</", "<\\/")

    # The first page as the page script draws it with no filter on: soonest deadline first, under its month.
    # Must match itemHTML, statusOf and roundNote in src/assets/app.js, or the page jumps on load.
    bm = ('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
          'stroke-linejoin="round"><path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/></svg>')
    cal = ('<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
           'stroke-linejoin="round" role="img" aria-label="No fixed date"><rect x="3" y="5" width="18" height="16" rx="2"/>'
           '<path d="M16 3v4M8 3v4M3 11h18"/></svg>')

    def order(r):
        nd, days, status = next_deadline(r)
        return days if nd else 10000 + {"rolling": 0, "varies": 1}.get(status, 2)

    def month_key(r):
        nd = next_deadline(r)[0]
        return f"{nd.year}-{nd.month:02d}" if nd else "none"

    def month_title(k, short=False):
        if k == "none":
            return "No fixed date"
        name = MONTHS[int(k[5:]) - 1]
        return f"{name[:3] if short else name} {k[:4]}"

    def status(r):
        nd, days, st = next_deadline(r)
        if nd:
            text = ("Closes today" if days == 0 else "Closes tomorrow" if days == 1
                    else f"Closes in {'about ' if r.get('approx') else ''}{days} days")
            return text, "soon" if days <= 7 else "near" if days <= 30 else "far"
        if st == "rolling":
            return "Open year-round", "far"
        return ("Deadline varies", "none") if st == "varies" else ("Next call not yet announced", "none")

    def iso_code(flag):
        n = [ord(c) - 0x1F1E6 for c in flag or ""]
        return "".join(chr(65 + x) for x in n) if len(n) == 2 and all(0 <= x < 26 for x in n) else ""

    def item(r):
        nd = next_deadline(r)[0]
        text, cls = status(r)
        opens = opens_date(r)
        note = " · ".join(x for x in ((f"Opens {fmt_date(opens, False)}" if opens and opens > TODAY else ""), round_note(r)) if x)
        tile = (f'<div class="tile"><span class="t-mon">{nd.strftime("%b").upper()}</span><span class="t-day">{nd.day}</span>'
                f'<span class="t-wd">{nd.strftime("%a").upper()}</span></div>') if nd else f'<div class="tile none">{cal}</div>'
        code = iso_code(r["flag"])
        href = f'{root}routes/{r["slug"]}/'
        levels = ", ".join(r.get("levels") or [])
        types = "".join(f'<span class="ity" style="--tc:{TYPE_COLORS.get(t, "var(--faint)")}">{e(t)}</span>' for t in r.get("types") or [])
        return (f'<article class="item">{tile}<div class="ibody"><h3><a class="iname" href="{href}">{e(r["name"])}</a></h3>'
                f'<p class="imeta">{f"""<span class="icode">{code}</span>""" if code else ""}{e(r["country"])}'
                f'{" · " + e(levels) if levels else ""}</p><p class="ifund">{e(r["funding"])}</p><div class="itypes">{types}</div></div>'
                f'<div class="iside"><span class="ist {cls}">{text}</span>{f"""<span class="round">{e(note)}</span>""" if note else ""}'
                f'<div class="iact"><button type="button" class="bookmark" data-save="{e(r["name"])}" aria-pressed="false" '
                f'aria-label="Save {e(r["name"])}">{bm}</button><a class="iview" href="{href}" aria-label="View {e(r["name"])}">View</a>'
                f'</div></div></article>')

    ranked = [r for _, r in sorted(enumerate(routes), key=lambda x: (order(x[1]), x[0]))]
    per_month = {}
    for r in ranked:
        per_month[month_key(r)] = per_month.get(month_key(r), 0) + 1
    grid, cur = "", None
    for r in ranked[:PER_PAGE_ALL]:  # the first page; the rest arrive through the pager
        k = month_key(r)
        if k != cur:
            grid += ("</section>" if cur else "") + (f'<section class="mgroup"><div class="mg-head"><h2>{month_title(k)}</h2>'
                                                    f'<span>{per_month[k]} scholarship{"" if per_month[k] == 1 else "s"}</span></div>')
            cur = k
        grid += item(r)
    grid += "</section>" if cur else ""
    keys = sorted(per_month, key=lambda k: (k == "none", k))
    months = "".join(f'<button type="button" class="mchip" aria-pressed="{"true" if not k else "false"}"><span>'
                     f'{month_title(k, True) if k else "All months"}</span><span class="mnum">{per_month[k] if k else len(routes)}</span></button>'
                     for k in [""] + keys)
    count = f'<b>{len(routes)}</b> scholarship{"" if len(routes) == 1 else "s"}'
    slug_of = {(d["name"], d["country"]): d["slug"] for d in directory}
    dsorted = sorted(schools, key=lambda s: (s["country"], s["name"]))
    dir_rows = "".join(
        f'<div class="dir-row in"><a class="dname" href="{root}school/?s={quote(slug_of[(s["name"], s["country"])])}">'
        f'{e(s["flag"])} {e(s["name"])}</a><span class="dloc">{e(s["city"])} · {e(s["country"])}</span>'
        f'<span class="dact"><span class="dgo" aria-hidden="true">→</span></span></div>'
        for s in dsorted[:PER_PAGE_DIR])
    body = (tpl.replace("{{CONFIG_JSON}}", config_json)
            .replace("{{GRID}}", grid)
            .replace("{{MONTHS}}", months)
            .replace("{{COUNT}}", count)
            .replace("{{SPONSORED}}", sponsored_box("board", root))
            .replace("{{DIR_ROWS}}", dir_rows)
            .replace("{{AD_HOME}}", ad_bay("between", wide=True))
            .replace("{{N_ROUTES}}", str(len(routes)))
            .replace("{{N_SCHOOLS}}", f"{DIRECTORY_SIZE:,}")
            .replace("{{N_COUNTRIES}}", str(len({r["country"] for r in routes})))
            .replace("{{LAST_CHECK}}", e(LAST_CHECK))
            .replace("{{ROOT}}", root))
    jsonld = [breadcrumb_ld([("", "Home"), ("scholarships/", "Scholarship board")])]
    title = "Scholarship board: live deadlines for funded study abroad"
    desc = search_description(None, f"Search {len(routes)} tuition-free universities and fully funded scholarships by level, field "
                                    f"and region, with live deadline countdowns and a directory of {DIRECTORY_SIZE:,} universities.", "scholarships/")
    LASTMOD["scholarships/"] = DATES.get("routes")
    write("scholarships/", page("scholarships/", title, desc, body, root=root, nav="scholarships/", body_class="home", jsonld=jsonld,
                               extra_head=f'<link rel="stylesheet" href="{asset(root, "app.css")}">\n',
                               scripts=[f"{root}data/data.js?v=" + DATA_VERSION, f"{root}data/schools.js?v=" + DATA_VERSION,
                                        f"{root}data/countries.js?v=" + DATA_VERSION, asset(root, "app.js")]))


def load_updates(route_slugs):
    """content/updates.json: what changed on the site, newest first. Shown on the home page and at /updates/."""
    path = CONTENT / "updates.json"
    if not path.exists():
        return []
    items = json.loads(path.read_text(encoding="utf-8"))
    for i, u in enumerate(items):
        where = f"content/updates.json entry {i}"
        try:
            dt.date.fromisoformat(u.get("date", ""))
        except ValueError:
            fail(f"{where}: date must be YYYY-MM-DD")
        for key, limit in (("title", 120), ("text", 400)):
            v = u.get(key)
            if not isinstance(v, str) or not v.strip() or len(v) > limit or re.search(r"[<>\x00-\x1f]", v):
                fail(f"{where}: '{key}' must be plain text of at most {limit} characters")
        if u.get("slug") and u["slug"] not in route_slugs:
            fail(f"{where}: slug {u['slug']!r} matches no route")
        if u.get("page") and not re.fullmatch(r"[a-z0-9-]+(/[a-z0-9-]+)*/", u["page"]):
            fail(f"{where}: page must be one of our own addresses, like deadlines/")
    return sorted(items, key=lambda u: u.get("date", ""), reverse=True)


def update_item(u, root):
    d = dt.date.fromisoformat(u["date"])
    to = f'routes/{u["slug"]}/' if u.get("slug") else u.get("page")
    title = f'<a href="{root}{to}">{e(u["title"])}</a>' if to else e(u["title"])
    return (f'<li class="lp-upd"><time datetime="{u["date"]}">{fmt_date(d)}</time>'
            f'<div><h3>{title}</h3><p>{e(u["text"])}</p></div></li>')


# The home page's "Choose your path" tabs. Each tab's list and count use the same rule as
# the board link it ends with, so "See all 35" opens a board showing 35.
PATHS = [
    ("masters", "Master's", "Funded and tuition-free master's degrees",
     "Scholarships that pay tuition and living costs, and universities that charge international students little or nothing.",
     lambda r: "Master's" in r["levels"], "level=Master%27s"),
    ("phd", "PhD", "Funded PhDs and doctoral grants",
     "Doctoral scholarships with a monthly stipend, and salaried PhD positions.",
     lambda r: "PhD" in r["levels"], "level=PhD"),
    ("bachelors", "Bachelor's", "Funded bachelor's degrees",
     "Undergraduate scholarships and universities that give need-based aid to international students.",
     lambda r: "Bachelor's" in r["levels"], "level=Bachelor%27s"),
    ("tuition-free", "Tuition-free", "Tuition-free universities",
     "Public universities where international students pay no tuition, only a small semester fee.",
     lambda r: r["kind"] != "program" and "Tuition-Free" in r["types"], "kind=Universities&type=Tuition-Free"),
    ("programmes", "Scholarship programmes", "Government and foundation scholarships",
     "National and foundation programmes that fund you at the university of your choice.",
     lambda r: r["kind"] == "program", "kind=Programmes"),
]


def by_urgency(routes):
    """Approaching deadlines first, soonest first; then everything else by name."""
    def key(r):
        nd, days, status = next_deadline(r)
        return (0, days, r["name"]) if status == "approaching" else (1, 0, r["name"])
    return sorted(routes, key=key)


POSITION_LEVELS = ["PhD", "Postdoc", "Research assistant"]
POSITION_DAYS = 60  # a listing comes down at its deadline, or 60 days after we posted it
# Each position has its own page, written in our own words from the official posting: the paragraphs
# about the post, then bulleted lists. "tasks" may be empty; the rest need at least one entry.
POSITION_SECTIONS = (("about", "About the position", 1, 4, 900), ("tasks", "What you will do", 0, 8, 600),
                     ("requirements", "Who can apply", 1, 8, 600), ("offer", "What is offered", 1, 8, 600),
                     ("apply", "How to apply", 1, 8, 600))


def load_positions():
    """content/positions.json: funded PhD and research openings, each with the write-up for its own page."""
    path = CONTENT / "positions.json"
    if not path.exists():
        return []
    items = json.loads(path.read_text(encoding="utf-8"))
    seen = set()
    for i, p in enumerate(items):
        where = f"content/positions.json entry {i} ({p.get('id', '?')})"
        for key, limit in (("id", 80), ("title", 140), ("institution", 120), ("country", 60), ("flag", 8),
                           ("funding", 200), ("summary", 500), ("source", 60)):
            v = p.get(key)
            if not isinstance(v, str) or not v.strip() or len(v) > limit or re.search(r"[<>\x00-\x1f]", v):
                fail(f"{where}: '{key}' must be plain text of at most {limit} characters")
        if not re.match(r"^[a-z0-9-]+$", p.get("id") or ""):
            fail(f"{where}: 'id' must be lowercase letters, digits and hyphens")
        if p.get("id") in seen:
            fail(f"{where}: duplicate id")
        seen.add(p.get("id"))
        if p.get("level") not in POSITION_LEVELS:
            fail(f"{where}: 'level' must be one of {POSITION_LEVELS}")
        if p.get("field") not in FIELDS:
            fail(f"{where}: 'field' must be one of {FIELDS}")
        if not URL_RE.match(p.get("link") or ""):
            fail(f"{where}: 'link' must be a plain https:// URL")
        for key in ("deadline", "posted"):
            try:
                dt.date.fromisoformat(p.get(key) or "")
            except ValueError:
                fail(f"{where}: '{key}' must be YYYY-MM-DD")
        d = p.get("details")
        if not isinstance(d, dict) or set(d) - {k for k, *_ in POSITION_SECTIONS}:
            fail(f"{where}: 'details' must hold {', '.join(k for k, *_ in POSITION_SECTIONS)}")
            continue
        for key, _, least, most, limit in POSITION_SECTIONS:
            v = d.get(key, [])
            if (not isinstance(v, list) or not least <= len(v) <= most
                    or any(not isinstance(x, str) or not x.strip() or len(x) > limit or re.search(r"[<>\x00-\x1f]", x) for x in v)):
                fail(f"{where}: details.{key} must be {least} to {most} plain-text entries of at most {limit} characters")
    return items


def open_positions(items, today=None):
    """The listings still open today, soonest deadline first."""
    today = today or TODAY
    live = []
    for p in items:
        deadline, posted = dt.date.fromisoformat(p["deadline"]), dt.date.fromisoformat(p["posted"])
        if deadline >= today and (today - posted).days <= POSITION_DAYS:
            live.append(p)
    return sorted(live, key=lambda p: (p["deadline"], p["title"]))


def closes_text(deadline):
    days = (deadline - TODAY).days
    return "Closes today" if days == 0 else ("Closes tomorrow" if days == 1 else f"Closes in {days} days")


def position_card(p):
    d = dt.date.fromisoformat(p["deadline"])
    return f"""<article class="pos" id="pos-{e(p['id'])}" data-level="{e(p['level'])}" data-field="{e(p['field'])}">
  <div class="pos-top"><span class="pos-level">{e(p['level'])}</span><span class="pos-field">{e(p['field'])}</span><span class="chip approaching" data-closes="{p['deadline']}">{closes_text(d)}</span></div>
  <h3><a href="{e(p['id'])}/">{e(p['title'])}</a></h3>
  <p class="pos-where">{e(p['flag'])} {e(p['institution'])} · {e(p['country'])}</p>
  <p class="pos-sum">{e(p['summary'])}</p>
  <dl class="pos-meta"><div><dt>Funding</dt><dd>{e(p['funding'])}</dd></div><div><dt>Deadline</dt><dd>{fmt_date(d)}</dd></div></dl>
  <p class="pos-foot"><a class="btn btn-line" href="{e(p['id'])}/">Full details →</a><span>Listed {fmt_date(dt.date.fromisoformat(p['posted']))}</span></p>
</article>"""


POST_SUBJECT = "A funded position for DegreeStep"
POST_BODY = ("Position title:\nUniversity and department:\nCountry:\nLevel (PhD / Postdoc / Research assistant):\n"
             "Field:\nFunding (salary or stipend, and for how long):\nApplication deadline:\n"
             "Link to the official posting on your institution's website:\nYour name and role:\n\n"
             "Please send this from your university email address.")


def post_position_link():
    return f"mailto:{CONFIG['contact_email']}?subject={quote(POST_SUBJECT)}&body={quote(POST_BODY)}"


def build_positions(items):
    root = "../"
    live = open_positions(items)
    countries = sorted({p["country"] for p in live})
    fields = [f for f in FIELDS if any(p["field"] == f for p in live)]
    cards = "".join(position_card(p) for p in live) or (
        '<p class="lede">No funded positions are open right now. New ones are added regularly; see '
        f'<a href="{root}updates/">what\'s new</a>.</p>')
    levels = [lv for lv in POSITION_LEVELS if any(p["level"] == lv for p in live)]
    filters = ("" if len(live) < 4 else
               '<div class="pos-filters" hidden><div class="seg" role="group" aria-label="Position type">'
               + "".join(f'<button type="button" data-level="{e(lv)}">{e(lv)}</button>' for lv in ["All"] + levels)
               + '</div><label class="pos-fieldsel"><span class="sr">Field</span><select aria-label="Field">'
               + "".join(f'<option value="{e(f)}">{e(f)}</option>' for f in ["All fields"] + fields)
               + '</select></label><span class="pos-count" aria-live="polite"></span></div>')
    where = and_list(countries) if countries else "several countries"
    body = f"""<div class="wrap"><header class="page-head">{crumbs(root, [("", "Funded positions")])}
<p class="eyebrow-s">Funded positions · {len(live)} open</p><h1>Funded PhD and research positions</h1>
<p class="lede">Salaried PhD posts, doctoral fellowships and postdocs. In much of northern Europe a PhD is a paid job with a salary, so you apply for the position itself rather than for a separate scholarship.</p>
<div class="byline"><span>Open now in <b>{e(where)}</b></span><span>Listings come down at their deadline</span></div></header>
{filters}
<div class="pos-list">{cards}</div>
{ad_bay("between", wide=True)}
<section class="pos-post" id="post">
  <h2>Post a funded position, free</h2>
  <p>Are you a professor, research group leader or university recruiter with a funded PhD, postdoc or research assistant position? Send it to us and we will list it here at no cost.</p>
  <ul>
    <li><b>What we need:</b> the title, institution, funding and its length, the deadline, and a link to the official posting on your institution's website.</li>
    <li><b>How we check it:</b> we confirm the position and its funding on that official page, and reply to your institutional email address before anything goes live.</li>
    <li><b>What we publish:</b> a page in our own words with the project, who can apply, the funding, the deadline and how to apply, linking to your posting. Applications always go through your own process.</li>
    <li><b>When it comes down:</b> at the application deadline, or after {POSITION_DAYS} days. Tell us if the position is filled earlier.</li>
  </ul>
  <p><a class="btn btn-primary" href="{e(post_position_link())}">Post a position by email</a></p>
  <p class="muted">We list only funded positions. We never ask candidates for fees, and you should be wary of anyone who does: see our <a href="{root}guides/scholarship-scams/">scam guide</a>.</p>
</section></div>"""
    for p in live:
        build_position_page(p, live)
    LASTMOD["positions/"] = DATES.get("positions")
    write("positions/", page("positions/", "Funded PhD and research positions",
                             f"{len(live)} open funded PhD, doctoral fellowship and postdoc positions, with salaries, deadlines and links.",
                             body, root=root, nav="positions/", body_class="positions-page",
                             extra_head=f'<link rel="stylesheet" href="{asset(root, "landing.css")}">\n',
                             scripts=[asset(root, "positions.js")],
                             jsonld=[breadcrumb_ld([("", "Home"), ("positions/", "Funded positions")])]))


def build_position_page(p, live):
    root = "../../"
    path = f"positions/{p['id']}/"
    d, deadline = p["details"], dt.date.fromisoformat(p["deadline"])
    sections = ""
    for key, heading, *_ in POSITION_SECTIONS:
        items = d.get(key) or []
        if not items:
            continue
        body = ("".join(f"<p>{e(x)}</p>" for x in items) if key == "about"
                else "<ul>" + "".join(f"<li>{e(x)}</li>" for x in items) + "</ul>")
        sections += f'<h2 id="{key}">{heading}</h2>{body}'
        if key == "requirements":
            sections += ad_bay("article")
    # more positions: the next two in the list (wrapping round, so each is linked from its neighbours),
    # then the nearest one in the same field
    i = next(k for k, o in enumerate(live) if o["id"] == p["id"])
    ring = live[i + 1:] + live[:i]
    others = ring[:2]
    others += ([o for o in ring[2:] if o["field"] == p["field"]] + ring[2:])[:1]
    more = "".join(
        f'<a class="row" href="../{e(o["id"])}/"><div><div class="row-name">{e(o["title"])}</div>'
        f'<div class="row-meta">{e(o["flag"])} {e(o["institution"])} · {e(o["level"])} · {e(o["field"])}</div></div>'
        f'<div class="row-side"><span class="chip approaching" data-closes="{o["deadline"]}">'
        f'{closes_text(dt.date.fromisoformat(o["deadline"]))}</span></div></a>' for o in others)
    more_html = (f'<section class="pos-more"><h2>More funded positions</h2><div class="rows">{more}</div>'
                 f'<p><a href="../">All open positions →</a></p></section>') if others else ""
    # one short line each, the way the scholarship shares read in a WhatsApp chat; the link goes underneath
    share_text = NL.join([f"🎓 {p['title']}", f"{p['institution']} · {p['country']} · {p['level']}",
                          f"Closes: {fmt_date(deadline)}"])
    body = f"""<div class="wrap">
<div class="page-head">
{crumbs(root, [("positions/", "Funded positions"), ("", p["title"])])}
<div class="eyebrow-s">{e(p["level"])} · {e(p["field"])}</div>
<h1>{e(p["title"])}</h1>
<p class="lede">{e(p["summary"])}</p>
<div class="head-share">{share_box(path, p["title"], share_text, "position")}</div>
</div>
<div class="layout has-rail"><div>
<section class="glance" aria-label="At a glance">
<dl class="glance-grid">
  <div><dt>Where</dt><dd>{e(p["flag"])} {e(p["institution"])}<span class="sub">{e(p["country"])}</span></dd></div>
  <div><dt>Deadline</dt><dd>{fmt_date(deadline)}<span class="sub"><span data-closes="{p["deadline"]}">{closes_text(deadline)}</span></span></dd></div>
  <div><dt>Funding</dt><dd>{e(p["funding"])}</dd></div>
  <div><dt>Position</dt><dd>{e(p["level"])}<span class="sub">{e(p["field"])}</span></dd></div>
</dl>
<div class="glance-cta"><a class="btn btn-line" href="#apply">How to apply ↓</a></div>
</section>
<article class="prose">
{sections}
</article>
<p class="pos-apply"><a class="btn btn-primary" href="{e(p["link"])}" target="_blank" rel="noopener">Apply on the official posting {EXT}</a></p>
{more_html}
</div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div>
</div>"""
    where = f"positions.json: {p['id']}"
    desc = search_description(p.get("meta_description"),
                              f"{p['title']} at {p['institution']}, {p['country']}. {p['funding']}. Deadline {fmt_date(deadline)}.",
                              where)
    title = search_title(p.get("meta_title"), f"{p['title']}, {p['institution']}", where)
    LASTMOD[path] = p.get("posted")
    og_image, og_photo = share_photo("position", p["id"], p["institution"])
    write(path, page(path, title, desc, body, root=root, nav="positions/", og_image=og_image, og_photo=og_photo,
                     body_class="position-page", extra_head=f'<link rel="stylesheet" href="{asset(root, "landing.css")}">\n',
                     scripts=[asset(root, "positions.js")],
                     jsonld=[breadcrumb_ld([("", "Home"), ("positions/", "Funded positions"), (path, p["title"])])]))


NEWS_CATEGORIES = ["Award", "Breakthrough", "Funding", "Industry", "Policy"]


def load_news():
    """content/news.json: research awards, breakthroughs and funding news. Each story has its own page, written in
    our own words with links to our own pages; its official source is credited at the end."""
    path = CONTENT / "news.json"
    if not path.exists():
        return []
    items = json.loads(path.read_text(encoding="utf-8"))
    seen = set()
    for i, n in enumerate(items):
        where = f"content/news.json entry {i} ({n.get('id', '?')})"
        for key, limit in (("id", 80), ("title", 160), ("summary", 900), ("why", 300), ("source_title", 160)):
            v = n.get(key)
            if not isinstance(v, str) or not v.strip() or len(v) > limit or re.search(r"[<>\x00-\x1f]", v):
                fail(f"{where}: '{key}' must be plain text of at most {limit} characters")
        if not re.match(r"^[a-z0-9-]+$", n.get("id") or "") or n.get("id") in seen:
            fail(f"{where}: 'id' must be unique lowercase letters, digits and hyphens")
        seen.add(n.get("id"))
        if n.get("category") not in NEWS_CATEGORIES:
            fail(f"{where}: 'category' must be one of {NEWS_CATEGORIES}")
        if not URL_RE.match(n.get("source_url") or ""):
            fail(f"{where}: 'source_url' must be a plain https:// URL")
        body = n.get("body")
        if (not isinstance(body, list) or not 2 <= len(body) <= 10
                or any(not isinstance(x, str) or not x.strip() or len(x) > 1500 or re.search(r"[<>\x00-\x1f]", x) for x in body)):
            fail(f"{where}: 'body' must be 2 to 10 plain-text paragraphs of at most 1,500 characters")
        else:
            for x in body:
                for m in LINK_MD.finditer(x):
                    if not re.match(r"^\{\{root\}\}[a-z0-9-]+(/[a-z0-9-]+)*/$", m.group(2)):
                        fail(f"{where}: body link {m.group(2)!r} must be a page on this site, written as {{{{root}}}}path/")
        try:
            dt.date.fromisoformat(n.get("date") or "")
        except ValueError:
            fail(f"{where}: 'date' must be YYYY-MM-DD")
        try:
            if "updated" in n and not dt.date.fromisoformat(n["date"]) < dt.date.fromisoformat(n["updated"]) <= dt.date.today():
                fail(f"{where}: 'updated' must be after 'date' and not in the future")
        except (TypeError, ValueError):
            fail(f"{where}: 'updated' must be YYYY-MM-DD")
        if n.get("art") and n["art"] not in NEWS_ART:
            fail(f"{where}: 'art' must be one of {sorted(NEWS_ART)}")
        for im in n.get("images") or []:
            f = im.get("file") or ""
            if not re.match(r"^news-[a-z0-9-]+\.jpg$", f) or not (SRC / "assets" / f).exists():
                fail(f"{where}: image {f!r} must be an existing src/assets/news-*.jpg")
            if im.get("kind") not in ("portrait", "wide"):
                fail(f"{where}: image 'kind' must be portrait or wide")
            if "focus" in im and (not isinstance(im["focus"], int) or not 0 <= im["focus"] <= 100):
                fail(f"{where}: image 'focus' must be a whole number from 0 (top) to 100 (bottom)")
            for key in ("name", "credit", "license"):
                v = im.get(key)
                if not isinstance(v, str) or not v.strip() or len(v) > 200 or re.search(r"[<>\x00-\x1f]", v):
                    fail(f"{where}: image '{key}' must be plain text")
            if not IMAGE_LICENCE.match(im.get("license") or ""):
                fail(f"{where}: image licence {im.get('license')!r} is not one we may use (CC0, public domain, CC BY or CC BY-SA)")
            for key in ("source_url", "license_url"):
                if (key == "source_url" or im.get(key)) and not URL_RE.match(im.get(key) or ""):
                    fail(f"{where}: image '{key}' must be a plain https:// URL")
    # newest first; items from the same day keep the order they were written in
    return sorted(items, key=lambda n: n.get("date", ""), reverse=True)


def _svg(inner):
    return (f'<svg viewBox="0 0 160 100" width="160" height="100" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{inner}</svg>')


def _network():
    layers = [(40, [25, 50, 75]), (80, [18, 39, 61, 82]), (120, [35, 65])]
    lines = "".join(f'<path d="M{x1} {y1}L{x2} {y2}" opacity=".45"/>'
                    for (x1, ys1), (x2, ys2) in zip(layers, layers[1:]) for y1 in ys1 for y2 in ys2)
    nodes = "".join(f'<circle cx="{x}" cy="{y}" r="5" fill="currentColor"/>' for x, ys in layers for y in ys)
    return _svg(lines + nodes)


def _atom():
    orbits = "".join(f'<ellipse cx="80" cy="50" rx="42" ry="14" transform="rotate({a} 80 50)"/>' for a in (0, 60, 120))
    return _svg(orbits + '<circle cx="80" cy="50" r="6" fill="currentColor"/>')


# Our own drawings, for news items with no freely licensed photo. Plain line art in the
# site's accent colour, so they suit both themes and raise no rights questions.
NEWS_ART = {
    "ai": _network(),
    "breakthrough": _atom(),
    "scholarship": _svg('<path d="M80 22 130 40 80 58 30 40Z"/><path d="M50 49v15c0 9 60 9 60 0V49"/>'
                        '<path d="M124 42v22"/><circle cx="124" cy="68" r="4" fill="currentColor"/>'),
    "award": _svg('<path d="M64 14l12 26M96 14 84 40"/><circle cx="80" cy="62" r="22"/><circle cx="80" cy="62" r="13"/>'
                  '<path d="M80 54l2.5 5 5.5.8-4 3.9 1 5.5-5-2.6-5 2.6 1-5.5-4-3.9 5.5-.8z" fill="currentColor"/>'),
}
NEWS_ART_FOR = {"Award": "award", "Breakthrough": "breakthrough", "Funding": "scholarship", "Industry": "breakthrough",
                "Policy": "scholarship"}
IMAGE_LICENCE = re.compile(r"^(CC0|Public domain|CC BY(-SA)? \d\.\d( [A-Z]{2,3})?)$")  # never NC or ND


def news_art(n):
    return NEWS_ART.get(n.get("art") or "") or NEWS_ART[NEWS_ART_FOR.get(n.get("category"), "award")]


def news_media(n, root):
    """Photos with their credits, or our own drawing when there are none."""
    imgs = n.get("images") or []
    if not imgs:
        return f'<div class="news-art">{news_art(n)}</div>'
    html_parts = ""
    for im in (i for i in imgs if i["kind"] == "wide"):
        html_parts += (f'<figure class="news-wide"><img src="{asset(root, im["file"])}" alt="{e(im["name"])}" loading="lazy" decoding="async">'
                       f'<figcaption>{e(im["name"])}</figcaption></figure>')
    people = [i for i in imgs if i["kind"] == "portrait"]
    if people:
        html_parts += '<div class="news-people">' + "".join(
            f'<figure><img src="{asset(root, im["file"])}" alt="{e(im["name"])}" loading="lazy" decoding="async">'
            f'<figcaption>{e(im["name"])}</figcaption></figure>' for im in people) + "</div>"

    def credit(im):
        who = f'<a href="{e(im["source_url"])}" target="_blank" rel="noopener">{e(im["credit"])}</a>'
        lic = (f'<a href="{e(im["license_url"])}" target="_blank" rel="noopener">{e(im["license"])}</a>'
               if im.get("license_url") else e(im["license"]))
        return (f'{e(im["name"])} by {who} ({lic})' if im["kind"] == "portrait" else f'{who} ({lic})')
    credits = "; ".join(credit(im) for im in imgs)
    return (f'<div class="news-media">{html_parts}'
            f'<p class="news-credit">{"Images" if len(imgs) > 1 else "Image"} via Wikimedia Commons, resized for the web: {credits}.</p></div>')


def news_thumb(n, root):
    imgs = n.get("images") or []
    if imgs:
        im = imgs[0]
        # "focus" moves the crop of a tall photo up or down, so the face stays in the short thumbnail
        focus = f' style="object-position:center {im["focus"]}%"' if "focus" in im else ""
        return f'<span class="lp-news-thumb"><img src="{asset(root, im["file"])}" alt="" loading="lazy" decoding="async"{focus}></span>'
    return f'<span class="lp-news-thumb art">{news_art(n)}</span>'


def news_card(n, root, href, summary=True):
    d = dt.date.fromisoformat(n["date"])
    return (f'<a class="lp-news-card" href="{href}">{news_thumb(n, root)}<span class="lp-news-meta"><span class="pos-level">{e(n["category"])}</span>'
            f'<time datetime="{n["date"]}">{fmt_date(d)}</time></span><span class="lp-news-title">{e(n["title"])}</span>'
            + (f'<span class="news-card-sum">{e(n["summary"])}</span><span class="news-card-more">Read the full story →</span>' if summary else "")
            + "</a>")


def news_inline(text, root, live_positions):
    """A story paragraph: plain text with [label]({{root}}path/) links to our own pages. A link to a position that
    has since closed keeps its words and loses the link, because that position's page is no longer built."""
    def keep(m):
        pos = re.match(r"^\{\{root\}\}positions/([a-z0-9-]+)/$", m.group(2))
        return m.group(1) if pos and pos.group(1) not in live_positions else m.group(0)
    return inline(LINK_MD.sub(keep, text), root)


def build_news_page(n, items, live_positions):
    root = "../../"
    path = f"news/{n['id']}/"
    d = dt.date.fromisoformat(n["date"])
    changed = n.get("updated") or n["date"]
    updated = (f' · Updated <time datetime="{changed}">{fmt_date(dt.date.fromisoformat(changed))}</time>' if n.get("updated") else "")
    paras = [f"<p>{news_inline(x, root, live_positions)}</p>" for x in n["body"]]
    paras.insert(min(2, len(paras)), ad_bay("article"))
    i = items.index(n)  # the next three stories, wrapping round, so each story is linked from the three before it
    others = [items[(i + k) % len(items)] for k in range(1, min(4, len(items)))]
    more = (f'<section class="news-more"><h2>More research news</h2><div class="lp-news-grid">'
            + "".join(news_card(o, root, f'../{e(o["id"])}/', summary=False) for o in others)
            + '</div><p><a href="../">All research news →</a></p></section>') if others else ""
    body = f"""<div class="wrap">
<div class="page-head">
{crumbs(root, [("news/", "Research news"), ("", n["title"])])}
<div class="eyebrow-s">{e(n["category"])} · <time datetime="{n["date"]}">{fmt_date(d)}</time>{updated}</div>
<h1>{e(n["title"])}</h1>
<p class="lede">{e(n["summary"])}</p>
<div class="head-share">{share_box(path, n["title"], n["title"], "story")}</div>
</div>
<div class="layout has-rail"><div>
<div class="news-story-media">{news_media(n, root)}</div>
<article class="prose">
{"".join(paras)}
<div class="callout"><b>Why it matters:</b> {e(n["why"])}</div>
</article>
<p class="news-story-src">Source: <a href="{e(n["source_url"])}" target="_blank" rel="noopener">{e(n["source_title"])}</a></p>
{more}
</div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div>
</div>"""
    desc = search_description(n.get("meta_description"), n["summary"], f"news.json: {n['id']}")
    title = search_title(n.get("meta_title"), n["title"], f"news.json: {n['id']}")
    article_ld = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": n["title"], "description": desc,
                  "datePublished": n["date"], "dateModified": changed, "mainEntityOfPage": BASE + path,
                  "author": {"@type": "Organization", "name": SITE, "url": BASE},
                  "publisher": {"@type": "Organization", "name": SITE, "url": BASE,
                                "logo": {"@type": "ImageObject", "url": BASE + "assets/apple-touch-icon.png"}}}
    if n.get("images"):
        # Google Discover shows a story with a big picture only when one is at least 1200 px wide: the share card is
        article_ld["image"] = [BASE + "assets/" + f"share-{n['id']}.jpg"] + [BASE + "assets/" + im["file"] for im in n["images"]]
    LASTMOD[path] = changed
    # a shared link previews the story's own 1200 x 630 picture, made by tools/share_images.py
    share = f"share-{n['id']}.jpg"
    if n.get("images") and not (SRC / "assets" / share).exists():
        fail(f"news.json: {n['id']} has photos but no src/assets/{share}; run python tools/share_images.py {n['id']}")
    og_image = BASE + "assets/" + share if n.get("images") else None
    write(path, page(path, title, desc, body, root=root, nav="news/", body_class="news-story", og_image=og_image,
                     extra_head=f'<link rel="stylesheet" href="{asset(root, "landing.css")}">\n', og_type="article",
                     jsonld=[breadcrumb_ld([("", "Home"), ("news/", "Research news"), (path, n["title"])]), article_ld]))


def build_news(items, live_positions):
    root = "../"
    for n in items:
        build_news_page(n, items, live_positions)
    months = {}
    for n in items:
        d = dt.date.fromisoformat(n["date"])
        months.setdefault(f"{MONTHS[d.month - 1]} {d.year}", []).append(n)
    sections = "".join(f'<h2 class="news-month">{e(m)}</h2><div class="news-list">'
                       + "".join(news_card(n, root, e(n["id"]) + "/") for n in ns) + "</div>"
                       for m, ns in months.items())
    body = f"""<div class="wrap"><header class="page-head">{crumbs(root, [("", "Research news")])}
<p class="eyebrow-s">Research and innovation</p><h1>Research and innovation news</h1>
<p class="lede">The year's major research prizes, discoveries and new funding for students and researchers, and why each one matters if you are planning a degree or a PhD.</p></header>
<div class="news-page">{sections or '<p class="lede">No news yet.</p>'}</div>
<div class="news-page-end">{ad_bay("between", wide=True)}</div></div>"""
    LASTMOD["news/"] = DATES.get("news")
    write("news/", page("news/", "Research and innovation news",
                        "Major research prizes, scientific breakthroughs and new funding for students and researchers, explained in plain English.",
                        body, root=root, nav="news/", body_class="news-page-body",
                        extra_head=f'<link rel="stylesheet" href="{asset(root, "landing.css")}">\n',
                        jsonld=[breadcrumb_ld([("", "Home"), ("news/", "Research news")])]))


def build_home(routes, schools, updates, positions, research):
    """The landing page: what DegreeStep is, the next deadline, the paths in, and what changed."""
    root = ""
    countries_n = len({r["country"] for r in routes})
    upcoming = []
    for r in routes:
        nd, days, status = next_deadline(r)
        if nd is not None and status == "approaching":
            upcoming.append((days, r["name"], r, nd))
    upcoming.sort(key=lambda t: (t[0], t[1]))
    soon30 = sum(1 for t in upcoming if t[0] <= 30)

    # the boarding pass: the next deadline, recounted live by landing.js
    pass_html = ""
    if upcoming:
        days, _, r, nd = upcoming[0]
        approx = "≈ " if r.get("approx") else ""
        when = "Today" if days == 0 else ("Tomorrow" if days == 1 else f"In {days} days")
        frm = "Any country" if ELIGIBILITY["routes"].get(r["slug"], {}).get("all") else "Eligible countries"
        note = round_note(r)
        pass_html = f"""<div class="pass-wrap">
  <a class="pass" href="routes/{r['slug']}/">
    <span class="pass-top"><span>Boarding pass</span><span>Next deadline</span></span>
    <span class="pass-name">{e(r['name'])}</span>
    {f'<span class="pass-round">{e(note)}</span>' if note else ""}
    <span class="pass-grid">
      <span><small>From</small>{e(frm)}</span>
      <span><small>To</small>{e(r['flag'])} {e(r['country'])}</span>
      <span><small>Closes</small>{approx}{fmt_date(nd)}</span>
      <span><small>Boarding</small><b class="hot" data-due="{nd.isoformat()}">{when}</b></span>
    </span>
    <span class="pass-stub"><span class="pass-code" aria-hidden="true"></span><span class="pass-go">Open this route →</span></span>
  </a>
</div>"""

    why = [
        ('<path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>', "Straight to the official page",
         "Every route links to the university, government or foundation page where you apply."),
        ('<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2.5M9 2h6"/>', "Live deadline countdowns",
         "See what closes next, save the routes you like, and add their deadlines to your calendar with reminders."),
        ('<path d="M4 4h16v16H4z"/><path d="M8 9h8M8 13h8M8 17h5"/>', "Costs and eligibility in plain English",
         "What each award covers, what you still pay, who qualifies and which documents to prepare, on one page per route."),
    ]
    why_html = "".join(
        f'<article class="lp-card"><span class="lp-icon"><svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{icon}</svg></span>'
        f'<h3>{e(t)}</h3><p>{e(txt)}</p></article>' for icon, t, txt in why)

    tabs, panels = [], []
    for pid, label, heading, text, rule, query in PATHS:
        picked = [r for r in routes if rule(r)]
        if not picked:
            continue
        tab_state = 'aria-selected="false" tabindex="-1"' if tabs else 'aria-selected="true"'
        tabs.append(f'<button type="button" role="tab" id="tab-{pid}" aria-controls="path-{pid}" {tab_state}>{e(label)}</button>')
        rows = "".join(route_row(r, root) for r in by_urgency(picked)[:4])
        panels.append(f"""<section class="lp-panel" id="path-{pid}" role="tabpanel" aria-labelledby="tab-{pid}">
  <div class="lp-panel-text">
    <p class="eyebrow-s">{e(label)} · {len(picked)} routes</p>
    <h3>{e(heading)}</h3>
    <p>{e(text)}</p>
    <a class="btn btn-primary" href="scholarships/?{query}">See all {len(picked)} on the board →</a>
  </div>
  <div class="rows">{rows}</div>
</section>""")

    soon_rows = "".join(route_row(t[2], root) for t in upcoming[:5])
    steps = [("Find a route", "Filter the scholarship board by study level, field, region and type of funding."),
             ("Check you qualify", "Each route page sets out eligibility, costs, documents and a timeline for applying."),
             ("Apply on the official site", "Save the route, add its deadline to your calendar, and apply before it closes.")]
    steps_html = "".join(f'<li><span class="lp-step-n">0{i + 1}</span><h3>{e(t)}</h3><p>{e(x)}</p></li>'
                         for i, (t, x) in enumerate(steps))
    news = "".join(update_item(u, root) for u in updates[:5])
    news_cards = "".join(news_card(n, root, f'news/{e(n["id"])}/', summary=False) for n in research[:3])
    news_html = (f"""<section class="lp-section wrap">
  <h2 class="lp-h2">Research and innovation news</h2>
  <div class="lp-news-grid">{news_cards}</div>
  <p class="lp-more center"><a href="news/">All research news →</a></p>
</section>""" if research else "")
    live_pos = open_positions(positions)
    pos_rows = "".join(
        f'<a class="row" href="positions/{e(p["id"])}/"><div><div class="row-name">{e(p["title"])}</div>'
        f'<div class="row-meta">{e(p["flag"])} {e(p["institution"])} · {e(p["level"])} · {e(p["field"])}</div></div>'
        f'<div class="row-side"><span class="chip approaching" data-closes="{p["deadline"]}">'
        f'{closes_text(dt.date.fromisoformat(p["deadline"]))}</span></div></a>' for p in live_pos[:4])
    pos_html = (f"""<section class="lp-section wrap">
  <h2 class="lp-h2">Funded PhD and research positions</h2>
  <div class="rows lp-pos">{pos_rows}</div>
  <p class="lp-more center"><a href="positions/">All {len(live_pos)} open positions →</a><span class="lp-dot" aria-hidden="true">·</span><a href="positions/#post">Post a position</a></p>
</section>""" if live_pos else "")
    # 9 Nov 2026: all 54 programmes as pills made a long wall on phones ("listed programs also make the site bulky").
    # The best-known ones show; the rest fold into one "Show all" so every link stays on the page.
    programmes = sorted((r for r in routes if r["kind"] == "program"), key=lambda r: r["name"])
    shown = [r for r in programmes if r["slug"] in HOME_PROGRAMMES]
    folded = [r for r in programmes if r["slug"] not in HOME_PROGRAMMES]
    pill = lambda r: f'<li><a href="routes/{r["slug"]}/">{e(r["name"])}</a></li>'
    prog_html = (f'<ul class="lp-progs">{"".join(pill(r) for r in shown)}</ul>'
                 + (f'<details class="lp-progs-more"><summary>Show all {len(programmes)} programmes</summary>'
                    f'<ul class="lp-progs">{"".join(pill(r) for r in folded)}</ul></details>' if folded else ""))

    faq = [("Can students from any country use it?",
            "Yes. DegreeStep is for international students from anywhere. Most routes are open to every nationality; "
            "the ones limited to certain countries say so on their page."),
           ("Do you handle applications?",
            "No. You apply directly to the university or scholarship provider. DegreeStep is independent and not affiliated with any of them.")]
    faq_html = "".join(f'<details class="lp-faq"><summary>{e(q)}</summary><p>{e(a)}</p></details>' for q, a in faq)

    body = f"""<section class="lp-hero">
<img class="lp-hero-photo" src="{asset(root, "hero-graduation-1920.jpg")}" srcset="{asset(root, "hero-graduation-960.jpg")} 960w, {asset(root, "hero-graduation-1920.jpg")} 1920w" sizes="100vw" width="1920" height="1280" alt="" fetchpriority="high" decoding="async">
<div class="lp-hero-shade" aria-hidden="true"></div>
<div class="wrap lp-hero-top"><a class="lp-newsbtn" href="news/"><span class="lp-newsbtn-dot" aria-hidden="true"></span>News<span aria-hidden="true">→</span></a></div>
<div class="wrap lp-hero-grid">
  <div class="lp-hero-text">
    <p class="eyebrow-s">Funded study abroad · Europe · USA · Canada</p>
    <h1>The world’s scholarships, <em>one step away</em></h1>
    <p class="lede">{len(routes)} tuition-free universities and fully funded scholarships in {countries_n} countries, for international students from anywhere, with live deadline countdowns.</p>
    <form class="lp-search" action="scholarships/" method="get" role="search">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
      <input type="search" name="q" placeholder="Search a school or country" aria-label="Search scholarships and universities" autocomplete="off" maxlength="80" required>
      <button type="submit">Search</button>
    </form>
    <div class="lp-cta"><a class="btn btn-primary btn-lg" href="scholarships/">View scholarships →</a></div>
  </div>
  <div class="lp-hero-side">
    {pass_html}
    {app_rank()}
    <div class="lp-hero-get">{app_badge()}</div>
    <div class="lp-hero-phones">
    {app_phones(root)}
    </div>
  </div>
</div>
</section>

<div class="wrap"><section class="lp-stats" aria-label="DegreeStep in numbers">
  <div><b>{len(routes)}</b><span>Funded routes</span></div>
  <div><b>{countries_n}</b><span>Countries</span></div>
  <div><b>{DIRECTORY_SIZE:,}</b><span>Universities indexed</span></div>
  <div><b class="hot">{soon30}</b><span>Closing within 30 days</span></div>
</section>{sponsored_box("home", root)}</div>

<section class="lp-section wrap">
  <h2 class="lp-h2">Find funding you can trust</h2>
  <div class="lp-cards">{why_html}</div>
</section>

<section class="lp-paths"><div class="wrap">
  <h2 class="lp-h2">Choose your path</h2>
  <div class="lp-tabs" role="tablist" aria-label="Choose your path" hidden>{"".join(tabs)}</div>
  {"".join(panels)}
</div></section>

{ad_bay("between", wide=True)}

{passport_home()}

<section class="lp-section wrap lp-two">
  <div>
    <h2 class="lp-h2 left">Closing soon</h2>
    <div class="rows">{soon_rows}</div>
    <p class="lp-more"><a href="deadlines/">Full deadline calendar →</a></p>
  </div>
  <div>
    <h2 class="lp-h2 left">How it works</h2>
    <ol class="lp-steps">{steps_html}</ol>
  </div>
</section>

{pos_html}

{news_html}

<section class="lp-section wrap">
  <h2 class="lp-h2">What’s new</h2>
  <ul class="lp-news">{news}</ul>
  <p class="lp-more center"><a href="updates/">All updates →</a></p>
</section>

{partner_strip(root)}

<section class="lp-section wrap">
  <h2 class="lp-h2">Programmes on DegreeStep</h2>
  {prog_html}
</section>

<section class="lp-section wrap lp-faqs">
  <h2 class="lp-h2">Questions</h2>
  {faq_html}
</section>

<section class="lp-band"><div class="wrap">
  <h2>Ready to find your scholarship?</h2>
  <div class="lp-cta center"><a class="btn btn-primary btn-lg" href="scholarships/">View scholarships →</a><a class="btn btn-line btn-lg" href="deadlines/">See deadlines</a><a class="btn btn-line btn-lg" href="editorial-policy/">How we verify</a></div>
</div></section>"""

    jsonld = [{"@context": "https://schema.org", "@type": "WebSite", "name": SITE, "url": BASE,
               "description": CONFIG["tagline"]},
              {"@context": "https://schema.org", "@type": "Organization", "name": SITE, "url": BASE,
               "logo": BASE + "assets/apple-touch-icon.png", "email": CONFIG["contact_email"], "founder": author_ld()},
              {"@context": "https://schema.org", "@type": "FAQPage",
               "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]}]
    title = f"{SITE}: Tuition-Free & Fully Funded Study Abroad"
    desc = (f"{len(routes)} tuition-free universities and fully funded scholarships for international students in Europe, "
            f"the USA and Canada, with live deadline countdowns.")
    LASTMOD[""] = latest(*DATES.values())
    write("", page("", title, desc, body, root=root, nav="", body_class="landing", jsonld=jsonld,
                   extra_head=f'<link rel="stylesheet" href="{asset(root, "landing.css")}">\n',
                   scripts=[asset(root, "landing.js")]))


def build_updates(updates):
    root = "../"
    months = {}
    for u in updates:
        d = dt.date.fromisoformat(u["date"])
        months.setdefault(f"{MONTHS[d.month - 1]} {d.year}", []).append(u)
    sections = "".join(f'<h2>{e(m)}</h2><ul class="lp-news">{"".join(update_item(u, root) for u in items)}</ul>'
                       for m, items in months.items())
    body = f"""<div class="wrap"><header class="page-head">{crumbs(root, [("", "What's new")])}
<p class="eyebrow-s">Changelog</p><h1>What’s new on {e(SITE)}</h1>
<p class="lede">Every change to the routes and pages, newest first: new routes, corrected deadlines and amounts, and closed calls.</p></header>
<div class="layout"><div class="updates">{sections or '<p class="lede">No updates yet.</p>'}</div></div></div>"""
    LASTMOD["updates/"] = DATES.get("updates")
    write("updates/", page("updates/", f"What's new on {SITE}",
                           "A dated list of every change to DegreeStep: new funded routes, corrected deadlines and amounts, and closed scholarship calls.",
                           body, root=root, nav="updates/", body_class="updates-page",
                           extra_head=f'<link rel="stylesheet" href="{asset(root, "landing.css")}">\n',
                           jsonld=[breadcrumb_ld([("", "Home"), ("updates/", "What's new")])]))


def build_route_pages(routes, notes, country_pages):
    by_slug = {r["slug"]: r for r in routes}
    for r in routes:
        root = "../../"
        n = notes.get(r["slug"])
        if not n:
            if ARGS.draft:
                n = {}
            else:
                fail(f"content/routes/{r['slug']}.json is missing: every route needs its own write-up")
                continue
        nd, days, status = next_deadline(r)
        cslug = slugify(r["country"])
        has_country = cslug in country_pages
        crumb_items = [("routes/", "Routes")]
        if has_country:
            crumb_items.append((f"countries/{cslug}/", r["country"]))
        crumb_items.append(("", r["name"]))
        tuition_only = r["kind"] == "school" and not ({"Full Scholarship", "Merit", "Need-Based Aid"} & set(r["types"]))
        low = "Low Tuition" in r["types"] and "Tuition-Free" not in r["types"]
        if n.get("who_pays"):
            kind_text = n["who_pays"]
        elif "-erasmus-mundus" in r["slug"]:
            kind_text = "The European Union, through Erasmus Mundus. You apply to the master's itself, and its universities choose the scholars."
        elif r["kind"] == "program":
            fail(f"content/routes/{r['slug']}.json: a scholarship programme needs 'who_pays': who funds it, and who you apply to")
            continue
        elif tuition_only:
            kind_text = (f"{'Low-tuition' if low else 'Tuition-free'} study, not a scholarship: you apply for admission, "
                         "and living costs need separate funding.")
        else:
            kind_text = "The university's own funding: you apply to the university, and its scholarship or aid process decides the award."
        covers_title = ("Fee exemptions" if low else "What is free") if tuition_only else "What the funding covers"
        depends = r.get("depends")
        rounds = r.get("rounds") or []
        rounds_html = ""
        if len(rounds) > 1 or any(x.get("for") for x in rounds):
            lis = ""
            for x in rounds:
                when = dt.date(x["y"], x["m"], x["d"])
                lis += (f'<li><span class="rd-date">{fmt_date(when)}</span><span class="rd-for">{e(x.get("for") or "Deadline")}</span>'
                        f'{status_chip({"deadlines": [x]})}</li>')
            note = f'<p class="rounds-note">Which date applies depends on {e(depends)}.</p>' if depends else ""
            rounds_html = f'<section class="rounds" aria-label="Deadlines by round"><h2>Deadlines by round</h2>{note}<ul>{lis}</ul></section>'

        # scope is about nationality; a one-subject award says so with only_fields, and a single Erasmus Mundus master's always is one
        any_field = (not n.get("only_fields") and "-erasmus-mundus" not in r["slug"] or r["slug"] == "erasmus-mundus-joint-masters") \
            and (r["scope"] == "all" or len(r["fields"]) == len(FIELDS))
        scope_text = "Any discipline may apply" if any_field else "Only certain fields are eligible"
        fields_sub = "" if any_field else f'<span class="sub">Eligible: {e(", ".join(r["fields"]))}</span>'
        opens = opens_date(r)
        next_text = ("Positions open year-round" if status == "rolling"
                     else "Not yet announced" if status == "tbc"
                     else "No single date; see the line above" if status == "varies"
                     else f"{'≈ ' if r.get('approx') else ''}{fmt_date(nd)}"
                          + (f" (applications open {fmt_date(opens)})" if opens else ""))
        # one short line each, the way it reads in a WhatsApp chat; the link goes underneath
        share_when = ("Applications open year-round" if status == "rolling"
                      else "Next call not yet announced" if status == "tbc"
                      else f"Deadline: {r['deadline']}" if status == "varies"
                      else f"Next deadline: {'around ' if r.get('approx') else ''}{fmt_date(nd)}")
        share_text = NL.join([f"\U0001F393 {r['name']}", f"{r['country']} · {and_list(r['types'])} · {and_list(r['levels'])}", share_when])
        glance = f"""<section class="glance" aria-label="At a glance">
<dl class="glance-grid">
  <div><dt>Funding</dt><dd>{tags_html(r["types"])}</dd></div>
  <div><dt>Status</dt><dd>{status_chip(r)}{f'<span class="sub warn">Depends on {e(depends)}: see the deadlines by round</span>' if depends else ''}</dd></div>
  <div><dt>Deadline</dt><dd>{e(r["deadline"])}<span class="sub">Next: <span data-next>{e(next_text)}</span>{' · varies by course or country' if r.get('approx') else ''}</span></dd></div>
  <div><dt>Study levels</dt><dd>{e(" · ".join(r["levels"]))}</dd></div>
  <div><dt>Fields</dt><dd>{e(scope_text)}{fields_sub}</dd></div>
  <div><dt>Who pays</dt><dd>{e(kind_text)}</dd></div>
</dl>
<div class="glance-cta">{share_box(f"routes/{r['slug']}/", r["name"], share_text, "opportunity")}
<small>Deadline verified {e(fmt_date(dt.date.fromisoformat(r["last_verified"])) if r.get("last_verified") else "unknown")}.</small></div>
</section>"""

        def section(title, items, ordered=False):
            if not items:
                return ""
            tag = "ol" if ordered else "ul"
            return f"<h2>{e(title)}</h2><{tag}>" + "".join(f"<li>{inline(x, root)}</li>" for x in items) + f"</{tag}>"

        costs = n.get("costs") or []
        if not all(isinstance(c, list) and len(c) == 2 and all(isinstance(x, str) and x.strip() for x in c) for c in costs):
            fail(f"{r['slug']}: costs must be [what, who pays] pairs of text")
            costs = []
        costs_html = ('<h2>What you will still pay</h2><div class="table-wrap fit"><table><tr><th>Cost</th><th>Who pays</th></tr>'
                      + "".join(f"<tr><td>{inline(a, root)}</td><td>{inline(b, root)}</td></tr>" for a, b in costs)
                      + "</table></div>") if costs else ""
        docs = n.get("documents") or []
        if not all(isinstance(x, str) and x.strip() for x in docs):
            fail(f"{r['slug']}: documents must be a list of text")
            docs = []
        docs_html = ('<h2>Documents you will need</h2><ul class="checklist">'
                     + "".join(f"<li>{inline(x, root)}</li>" for x in docs) + "</ul>") if docs else ""
        problems = [x for x in map(section_problem, n.get("sections") or []) if x]
        if problems:
            fail(f"content/routes/{r['slug']}.json: a section {problems[0]}")
        own_html = "" if problems else "".join(write_section(s, root) for s in n.get("sections") or [])
        if "fit" in n and not (isinstance(n["fit"], list) and len(n["fit"]) == 2 and all(isinstance(x, str) and x.strip() for x in n["fit"])):
            fail(f"content/routes/{r['slug']}.json: 'fit' must be [the degree it takes, the English it asks for]")
        faq = n.get("faq") or []
        if not all(isinstance(x, dict) and isinstance(x.get("q"), str) and isinstance(x.get("a"), str) and x["q"].strip() and x["a"].strip() for x in faq):
            fail(f"{r['slug']}: faq entries need a question (q) and an answer (a)")
            faq = []
        faq_html = ('<h2>Common questions</h2><div class="faq">' + "".join(
            f'<details><summary>{e(x["q"])}</summary><p>{inline(x["a"], root)}</p></details>' for x in faq) + "</div>") if faq else ""

        plan_html = ""
        if nd:
            steps = [(12, "Research the route in depth: confirm eligibility, costs and every required document"),
                     (10, "Ask your referees (for a PhD, email potential supervisors with a short, specific pitch)"),
                     (8, "Write the first full draft of your motivation letter or statement of purpose"),
                     (6, "Order transcripts and certified translations · book any language test"),
                     (4, "Second draft: get feedback from someone who reads critically"),
                     (2, "Finalise every document and complete the online form"),
                     (1, "Submit, but never on the last day"),
                     (0, "Deadline")]
            items = ""
            for w, text in steps:
                d = nd - dt.timedelta(weeks=w)
                cls = " final" if w == 0 else (" due" if d <= TODAY else "")
                items += (f'<div class="plan-item{cls}"><span class="plan-date">{fmt_date(d)}{" · NOW" if cls == " due" else ""}</span>'
                          f'<span class="plan-dot"></span><span class="plan-text">{e(text)}</span></div>')
            plan_html = (f'<h2>A working timeline</h2><p>Counting back from the next deadline '
                         f'({"≈ " if r.get("approx") else ""}{fmt_date(nd)}). Steps marked NOW are already due if you start today.</p>'
                         f'<div class="plan-list" data-plan="{e(json.dumps(r["deadlines"]))}">{items}</div>')

        related = [by_slug[s] for s in n.get("related", []) if s in by_slug]
        if len(related) < 3:
            pool = [x for x in routes if x is not r and x not in related and
                    (x["country"] == r["country"] or set(x["levels"]) & set(r["levels"]) and set(x["types"]) & set(r["types"]))]
            related += pool[: 3 - len(related)]
        related_html = ('<h2>Related routes</h2><div class="rows">' + "".join(route_row(x, root) for x in related[:4]) + "</div>") if related else ""
        sources = n.get("sources") or []
        for s in sources:
            if not URL_RE.match(s.get("url", "")):
                fail(f"{r['slug']}: source URL must be https: {s!r}")
        sources_html = ('<h2>Sources</h2><ul>' + "".join(
            f'<li><a href="{e(s["url"])}" target="_blank" rel="noopener">{e(s["title"])}</a></li>' for s in sources) + "</ul>") if sources else ""
        reviewed = n.get("reviewed", r.get("last_verified", ""))
        article = f"""<div class="wrap">
<div class="page-head">
{crumbs(root, crumb_items)}
<div class="eyebrow-s">{e(r["flag"])} {e(r["country"])} · {"Funding programme" if r["kind"] == "program" else "University"}</div>
<h1>{e(r["name"])}</h1>
<p class="lede">{inline(n.get("summary") or r["funding"], root)}</p>
</div>
<div class="layout has-rail"><div>
{glance}
{rounds_html}
<article class="prose">
{section(covers_title, n.get("covers"))}
{costs_html}
{section("Who can apply", n.get("eligibility"))}
{nationality_html(r["slug"])}
{ad_bay("article")}
{docs_html}
{section("How to apply", n.get("how_to_apply"), ordered=True)}
{own_html}
{section("Before you apply: things to know", n.get("watch_out"))}
{faq_html}
{plan_html}
</article>
<div class="route-official"><a class="btn btn-primary route-official-btn" href="{e(r["link"])}" target="_blank" rel="noopener noreferrer">Official page on {e(domain(r["link"])).replace(".", ".<wbr>")} {EXT}</a>
<small>Cycles shift each year; confirm the dates there before you apply.</small></div>
<div class="prose">
{related_html}
{sources_html}
<p class="muted">Write-up reviewed {e(fmt_date(dt.date.fromisoformat(reviewed)) if reviewed else "unknown")}; deadline verified {e(fmt_date(dt.date.fromisoformat(r["last_verified"])) if r.get("last_verified") else "unknown")}. Spotted something out of date? <a href="{root}contact/">Tell us</a> and we will check it against the official source.</p>
</div>
</div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div>
</div>"""
        where = f"content/routes/{r['slug']}.json"
        desc = search_description(n.get("meta_description"),
                                  f"{r['name']} ({r['country']}): {r['funding']} Eligibility, how to apply and the deadline ({r['deadline']}).",
                                  where)
        # the update robot adds routes without a meta_title, so fall back to the longest wording that fits
        title = search_title(n.get("meta_title"), next((t for t in (f"{r['name']}: funding, eligibility and deadlines",
                                                                     f"{r['name']}: funding and deadlines")
                                                         if len(t) <= TITLE_MAX), r["name"]), where)
        ld = [breadcrumb_ld([("", "Home"), ("routes/", "Routes")] + ([(f"countries/{cslug}/", r["country"])] if has_country else [])
                            + [(f"routes/{r['slug']}/", r["name"])]),
              {"@context": "https://schema.org", "@type": "WebPage", "name": r["name"], "description": desc,
               "dateModified": reviewed or None, "url": BASE + f"routes/{r['slug']}/"}]
        if faq:
            ld.append({"@context": "https://schema.org", "@type": "FAQPage",
                       "mainEntity": [{"@type": "Question", "name": x["q"],
                                       "acceptedAnswer": {"@type": "Answer", "text": LINK_MD.sub(r"", x["a"])}} for x in faq]})
        shut = (r["closed_on"] + dt.timedelta(days=1)).isoformat() if r.get("closed_on") else None  # the day its wording changed
        LASTMOD[f"routes/{r['slug']}/"] = latest(reviewed, r.get("last_verified"), shut)
        og_image, og_photo = share_photo("route", r["slug"])
        write(f"routes/{r['slug']}/", page(f"routes/{r['slug']}/", title, desc,
                                            article, root=root, nav="routes/", jsonld=ld, og_type="article",
                                            og_image=og_image, og_photo=og_photo))


def build_routes_index(routes, country_pages):
    root = "../"
    groups = {}
    for r in routes:
        groups.setdefault(r["region"], {}).setdefault(r["country"], []).append(r)
    order = ["Europe", "USA", "Canada", "Asia", "Africa", "Oceania", "Global"]
    body = ""
    for region in order:
        if region not in groups:
            continue
        body += f'<h2 class="section-title sr">{e(region)}</h2>'
        for country in sorted(groups[region]):
            cs = slugify(country)
            label = f'<a href="{root}countries/{cs}/">{e(country)} →</a>' if cs in country_pages else e(country)
            body += f'<div class="group-title" id="{cs}">{label}</div><div class="rows">' + "".join(
                route_row(r, root) for r in sorted(groups[region][country], key=lambda x: x["name"])) + "</div>"
    html_body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "Routes")])}
<div class="eyebrow-s">{len(routes)} routes · {len({r["country"] for r in routes})} countries</div>
<h1>Every funded route, by country</h1>
<p class="lede">Universities that charge international students no tuition, and scholarships that pay tuition and living costs. Each route has its own page with eligibility, how to apply and a working timeline. Prefer to filter? Use the <a href="{root}" style="color:var(--brass)">live board</a>.</p>
</div><div class="layout">{body}{ad_bay("between", wide=True)}</div></div>"""
    LASTMOD["routes/"] = DATES.get("routes")
    write("routes/", page("routes/", "All tuition-free and fully funded routes by country",
                          f"All {len(routes)} tuition-free universities and fully funded scholarships on {SITE}, grouped by country, each with eligibility, deadlines and how to apply.",
                          html_body, root=root, nav="routes/",
                          jsonld=[breadcrumb_ld([("", "Home"), ("routes/", "Routes")])]))


def build_countries(routes, countries):
    for slug, c in countries:
        root = "../../"
        rs = [r for r in routes if slugify(r["country"]) == slug]
        if not rs:
            fail(f"country page {slug} has no routes")
        sections = ""
        for i, s in enumerate(c["sections"]):
            sections += f'<h2 id="{slugify(s["h"])}">{e(s["h"])}</h2>{s["html"].replace("{{root}}", root)}'
            if i == 1:
                sections += ad_bay("article")
        sources = "".join(f'<li><a href="{e(s["url"])}" target="_blank" rel="noopener">{e(s["title"])}</a></li>' for s in c.get("sources", []))
        # the numbers people come for, then the questions they ask; both plain text, checked here
        glance, faq = c.get("glance") or [], c.get("faq") or []
        for item in glance:
            if (not isinstance(item, list) or len(item) != 2 or not all(isinstance(x, str) and x.strip() for x in item)
                    or any(re.search(r"[<>]", x) for x in item)):
                fail(f"content/countries/{slug}.json: each 'glance' item must be [label, plain text]")
        for q in faq:
            if not all(isinstance(q.get(k), str) and q[k].strip() and not re.search(r"[<>]", q[k]) for k in ("q", "a")):
                fail(f"content/countries/{slug}.json: each 'faq' item needs plain-text 'q' and 'a'")
        glance_html = ('<div class="glance"><p class="eyebrow-s">At a glance · international students</p><dl class="glance-grid">'
                       + "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in glance) + "</dl></div>") if glance else ""
        faq_html = ('<h2 id="common-questions">Common questions</h2>'
                    + "".join(f"<h3>{e(q['q'])}</h3><p>{e(q['a'])}</p>" for q in faq)) if faq else ""
        faq_ld = ([{"@context": "https://schema.org", "@type": "FAQPage",
                    "mainEntity": [{"@type": "Question", "name": q["q"], "acceptedAnswer": {"@type": "Answer", "text": q["a"]}}
                                   for q in faq]}] if faq else [])
        body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("countries/", "Countries"), ("", c["name"])])}
<div class="eyebrow-s">{e(c.get("flag", ""))} {len(rs)} funded route{"s" if len(rs) != 1 else ""}</div>
<h1>{e(c["title"])}</h1><p class="lede">{e(c["lede"])}</p>
<div class="byline"><span>By <b>{author_link(root)}</b></span><span>Reviewed <b>{e(fmt_date(dt.date.fromisoformat(c["reviewed"])))}</b></span></div></div>
<div class="layout has-rail"><div>{glance_html}{sponsored_box("country", root, slug)}
<h2 class="group-title">Funded routes in {e(c["name"])}</h2><div class="rows">{"".join(route_row(r, root) for r in rs)}</div>
<article class="prose" style="margin-top:12px">{sections}{faq_html}
{"<h2>Sources</h2><ul>" + sources + "</ul>" if sources else ""}</article>
</div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div></div>"""
        LASTMOD[f"countries/{slug}/"] = c.get("reviewed")
        where = f"content/countries/{slug}.json"
        og_image, og_photo = share_photo("country", slug)
        write(f"countries/{slug}/", page(f"countries/{slug}/", search_title(c.get("meta_title"), c["title"], where),
                                          search_description(c["description"], "", where), body, root=root, nav="countries/",
                                          jsonld=[breadcrumb_ld([("", "Home"), ("countries/", "Countries"), (f"countries/{slug}/", c["name"])]),
                                                  {"@context": "https://schema.org", "@type": "Article", "headline": c["title"],
                                                   "description": c["description"], "dateModified": c["reviewed"],
                                                   "author": author_ld(), "publisher": {"@type": "Organization", "name": SITE, "url": BASE},
                                                   "mainEntityOfPage": BASE + f"countries/{slug}/"}] + faq_ld,
                                          og_type="article", og_image=og_image, og_photo=og_photo))
    root = "../"
    tiles = "".join(
        f'<a class="tile" href="{slug}/"><span class="tile-kicker">{e(c.get("flag", ""))} {len([r for r in routes if slugify(r["country"]) == slug])} routes</span>'
        f'<h2>{e(c["name"])}</h2><p>{e(c["card"])}</p><span class="more">Country guide →</span></a>' for slug, c in countries)
    others = sorted({r["country"] for r in routes} - {c["name"] for _, c in countries})
    other_html = ", ".join(f'<a href="{root}routes/#{slugify(o)}">{e(o)}</a>' for o in others)
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "Countries")])}
<div class="eyebrow-s">Country guides</div><h1>Where tuition is free, and where scholarships pay</h1>
<p class="lede">How tuition, living costs and funding work for international students in each country with several funded routes.</p></div>
<div class="tiles three">{tiles}</div>
<p class="muted" style="margin:28px 0 48px;line-height:1.7">Also on the board, with one route each: {other_html}.</p></div>"""
    LASTMOD["countries/"] = DATES.get("countries")
    write("countries/", page("countries/", "Country guides: free tuition and full scholarships",
                             "Country-by-country guides to tuition-free study and fully funded scholarships for international students in Europe, the USA and Canada.",
                             body, root=root, nav="countries/", jsonld=[breadcrumb_ld([("", "Home"), ("countries/", "Countries")])]))


def build_subjects(subjects, routes, positions, notes):
    """One page per study field: written guidance, the routes that suit the field best and why, its open PhD and
    postdoc posts, then every other route that funds it. The board's field filter links here and back."""
    by_slug = {r["slug"]: r for r in routes}
    live = open_positions(positions)
    seen = set()
    for s in subjects:
        where = f"content/subjects/{s['slug']}.html"
        field = s.get("field")
        if field not in FIELDS:
            fail(f"{where}: 'field' must be one of {FIELDS}")
            continue
        if field in seen:
            fail(f"{where}: another subject page already covers {field}")
        seen.add(field)
        for k in ("noun", "lede", "updated", "fits"):
            if not isinstance(s.get(k), str) or not s[k].strip():
                fail(f"{where}: front matter needs '{k}'")
        picks = []
        for p in s.get("picks") or []:
            r = by_slug.get(p.get("slug"))
            if not r:
                continue  # the update robot can retire a route; the page simply shows one fewer pick
            if field not in r["fields"]:
                fail(f"{where}: pick {r['slug']} does not list {field} among its fields, so the board filter would hide it")
            elif not isinstance(p.get("why"), str) or not p["why"].strip() or re.search(r"[<>]", p["why"]):
                fail(f"{where}: pick {r['slug']} needs a plain-text 'why'")
            else:
                picks.append((r, p["why"]))
        faq = s.get("faq") or []
        for q in faq:
            if not all(isinstance(q.get(k), str) and q[k].strip() and not re.search(r"[<>]", q[k]) for k in ("q", "a")):
                fail(f"{where}: each 'faq' item needs plain-text 'q' and 'a'")
        s["picked"], s["posts"] = picks, [p for p in live if p["field"] == field]
        s["others"] = sorted((r for r in routes if field in r["fields"] and r["slug"] not in {x["slug"] for x, _ in picks}),
                             key=lambda r: r["name"].lower())
    if ERRORS:
        return
    for s in subjects:
        root = "../../"
        field, noun = s["field"], s["noun"]
        where = f"content/subjects/{s['slug']}.html"
        board = f'{root}scholarships/?field={quote(field)}'
        picks_html = "".join(f'<div class="pick">{route_row(r, root)}<p class="pick-why">{e(why)}</p></div>' for r, why in s["picked"])
        posts_html = ""
        if s["posts"]:
            rows = "".join(
                f'<a class="row" href="{root}positions/{e(p["id"])}/"><div><div class="row-name">{e(p["title"])}</div>'
                f'<div class="row-meta">{e(p["flag"])} {e(p["institution"])} · {e(p["level"])} · {e(p["funding"])}</div></div>'
                f'<div class="row-side"><span class="chip approaching" data-closes="{p["deadline"]}">{closes_text(dt.date.fromisoformat(p["deadline"]))}</span>'
                f'<span class="row-arrow">Details →</span></div></a>' for p in s["posts"])
            posts_html = f'<h2 class="group-title">Funded PhD and postdoc positions</h2><div class="rows">{rows}</div>'
        # a write-up's 'fit' is [the degree it takes, the English it asks for]; the soonest deadline comes first
        fits = sorted(((r, notes[r["slug"]]["fit"]) for r in routes if field in r["fields"] and (notes.get(r["slug"]) or {}).get("fit")),
                      key=lambda x: (next_deadline(x[0])[0] or dt.date.max, x[0]["name"].lower()))
        fits_html = ""
        if fits:
            rows = "".join(f'<tr><td><a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a></td><td>{e(degree)}</td><td>{e(english)}</td>'
                           f'<td>{status_chip(r)}</td></tr>' for r, (degree, english) in fits)
            fits_html = (f'<h2 class="group-title" id="requirements">{e(s["fits"])}</h2><div class="table-wrap"><table class="data fits">'
                         f'<tr><th>Programme</th><th>Your degree</th><th>English</th><th>Deadline</th></tr>{rows}</table></div>')
        others_html = ""
        if s["others"]:
            names = ", ".join(f'<a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a>' for r in s["others"])
            others_html = (f'<h2>Also open to {e(noun)}</h2><p>{len(s["others"])} more routes fund {e(noun)} among other subjects: {names}.</p>'
                           f'<p><a href="{board}">See them all on the scholarship board →</a></p>')
        faq = s.get("faq") or []
        faq_html = ('<h2 id="common-questions">Common questions</h2>'
                    + "".join(f"<h3>{e(q['q'])}</h3><p>{e(q['a'])}</p>" for q in faq)) if faq else ""
        faq_ld = ([{"@context": "https://schema.org", "@type": "FAQPage",
                    "mainEntity": [{"@type": "Question", "name": q["q"], "acceptedAnswer": {"@type": "Answer", "text": q["a"]}}
                                   for q in faq]}] if faq else [])
        path = f"subjects/{s['slug']}/"
        body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("subjects/", "Subjects"), ("", field)])}
<div class="eyebrow-s">{len(s["picked"]) + len(s["others"])} funded routes · {len(s["posts"])} open position{"s" if len(s["posts"]) != 1 else ""}</div>
<h1>{e(s["title"])}</h1><p class="lede">{e(s["lede"])}</p>
<div class="byline"><span>By <b>{author_link(root)}</b></span><span>Updated <b>{e(fmt_date(dt.date.fromisoformat(s["updated"])))}</b></span></div></div>
<div class="layout has-rail"><div>
<article class="prose">{s["body"].replace("{{root}}", root)}</article>
<h2 class="group-title">The best fits for {e(noun)}</h2><div class="rows picks">{picks_html}</div>
{fits_html}
{posts_html}
{ad_bay("article")}
<article class="prose" style="margin-top:12px">{others_html}{faq_html}</article>
</div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div></div>"""
        LASTMOD[path] = s["updated"]
        write(path, page(path, search_title(s.get("meta_title"), s["title"], where),
                         search_description(s.get("meta_description") or s["description"], "", where), body, root=root,
                         nav="subjects/", og_type="article",
                         jsonld=[breadcrumb_ld([("", "Home"), ("subjects/", "Subjects"), (path, field)]),
                                 {"@context": "https://schema.org", "@type": "Article", "headline": s["title"],
                                  "description": s["description"], "dateModified": s["updated"], "author": author_ld(),
                                  "publisher": {"@type": "Organization", "name": SITE, "url": BASE}, "mainEntityOfPage": BASE + path}] + faq_ld))
    root = "../"
    tiles = "".join(
        f'<a class="tile" href="{s["slug"]}/"><span class="tile-kicker">{len(s["picked"]) + len(s["others"])} routes · '
        f'{len(s["posts"])} position{"s" if len(s["posts"]) != 1 else ""}</span><h2>{e(s["field"])}</h2><p>{e(s["lede"])}</p>'
        f'<span class="more">Read the guide →</span></a>' for s in sorted(subjects, key=lambda s: FIELDS.index(s["field"])))
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "Subjects")])}
<div class="eyebrow-s">Funding by subject</div><h1>Fully funded study, subject by subject</h1>
<p class="lede">Which tuition-free universities, scholarships and paid PhD posts suit your field, and what to know before you apply.</p></div>
<div class="tiles three">{tiles}</div><div style="height:48px"></div></div>"""
    LASTMOD["subjects/"] = latest(*(s["updated"] for s in subjects))
    write("subjects/", page("subjects/", "Fully funded study by subject",
                            "Fully funded routes for each field: engineering, computer science, the sciences, medicine, business, social sciences, the humanities and agriculture.",
                            body, root=root, nav="subjects/", jsonld=[breadcrumb_ld([("", "Home"), ("subjects/", "Subjects")])]))


APP_FEED_VERSION = 1


class AppBlocks(HTMLParser):
    """A guide or subject page's HTML as the blocks the iPhone app draws itself: headings (h, h3), paragraphs (p),
    list items (li, or ol with its number), quotes (q), tables and ad slots, with a callout's tone in "c". Inline
    bold, italics and links become Markdown, so the app reads every word without opening the website."""
    KINDS = {"h2": "h", "h3": "h3", "p": "p", "li": "li"}
    INLINE = {"strong": "**", "b": "**", "em": "*", "i": "*"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.buf, self.kind = [], [], None
        self.lists, self.divs, self.hrefs = [], [], []
        self.quote, self.table, self.row, self.cell, self.head_row = False, None, None, None, False

    def callout(self):
        tone = next((d for d in reversed(self.divs) if d), None)
        return tone

    def out(self):
        return self.cell if self.cell is not None else self.buf

    def flush(self):
        x = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        if x and self.kind:
            kind = "q" if self.quote else self.kind
            b = {"t": kind, "x": x}
            if kind == "li" and self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                b = {"t": "ol", "n": self.lists[-1][1], "x": x}
            if self.callout():
                b["c"] = self.callout()
            self.blocks.append(b)
        self.buf, self.kind = [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.KINDS and self.cell is None:
            self.flush()
            self.kind = self.KINDS[tag]
        elif tag in ("ul", "ol"):
            self.flush()
            self.lists.append([tag, 0])
        elif tag == "div":
            cls = a.get("class") or ""
            self.flush()
            self.divs.append(("warn" if "warn" in cls else "good" if "good" in cls else "note") if "callout" in cls else None)
        elif tag == "blockquote":
            self.flush()
            self.quote = True
        elif tag == "table":
            self.flush()
            self.table = {"t": "table", "head": [], "rows": []}
        elif tag == "tr" and self.table is not None:
            self.row, self.head_row = [], True
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
            self.head_row = self.head_row and tag == "th"
        elif tag in self.INLINE:
            self.out().append(self.INLINE[tag])
        elif tag == "a":
            href = (a.get("href") or "").replace("{{root}}", BASE)
            href = BASE + href[1:] if href.startswith("/") else href
            self.hrefs.append(href if href.startswith(("http://", "https://", "mailto:")) else "")
            if self.hrefs[-1]:
                self.out().append("[")
        elif tag == "br":
            self.out().append(" ")

    def handle_endtag(self, tag):
        if tag in self.KINDS and self.cell is None:
            self.flush()
        elif tag in ("ul", "ol") and self.lists:
            self.flush()
            self.lists.pop()
        elif tag == "div" and self.divs:
            self.flush()
            self.divs.pop()
        elif tag == "blockquote":
            self.flush()
            self.quote = False
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                (self.table["head"] if self.head_row and not self.table["head"] else self.table["rows"]).append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.table["head"] = self.table["head"][0] if self.table["head"] else []
            self.blocks.append(self.table)
            self.table = None
        elif tag in self.INLINE:
            self.out().append(self.INLINE[tag])
        elif tag == "a" and self.hrefs:
            href = self.hrefs.pop()
            if href:
                self.out().append(f"]({href})")

    def handle_data(self, data):
        if self.cell is None and self.table is not None:
            return
        if self.cell is None and not self.kind and data.strip():
            self.kind = "p"
        self.out().append(re.sub(r"([\\*_\[\]`])", r"\\\1", data))

    def handle_comment(self, data):
        if data.strip() == "ad":
            self.flush()
            self.blocks.append({"t": "ad"})


def app_blocks(body):
    parser = AppBlocks()
    parser.feed(body)
    parser.close()
    parser.flush()
    return parser.blocks


def load_route_photos(slugs):
    """data/route_photos.json: one photograph per route for the app, of the university itself or, for a national
    programme, of its host country or city, never one university standing in for others. Each is free-licensed on
    Wikimedia Commons and credited where it is shown."""
    path = DATA / "route_photos.json"
    if not path.exists():
        return {}
    photos = json.loads(path.read_text(encoding="utf-8"))
    for slug, ph in photos.items():
        where = f"route_photos.json: {slug}"
        if slug not in slugs:  # a photo can wait in the file for a route that is still being folded in
            continue
        f = ph.get("file") or ""
        if f != f"route-{slug}.jpg" or not (SRC / "assets" / f).exists():
            fail(f"{where}: file must be an existing src/assets/route-{slug}.jpg")
        if not IMAGE_LICENCE.match(ph.get("license") or ""):
            fail(f"{where}: licence {ph.get('license')!r} is not one we may use (CC0, public domain, CC BY or CC BY-SA)")
        if not isinstance(ph.get("credit"), str) or not ph["credit"].strip() or re.search(r"[<>\x00-\x1f]", ph["credit"]):
            fail(f"{where}: credit must be plain text")
        if not URL_RE.match(ph.get("source_url") or ""):
            fail(f"{where}: source_url must be a plain https:// URL")
    return photos


def write_app_feed(routes, notes, positions, news, subjects, guides, photos=None):
    """app/feed-v2.json: everything the DegreeStep iPhone app shows, so its content updates with every deploy and never
    needs a new App Store version. The app keeps the last copy for offline use and works out each route's next
    deadline itself, so a feed a few days old still counts down correctly. Every guide, story, subject page and
    listing travels in full, so the app shows them itself instead of opening the website.

    app/feed.json is the same feed for app 1.0 (build 18), cut to the routes in data/app_feed_v1.json. That build
    draws every Explore row at once, and on iOS 27.2 SwiftUI crashed (8 Nov 2026) once the list grew past the 88
    routes it had before 7 Nov. App 1.0.1 and later read feed-v2.json, whose Explore makes rows as they scroll in."""
    order = {name: i for i, name in enumerate(ELIGIBILITY["countries"])}
    slugs = {r["slug"] for r in routes}
    live = open_positions(positions)
    live_ids = {p["id"] for p in live}

    def open_rule(slug):
        kind, names, rule = who_can_apply(slug)
        idx = sorted(order[n] for n in names)
        return {"x": idx} if kind == "all" else {"o": idx} if kind == "only" else {"c": rule.get("check", "")}

    def md(text):
        """Route notes and stories already use [label]({{root}}path/) links; the app needs them absolute, and a link to
        a closed listing keeps its words but loses the link, as on the website."""
        def keep(m):
            pos = re.match(r"^\{\{root\}\}positions/([a-z0-9-]+)/$", m.group(2))
            return m.group(1) if pos and pos.group(1) not in live_ids else m.group(0)
        return LINK_MD.sub(keep, text).replace("{{root}}", BASE)

    def note(slug, key):
        return [md(x) for x in (notes.get(slug) or {}).get(key) or []]

    photos = photos or {}

    def photo(slug):
        ph = photos.get(slug)
        return {"image": BASE + "assets/" + ph["file"], "credit": f'{ph["credit"]}, {ph["license"]}',
                "image_source": ph["source_url"]} if ph else {}

    feed = {
        "version": APP_FEED_VERSION,
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "site": BASE,
        "countries": ELIGIBILITY["countries"],
        "routes": [{
            "slug": r["slug"], "name": r["name"], "flag": r["flag"], "country": r["country"], "region": r["region"],
            "kind": r["kind"], "levels": r["levels"], "types": r["types"], "fields": r["fields"],
            "funding": r["funding"], "summary": (notes.get(r["slug"]) or {}).get("summary", ""),
            # deadlines are confirmed dates still ahead, each with its year. The 1.0 app knows only rolling and tbc:
            # a route with neither and no dates shows its deadline text, which is how "varies" reads there
            "deadline": r["deadline"], "deadlines": r.get("deadlines", []), "approx": bool(r.get("approx")),
            "rolling": bool(r.get("rolling")), "tbc": bool(r.get("tbc")), "varies": bool(r.get("varies")),
            "rounds": r.get("rounds") or [], **({"depends": r["depends"]} if r.get("depends") else {}),
            **({"opens": r["opens"]} if r.get("opens") else {}),
            "url": BASE + f"routes/{r['slug']}/", "official": r["link"], "open": open_rule(r["slug"]),
            "covers": note(r["slug"], "covers"), "eligibility": note(r["slug"], "eligibility"),
            "how_to_apply": note(r["slug"], "how_to_apply"), "watch_out": note(r["slug"], "watch_out"),
            "sources": [{"title": s["title"], "url": s["url"]} for s in (notes.get(r["slug"]) or {}).get("sources") or []],
            "related": [x for x in (notes.get(r["slug"]) or {}).get("related") or [] if x in slugs],
            **photo(r["slug"]),
        } for r in routes],
        "positions": [{
            "id": p["id"], "title": p["title"], "institution": p["institution"], "country": p["country"], "flag": p["flag"],
            "level": p["level"], "field": p["field"], "funding": p["funding"], "summary": p["summary"],
            "deadline": p["deadline"], "url": BASE + f"positions/{p['id']}/",
            "official": p["link"], "source": p.get("source", ""), "posted": p.get("posted", ""),
            "details": {k: list(v) for k, v in (p.get("details") or {}).items()},
        } for p in live],
        "news": [{
            "id": n["id"], "title": n["title"], "summary": n["summary"], "date": n["date"], "category": n.get("category", ""),
            "url": BASE + f"news/{n['id']}/",
            "image": (BASE + "assets/" + n["images"][0]["file"]) if n.get("images") else None,
            "credit": (f'{n["images"][0]["credit"]}, {n["images"][0]["license"]}') if n.get("images") else None,
            "body": [md(x) for x in n.get("body") or []], "why": n.get("why", ""),
            "source_title": n.get("source_title", ""), "source_url": n.get("source_url", ""),
        } for n in sorted(news, key=lambda n: n["date"], reverse=True)[:30]],
        "subjects": [{"slug": s["slug"], "field": s["field"], "title": s["title"], "lede": s["lede"],
                      "url": BASE + f"subjects/{s['slug']}/", "updated": s.get("updated", ""),
                      "blocks": app_blocks(s["body"]),
                      "picks": [{"slug": p["slug"], "why": p["why"]} for p in s.get("picks") or [] if p["slug"] in slugs],
                      "faq": [{"q": q["q"], "a": md(q["a"])} for q in s.get("faq") or []],
                      } for s in sorted(subjects, key=lambda s: FIELDS.index(s["field"]))],
        # professors post positions by email, from the app as from the positions page
        "contact": {"email": CONFIG["contact_email"], "position_subject": POST_SUBJECT, "position_body": POST_BODY},
        "guides": [{"slug": g["slug"], "title": g["title"], "description": g["description"],
                    "url": BASE + f"guides/{g['slug']}/", "kicker": g.get("kicker", "Guide"), "updated": g.get("updated", ""),
                    "minutes": max(1, round(words(g["body"]) / 220)), "blocks": app_blocks(g["body"])} for g in guides],
    }
    (OUT / "app").mkdir(exist_ok=True)
    (OUT / "app" / "feed-v2.json").write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    v1_slugs = set(json.loads((DATA / "app_feed_v1.json").read_text(encoding="utf-8"))["slugs"])
    v1_routes = [{**r, "related": [x for x in r["related"] if x in v1_slugs]} for r in feed["routes"] if r["slug"] in v1_slugs]
    (OUT / "app" / "feed.json").write_text(json.dumps({**feed, "routes": v1_routes}, ensure_ascii=False, separators=(",", ":")),
                                           encoding="utf-8")


CONTINENTS = {"Europe": "Europe", "USA": "North America", "Canada": "North America", "Asia": "Asia", "Africa": "Africa",
              "Oceania": "Oceania"}


def url_host(url):
    h = urlsplit(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def load_world_universities():
    """data/world_universities.json: about 10,000 universities worldwide with their official websites, from Hipo's
    university-domains-list (MIT licence, data/world_universities.LICENSE.txt), minus the schools we curate."""
    path = DATA / "world_universities.json"
    if not path.exists():
        return []
    items = json.loads(path.read_text(encoding="utf-8"))
    for i, u in enumerate(items):
        where = f"world_universities.json entry {i} ({u.get('name', '?')})"
        for key in ("name", "code", "country", "continent", "url"):
            if not isinstance(u.get(key), str) or not u[key].strip() or re.search(r"[<>\x00-\x1f]", u[key]):
                fail(f"{where}: bad '{key}'")
        if not re.match(r"^[A-Z]{2}$", u.get("code") or "") or not re.match(r"^https?://\S+$", u.get("url") or ""):
            fail(f"{where}: bad country code or url")
    return items


def load_us_programs():
    """data/us_programs.json: the degree levels and subjects each US university in the directory awards, keyed by its
    website host, from the U.S. Department of Education's IPEDS (public domain). Made by tools outside the build from
    the IPEDS directory and completions files; only US schools have this."""
    path = DATA / "us_programs.json"
    if not path.exists():
        return {"levels": {}, "fields": [], "schools": {}}
    doc = json.loads(path.read_text(encoding="utf-8"))
    n = len(doc.get("fields") or [])
    if set(doc.get("levels") or {}) != {"b", "m", "d"} or not n:
        fail("us_programs.json: levels must be b, m, d and fields must be listed")
    for h, offers in (doc.get("schools") or {}).items():
        if not re.match(r"^[a-z0-9.-]+$", h) or not offers or any(
                lvl not in ("b", "m", "d") or not fs or any(not isinstance(f, int) or not 0 <= f < n for f in fs)
                for lvl, fs in offers.items()):
            fail(f"us_programs.json: bad entry for {h}")
    return doc


def flag_emoji(code):
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code.upper())


def make_directory(schools, routes, world=(), programs=None):
    """The schools directory shared by the site and the app: the schools we curate plus the world list. Each has its
    official website, its route page when it has one (by name for the schools we curate, by website for the rest),
    a slug for its page on degreestep.com and, for US universities, the degree levels and subjects it awards."""
    by_name = {r["name"]: r["slug"] for r in routes}
    by_host = {url_host(r["link"]): r["slug"] for r in routes if r["kind"] == "school"}

    def route_for(url):
        h = url_host(url)
        return next((slug for rh, slug in by_host.items() if rh == h or rh.endswith("." + h)), None)

    out = [{"name": s["name"], "country": s["country"], "flag": s.get("flag", ""), "city": s.get("city", ""),
            "continent": CONTINENTS.get(s["region"], s["region"]), "url": s["link"],
            "route": by_name.get(s.get("atlasName") or "") or route_for(s["link"])} for s in schools]
    out += [{"name": u["name"], "country": u["country"], "flag": flag_emoji(u["code"]), "city": u.get("region", ""),
             "continent": u["continent"], "url": u["url"], "route": route_for(u["url"])} for u in world]
    out.sort(key=lambda s: (s["country"], s["name"]))
    programs = programs or {"levels": {}, "fields": [], "schools": {}}
    taken = set()
    for s in out:
        offers = s["country"] == "United States" and programs["schools"].get(url_host(s["url"]))
        if offers:  # US universities: the levels and subjects they award degrees in
            s["offers"] = offers
        slug = slugify(s["name"]) or "university"
        if slug in taken:
            slug = f"{slug}-{slugify(s['country'])}"
        base, n = slug, 2
        while slug in taken:
            slug, n = f"{base}-{n}", n + 1
        taken.add(slug)
        s["slug"] = slug
    return out


def load_us_profiles():
    """data/us_profiles.json: one US university's own facts (type, setting, size, research classification, degrees
    awarded, its admissions, aid, application and net price pages), keyed by website host, made by tools/us_profiles.py
    from IPEDS (U.S. Department of Education, public domain)."""
    path = DATA / "us_profiles.json"
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for h, p in (doc.get("profiles") or {}).items():
        where = f"us_profiles.json {h}"
        if not re.match(r"^[a-z0-9.-]+$", h) or not isinstance(p, dict):
            fail(f"{where}: bad entry")
            continue
        for key in ("city", "state", "control", "setting", "size", "kind"):
            v = p.get(key)
            if v is not None and (not isinstance(v, str) or len(v) > 120 or re.search(r"[<>\x00-\x1f]", v)):
                fail(f"{where}: bad '{key}'")
        for v in (p.get("links") or {}).values():
            if not URL_RE.match(v or ""):
                fail(f"{where}: links must be plain https:// URLs, got {v!r}")
        out[h] = p
    return out


def write_us_profiles(directory, profiles):
    """app/us-profiles.json, by school slug: fetched only by US university pages, so the directory stays light."""
    by_slug = {s["slug"]: profiles[url_host(s["url"])] for s in directory
               if s["country"] == "United States" and url_host(s["url"]) in profiles}
    doc = {"source": "U.S. Department of Education, IPEDS: institutional directory 2024-25 and completions 2022-23",
           "profiles": by_slug}
    (OUT / "app").mkdir(exist_ok=True)
    (OUT / "app" / "us-profiles.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(by_slug)


def load_world_profiles():
    """data/world_profiles.json: founding year, student numbers with their year, town and kind of institution for
    universities outside the US, keyed by website host, made by tools/world_profiles.py from Wikidata (CC0)."""
    path = DATA / "world_profiles.json"
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for h, p in (doc.get("profiles") or {}).items():
        where = f"world_profiles.json {h}"
        ok = (re.match(r"^[a-z0-9.-]+$", h) and isinstance(p, dict) and re.match(r"^Q[0-9]{1,12}$", p.get("qid") or "")
              and all(isinstance(p.get(k, 0), int) for k in ("founded", "students", "students_year"))
              and all(p.get(k) is None or (isinstance(p[k], str) and len(p[k]) <= 80 and not re.search(r"[<>\x00-\x1f]", p[k]))
                      for k in ("city", "type")))
        if not ok:
            fail(f"{where}: bad entry")
            continue
        out[h] = p
    return out


def write_world_profiles(directory, profiles):
    """app/world-profiles.json, by school slug: fetched only by pages of universities outside the US."""
    by_slug = {s["slug"]: profiles[url_host(s["url"])] for s in directory
               if s["country"] != "United States" and url_host(s["url"]) in profiles}
    doc = {"source": "Wikidata (CC0)", "profiles": by_slug}
    (OUT / "app").mkdir(exist_ok=True)
    (OUT / "app" / "world-profiles.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(by_slug)


def write_app_schools(directory, programs=None):
    """app/schools.json: the schools directory for the app and for the site's directory and school pages, kept apart
    from feed.json because it is large and only needed when someone opens it."""
    programs = programs or {"levels": {}, "fields": [], "schools": {}}
    doc = {"version": 1, "schools": directory}
    if programs["schools"]:
        doc.update(levels=programs["levels"], fields=programs["fields"], programsSource=programs.get("source", ""))
    (OUT / "app").mkdir(exist_ok=True)
    (OUT / "app" / "schools.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def build_school_page(country_pages):
    """school/?s=<slug>: one page for every university in the directory, filled in by school.js from
    app/schools.json. Location, degrees (US), our funding guide for it, funded routes and our guide for its country,
    come before its official website; other universities there follow it. Kept out of search results and the sitemap:
    ten thousand pages built from one template would read as thin content."""
    root = "../"
    config = {"root": root, "base": BASE, "ext": EXT,
              "countryPages": {c["name"]: slug for slug, c in country_pages.items()},
              # each guide country's essentials (tuition, application fee, proof of funds, work, after graduating)
              "countryFacts": {c["name"]: [[a, b] for a, b in (c.get("glance") or [])] for c in country_pages.values()}}
    config_json = json.dumps(config, ensure_ascii=False).replace("</", "<\\/")
    body = f"""<div class="wrap school-page">
<header class="page-head">
{crumbs(root, [("scholarships/#directory", "Schools directory"), ("", "University")])}
<p class="eyebrow-s" id="schEyebrow">University</p>
<h1 id="schName">Opening the university\u2026</h1>
<p class="lede" id="schPlace"></p>
<div class="school-share" id="schShare" hidden>{share_box("school/", SITE, SITE, noun="university")}</div>
</header>
<noscript><p class="lede">This page needs JavaScript. <a href="{root}scholarships/#directory">Open the schools directory</a>.</p></noscript>
<div class="prose school-body">
<section id="schAbout" hidden></section>
<section id="schDegrees" hidden></section>
<section id="schOwn" hidden></section>
<section id="schPages" hidden></section>
<section id="schApply" hidden>
<h2>Before you apply</h2>
<ul>
<li>Find your programme on the university's own website and check its entry requirements, language tests and fees.</li>
<li>Look for a scholarships or financial aid page there; many universities fund international students directly.</li>
<li>Note the deadline for your intake, then work back to when you need transcripts, references and test results.</li>
<li>Apply through the university or the official national portal it names. Never pay an agent who promises admission.</li>
</ul>
</section>
</div>
<div class="route-official" id="schOfficial" hidden></div>
<div class="prose school-body">
{ad_bay("article")}
<section id="schFacts" hidden></section>
<section id="schFunding" hidden></section>
<section id="schMore" hidden></section>
<p class="school-src" id="schSource" hidden></p>
</div>
</div>
<script type="application/json" id="schoolConfig">{config_json}</script>"""
    write("school/", page("school/", "University", "A university in the DegreeStep schools directory: where it is, "
                          "funding for study there and its official website.", body, root=root, nav="scholarships/",
                          noindex=True, scripts=[f"{root}data/data.js?v=" + DATA_VERSION, asset(root, "school.js")]))
    NOINDEX.add("school/")


def add_heading_ids(body):
    toc = []

    def repl(m):
        text = re.sub(r"<[^>]+>", "", m.group(1))
        hid = slugify(text)
        toc.append((hid, text))
        return f'<h2 id="{hid}">{m.group(1)}</h2>'
    return re.sub(r"<h2>(.*?)</h2>", repl, body), toc


NO_FEE_LEVELS = ("Bachelor's", "Master's", "PhD")

# The programmes the home page shows by name; the others sit behind "Show all".
HOME_PROGRAMMES = {"chevening-scholarships", "daad-scholarships", "erasmus-mundus-joint-masters", "commonwealth-masters-scholarships",
                   "fulbright-foreign-student-program", "gates-cambridge-scholarship", "rhodes-scholarship",
                   "mastercard-foundation-scholars-program", "turkiye-burslari", "mext-japanese-government-scholarship"}


def search_pages(no_fee, guides, countries, subjects):
    """The pages the board's search can suggest above the routes: lists, guides, country and subject guides. A search
    like "free application fee" is about a topic, not a scholarship, and these pages answer it."""
    pages = [{"t": "Universities with no application fee", "u": "no-application-fee/",
              "d": f"{len(no_fee['entries'])} universities and colleges where international students can apply without a fee.",
              "k": "free application apply for free no fee application fee waiver"},
             {"t": "Funded PhD and research positions", "u": "positions/",
              "d": "Salaried PhD, postdoc and research assistant positions with a deadline ahead.",
              "k": "phd position positions job jobs salary paid postdoc research assistant"},
             {"t": "Deadline calendar", "u": "deadlines/", "d": "Every scholarship deadline in date order, soonest first.",
              "k": "deadline deadlines closing soon calendar dates"},
             {"t": f"Scholarship Passport Index {PASSPORT_INDEX['edition']}", "u": PASSPORT_PATH,
              "d": f"{len(PASSPORT_INDEX['rows'])} passports ranked by how many scholarships they open.",
              "k": "passport ranking index nationality citizenship compare countries rank"}]
    pages += [{"t": g["title"], "u": f"guides/{g['slug']}/", "d": g["description"], "k": g.get("meta_title", "")} for g in guides]
    pages += [{"t": c.get("title") or c["name"], "u": f"countries/{slug}/", "d": c.get("description", ""), "k": c["name"]}
              for slug, c in countries]
    pages += [{"t": s["title"], "u": f"subjects/{s['slug']}/", "d": s["description"], "k": s.get("field", "")} for s in subjects]
    pages += [{"t": f"Scholarships for {p['demonym']} students", "u": nat_place(p),
               "d": f"What citizens of {the_country(p['country'])} can apply for.", "k": f"{p['demonym']} {p['country']}"}
              for p in NAT_PAGES]
    return pages


def load_no_fee(route_slugs):
    """data/no_application_fee.json: the universities whose own pages say applying is free. One list feeds both the
    no-application-fee/ page and the table in the application-fee guide, so the two can never disagree."""
    doc = json.loads((DATA / "no_application_fee.json").read_text(encoding="utf-8"))
    try:
        dt.date.fromisoformat(doc.get("updated", ""))
    except ValueError:
        fail("data/no_application_fee.json: 'updated' must be a date like 2026-11-09")
    seen = set()
    for i, x in enumerate(doc.get("entries") or []):
        where = f"data/no_application_fee.json entry {i + 1} ({x.get('name')!r})"
        for key in ("name", "country", "note", "source"):
            if not isinstance(x.get(key), str) or not x[key].strip():
                fail(f"{where}: needs '{key}'")
        if not str(x.get("source", "")).startswith("https://"):
            fail(f"{where}: 'source' must be the official https:// page that says there is no fee")
        if not x.get("levels") or any(lv not in NO_FEE_LEVELS for lv in x["levels"]):
            fail(f"{where}: 'levels' must list some of {', '.join(NO_FEE_LEVELS)}")
        if bool(x.get("route")) == bool(x.get("school")):
            fail(f"{where}: give either 'route' or 'school', not both or neither")
        if x.get("route") and x["route"] not in route_slugs:
            fail(f"{where}: route {x['route']!r} does not exist")
        more = x.get("more")
        if more and (not isinstance(more.get("href"), str) or not isinstance(more.get("label"), str)
                     or more["href"].startswith(("http", "/")) or not more["href"].endswith("/")):
            fail(f"{where}: 'more' needs a label and an href to a page on this site, like guides/slug/")
        if x.get("name") in seen:
            fail(f"{where}: listed twice")
        seen.add(x.get("name"))
    return doc


def no_fee_path(x):
    """Each university opens our own page first: its route when we have one, otherwise its directory page."""
    return f'routes/{x["route"]}/' if x.get("route") else f'school/?s={quote(x["school"])}'


def no_fee_table(doc):
    """The guide's tables, one for each country, with {{root}} links that build_guides fills in."""
    groups = {}
    for x in doc["entries"]:
        groups.setdefault(x["country"], []).append(x)
    out = ['<p class="jump">' + " · ".join(f'<a href="#free-{slugify(c)}">{e(c)} ({len(xs)})</a>' for c, xs in groups.items()) + "</p>"]
    for country, xs in groups.items():
        rows = "\n".join(f'<tr><td><a href="{{{{root}}}}{no_fee_path(x)}">{e(x["name"])}</a></td>'
                         f'<td>{e(", ".join(x["levels"]))}</td><td>{e(x["note"])}</td></tr>' for x in xs)
        more = "".join(f'<p><a href="{{{{root}}}}{e(x["more"]["href"])}">{e(x["more"]["label"])} →</a></p>' for x in xs if x.get("more"))
        out.append(f'<h3 id="free-{slugify(country)}">{e(country)}</h3>\n<div class="table-wrap"><table>\n'
                   f"<tr><th>University</th><th>Level</th><th>What to know</th></tr>\n{rows}\n</table></div>{more}")
    return "\n".join(out)


def build_no_fee_page(doc, directory_slugs):
    """no-application-fee/: the same universities as the guide's table, on a page of their own, grouped by country."""
    for x in doc["entries"]:
        if x.get("school") and x["school"] not in directory_slugs:
            fail(f"data/no_application_fee.json: school {x['school']!r} ({x['name']}) is not in the schools directory")
    root = "../"
    groups = {}
    for x in doc["entries"]:
        groups.setdefault(x["country"], []).append(x)
    n = len(doc["entries"])
    per_level = {lv: sum(lv in x["levels"] for x in doc["entries"]) for lv in NO_FEE_LEVELS}
    jump = ('<p class="jump">' + " · ".join(f'<a href="#{slugify(c)}">{e(c)} ({len(xs)})</a>' for c, xs in groups.items()) + "</p>")
    sections = []
    for i, (country, xs) in enumerate(groups.items()):
        tiles = "".join(f'<a class="tile" href="{root}{no_fee_path(x)}"><span class="tile-kicker">{e(" · ".join(x["levels"]))}</span>'
                        f'<h3>{e(x["name"])}</h3><p>{e(x["note"])}</p></a>' for x in xs)
        mores = "".join(f'<p><a href="{root}{e(x["more"]["href"])}">{e(x["more"]["label"])} →</a></p>' for x in xs if x.get("more"))
        sections.append(f'<h2 id="{slugify(country)}">{e(country)}</h2><div class="tiles">{tiles}</div>{mores}')
        if i == 1:
            sections.append(ad_bay("between", wide=True))
    sources = ('<h2 id="sources">Sources</h2><ul>' + "".join(
        f'<li><a href="{e(x["source"])}" target="_blank" rel="noopener">{e(x["name"])}: admissions page</a></li>' for x in doc["entries"])
        + "</ul>")
    levels = " · ".join(f"{lv}: {per_level[lv]}" for lv in NO_FEE_LEVELS)
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "No application fee")])}
<div class="eyebrow-s">Apply for free</div><h1>Universities with no application fee</h1>
<p class="lede">{n} universities and colleges in {len(groups)} countries where international students can apply without paying an application fee.</p>
<p>{e(levels)}</p></div>
<div class="layout has-rail"><div><div class="prose">{jump}{"".join(sections)}
<h2 id="more">Waivers and what everyone else charges</h2>
<p>Some universities refund the fee when you enrol, many waive it for applicants who cannot pay, and the rest charge between €50 and £90. Read <a href="{root}guides/universities-with-no-application-fee/">the full guide to application fees</a>.</p>
{sources}</div></div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div></div>"""
    path = "no-application-fee/"
    ld = [breadcrumb_ld([("", "Home"), (path, "No application fee")]),
          {"@context": "https://schema.org", "@type": "ItemList", "name": "Universities with no application fee",
           "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": x["name"], "url": BASE + no_fee_path(x)}
                               for i, x in enumerate(doc["entries"])]}]
    LASTMOD[path] = doc["updated"]
    write(path, page(path, f"Apply for free: {n} universities with no application fee",
                     f"{n} universities and colleges where international students can apply without a fee, country by country, and what each one offers.",
                     body, root=root, nav=path, jsonld=ld))


def build_guides(guides, routes):
    for g in guides:
        root = "../../"
        body, toc = add_heading_ids(g["body"].replace("{{root}}", root))
        body = body.replace("<!--ad-->", ad_bay("article"))
        faq = g.get("faq") or []
        if not all(isinstance(q, dict) and isinstance(q.get("q"), str) and isinstance(q.get("a"), str)
                   and q["q"].strip() and q["a"].strip() for q in faq):
            fail(f"content/guides/{g['slug']}.html: each 'faq' item needs plain-text 'q' and 'a'")
            faq = []
        if faq:
            body += ('<h2 id="common-questions">Common questions</h2>'
                     + "".join(f"<h3>{e(q['q'])}</h3><p>{e(q['a'])}</p>" for q in faq))
            toc.append(("common-questions", "Common questions"))
        mins = max(1, round(words(body) / 220))
        toc_html = ('<nav class="toc" aria-label="On this page"><p>On this page</p><ol>' +
                    "".join(f'<li><a href="#{hid}">{e(t)}</a></li>' for hid, t in toc) + "</ol></nav>") if len(toc) >= 4 else ""
        others = sorted((x for x in guides if x is not g), key=lambda x: x.get("kicker") != g.get("kicker"))[:3]  # same topic first
        more = '<h2>Keep reading</h2><div class="tiles">' + "".join(
            f'<a class="tile" href="{root}guides/{x["slug"]}/"><span class="tile-kicker">{e(x.get("kicker", "Guide"))}</span>'
            f'<h3>{e(x["title"])}</h3><p>{e(x["description"])}</p></a>' for x in others) + "</div>"
        html_body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("guides/", "Guides"), ("", g["title"])])}
<div class="eyebrow-s">{e(g.get("kicker", "Guide"))}</div><h1>{e(g["title"])}</h1><p class="lede">{e(g["description"])}</p>
<div class="byline"><span>By <b>{author_link(root)}</b></span><span>Updated {e(fmt_date(dt.date.fromisoformat(g["updated"])))}</span><span>{mins} min read</span></div>
<div class="head-share">{share_box(f"guides/{g['slug']}/", g["title"], g["title"], "guide")}</div>{guide_lang_links(g["slug"], root)}</div>
<div class="layout has-rail"><div><article class="prose">{toc_html}{body}</article>
<div class="prose" style="margin-top:8px">{more}</div></div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div></div>"""
        ld = [breadcrumb_ld([("", "Home"), ("guides/", "Guides"), (f"guides/{g['slug']}/", g["title"])]),
              {"@context": "https://schema.org", "@type": "Article", "headline": g["title"], "description": g["description"],
               "dateModified": g["updated"], "datePublished": g.get("published", g["updated"]),
               "author": author_ld(), "publisher": {"@type": "Organization", "name": SITE, "url": BASE},
               "mainEntityOfPage": BASE + f"guides/{g['slug']}/"}]
        if faq:
            ld.append({"@context": "https://schema.org", "@type": "FAQPage",
                       "mainEntity": [{"@type": "Question", "name": q["q"], "acceptedAnswer": {"@type": "Answer", "text": q["a"]}}
                                      for q in faq]})
        LASTMOD[f"guides/{g['slug']}/"] = g.get("updated")
        where = f"content/guides/{g['slug']}.html"
        og_image, og_photo = share_photo("guide", g["slug"])
        write(f"guides/{g['slug']}/", page(f"guides/{g['slug']}/", search_title(g.get("meta_title"), g["title"], where),
                                            search_description(g.get("meta_description"), g["description"], where), html_body, root=root,
                                            nav="guides/", jsonld=ld, og_type="article",
                                            og_image=og_image, og_photo=og_photo, extra_head=guide_alternates(g["slug"])))
    root = "../"
    tiles = "".join(
        f'<a class="tile" href="{g["slug"]}/"><span class="tile-kicker">{e(g.get("kicker", "Guide"))}</span><h2>{e(g["title"])}</h2>'
        f'<p>{e(g["description"])}</p><span class="more">Read · {max(1, round(words(g["body"]) / 220))} min →</span></a>' for g in guides)
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "Guides")])}<div class="eyebrow-s">Guides</div>
<h1>How to win a funded place, step by step</h1><p class="lede">Practical guides for international applicants: what the funding labels really mean, what "free" tuition still costs, how to plan a year out, and how to write the documents that decide it.</p></div>
<div class="tiles three" style="margin-bottom:48px">{tiles}</div></div>"""
    LASTMOD["guides/"] = DATES.get("guides")
    write("guides/", page("guides/", "Guides for funded study abroad",
                          "Practical guides for international students applying to tuition-free universities and fully funded scholarships.",
                          body, root=root, nav="guides/", jsonld=[breadcrumb_ld([("", "Home"), ("guides/", "Guides")])]))


def build_deadlines(routes):
    root = "../"
    by_month = {k: [] for k in range(12)}  # k = months from now
    rolling, tbc, varies = [], [], []
    for r in routes:
        if r.get("rolling"):
            rolling.append(r)
            continue
        if r.get("varies"):
            varies.append(r)
            continue
        if r.get("tbc"):
            tbc.append(r)
            continue
        for dl in r.get("rounds") or r["deadlines"]:
            k = (int(dl["y"]) - TODAY.year) * 12 + int(dl["m"]) - TODAY.month
            if 0 <= k < 12:
                by_month[k].append((int(dl["d"]), r, dl.get("for")))
    cards = ""
    for k in range(12):
        m = (TODAY.month - 1 + k) % 12 + 1
        items = sorted(by_month[k], key=lambda x: (x[0], x[1]["name"]))
        lis = ""
        for d, r, label in items:
            lis += (f'<li><span class="day">{"≈" if r.get("approx") else ""}{d}</span>'
                    f'<span><a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a>'
                    f'<span class="note">{e(r["flag"])} {e(r["country"])} · {e(label or r["deadline"])}</span></span></li>')
        cards += (f'<section class="month{" now" if k == 0 else ""}" data-month="{m}"><h2>{MONTHS[m - 1]} <small>{len(items)} deadline{"s" if len(items) != 1 else ""}</small></h2>'
                  + (f"<ul>{lis}</ul>" if lis else '<p class="empty-m">No confirmed deadlines this month; a good month to prepare documents.</p>') + "</section>")
        if k == 5:
            cards += "</div>" + ad_bay("between", wide=True) + '<div class="months">'

    def names(rs):
        return ", ".join(f'<a href="{root}routes/{r["slug"]}/" style="color:var(--brass)">{e(r["name"])}</a>' for r in rs) or "none"
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "Deadlines")])}<div class="eyebrow-s">Deadline calendar</div>
<h1>Every confirmed deadline, month by month</h1>
<p class="lede">The next twelve months, starting now. Each date is the deadline the official page gives for the coming round. When a round has not been announced yet, the route is listed below the calendar instead of being given a guessed date. Plan to submit at least a week early.</p></div>
<div class="months">{cards}</div>
<p class="muted" style="margin:24px 0 8px;line-height:1.7">Open year-round (no fixed deadline): {names(rolling)}.</p>
<p class="muted" style="margin:0 0 8px;line-height:1.7">No single deadline (set by each programme, round, faculty or country): {names(varies)}.</p>
<p class="muted" style="margin:0 0 48px;line-height:1.7">Next call not yet announced: {names(tbc)}.</p></div>"""
    LASTMOD["deadlines/"] = DATES.get("routes")
    write("deadlines/", page("deadlines/", "Scholarship and admission deadline calendar",
                             "Month-by-month calendar of confirmed deadlines for tuition-free universities and fully funded scholarships for international students.",
                             body, root=root, nav="deadlines/", jsonld=[breadcrumb_ld([("", "Home"), ("deadlines/", "Deadlines")])]))


# ---------------------------------------------------------------- scholarships by nationality

NAT_GROUPS = []  # filled by load_nationality_pages(): the pages at /for/, each for several countries
NAT_MERGED = "2026-12-31"


def the_country(name):
    return f"the {name}" if name.startswith("United ") or name in ("Netherlands", "Philippines") else name


def load_nationality_pages():
    doc = json.loads((DATA / "nationality_pages.json").read_text(encoding="utf-8"))
    known = set(ELIGIBILITY.get("countries", []))
    seen = set()
    out = []
    NAT_GROUPS[:] = doc.get("groups", [])
    for g in NAT_GROUPS:
        if not re.fullmatch(r"[a-z-]+", g.get("slug") or "") or not g.get("name") or not g.get("description"):
            fail(f"nationality_pages.json: group {g.get('slug')!r} needs a slug, a name and a description")
    for i, p in enumerate(doc.get("pages", [])):
        where = f"nationality_pages.json: entry {i + 1}"
        if p.get("country") not in known:
            fail(f"{where}: {p.get('country')!r} is not in eligibility.json's countries")
            continue
        if p["country"] in seen:
            fail(f"{where}: {p['country']} appears twice")
        seen.add(p["country"])
        if not re.fullmatch(r"[A-Z][A-Za-z ]+", p.get("demonym") or ""):
            fail(f"{where}: demonym must be plain words, like Indian")
        if p.get("group") not in {g.get("slug") for g in NAT_GROUPS}:
            fail(f"{where}: group must be one of {', '.join(g['slug'] for g in NAT_GROUPS)}")
        out.append(dict(p, slug=slugify(p["country"])))
    return out


def nationality_split(routes, country):
    """open_: routes citizens of country can apply for; only: the open ones limited to some countries;
    shut: routes they cannot apply for; check: routes whose call has to be read."""
    open_, only, shut, check = [], [], [], []
    for r in routes:
        kind, names, rule = who_can_apply(r["slug"])
        if kind == "check":
            check.append((r, rule.get("check") or ""))
        elif kind == "all":
            (shut if country in names else open_).append(r)
        elif country in names:
            open_.append(r)
            only.append(r)
        else:
            shut.append(r)
    return open_, only, shut, check


NAT_NOTES = {}  # filled in main(): country -> its own section, from data/nationality_notes.json
NAT_NOTES_I18N = {}  # language code -> country -> the same section translated
NAT_RULES = {}  # data/nationality_rules.json: visa and paperwork rules that depend on the country
NAT_WORDS_MIN = 100  # a nationality page needs this many words of its own; lists alone read the same on every page
NOTE_LINK = re.compile(r"\]\(r:([a-z0-9-]+)\)")


def note_html(text, root):
    """Note text with [label](r:slug) links to our own route pages."""
    return inline(NOTE_LINK.sub(r"]({{root}}routes/\1/)", text), root)


def note_sections(note, root, tag="h2"):
    return "".join(f"<{tag}>{e(s[0])}</{tag}>" + "".join(f"<p>{note_html(x, root)}</p>" for x in s[1:])
                   for s in note["sections"])


def note_fingerprint(note):
    return hashlib.sha1(json.dumps([note["intro"], note["sections"]], ensure_ascii=False).encode()).hexdigest()[:10]


def load_nationality_notes(nat_pages, routes):
    """The part of each /for/ page that is true of that country only, and its translations."""
    slugs = {r["slug"] for r in routes}
    lists = ELIGIBILITY.get("lists", {})

    def check(where, n):
        text = [n.get("intro")] + [x for s in n.get("sections") or [] for x in s]
        if len(text) < 2 or not all(isinstance(x, str) and x.strip() for x in text) or any(len(s) < 2 for s in n["sections"]):
            fail(f"{where} needs an intro and sections, each a heading and at least one paragraph")
            return ""
        joined = " ".join(text)
        if "<" in joined or ">" in joined:
            fail(f"{where}: text may not contain markup")
        for s in NOTE_LINK.findall(joined):
            if s not in slugs:
                fail(f"{where} links a route that does not exist: {s}")
        return joined
    doc = json.loads((DATA / "nationality_notes.json").read_text(encoding="utf-8")).get("countries", {})
    for p in nat_pages:
        c = p["country"]
        where = f"nationality_notes.json: {c}"
        n = doc.get(c)
        if not n:
            fail(f"{where} is missing: a nationality page needs a section of its own")
            continue
        joined = check(where, n)
        if joined and len(NOTE_LINK.sub("]", joined).split()) < NAT_WORDS_MIN:
            fail(f"{where} has under {NAT_WORDS_MIN} words of its own")
        for side, want in (("on", True), ("off", False)):
            for name in n.get(side) or []:
                if name not in lists:
                    fail(f"{where} names an unknown list {name!r}")
                elif (c in lists[name]["countries"]) != want:
                    fail(f"{where} says the country is {'on' if want else 'not on'} the {name} list, and eligibility.json "
                         f"now says otherwise; correct the text")
        for x in n.get("links") or []:
            if len(x) != 2 or not URL_RE.match(x[1]):
                fail(f"{where}: a link is a label and a web address")
    tr = json.loads((DATA / "nationality_notes_i18n.json").read_text(encoding="utf-8")).get("languages", {})
    for lang, L in NAT_I18N.items():
        for c in L.get("countries") or {}:
            where = f"nationality_notes_i18n.json: {lang} {c}"
            n = (tr.get(lang) or {}).get(c)
            if not n:
                fail(f"{where} is missing: translate the country's section in nationality_notes.json")
                continue
            check(where, n)
            if c in doc and n.get("of") != note_fingerprint(doc[c]):
                fail(f"{where} translates an older English text; update it and set of to {note_fingerprint(doc[c])}")
    return doc, tr


def load_nationality_rules():
    doc = json.loads((DATA / "nationality_rules.json").read_text(encoding="utf-8"))
    known = set(ELIGIBILITY.get("countries", []))
    stamp = doc["apostille"]
    named = [(r["id"], c) for r in doc["rules"] for c in r["listed"] + r.get("skip", [])]
    named += [("apostille", c) for c in [*stamp["since"], *stamp["objections"], *stamp["outside"]]]
    for rule, c in named:
        if c not in known:
            fail(f"nationality_rules.json: {rule} names {c!r}, which is not in eligibility.json's countries")
    for p in NAT_PAGES:
        if (p["country"] in stamp["since"]) == (p["country"] in stamp["outside"]):
            fail(f"nationality_rules.json: {p['country']} must be either a member of the Apostille Convention or outside it")
    return doc


def travel_rules(country):
    """(rule id, label, what it means, source) for each visa and paperwork rule that applies, worded for a table that
    names the country beside it."""
    out = []
    groups = ELIGIBILITY.get("groups", {})
    for r in NAT_RULES["rules"]:
        if country in r.get("skip", []) or (r.get("skip_group") and country in groups[r["skip_group"]]["countries"]):
            continue
        text = r["yes"] if country in r["listed"] else r["no"]
        if text:
            text = re.sub(r"^(Not \w+) (?:from|in) \{c\}$", r"\1", text).replace("in {c}", "there").replace("from {c}", "from there")
            out.append((r["id"], r["label"], text, r["source"]))
    stamp = NAT_RULES["apostille"]
    since = stamp["since"].get(country)
    if not since:
        text = "No apostille: ask each embassy how it wants papers legalised"
    elif dt.date.fromisoformat(since) > TODAY:
        text = f"Embassy legalisation for now; apostille from {fmt_date(dt.date.fromisoformat(since))}"
    elif country in stamp["objections"]:
        text = "Apostille, but some member countries object to it, so ask first"
    else:
        text = "Apostille"
    return out + [("apostille", stamp["label"], text, stamp["source"])]


def rules_table(countries, root):
    """One table for all the countries on a page: a row for each answer, with the countries it is the answer for."""
    found = {}
    for c in countries:
        for rid, label, text, src in travel_rules(c):
            found.setdefault(rid, (label, src, {}))[2].setdefault(text, []).append(c)
    rows = ""
    for label, src, answers in found.values():
        for i, (text, who) in enumerate(sorted(answers.items(), key=lambda x: -len(x[1]))):
            head = (f'<th scope="rowgroup" rowspan="{len(answers)}"><a href="{e(src[1])}" target="_blank" rel="noopener">{e(label)}</a></th>'
                    if i == 0 else "")
            names = "All of them" if len(who) == len(countries) and len(countries) > 2 else and_list(who)
            rows += f"<tr>{head}<td>{e(names)}</td><td>{e(text)}</td></tr>"
    return (f'<h2>Visas and paperwork</h2><div class="table-wrap"><table><thead><tr><th>Rule</th><th>Coming from</th><th>What it means</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>")


def for_whole_continent(r):
    """Open to every African country and nobody else: named in one line, not a row each."""
    return who_can_apply(r["slug"])[2].get("groups") == ["africa"]


def country_rows(open_, only, n=6):
    """What a one-country page lists: every award limited to some countries that this one can win, soonest deadline
    first. A country with only a few of those also gets the next deadlines open to everyone, to make up n rows."""
    limited = by_urgency([r for r in only if not for_whole_continent(r)])
    soon = [r for r in by_urgency(open_) if next_deadline(r)[2] == "approaching" and r not in only]
    return limited, soon[:max(0, n - len(limited))], sorted([r for r in only if for_whole_continent(r)], key=lambda r: r["name"])


def left_out(shut, note):
    """Routes that turn this country's citizens away by name, apart from those its own section already explains."""
    told = set(NOTE_LINK.findall(json.dumps(note["sections"])))
    return sorted([r for r in shut if who_can_apply(r["slug"])[0] == "all" and r["slug"] not in told], key=lambda r: r["name"])


def nat_place(p):
    """Where a country lives: its own part of the page for its part of the world."""
    return f"for/{p['group']}/#{p['slug']}"


def nat_lang_place(lang, p):
    """The same in another language: one page for the language when several countries read it, else the country's page."""
    many = len(NAT_I18N[lang].get("countries") or {}) > 1
    return f"{lang}/for/#{p['slug']}" if many else f"{lang}/for/{p['slug']}/"


def write_moved(old, new, label, lang="en"):
    """An address that has moved. GitHub Pages cannot answer with a 301, so the old page sends readers on at once and
    names the new one as canonical, which Google treats as a permanent move."""
    url = BASE + new
    NOINDEX.add(old)
    write(old, f'<!doctype html>\n<html lang="{lang}"><head><meta charset="utf-8"><title>{e(label)}</title>\n'
               f'<link rel="canonical" href="{e(url.split("#")[0])}">\n<meta http-equiv="refresh" content="0; url={e(url)}">\n'
               f'<meta name="viewport" content="width=device-width, initial-scale=1"></head>\n'
               f'<body><p><a href="{e(url)}">{e(label)}</a></p></body></html>\n')


def group_rows(routes, pages):
    """The awards limited to some countries that anyone on the page can win, soonest first, with who can win each."""
    who = {}
    for p in pages:
        for r in nationality_split(routes, p["country"])[1]:
            who.setdefault(r["slug"], []).append(p)
    return [(r, who[r["slug"]]) for r in by_urgency([r for r in routes if r["slug"] in who])]


def build_nationality_pages(routes, nat_pages):
    """/for/<part of the world>/: one page for countries that share awards, with a part of its own for each. Until
    31 Dec 2026 every country had a page to itself, 53 of them that were mostly the same lists; those addresses now
    lead to the country's part."""
    root = "../../"
    for g in NAT_GROUPS:
        pages = sorted((p for p in nat_pages if p["group"] == g["slug"]), key=lambda p: p["country"])
        rows = group_rows(routes, pages)
        continent = sorted([r for r, _ in rows if for_whole_continent(r)], key=lambda r: r["name"])
        listed = "".join(route_row(r, root, "Every country on this page" if len(who) == len(pages)
                                   else "For " + and_list(the_country(p["country"]) for p in who))
                         for r, who in rows if r not in continent)
        splits = {p["country"]: nationality_split(routes, p["country"]) for p in pages}
        soon_html = ""
        if len(rows) - len(continent) < 6:
            soon = [r for r in by_urgency(routes) if next_deadline(r)[2] == "approaching" and all(r in splits[p["country"]][0] for p in pages)
                    and r not in [x for x, _ in rows]][:6]
            soon_html = ('<h2 class="section-title">Closing soon</h2><div class="rows">' + "".join(route_row(r, root) for r in soon)
                         + "</div>") if soon else ""
        continent_html = ("<h2>For citizens of any African country</h2><p>" + ", ".join(
            f'<a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a>' for r in continent) + ".</p>") if continent else ""
        shut = {}
        for p in pages:
            for r in splits[p["country"]][2]:
                if who_can_apply(r["slug"])[0] == "all":
                    shut.setdefault(r["slug"], (r, []))[1].append(the_country(p["country"]))
        shut_html = ("<h2>Not open to everyone here</h2><ul>" + "".join(
            f'<li><a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a>: not for citizens of {e(and_list(names))}</li>'
            for r, names in sorted(shut.values(), key=lambda x: x[0]["name"])) + "</ul>") if shut else ""
        picker = '<ul class="nat-index nat-jump">' + "".join(
            f'<li><a href="#{p["slug"]}">{e(p["country"])}</a> <span class="muted">· {len(splits[p["country"]][0])} scholarships</span></li>'
            for p in pages) + "</ul>"
        parts = ""
        for i, p in enumerate(pages):
            country, note = p["country"], NAT_NOTES[p["country"]]
            langs = nat_languages(country)
            lang_links = ('<p class="muted lang-links">' + " · ".join(
                f'<a href="{root}{nat_lang_place(lang, p)}" hreflang="{lang}" lang="{lang}">{e(L["name"])}</a>' for lang, L in langs)
                + "</p>") if langs else ""
            links = ", ".join(f'<a href="{e(u)}" target="_blank" rel="noopener">{e(label)}</a>' for label, u in note["links"])
            parts += f"""<section class="nat-part" id="{p["slug"]}">
<h2>{e(p["demonym"])} students</h2>
<p><b>{e(note["intro"])}</b></p>
{note_sections(note, root, "h3")}
<p class="muted">Official pages: {links}.</p>
<p><a class="btn btn-line" href="{root}scholarships/?nat={quote(country)}">All {len(splits[country][0])} open to {e(the_country(country))} →</a></p>{passport_line(country, root)}{lang_links}
</section>
"""
            if i % 5 == 4 and i + 1 < len(pages):
                parts += ad_bay("article")
        body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("for/", "By nationality"), ("", g["name"])])}
<div class="eyebrow-s">{len(pages)} countries</div>
<h1>Scholarships for {e(g["name"])}</h1>
{picker}</div>
<div class="layout">
<h2 class="section-title">Limited to some countries</h2><div class="rows">{listed}</div>
{soon_html}
{ad_bay("between", wide=True)}
<div class="prose">
{continent_html}
{parts}
{rules_table([p["country"] for p in pages], root)}
{shut_html}
</div></div></div>"""
        path = f"for/{g['slug']}/"
        where = f"nationality_pages.json: {g['slug']}"
        LASTMOD[path] = latest(DATES.get("routes"), NAT_RULES["as_of"], NAT_MERGED)
        write(path, page(path, search_title(g.get("title"), f"Fully funded scholarships for {g['name']}", where),
                         search_description(g["description"], "", where), body, root=root, nav="for/",
                         jsonld=[breadcrumb_ld([("", "Home"), ("for/", "By nationality"), (path, g["name"])])]))
        for p in pages:
            write_moved(f"for/{p['slug']}/", nat_place(p), f"Scholarships for {p['demonym']} students")

    root = "../"
    cards = ""
    for g in NAT_GROUPS:
        pages = sorted((p for p in nat_pages if p["group"] == g["slug"]), key=lambda p: p["demonym"])
        name = g["name"][0].upper() + g["name"][1:]
        cards += f'<h2><a href="{g["slug"]}/">{e(name)}</a></h2><ul class="nat-index">' + "".join(
            f'<li><a href="{nat_place(p)[4:]}">{e(p["demonym"])} students</a> '
            f'<span class="muted">· {len(nationality_split(routes, p["country"])[0])} routes</span>'
            + "".join(f' · <a href="../{nat_lang_place(lang, p)}" hreflang="{lang}" lang="{lang}">{e(L["name"])}</a>'
                      for lang, L in nat_languages(p["country"])) + "</li>" for p in pages) + "</ul>"
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "By nationality")])}
<div class="eyebrow-s">{len(nat_pages)} nationalities</div>
<h1>Scholarships by nationality</h1>
<p class="lede">What citizens of each country can apply for. Not listed? Pick your country on the <a href="{root}scholarships/" style="color:var(--brass)">live board</a>.</p>
<p><a class="btn btn-line" href="{root}{PASSPORT_PATH}">Scholarship Passport Index {PASSPORT_INDEX["edition"]} →</a></p></div>
<div class="prose">{cards}</div></div>"""
    LASTMOD["for/"] = DATES.get("routes")
    write("for/", page("for/", "Scholarships by nationality",
                       "Fully funded scholarships and tuition-free universities sorted by the nationality of the applicant.",
                       body, root=root, nav="for/", jsonld=[breadcrumb_ld([("", "Home"), ("for/", "By nationality")])]))


# ---------------------------------------------------------------- the Scholarship Passport Index

PASSPORT_PATH = "scholarship-passport-index/"
PASSPORT_REGIONS = ("Africa", "Asia", "Europe", "North America", "South America", "Oceania")
PASSPORT_INDEX = {}  # filled in main(): the ranking and the totals it counts


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def flag_drawings():
    """The flags tools/flags.py draws, by country code: the drawing, and the flag's own colours for its bars (white is
    left out there, and black becomes the text colour, so a bar shows on every theme)."""
    svg = (SRC / "assets" / "flags.svg").read_text(encoding="utf-8")
    return dict(re.findall(r'<symbol id="([a-z]{2})" viewBox="0 0 30 20">(.*?)</symbol>', svg, re.S)), json.loads((DATA / "flag_colours.json").read_text(encoding="utf-8"))


def flag_svg(code, root=None):
    """A country's flag, 3:2. Drawn in place on a page with a few of them; root gives the shared file's address on a page with many."""
    inside = flag_drawings()[0][code.lower()] if root is None else f'<use href="{asset(root, "flags.svg")}#{code.lower()}"/>'
    return f'<svg class="flag flag-{code.lower()}" viewBox="0 0 30 20" aria-hidden="true">{inside}</svg>'


def load_passport_index(routes):
    """Every passport ranked by how many listed programmes its holders may apply for, from eligibility.json's rules.
    Programmes that set their country list call by call ('check') count for nobody and stay out of the total."""
    doc = json.loads((DATA / "passports.json").read_text(encoding="utf-8"))
    places = doc.get("passports") or {}
    want = {c for c in ELIGIBILITY.get("countries", []) if c not in TERRITORIES}
    for c in sorted(want ^ set(places)):
        fail(f"passports.json: {c!r} is {'missing' if c in want else 'not a country in eligibility.json'}")
    if len({tuple(v[2:]) for v in places.values()}) != len(places):
        fail("passports.json: two passports share a place on the map")
    for c, v in places.items():
        if not re.fullmatch(r"[A-Z]{2}", v[0]) or v[1] not in PASSPORT_REGIONS:
            fail(f"passports.json: {c} needs a two-letter code and a region")
    drawn, colours = flag_drawings()
    for c, v in places.items():
        if v[0].lower() not in drawn or not colours.get(v[0]):
            fail(f"{c} has no flag: add {v[0]} to tools/flags.py and run it")
    if ERRORS:
        return {}
    rules = [(r, *who_can_apply(r["slug"])[:2]) for r in routes]
    counted = [x for x in rules if x[1] != "check"]
    page_of = {p["country"]: p for p in NAT_PAGES}
    rows = []
    for c, (code, region, col, row) in places.items():
        mine = [r for r, kind, names in counted if (c in names) == (kind == "only")]
        rows.append({"country": c, "slug": slugify(c), "code": code, "colours": ["var(--text)" if c == "#000000" else c for c in colours[code]], "region": region, "col": col, "row": row,
                     "n": len(mine), "levels": [sum(1 for r in mine if lv in r["levels"]) for lv in LEVELS],
                     "page": page_of.get(c)})
    rows.sort(key=lambda x: (-x["n"], x["country"]))
    scores = [x["n"] for x in rows]
    total = len(counted)
    for x in rows:
        x["rank"] = scores.index(x["n"]) + 1
        x["joint"] = scores.count(x["n"]) > 1
    return {"edition": doc["edition"], "rows": rows, "total": total,
            "levels": [sum(1 for r, _, _ in counted if lv in r["levels"]) for lv in LEVELS],
            "africa_only": sum(1 for r, kind, _ in counted if kind == "only" and for_whole_continent(r)),
            "no_eu": sum(1 for r, kind, names in counted if kind == "all" and {"Germany", "France", "Spain"} <= names),
            "by": {x["country"]: x for x in rows}}


def passport_place(x):
    return ("joint " if x["joint"] else "") + ordinal(x["rank"])


def passport_line(country, root):
    """The country page's own line in the ranking."""
    x = PASSPORT_INDEX["by"].get(country)
    if not x:
        return ""
    where = passport_place(x)
    return (f'<p class="spi-line"><a href="{root}{PASSPORT_PATH}?country={x["slug"]}">{e(where[0].upper() + where[1:])} of '
            f'{len(PASSPORT_INDEX["rows"])}</a> in the Scholarship Passport Index</p>')


def passport_options():
    return "".join(f'<option value="{x["slug"]}">{e(x["country"])}</option>'
                   for x in sorted(PASSPORT_INDEX["rows"], key=lambda x: slugify(x["country"])))


def passport_home():
    """The home page's way in: the first five, and a box to look up your own."""
    ix = PASSPORT_INDEX
    top = "".join(f'<li><a href="{PASSPORT_PATH}?country={x["slug"]}"><span class="spi-n">{x["rank"]}</span>'
                  f'<span class="spi-who">{flag_svg(x["code"])}{e(x["country"])}</span><span><b>{x["n"]}</b> of {ix["total"]}</span></a></li>' for x in ix["rows"][:5])
    return f"""<section class="lp-section wrap">
  <h2 class="lp-h2">Which passport opens the most scholarships?</h2>
  <div class="spi-home">
    <ol class="spi-top">{top}</ol>
    <form class="spi-ask" action="{PASSPORT_PATH}" method="get">
      <label for="spi-home-pick">Your passport</label>
      <select id="spi-home-pick" name="country" required><option value="">Choose a country</option>{passport_options()}</select>
      <button type="submit" class="btn btn-primary">See where it ranks</button>
      <a href="{PASSPORT_PATH}">All {len(ix["rows"])} passports \u2192</a>
    </form>
  </div>
</section>"""


def build_passport_index():
    """scholarship-passport-index/: the ranking, a map with one equal tile per country, and a tool to look up and compare
    passports (passport.js). Everything a reader or a reporter needs is on the page without the script."""
    ix = PASSPORT_INDEX
    root = "../"
    rows, total, year = ix["rows"], ix["total"], ix["edition"]
    first = rows[0]
    leaders = [x for x in rows if x["rank"] == first["rank"]]
    lead_names = and_list(the_country(x["country"]) for x in leaders)
    lead_names = lead_names[0].upper() + lead_names[1:]
    title = f"Scholarship Passport Index {year}"

    def card(x):
        bars = "".join(
            f'<li><span>{e(lv)}</span><span class="spi-bar"><i style="width:{n / of:.1%};background:{x["colours"][i % len(x["colours"])]}"></i></span><span>{n} of {of}</span></li>'
            for i, (lv, n, of) in enumerate(zip(LEVELS, x["levels"], ix["levels"])))
        more = (f'<a class="btn btn-line" href="{root}{nat_place(x["page"])}">For {e(x["page"]["demonym"])} students</a>' if x["page"] else "")
        where = passport_place(x)
        return (f'<article class="spi-card" id="spi-card-a"><p class="spi-rank"><b>{e(where[0].upper() + where[1:])}</b> of {len(rows)}</p>'
                f'<h2>{flag_svg(x["code"], root)}{e(x["country"])}</h2><p class="spi-total"><b>{x["n"]}</b> of {total} scholarships</p>'
                f'<ul class="spi-levels">{bars}</ul><p class="spi-go"><a class="btn btn-primary" href="{root}scholarships/?nat={quote(x["country"])}">'
                f'See all {x["n"]} \u2192</a>{more}</p></article>')

    tiles = "".join(
        f'<a class="spi-tile" style="grid-area:{x["row"]}/{x["col"]}" href="#p-{x["slug"]}" data-p="{x["slug"]}" '
        f'aria-label="{e(x["country"])}, {passport_place(x)}, {x["n"]} of {total}">{flag_svg(x["code"], root)}<span>{x["n"]}</span></a>' for x in rows)

    def leader(region):
        mine = [x for x in rows if x["region"] == region]
        top = [x for x in mine if x["n"] == mine[0]["n"]]
        named = [f'{flag_svg(x["code"], root)}{e(x["country"])}' for x in top]
        names = and_list(named if len(top) <= 3 else named[:2] + [f"{len(top) - 2} more"])
        return (f'<tr><th scope="row">{e(region)}</th><td>{names}</td><td class="num">{top[0]["n"]}</td>'
                f'<td class="num">{passport_place(top[0])}</td></tr>')

    def tr(x):
        name = (f'<a href="{root}{nat_place(x["page"])}">{e(x["country"])}</a>' if x["page"]
                else f'<a href="{root}scholarships/?nat={quote(x["country"])}" rel="nofollow">{e(x["country"])}</a>')
        return (f'<tr id="p-{x["slug"]}" data-r="{e(x["region"])}"><td class="num">{x["rank"]}</td><td>{flag_svg(x["code"], root)}{name}</td>'
                f'<td class="spi-score"><b>{x["n"]}</b><span class="spi-bar"><i style="width:{x["n"] / total:.1%};background:{next((c for c in x["colours"] if c[0] == "#"), x["colours"][0])}"></i></span></td>'
                + "".join(f'<td class="num lv">{n}</td>' for n in x["levels"]) + "</tr>")

    data = {"total": total, "count": len(rows), "levels": [[lv, n] for lv, n in zip(LEVELS, ix["levels"])], "url": BASE + PASSPORT_PATH,
            "flags": asset(root, "flags.svg"), "rows": [[x["slug"], x["country"], x["code"], x["rank"], 1 if x["joint"] else 0, x["n"], *x["levels"],
                      x["page"]["demonym"] if x["page"] else "", " ".join(x["colours"]), nat_place(x["page"]) if x["page"] else ""] for x in rows]}
    data_json = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    text = (f"\U0001F393 {title}: {lead_names} {'opens' if len(leaders) == 1 else 'open'} {first['n']} of {total} funded scholarships, "
            f"the most of any passport. Where is yours?")
    regions = "".join(f"<option>{e(r)}</option>" for r in PASSPORT_REGIONS)
    eu = [x for x in rows if x["country"] in ELIGIBILITY["groups"]["eu"]["countries"]]
    low, high = min(x["n"] for x in eu), max(x["n"] for x in eu)
    us, gb = ix["by"]["United States"], ix["by"]["United Kingdom"]
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("for/", "By nationality"), ("", "Passport index")])}
<div class="eyebrow-s">{len(rows)} passports \u00b7 {e(LAST_CHECK)}</div>
<h1 class="spi-h1">{e(title)}</h1></div>
<div class="layout">
<section class="spi-tool" aria-label="Look up a passport">
<div class="spi-pick"><label for="spi-a">Your passport<select id="spi-a">{passport_options().replace(f'value="{first["slug"]}"', f'value="{first["slug"]}" selected')}</select></label>
<label for="spi-b" id="spi-b-box" hidden>Compare with<select id="spi-b"><option value="">Choose a passport</option></select></label>
{share_box(PASSPORT_PATH, title, text)}</div>
<div class="spi-cards">{card(first)}<article class="spi-card" id="spi-card-b" hidden></article></div>
</section>
<h2 class="section-title">Scholarships open to each passport</h2>
<div class="spi-map-box"><div class="spi-map" id="spi-map" role="group" aria-label="Every passport on a map, one tile each">{tiles}</div></div>
<div class="spi-tip" id="spi-tip" hidden></div>
<h2 class="section-title">First in each region</h2>
<div class="table-wrap spi-regions"><table class="data"><thead><tr><th scope="col">Region</th><th scope="col">Passport</th><th scope="col">Open</th><th scope="col">World rank</th></tr></thead>
<tbody>{"".join(leader(r) for r in PASSPORT_REGIONS)}</tbody></table></div>
{ad_bay("between", wide=True)}
<h2 class="section-title" id="ranking">The full ranking</h2>
<div class="spi-find" id="spi-find" hidden><label class="sr" for="spi-q">Find a country</label><input type="search" id="spi-q" placeholder="Find a country" autocomplete="off" maxlength="40">
<label class="sr" for="spi-r">Region</label><select id="spi-r"><option value="">Every region</option>{regions}</select></div>
<div class="table-wrap spi-full"><table class="data" id="spi-table"><thead><tr><th scope="col">Rank</th><th scope="col">Passport</th><th scope="col">Open, of {total}</th>{"".join(f'<th scope="col" class="lv">{e(lv)}, of {n}</th>' for lv, n in zip(LEVELS, ix["levels"]))}</tr></thead>
<tbody>{"".join(tr(x) for x in rows)}</tbody></table></div>
<p class="spi-none" id="spi-none" hidden>No passport matches.</p>
<div class="spi-more"><button type="button" class="btn btn-line" id="spi-all" hidden>Show all {len(rows)}</button>
<a class="btn btn-line" href="{root}data/scholarship-passport-index.csv" download>Download the table</a></div>
<div class="prose">
<h2>Why African passports lead</h2>
<p>{ix["africa_only"]} of the {total} are kept for African citizens, from the Mastercard Foundation Scholars Program to the Pan African University. Many African countries are also on the country lists of awards such as Chevening, the Commonwealth Scholarships and Belgium's VLIR-UOS.</p>
<h2>Why European Union passports come last</h2>
<p>EU citizens can apply for {low} to {high}. {ix["no_eu"]} of the {total} leave them out, and most of those are tuition awards for students charged the higher non-EU fee. An EU citizen pays the local fee at a public university in another EU country, so there is less to waive.</p>
<h2>Where the United States and the United Kingdom rank</h2>
<p>The United States is {passport_place(us)} with {us["n"]} and the United Kingdom {passport_place(gb)} with {gb["n"]}. Citizens of both can use the awards open to every nationality, but few of the ones limited to certain countries.</p>
</div>
</div></div>
<script type="application/json" id="spi-data">{data_json}</script>"""
    (OUT / "data").mkdir(parents=True, exist_ok=True)
    csv_rows = [["rank", "passport", "iso2", "region", "open", "counted", "bachelors", "masters", "phd"]]
    csv_rows += [[x["rank"], x["country"], x["code"], x["region"], x["n"], total, *x["levels"]] for x in rows]
    (OUT / "data" / "scholarship-passport-index.csv").write_text(
        "\ufeff" + "".join(",".join(str(v) for v in row) + "\n" for row in csv_rows), encoding="utf-8", newline="\n")
    LASTMOD[PASSPORT_PATH] = DATES.get("routes")
    desc = search_description(None, f"{lead_names} ranks first with {first['n']} of {total} funded scholarships open to its citizens. See where your passport "
                                    f"ranks among {len(rows)}, and compare two.", PASSPORT_PATH)
    dataset = {"@context": "https://schema.org", "@type": "Dataset", "name": title, "url": BASE + PASSPORT_PATH,
               "description": f"{len(rows)} passports ranked by how many of {total} funded scholarships and tuition-free universities their holders "
                              f"may apply for, with counts for bachelor's, master's and PhD programmes.",
               "creator": {"@type": "Organization", "name": SITE, "url": BASE}, "isAccessibleForFree": True, "dateModified": LASTMOD[PASSPORT_PATH],
               "license": {"@type": "CreativeWork", "name": f"{SITE} terms of use", "url": BASE + "terms/"},
               "spatialCoverage": "World", "variableMeasured": "Scholarships open to each nationality",
               "distribution": [{"@type": "DataDownload", "encodingFormat": "text/csv", "contentUrl": BASE + "data/scholarship-passport-index.csv"}]}
    write(PASSPORT_PATH, page(PASSPORT_PATH, f"{title}: {len(rows)} passports ranked", desc, body, root=root, nav=PASSPORT_PATH,
                              og_image=share_image("passport-index"), scripts=[asset(root, "passport.js")],
                              jsonld=[breadcrumb_ld([("", "Home"), ("for/", "By nationality"), (PASSPORT_PATH, title)]), dataset]))


# ---------------------------------------------------------------- deadlines widget for other websites

WIDGET_CSS = """:root{--bg:#FFFFFF;--line:#D3DAE5;--text:#14213A;--dim:#5E6E87;--brass:#8C6414;--soon:#A55A00;--wash:rgba(140,100,20,.06)}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#0B1322;--line:#243450;--text:#E9EEF7;--dim:#A4B4CC;--brass:#D7A94C;--soon:#EFA94A;--wash:rgba(215,169,76,.06)}}
:root[data-theme="dark"]{--bg:#0B1322;--line:#243450;--text:#E9EEF7;--dim:#A4B4CC;--brass:#D7A94C;--soon:#EFA94A;--wash:rgba(215,169,76,.06)}
*{box-sizing:border-box;margin:0;padding:0}
html,body{background:var(--bg);color:var(--text);font:14px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
.w{border:1px solid var(--line);border-radius:12px;overflow:hidden}
.hd{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;border-bottom:1px solid var(--line)}
.hd h1{font-size:15px;font-weight:700}
.hd p{font-size:12px;color:var(--dim)}
.brand{color:var(--text);display:block;flex:none}
.brand svg{height:24px;width:auto;display:block}
ol{list-style:none}
li a{display:flex;justify-content:space-between;gap:12px;padding:10px 14px;border-bottom:1px solid var(--line);color:inherit;text-decoration:none}
li a:hover,li a:focus-visible{background:var(--wash);outline:none}
.nm{font-weight:600;display:block}
.mt{font-size:12px;color:var(--dim);display:block}
.dl{text-align:right;flex:none;font-variant-numeric:tabular-nums}
.dl b{display:block;color:var(--soon);font-size:13px}
.dl small{font-size:12px;color:var(--dim)}
.empty{padding:16px 14px;color:var(--dim)}
.ft{display:flex;justify-content:space-between;gap:12px;padding:10px 14px;font-size:12.5px;font-weight:600}
.ft a{color:var(--brass);text-decoration:none}
.ft a:hover{text-decoration:underline}"""

WIDGET_JS = """(function(){var C=window.DS_C,R=window.DS_R,B=window.DS_B,p;try{p=new URLSearchParams(location.search)}catch(e){return}
var nat=p.get("nat")||"",ni=C.indexOf(nat),n=Math.min(Math.max(parseInt(p.get("n"),10)||6,1),20),th=p.get("theme");
if(th==="dark"||th==="light")document.documentElement.setAttribute("data-theme",th);
var M=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"],today=new Date();today.setHours(0,0,0,0);
var rows=[];R.forEach(function(r){if(ni>=0){if(r.k)return;if(r.o&&r.o.indexOf(ni)<0)return;if(r.x&&r.x.indexOf(ni)>=0)return}
for(var i=0;i<r.d.length;i++){var t=new Date(r.d[i]+"T00:00:00");if(t>=today){rows.push({r:r,t:t});return}}});
rows.sort(function(a,b){return a.t-b.t||(a.r.n<b.r.n?-1:1)});rows=rows.slice(0,n);
var tag="utm_source=widget&utm_medium=embed",ol=document.getElementById("list");ol.textContent="";
function el(k,c,t){var x=document.createElement(k);if(c)x.className=c;if(t!=null)x.textContent=t;return x}
rows.forEach(function(w){var r=w.r,days=Math.round((w.t-today)/864e5),li=el("li"),a=el("a");
a.href=B+"routes/"+r.s+"/?"+tag;a.target="_blank";a.rel="noopener";
var l=el("span");l.appendChild(el("span","nm",r.n));l.appendChild(el("span","mt",r.f+" "+r.c));
var d=el("span","dl");d.appendChild(el("b",null,(r.q?"\\u2248 ":"")+M[w.t.getMonth()]+" "+w.t.getDate()));
d.appendChild(el("small",null,days===0?"today":"in "+days+" day"+(days===1?"":"s")));
a.appendChild(l);a.appendChild(d);li.appendChild(a);ol.appendChild(li)});
if(!rows.length)ol.appendChild(el("li","empty","No confirmed deadlines right now."));
if(ni>=0)document.getElementById("sub").textContent="Open to applicants from "+nat;
var all=document.getElementById("all");all.href=B+"scholarships/"+(ni>=0?"?nat="+encodeURIComponent(nat)+"&":"?")+tag})();"""


def widget_data(routes):
    countries = ELIGIBILITY.get("countries", [])
    idx = {c: i for i, c in enumerate(countries)}
    out = []
    for r in routes:
        if r.get("rolling") or r.get("varies") or r.get("tbc") or not r.get("deadlines"):
            continue
        dates = sorted({dt.date(int(d["y"]), int(d["m"]), int(d["d"])) for d in (r.get("rounds") or r["deadlines"])})
        item = {"n": r["name"], "s": r["slug"], "f": r["flag"], "c": r["country"], "d": [d.isoformat() for d in dates]}
        if r.get("approx"):
            item["q"] = 1
        kind, names, _ = who_can_apply(r["slug"])
        if kind == "all":
            item["x"] = sorted(idx[c] for c in names if c in idx)
        elif kind == "only":
            item["o"] = sorted(idx[c] for c in names if c in idx)
        else:
            item["k"] = 1
        out.append(item)
    return countries, out


def build_widget(routes):
    """embed/deadlines/: a small page other websites put in an iframe. ?nat=<country> keeps the deadlines that
    country's citizens can apply for, ?n= sets how many (1-20), ?theme=dark|light overrides the reader's setting."""
    countries, items = widget_data(routes)
    upcoming = sorted(((d, it) for it in items if not it.get("k")
                       for d in [next((x for x in it["d"] if x >= TODAY.isoformat()), None)] if d), key=lambda x: (x[0], x[1]["n"]))[:6]
    tag = "utm_source=widget&amp;utm_medium=embed"
    lis = "".join(f'<li><a href="{BASE}routes/{it["s"]}/?{tag}" target="_blank" rel="noopener"><span><span class="nm">{e(it["n"])}</span>'
                  f'<span class="mt">{e(it["f"])} {e(it["c"])}</span></span><span class="dl"><b>{e(fmt_date(dt.date.fromisoformat(d), False))}</b></span></a></li>'
                  for d, it in upcoming)

    def js_json(x):
        return json.dumps(x, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html_text = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<meta name="robots" content="noindex">
<title>Scholarship deadlines · {SITE}</title>
<meta name="description" content="Fully funded scholarship deadlines, closing soonest, from {SITE}.">
<link rel="canonical" href="{BASE}embed/">
<style>{WIDGET_CSS}</style>
</head>
<body>
<div class="w" id="main">
<div class="hd"><div><h1>Scholarship deadlines</h1><p id="sub">Fully funded, closing soonest</p></div>
<a class="brand" href="{BASE}?{tag}" target="_blank" rel="noopener">{BRAND_LOGO}</a></div>
<ol id="list">{lis}</ol>
<div class="ft"><a id="all" href="{BASE}scholarships/?{tag}" target="_blank" rel="noopener">All scholarships →</a>
<a href="{e(APP_STORE_URL)}" target="_blank" rel="noopener">Get the iPhone app</a></div>
</div>
<script nonce="{NONCE}">window.DS_C={js_json(countries)};window.DS_R={js_json(items)};window.DS_B={js_json(BASE)};</script>
<script nonce="{NONCE}">{WIDGET_JS}</script>
</body>
</html>
"""
    NOINDEX.add("embed/deadlines/")
    write("embed/deadlines/", html_text)

    root = "../"
    options = "".join(f'<option value="{e(c)}">{e(c)}</option>' for c in countries)
    snippet = (f'<iframe src="{BASE}embed/deadlines/" width="100%" height="470" style="border:0;max-width:520px" '
               f'title="Scholarship deadlines from {SITE}" loading="lazy"></iframe>')
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "Add to your website")])}
<div class="eyebrow-s">Free widget</div>
<h1>Put live scholarship deadlines on your website</h1>
<p class="lede">Free for schools, universities and blogs. It updates itself every day.</p></div>
<div class="embed-tool">
<div class="embed-controls">
<label>Who is it for?<select id="emb-nat"><option value="">Every nationality</option>{options}</select></label>
<label>How many deadlines?<select id="emb-n"><option>4</option><option selected>6</option><option>8</option><option>10</option></select></label>
<label>Code to paste<textarea id="emb-code" rows="4" readonly>{e(snippet)}</textarea></label>
<button type="button" class="btn btn-primary" id="emb-copy">Copy code</button>
</div>
<div class="embed-preview"><iframe id="emb-frame" src="{root}embed/deadlines/" width="100%" height="470" style="border:0" title="Preview of the deadlines widget" loading="lazy"></iframe></div>
</div></div>
<script nonce="{NONCE}">(function(){{var nat=document.getElementById("emb-nat"),n=document.getElementById("emb-n"),code=document.getElementById("emb-code"),
frame=document.getElementById("emb-frame"),copy=document.getElementById("emb-copy"),base={js_json(BASE + "embed/deadlines/")};
function q(){{var p=[];if(nat.value)p.push("nat="+encodeURIComponent(nat.value));if(n.value!=="6")p.push("n="+n.value);return p.length?"?"+p.join("&"):""}}
function upd(){{var s=q(),h=Math.round(130+Number(n.value)*56);
var f=document.createElement("iframe"),at={{src:base+s,width:"100%",height:String(h),style:"border:0;max-width:520px",title:"Scholarship deadlines from {SITE}",loading:"lazy"}};
for(var k in at)f.setAttribute(k,at[k]);code.value=f.outerHTML;
frame.src="../embed/deadlines/"+s;frame.height=h}}
nat.addEventListener("change",upd);n.addEventListener("change",upd);
copy.addEventListener("click",function(){{code.select();var done=function(){{copy.textContent="Copied"}};
if(navigator.clipboard)navigator.clipboard.writeText(code.value).then(done,function(){{document.execCommand("copy");done()}});else{{document.execCommand("copy");done()}}}});}})();</script>"""
    LASTMOD["embed/"] = DATES.get("routes")
    write("embed/", page("embed/", "Free scholarship deadlines widget for your website",
                         "Add live, fully funded scholarship deadlines to a school, university or blog website. Free, filtered by nationality, updated every day.",
                         body, root=root, jsonld=[breadcrumb_ld([("", "Home"), ("embed/", "Add to your website")])]))


# ---------------------------------------------------------------- nationality pages in other languages

NAT_I18N = {}  # filled in main(): data/nationality_i18n.json, language code -> its words
I18N_KEYS = ("title", "eyebrow", "board", "only_head", "soon_head", "africa", "shut_head", "links_head", "due", "rolling", "tbc", "varies", "home", "by_nat", "note")
I18N_COUNTRY_KEYS = ("country", "subj", "people", "citizens", "from")


def load_nationality_i18n(nat_pages, routes):
    doc = json.loads((DATA / "nationality_i18n.json").read_text(encoding="utf-8"))
    have = {p["country"] for p in nat_pages}
    dests = {r["country"] for r in routes}
    levels = {lv for r in routes for lv in r["levels"]}

    def strings(x):
        if isinstance(x, str):
            yield x
        elif isinstance(x, dict):
            for v in x.values():
                yield from strings(v)
        elif isinstance(x, list):
            for v in x:
                yield from strings(v)
    for lang, L in doc.get("languages", {}).items():
        where = f"nationality_i18n.json: {lang}"
        if not re.fullmatch(r"[a-z]{2}", lang):
            fail(f"{where}: a language code is two lower-case letters")
        if any("<" in s or ">" in s for s in strings(L)):
            fail(f"{where}: text may not contain markup")
        gaps = [k for k in I18N_KEYS if not (L.get("t") or {}).get(k)]
        if gaps:
            fail(f"{where} has no text for {', '.join(gaps)}")
        if len(L.get("months") or []) != 12 or not all(x in (L.get("date") or "") for x in ("{d}", "{M}", "{y}")):
            fail(f"{where} needs 12 months and a date pattern with {{d}}, {{M}} and {{y}}")
        for c, f in (L.get("countries") or {}).items():
            if c not in have:
                fail(f"{where}: {c} has no English page in nationality_pages.json")
            missing = [k for k in I18N_COUNTRY_KEYS if not f.get(k)]
            if missing:
                fail(f"{where}: {c} has no {', '.join(missing)}")
        for label, need, got in (("destination", dests, L.get("dest") or {}), ("level", levels, L.get("levels") or {})):
            if need - set(got):
                fail(f"{where} has no translation for {label} {', '.join(sorted(need - set(got)))}")
    return doc.get("languages", {})


def i18n_fill(text, **kw):
    for k, v in kw.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def i18n_date(L, d):
    return i18n_fill(L["date"], d=d.day, M=L["months"][d.month - 1], y=d.year)


def i18n_row(r, root, L, extra=""):
    nd, days, status = next_deadline(r)
    if status in ("rolling", "tbc", "varies"):
        text, chip = L["t"][status], ("rolling" if status == "rolling" else "closed")
    else:
        text, chip = i18n_fill(L["t"]["due"], date=("≈ " if r.get("approx") else "") + i18n_date(L, nd)), status
    levels = " · ".join(L["levels"][lv] for lv in r["levels"])
    return (f'<a class="row" href="{root}routes/{r["slug"]}/"><div><div class="row-name">{e(r["name"])}</div>'
            f'<div class="row-meta">{e(r["flag"])} {e(L["dest"][r["country"]])} · {e(levels)}</div>'
            + (f'<div class="row-meta row-who">{e(extra)}</div>' if extra else "") + "</div>"
            f'<div class="row-side"><span class="chip {chip}">{e(text)}</span><span class="row-arrow">→</span></div></a>')


def nat_languages(country):
    return [(lang, L) for lang, L in NAT_I18N.items() if country in (L.get("countries") or {})]


def build_language_group_page(routes, nat_pages, lang, L):
    """/<lang>/for/: one page for the countries that share a language, each with its own part."""
    root = "../../"
    t, g = L["t"], L.get("group") or {}
    where = f"nationality_i18n.json: {lang}"
    if not all(g.get(k) for k in ("people", "only_head", "description")):
        fail(f"{where} has several countries, so it needs a group with people, only_head and description")
        return
    pages = [p for p in nat_pages if p["country"] in L["countries"]]
    name = lambda p: L["countries"][p["country"]]["country"]
    listed = "".join(i18n_row(r, root, L, ", ".join(name(p) for p in who)) for r, who in group_rows(routes, pages))
    parts = ""
    for p in pages:
        f, note = L["countries"][p["country"]], NAT_NOTES_I18N[lang][p["country"]]
        open_, only, shut, check = nationality_split(routes, p["country"])
        shut_all = left_out(shut, note)
        links = ", ".join(f'<a href="{e(u)}" target="_blank" rel="noopener">{e(domain(u))}</a>'
                          for u in {domain(u): u for _, u in reversed(NAT_NOTES[p["country"]]["links"])}.values())
        parts += f"""<section class="nat-part" id="{p["slug"]}">
<h2>{e(f["country"])}</h2>
<p><b>{e(note["intro"])}</b></p>
{note_sections(note, root, "h3")}
{f'<h3>{e(i18n_fill(t["shut_head"], **f))}</h3><p>' + ", ".join(f'<a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a>' for r in shut_all) + ".</p>" if shut_all else ""}
<p class="muted">{e(t["links_head"])}: {links}.</p>
<p><a class="btn btn-line" href="{root}scholarships/?nat={quote(p["country"])}">{e(i18n_fill(t["eyebrow"], n=len(open_), **f))} →</a></p>
</section>
"""
        write_moved(f"{lang}/for/{p['slug']}/", nat_lang_place(lang, p), i18n_fill(t["title"], **f), lang)
    title = i18n_fill(t["title"], people=g["people"])
    tr_guides = GUIDE_TRANSLATIONS.get(lang, {})
    guides_html = (f"<h2>{e(t['guides'])}</h2><ul>" + "".join(
        f'<li><a href="{root}{lang}/guides/{s}/">{e(x["title"])}</a></li>' for s, x in sorted(tr_guides.items())) + "</ul>") if tr_guides else ""
    picker = '<ul class="nat-index nat-jump">' + "".join(f'<li><a href="#{p["slug"]}">{e(name(p))}</a></li>' for p in pages) + "</ul>"
    path = f"{lang}/for/"
    body = f"""<div class="wrap" lang="{lang}"><div class="page-head"><nav class="crumbs" aria-label="Breadcrumb"><a href="{root}">{e(t["home"])}</a><span aria-hidden="true">›</span><a href="{root}for/">{e(t["by_nat"])}</a><span aria-hidden="true">›</span><span>{e(title)}</span></nav>
<h1>{e(title)}</h1>
<p class="muted lang-links">{e(t["note"])} <a href="{root}for/" hreflang="en" lang="en">English</a></p>
{picker}</div>
<div class="layout">
<h2 class="section-title">{e(g["only_head"])}</h2><div class="rows">{listed}</div>
{ad_bay("between", wide=True)}
<div class="prose">
{parts}
{guides_html}
</div></div></div>"""
    LASTMOD[path] = latest(DATES.get("routes"), NAT_RULES["as_of"], NAT_MERGED)
    write(path, page(path, search_title(g.get("title"), title, where), search_description(g["description"], "", where), body, root=root,
                     nav="for/", lang=lang, jsonld=[breadcrumb_ld([("", t["home"]), ("for/", t["by_nat"]), (path, title)])]))


def build_localized_nationality_pages(routes, nat_pages):
    for lang, L in NAT_I18N.items():
        if len(L.get("countries") or {}) > 1:
            build_language_group_page(routes, nat_pages, lang, L)
    for p in nat_pages:
        for lang, L in nat_languages(p["country"]):
            if len(L["countries"]) > 1:
                continue
            root = "../../../"
            t, f = L["t"], L["countries"][p["country"]]
            words = dict(f)
            note = NAT_NOTES_I18N[lang][p["country"]]
            open_, only, shut, check = nationality_split(routes, p["country"])
            n = len(open_)
            limited, soon, continent = country_rows(open_, only)
            only_html = (f'<h2 class="section-title">{e(i18n_fill(t["only_head"], **words))}</h2><div class="rows">'
                         + "".join(i18n_row(r, root, L) for r in limited) + "</div>") if limited else ""
            soon_html = (f'<h2 class="section-title">{e(t["soon_head"])}</h2><div class="rows">'
                         + "".join(i18n_row(r, root, L) for r in soon) + "</div>") if soon else ""
            continent_html = (f"<h2>{e(t['africa'])}</h2><p>" + ", ".join(
                f'<a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a>' for r in continent) + ".</p>") if continent else ""
            shut_all = left_out(shut, note)
            shut_html = (f"<h2>{e(i18n_fill(t['shut_head'], **words))}</h2><p>" + ", ".join(
                f'<a href="{root}routes/{r["slug"]}/">{e(r["name"])}</a>' for r in shut_all) + ".</p>") if shut_all else ""
            title = i18n_fill(t["title"], **words)
            tr_guides = GUIDE_TRANSLATIONS.get(lang, {})
            guides_html = (f"<h2>{e(t['guides'])}</h2><ul>" + "".join(
                f'<li><a href="{root}{lang}/guides/{s}/">{e(x["title"])}</a></li>' for s, x in sorted(tr_guides.items()))
                + "</ul>") if tr_guides else ""
            links_html = f"<h2>{e(t['links_head'])}</h2><ul>" + "".join(
                f'<li><a href="{e(u)}" target="_blank" rel="noopener">{e(domain(u))}</a></li>'
                for u in {domain(u): u for _, u in reversed(NAT_NOTES[p["country"]]["links"])}.values()) + "</ul>"
            board = f'{root}scholarships/?nat={quote(p["country"])}'
            path = f"{lang}/for/{p['slug']}/"
            crumbs_html = (f'<nav class="crumbs" aria-label="Breadcrumb"><a href="{root}">{e(t["home"])}</a>'
                           f'<span aria-hidden="true">›</span><a href="{root}for/">{e(t["by_nat"])}</a>'
                           f'<span aria-hidden="true">›</span><span>{e(title)}</span></nav>')
            body = f"""<div class="wrap" lang="{lang}"><div class="page-head">{crumbs_html}
<div class="eyebrow-s">{e(i18n_fill(t["eyebrow"], n=n, **words))}</div>
<h1>{e(title)}</h1>
<p class="lede">{e(note["intro"])}</p>
<p><a class="btn btn-primary" href="{board}">{e(t["board"])}</a></p>
<p class="muted lang-links">{e(t["note"])} <a href="{root}{nat_place(p)}" hreflang="en" lang="en">English</a></p></div>
<div class="layout">
<div class="prose">
{note_sections(note, root)}
</div>
{only_html}
{soon_html}
{ad_bay("between", wide=True)}
<div class="prose">
{continent_html}
{shut_html}
{guides_html}
{links_html}
</div></div></div>"""
            desc = search_description(None, note["intro"], path)
            LASTMOD[path] = latest(DATES.get("routes"), NAT_RULES["as_of"])
            write(path, page(path, search_title(None, title, path), desc, body, root=root, nav="for/", lang=lang,
                             jsonld=[breadcrumb_ld([("", t["home"]), ("for/", t["by_nat"]), (path, title)])]))


# ---------------------------------------------------------------- guides in other languages

GUIDE_I18N_KEYS = ("guides", "updated", "min_read", "on_page", "faq_head", "translated")
GUIDE_TRANSLATIONS = {}  # filled in main(): language code -> {slug: translated guide}


def load_guide_translations(guides):
    """content/guides/<lang>/<slug>.html: a translation of the English guide with the same slug. Its front matter
    says which English edition it translates ('source_updated'); when the English guide is updated after that, the
    build stops until the translation is brought up to date, so a translation never keeps a fact the English page
    has corrected."""
    english = {g["slug"]: g for g in guides}
    out = {}
    for folder in sorted(p for p in (CONTENT / "guides").iterdir() if p.is_dir()):
        lang = folder.name
        where = f"content/guides/{lang}"
        if lang not in NAT_I18N:
            fail(f"{where}: {lang} is not a language in nationality_i18n.json")
            continue
        gaps = [k for k in GUIDE_I18N_KEYS if not NAT_I18N[lang]["t"].get(k)]
        if gaps:
            fail(f"nationality_i18n.json: {lang} has no text for {', '.join(gaps)}")
            continue
        for g in load_html_docs(f"guides/{lang}"):
            src = english.get(g["slug"])
            if not src:
                fail(f"{where}/{g['slug']}.html matches no English guide")
                continue
            if g.get("source_updated") != src.get("updated"):
                fail(f"{where}/{g['slug']}.html translates the English guide of {g.get('source_updated')}, but the English "
                     f"guide was updated {src.get('updated')}; update the translation and its source_updated")
            if not g.get("updated"):
                fail(f"{where}/{g['slug']}.html: front matter needs 'updated'")
            out.setdefault(lang, {})[g["slug"]] = g
    return out


def guide_languages(slug):
    return [(lang, NAT_I18N[lang], docs[slug]) for lang, docs in GUIDE_TRANSLATIONS.items() if slug in docs]


def guide_alternates(slug):
    langs = guide_languages(slug)
    if not langs:
        return ""
    links = [("en", f"{BASE}guides/{slug}/"), ("x-default", f"{BASE}guides/{slug}/")]
    links += [(lang, f"{BASE}{lang}/guides/{slug}/") for lang, _, _ in langs]
    return "".join(f'<link rel="alternate" hreflang="{h}" href="{e(u)}">\n' for h, u in links)


def guide_lang_links(slug, root):
    langs = guide_languages(slug)
    return ('<p class="muted lang-links">' + " · ".join(
        f'<a href="{root}{lang}/guides/{slug}/" hreflang="{lang}" lang="{lang}">{e(L["name"])}</a>' for lang, L, _ in langs)
        + "</p>") if langs else ""


def build_guide_translations(guides):
    english = {g["slug"]: g for g in guides}
    for lang, docs in GUIDE_TRANSLATIONS.items():
        L = NAT_I18N[lang]
        t = L["t"]
        for slug, g in docs.items():
            root = "../../../"
            path = f"{lang}/guides/{slug}/"
            body, toc = add_heading_ids(g["body"].replace("{{root}}", root))
            body = body.replace("<!--ad-->", ad_bay("article"))
            faq = g.get("faq") or []
            if not all(isinstance(q, dict) and isinstance(q.get("q"), str) and isinstance(q.get("a"), str)
                       and q["q"].strip() and q["a"].strip() for q in faq):
                fail(f"content/guides/{lang}/{slug}.html: each 'faq' item needs plain-text 'q' and 'a'")
                faq = []
            if faq:
                body += (f'<h2 id="faq">{e(t["faq_head"])}</h2>'
                         + "".join(f"<h3>{e(q['q'])}</h3><p>{e(q['a'])}</p>" for q in faq))
                toc.append(("faq", t["faq_head"]))
            # Japanese and Chinese have no spaces between words: about 500 characters a minute
            mins = max(1, round(len(re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", body))) / 500) if lang in ("ja", "zh")
                       else round(words(body) / 220))
            toc_html = (f'<nav class="toc" aria-label="{e(t["on_page"])}"><p>{e(t["on_page"])}</p><ol>' +
                        "".join(f'<li><a href="#{hid}">{e(x)}</a></li>' for hid, x in toc) + "</ol></nav>") if len(toc) >= 4 else ""
            crumbs_html = (f'<nav class="crumbs" aria-label="Breadcrumb"><a href="{root}">{e(t["home"])}</a>'
                           f'<span aria-hidden="true">›</span><a href="{root}guides/">{e(t["guides"])}</a>'
                           f'<span aria-hidden="true">›</span><span>{e(g["title"])}</span></nav>')
            others = [(s, x) for s, x in sorted(docs.items(), key=lambda kv: english[kv[0]].get("order", 99)) if s != slug]
            more = ('<div class="tiles">' + "".join(
                f'<a class="tile" href="{root}{lang}/guides/{s}/"><span class="tile-kicker">{e(x.get("kicker", ""))}</span>'
                f'<h3>{e(x["title"])}</h3><p>{e(x["description"])}</p></a>' for s, x in others) + "</div>") if others else ""
            updated = i18n_fill(t["updated"], date=i18n_date(L, dt.date.fromisoformat(g["updated"])))
            html_body = f"""<div class="wrap" lang="{lang}"><div class="page-head">{crumbs_html}
<div class="eyebrow-s">{e(g.get("kicker", ""))}</div><h1>{e(g["title"])}</h1><p class="lede">{e(g["description"])}</p>
<div class="byline"><span><b>{SITE}</b></span><span>{e(updated)}</span><span>{e(i18n_fill(t["min_read"], n=mins))}</span></div>
<div class="head-share">{share_box(path, g["title"], g["title"], "guide")}</div>
<p class="muted lang-links">{e(t["translated"])} <a href="{root}guides/{slug}/" hreflang="en" lang="en">English</a></p></div>
<div class="layout has-rail"><div><article class="prose">{toc_html}{body}</article>
<div class="prose" style="margin-top:8px">{more}</div></div><aside class="rail" aria-label="Advertisements">{ad_bay("rail")}</aside></div></div>"""
            ld = [breadcrumb_ld([("", t["home"]), ("guides/", t["guides"]), (path, g["title"])]),
                  {"@context": "https://schema.org", "@type": "Article", "headline": g["title"], "description": g["description"],
                   "inLanguage": lang, "dateModified": g["updated"], "datePublished": g["updated"],
                   "author": author_ld(), "publisher": {"@type": "Organization", "name": SITE, "url": BASE},
                   "mainEntityOfPage": BASE + path, "translationOfWork": {"@id": BASE + f"guides/{slug}/"}}]
            if faq:
                ld.append({"@context": "https://schema.org", "@type": "FAQPage", "inLanguage": lang,
                           "mainEntity": [{"@type": "Question", "name": q["q"], "acceptedAnswer": {"@type": "Answer", "text": q["a"]}}
                                          for q in faq]})
            LASTMOD[path] = g["updated"]
            where = f"content/guides/{lang}/{slug}.html"
            og_image, og_photo = share_photo("guide", slug)
            write(path, page(path, search_title(g.get("meta_title"), g["title"], where),
                             search_description(g.get("meta_description"), g["description"], where), html_body, root=root,
                             nav="guides/", jsonld=ld, og_type="article", og_image=og_image, og_photo=og_photo, lang=lang,
                             extra_head=guide_alternates(slug)))


# ---------------------------------------------------------------- partners

PARTNERS = []  # filled in main(): data/partners.json


def load_partners():
    doc = json.loads((DATA / "partners.json").read_text(encoding="utf-8"))
    out = []
    for p in doc.get("partners", []):
        where = f"partners.json: {p.get('slug')}"
        missing = [f for f in ("slug", "name", "logo", "tagline", "link", "cta", "intro", "page", "title", "eyebrow",
                                "description") if not p.get(f)]
        if missing:
            fail(f"{where} needs {', '.join(missing)}")
            continue
        if not URL_RE.match(p["link"]):
            fail(f"{where}: link must be a plain https:// URL")
        if not (SRC / "assets" / p["logo"]).exists():
            fail(f"{where}: src/assets/{p['logo']} is missing")
        for x in p.get("points", []):
            if not (x.get("h") and x.get("text") and URL_RE.match(x.get("source") or "")):
                fail(f"{where}: each point needs h, text and a plain https:// source")
        if not re.fullmatch(r"[a-z0-9-]+", p["page"]) or "partner" in p["page"]:
            fail(f"{where}: page is a plain slug, without the word partner (it shows when the page is shared)")
        if p.get("share_image") and not (SRC / "assets" / p["share_image"]).exists():
            fail(f"{where}: src/assets/{p['share_image']} is missing")
        texts = [p.get(f) or "" for f in ("name", "tagline", "cta", "intro", "title", "eyebrow", "description")]
        texts += [x.get(f) or "" for x in p.get("points", []) for f in ("h", "text")]
        if any("<" in t or ">" in t for t in texts):
            fail(f"{where}: text may not contain markup")
        out.append(p)
    return out


def partner_logo(p, root, big=False):
    return (f'<span class="partner-logo{" big" if big else ""}"><img src="{asset(root, p["logo"])}" alt="{e(p["name"])}" '
            f'width="{160 if big else 110}" height="{36 if big else 25}" loading="lazy"></span>')


def partner_card(p, root):
    return (f'<a class="partner-card" href="{root}{p["page"]}/">{partner_logo(p, root)}'
            f'<span class="partner-text"><b>{e(p["tagline"])}</b></span><span class="partner-go">See the offer →</span></a>')


def partner_strip(root):
    """The home page's small card for each partner, below What's new, under a small Partners heading."""
    if not PARTNERS:
        return ""
    return ('<section class="lp-section wrap partner-strip" aria-labelledby="partners-h">'
            f'<p class="partner-strip-h" id="partners-h"><a href="{root}partners/">Partners</a></p>'
            + "".join(partner_card(p, root) for p in PARTNERS) + "</section>")


def build_partners():
    """Each partner's offer has its own page (shared without the word partner in its address or preview);
    /partners/ lists them."""
    photos = json.loads((DATA / "route_photos.json").read_text(encoding="utf-8"))
    for p in PARTNERS:
        root = "../"
        path = f"{p['page']}/"
        # each point keeps its source in partners.json; on the page every way into the partner's site is our partner link
        points = "".join(f'<li><b>{e(x["h"])}.</b> {e(x["text"])}</li>' for x in p.get("points", []))
        body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", p["name"])])}
<div class="eyebrow-s">{e(p["eyebrow"])}</div>
<h1>{e(p["title"])}</h1>
<p class="lede">{e(p["intro"])}</p></div>
<div class="prose"><article class="partner-panel" id="{e(p["slug"])}">
<div class="partner-head">{partner_logo(p, root, big=True)}<div><h2>{e(p["name"])}</h2><p class="muted">{e(p["tagline"])}</p></div></div>
<ul class="partner-points">{points}</ul>
<div class="partner-cta"><a class="btn btn-primary" href="{e(p["link"])}" target="_blank" rel="sponsored noopener">{e(p["cta"])} →</a>{share_box(path, p["title"], p["title"], "page")}</div>
</article></div></div>"""
        og_image = BASE + "assets/" + p["share_image"] if p.get("share_image") else None
        og_photo = photos.get(p.get("photo", ""))
        LASTMOD[path] = DATES.get("routes")
        write(path, page(path, search_title(None, p["title"], f"partners.json: {p['slug']}"),
                         search_description(None, p["description"], f"partners.json: {p['slug']}"), body, root=root,
                         og_image=og_image, og_photo=og_photo,
                         jsonld=[breadcrumb_ld([("", "Home"), (path, p["name"])])]))
    root = "../"
    body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", "Partners")])}
<div class="eyebrow-s">Partners</div>
<h1>Partners</h1>
<p class="lede">Services for the step after your admission letter.</p></div>
<div class="partner-list">{"".join(partner_card(p, root) for p in PARTNERS)}</div></div>"""
    LASTMOD["partners/"] = DATES.get("routes")
    if len(PARTNERS) < 3:  # one card is too little to be a search result of its own; the offer page is indexed
        NOINDEX.add("partners/")
    write("partners/", page("partners/", "Partners for students going abroad",
                            "Services for international students after the admission letter: Fintiba's blocked account and health insurance for Germany.",
                            body, root=root, nav="partners/", noindex=len(PARTNERS) < 3,
                            jsonld=[breadcrumb_ld([("", "Home"), ("partners/", "Partners")])]))


# ---------------------------------------------------------------- language button

LANG_GROUPS = {}  # path -> {language code: path} for every page that exists in more than one language, filled in main()
GLOBE = ('<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
         'stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/>'
         '<path d="M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18z"/></svg>')


def link_language_groups(nat_pages):
    groups = []
    for g in NAT_GROUPS:
        here = [(lang, p) for p in nat_pages if p["group"] == g["slug"] for lang, _ in nat_languages(p["country"])]
        LANG_GROUPS[f"for/{g['slug']}/"] = {"en": f"for/{g['slug']}/", **{lang: nat_lang_place(lang, p).split("#")[0] for lang, p in here}}
        for lang, p in here:
            path = nat_lang_place(lang, p).split("#")[0]
            LANG_GROUPS[path] = {"en": "for/" if path == f"{lang}/for/" else nat_place(p), lang: path}
    slugs = {s for docs in GUIDE_TRANSLATIONS.values() for s in docs}
    for s in slugs:
        groups.append({"en": f"guides/{s}/", **{lang: f"{lang}/guides/{s}/" for lang, _, _ in guide_languages(s)}})
    for g in groups:
        for path in g.values():
            LANG_GROUPS[path] = g


def lang_button(path, root, lang):
    """The globe beside the theme button: every language, opening this page's own translation when it has one and
    otherwise the page that lists what exists in that language."""
    if not NAT_I18N:
        return ""
    group = LANG_GROUPS.get(path, {})
    names = [("en", "English")] + [(code, L["name"]) for code, L in NAT_I18N.items()]
    items = ""
    for code, name in names:
        href = root + (group.get(code) or ("" if code == "en" else f"{code}/"))
        cur = ' aria-current="true"' if code == lang else ""
        items += f'<li><a href="{href or "./"}" hreflang="{code}" lang="{code}"{cur}>{e(name)}</a></li>'
    return (f'<details class="lang-menu"><summary class="lang-btn" aria-label="Language" title="Language">{GLOBE}'
            f'<span class="lang-code">{lang.upper()}</span></summary>'
            f'<div class="lang-panel"><ul>{items}</ul></div></details>')


def build_language_indexes(nat_pages):
    """/<lang>/: what exists in that language, for the language button to open."""
    for lang, L in NAT_I18N.items():
        t = L["t"]
        if not t.get("index_lede"):
            fail(f"nationality_i18n.json: {lang} has no index_lede")
            continue
        root = "../"
        nat = "".join(f'<li><a href="{nat_lang_place(lang, p)[len(lang) + 1:]}">{e(i18n_fill(t["title"], **L["countries"][p["country"]]))}</a></li>'
                      for p in nat_pages if p["country"] in (L.get("countries") or {}))
        guides = "".join(f'<li><a href="guides/{s}/">{e(g["title"])}</a></li>'
                         for s, g in sorted(GUIDE_TRANSLATIONS.get(lang, {}).items()))
        body = f"""<div class="wrap" lang="{lang}"><div class="page-head">
<div class="eyebrow-s">DegreeStep</div>
<h1>{e(L["name"])}</h1>
<p class="lede">{e(t["index_lede"])}</p>
<p class="muted lang-links"><a href="{root}" hreflang="en" lang="en">English</a></p></div>
<div class="prose">{f'<h2>{e(t["by_nat"])}</h2><ul>{nat}</ul>' if nat else ''}{f'<h2>{e(t["guides"])}</h2><ul>{guides}</ul>' if guides else ''}</div></div>"""
        path = f"{lang}/"
        NOINDEX.add(path)
        write(path, page(path, f"DegreeStep: {L['name']}", search_description(None, t["index_lede"], path), body,
                         root=root, lang=lang, noindex=True))


def build_static_pages(pages):
    for p in pages:
        root = "../"
        body = p["body"].replace("{{root}}", root).replace("{{email}}", e(CONFIG["contact_email"])) \
            .replace("{{site}}", e(SITE)).replace("{{base}}", e(BASE))
        html_body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("", p["title"])])}
<h1>{e(p["title"])}</h1>{f'<p class="lede">{e(p["lede"])}</p>' if p.get("lede") else ""}
<div class="byline"><span>Last updated <b>{e(fmt_date(dt.date.fromisoformat(p["updated"])))}</b></span></div></div>
<div class="layout"><article class="prose">{body}</article></div></div>"""
        LASTMOD[f"{p['slug']}/"] = p.get("updated")
        where = f"content/pages/{p['slug']}.html"
        if p.get("noindex"):
            NOINDEX.add(f"{p['slug']}/")
        write(f"{p['slug']}/", page(f"{p['slug']}/", search_title(None, p["title"], where),
                                     search_description(p["description"], "", where), html_body, root=root,
                                     nav=f"{p['slug']}/" if p["slug"] == "about" else None, ads=p.get("ads", False),
                                     noindex=bool(p.get("noindex"))))


def build_retired_routes(routes):
    """content/retired/<slug>.json: a scheme that has closed keeps its old address, so people (and search engines)
    who still look for it learn what happened and where to go instead, rather than meeting a 404."""
    live = {r["slug"] for r in routes}
    for path in sorted((CONTENT / "retired").glob("*.json")):
        slug, p = path.stem, json.loads(path.read_text(encoding="utf-8"))
        where = f"content/retired/{slug}.json"
        if slug in live:
            fail(f"{where}: '{slug}' is a live route; a retired page would overwrite it")
            continue
        root = "../../"
        html_body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("routes/", "Routes"), ("", p["name"])])}
<div class="eyebrow-s">{e(p.get("flag", ""))} Closed</div>
<h1>{e(p["title"])}</h1><p class="lede">{e(p["lede"])}</p>
<div class="byline"><span>By <b>{author_link(root)}</b></span><span>Reviewed <b>{e(fmt_date(dt.date.fromisoformat(p["reviewed"])))}</b></span></div></div>
<div class="layout"><article class="prose">{p["body"].replace("{{root}}", root)}
<h2>Sources</h2><ul>{"".join(f'<li><a href="{e(s["url"])}" target="_blank" rel="noopener">{e(s["title"])}</a></li>' for s in p["sources"])}</ul>
</article></div></div>"""
        LASTMOD[f"routes/{slug}/"] = p["reviewed"]
        write(f"routes/{slug}/", page(f"routes/{slug}/", search_title(p.get("meta_title"), p["title"], where),
                                      search_description(p["description"], "", where), html_body, root=root, nav="routes/",
                                      jsonld=[breadcrumb_ld([("", "Home"), ("routes/", "Routes"), (f"routes/{slug}/", p["name"])])],
                                      og_type="article"))


def build_author(guides, countries):
    root = "../../"
    a = AUTHOR
    body = a["body"].replace("{{root}}", root).replace("{{site}}", e(SITE))
    listed = ('<h2>Guides by ' + e(a["name"].split()[0]) + '</h2><ul>'
              + "".join(f'<li><a href="{root}guides/{g["slug"]}/">{e(g["title"])}</a></li>' for g in guides)
              + "".join(f'<li><a href="{root}countries/{slug}/">{e(c["title"])}</a></li>' for slug, c in countries) + "</ul>")
    html_body = f"""<div class="wrap"><div class="page-head">{crumbs(root, [("about/", "About"), ("", a["name"])])}
<h1>{e(a["name"])}</h1><p class="lede">{e(a["role"])}</p>
<div class="byline"><span>Last updated <b>{e(fmt_date(dt.date.fromisoformat(a["updated"])))}</b></span></div></div>
<div class="layout"><article class="prose">{body.replace("<!--guides-->", listed) if "<!--guides-->" in body else body + listed}</article></div></div>"""
    person = dict(author_ld(), jobTitle=a["role"], worksFor={"@type": "Organization", "name": SITE, "url": BASE})
    LASTMOD[a["path"]] = a["updated"]
    write(a["path"], page(a["path"], f'{a["name"]}, {a["role"]}', a["description"], html_body, root=root, nav="about/", ads=False,
                          jsonld=[breadcrumb_ld([("", "Home"), ("about/", "About"), (a["path"], a["name"])]),
                                  {"@context": "https://schema.org", "@type": "ProfilePage", "dateModified": a["updated"],
                                   "mainEntity": person}]))


def build_404():
    body = f"""<div class="wrap center" style="padding:80px 0 64px"><div class="big404">404</div>
<h1 style="font-family:var(--serif);font-weight:400;font-size:32px;margin-top:12px">This gate doesn't exist</h1>
<p class="lede" style="margin:14px auto 28px">The page may have moved when a route was renamed. Try the full list or the scholarship board.</p>
<p><a class="btn btn-primary" href="{BASE}routes/">All funded routes</a> <a class="btn btn-line" href="{BASE}scholarships/">Scholarship board</a></p></div>"""
    # served at any depth, so links and assets are absolute
    text = page("404.html", "Page not found", "The page you were looking for isn't on DegreeStep; try the full list of funded routes or the live deadline board.",
                body, root=BASE, noindex=True, ads=False)
    write("404.html", text)


def write_meta_files(routes):
    # data files for the live board — only the fields the page uses
    keep = ("name", "slug", "flag", "country", "region", "kind", "scope", "types", "levels", "fields", "funding",
            "deadline", "deadlines", "rounds", "depends", "opens", "approx", "rolling", "tbc", "varies", "only_at", "link", "last_verified")
    slim = [{k: r[k] for k in keep if k in r} for r in ROUTES]
    # who can apply, as positions in SCHOLAR_COUNTRIES: x = everyone except these, o = only these, c = check, with why
    order = {name: i for i, name in enumerate(ELIGIBILITY["countries"])}
    for s in slim:
        kind, names, rule = who_can_apply(s["slug"])
        idx = sorted(order[n] for n in names)
        s["open"] = {"x": idx} if kind == "all" else {"o": idx} if kind == "only" else {"c": rule.get("check", "")}
    (OUT / "data").mkdir(parents=True, exist_ok=True)
    (OUT / "data" / "data.js").write_text("window.SCHOLAR_DATA = " + json.dumps(slim, ensure_ascii=False).replace("</", "<\\/") + ";\n", encoding="utf-8")
    (OUT / "data" / "countries.js").write_text("window.SCHOLAR_COUNTRIES = " + json.dumps(ELIGIBILITY["countries"], ensure_ascii=False) + ";\n",
                                               encoding="utf-8")
    (OUT / "data" / "schools.js").write_text("window.SCHOLAR_SCHOOLS = " + json.dumps(SCHOOLS, ensure_ascii=False).replace("</", "<\\/") + ";\n", encoding="utf-8")
    # each page's own last change, never the build date: Google ignores sitemap dates that are not accurate
    urls = "".join(f"<url><loc>{e(BASE + p)}</loc>" + (f"<lastmod>{LASTMOD[p]}</lastmod>" if LASTMOD.get(p) else "") + "</url>\n"
                   for p in PAGES if (p.endswith("/") or p == "") and p not in NOINDEX)
    (OUT / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                     + urls + "</urlset>\n", encoding="utf-8")
    (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {BASE}sitemap.xml\n", encoding="utf-8")
    shutil.copy2(SRC / "assets" / "favicon.ico", OUT / "favicon.ico")  # browsers and crawlers ask for /favicon.ico
    indexnow_key = (CONFIG.get("indexnow") or {}).get("key")
    if indexnow_key:
        (OUT / f"{indexnow_key}.txt").write_text(indexnow_key, encoding="utf-8")  # proves to IndexNow that the site owns the key
    client = adsense_client()
    if client:
        # AdSense reads ads.txt; AdMob reads app-ads.txt for the DegreeStep app. Same account, same Google line.
        line = f"google.com, {client.replace('ca-', '')}, DIRECT, f08c47fec0942fa0\n"
        # Ezoic's sellers join ours once Ezoic serves a list for the site (GitHub Pages cannot redirect ads.txt,
        # so the daily deploy copies it, the method Ezoic's docs give for automated updates)
        ezoic = [ln for ln in ezoic_ads_txt() if ln.lower() != line.strip().lower()]
        (OUT / "ads.txt").write_text(line + "".join(ln + "\n" for ln in dict.fromkeys(ezoic)), encoding="utf-8")
        # the app's AdMob bidding partners (OpenX since 4 Nov 2026) only buy when app-ads.txt names them
        sellers = [s.strip() for s in (CONFIG.get("app_ads_txt") or {}).get("sellers", [])]
        for s in sellers:
            if not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}, [A-Za-z0-9-]+, (DIRECT|RESELLER)(, [a-z0-9]+)?$", s):
                fail(f"site.json app_ads_txt.sellers: {s!r} is not an app-ads.txt line (domain, account, DIRECT|RESELLER, cert)")
        (OUT / "app-ads.txt").write_text(line + "".join(s + "\n" for s in sellers), encoding="utf-8")
    (OUT / ".well-known").mkdir(exist_ok=True)
    expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=365)).strftime("%Y-%m-%dT00:00:00Z")
    (OUT / ".well-known" / "security.txt").write_text(
        f"Contact: mailto:{CONFIG['contact_email']}\nExpires: {expires}\nPreferred-Languages: en\nCanonical: {BASE}.well-known/security.txt\n",
        encoding="utf-8")
    (OUT / ".nojekyll").write_text("", encoding="utf-8")


def check_links():
    """Every internal href/src on every page must point at a file we built."""
    for f in OUT.rglob("*.html"):
        rel_dir = f.parent.relative_to(OUT)
        text = f.read_text(encoding="utf-8")
        for attr, url in re.findall(r'\s(href|src)="([^"]+)"', text):
            url = html.unescape(url)
            base_dir = rel_dir
            if url.startswith(BASE):  # canonical links and the 404 page use absolute URLs
                url = url[len(BASE):] or "./"
                base_dir = Path(".")
            elif url.startswith(("http://", "https://", "mailto:", "#", "data:")):
                continue
            path = url.split("#")[0].split("?")[0]
            if not path:
                continue
            target = (OUT / base_dir / path).resolve()
            if path.endswith("/") or target.is_dir():
                target = target / "index.html"
            if not target.exists():
                msg = f"broken link in {f.relative_to(OUT)}: {attr}={url}"
                if ARGS.draft:
                    print("  (draft) " + msg)
                else:
                    fail(msg)


# ---------------------------------------------------------------- main

def main():
    global ROUTES, SCHOOLS, LAST_CHECK, DATA_VERSION, PAGES, ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview-ads", action="store_true", help="draw placeholder ad bays for design review")
    ap.add_argument("--draft", action="store_true", help="local only: build route pages even without a write-up")
    ARGS = ap.parse_args()
    PAGES = []

    ROUTES = load_routes()
    SCHOOLS = load_schools({r["name"] for r in ROUTES})
    checked = [r.get("last_checked") or r.get("last_verified") for r in ROUTES if r.get("last_checked") or r.get("last_verified")]
    LAST_CHECK = fmt_date(dt.date.fromisoformat(max(checked))) if checked else "unknown"
    DATA_VERSION = hashlib.sha256(b"".join(p.read_bytes() for p in [DATA / "data.json", DATA / "schools.json", DATA / "eligibility.json",
                                                                     *sorted((DATA / "incoming").glob("*.json"))])).hexdigest()[:10]
    ELIGIBILITY.update(load_eligibility({r["slug"] for r in ROUTES}))

    notes = load_json_docs("routes")
    for slug in notes:
        if slug not in {r["slug"] for r in ROUTES}:
            fail(f"content/routes/{slug}.json matches no route")
    for r in ROUTES:  # the pages, the board and the app all read the write-up after this
        if r["slug"] in notes:
            notes[r["slug"]] = settle_writeup(notes[r["slug"]], r)
    countries_raw = {slug: settle_doc(c) for slug, c in load_json_docs("countries").items()}
    countries = sorted(countries_raw.items(), key=lambda kv: kv[1]["name"])
    guides = sorted(map(settle_doc, load_html_docs("guides")), key=lambda g: g.get("order", 99))
    no_fee = load_no_fee({r["slug"] for r in ROUTES})
    for g in guides:  # the application-fee guide's table comes from the same list as the no-application-fee/ page
        g["body"] = g["body"].replace("{{NO_FEE_TABLE}}", no_fee_table(no_fee))
    static_pages = load_html_docs("pages")
    NAT_PAGES[:] = load_nationality_pages()
    PARTNERS[:] = load_partners()
    NAT_I18N.update(load_nationality_i18n(NAT_PAGES, ROUTES))
    for store, got in zip((NAT_NOTES, NAT_NOTES_I18N), load_nationality_notes(NAT_PAGES, ROUTES)):
        store.update(got)
    for c, note in NAT_NOTES.items():  # after the translations were checked against the English as written
        NAT_NOTES[c] = settle_doc(note, ("intro", "sections"))
    NAT_RULES.update(load_nationality_rules())
    PASSPORT_INDEX.update(load_passport_index(ROUTES))
    GUIDE_TRANSLATIONS.update(load_guide_translations(guides))
    link_language_groups(NAT_PAGES)
    subjects = [settle_doc(x) for x in load_html_docs("subjects")]
    AUTHOR.update(load_author())
    MENU_GUIDES[:] = [g for g in guides if g.get("featured")][:6] or guides[:6]
    MENU_COUNTRIES[:] = [(slug, c["name"]) for slug, c in countries]
    if ERRORS:
        return report()

    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "assets").mkdir(parents=True)
    for f in (SRC / "assets").iterdir():
        shutil.copy2(f, OUT / "assets" / f.name)
        ASSET_VERSIONS[f.name] = hashlib.sha256(f.read_bytes()).hexdigest()[:10]

    updates = load_updates({r["slug"] for r in ROUTES})
    positions = load_positions()
    news = [settle_doc(n) for n in load_news()]
    if ERRORS:
        return report()
    DATES.update(routes=latest(*(r.get("last_verified") for r in ROUTES), *(x.get("reviewed") for x in notes.values())),
                 news=latest(*(n["date"] for n in news)), positions=latest(*(p.get("posted") for p in open_positions(positions))),
                 updates=latest(*(u["date"] for u in updates)), guides=latest(*(g.get("updated") for g in guides)),
                 countries=latest(*(c.get("reviewed") for _, c in countries)))
    global DIRECTORY_SIZE
    programs = load_us_programs()
    directory = make_directory(SCHOOLS, ROUTES, load_world_universities(), programs)
    SPONSORS[:] = load_sponsored(ROUTES, directory)
    DIRECTORY_SIZE = len(directory)  # the schools directory on the site and in the app: curated + world list
    page_of = {(d["name"], d["country"]): d["slug"] for d in directory}
    for s in SCHOOLS:  # the board's built-in directory rows open the same university pages
        s["page"] = page_of[(s["name"], s["country"])]
    build_home(ROUTES, SCHOOLS, updates, positions, news)
    build_app_page()
    build_positions(positions)
    build_news(news, {p["id"] for p in open_positions(positions)})
    build_board(ROUTES, SCHOOLS, directory, search_pages(no_fee, guides, countries, subjects))
    build_school_page(dict(countries))
    build_updates(updates)
    build_route_pages(ROUTES, notes, dict(countries))
    build_routes_index(ROUTES, dict(countries))
    build_retired_routes(ROUTES)
    build_countries(ROUTES, countries)
    build_subjects(subjects, ROUTES, positions, notes)
    build_guides(guides, ROUTES)
    build_guide_translations(guides)
    build_deadlines(ROUTES)
    build_no_fee_page(no_fee, {d["slug"] for d in directory})
    build_nationality_pages(ROUTES, NAT_PAGES)
    build_localized_nationality_pages(ROUTES, NAT_PAGES)
    build_language_indexes(NAT_PAGES)
    build_passport_index()
    build_widget(ROUTES)
    build_static_pages(static_pages)
    build_partners()
    build_author(guides, countries)
    build_404()
    write_meta_files(ROUTES)
    write_app_feed(ROUTES, notes, positions, news, subjects, guides, load_route_photos({r['slug'] for r in ROUTES}))
    write_app_schools(directory, programs)
    write_us_profiles(directory, load_us_profiles())
    write_world_profiles(directory, load_world_profiles())
    check_links()
    return report()


def report():
    if ERRORS:
        print(f"BUILD FAILED: {len(ERRORS)} problem(s):", file=sys.stderr)
        for m in ERRORS:
            print("  • " + m, file=sys.stderr)
        return 1
    n = len(list(OUT.rglob("*.html")))
    print(f"Built {n} pages into {OUT.relative_to(ROOT)}/ (ads: {'on' if adsense_client() else 'preview' if ARGS.preview_ads else 'off'}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
