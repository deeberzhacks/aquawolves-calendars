"""
Aquawolves practice calendars: one subscribable calendar per training group.

Every run:
  1. Reads Coach's recent News posts and finds every schedule grid in them,
     whatever the post is called ("Schedule Week of 1/4", "Schedule for Winter
     Break", "DRAFT ...").
  2. Works out the date of each row (from the row itself, e.g. "Monday 12/21",
     or from a "Week of 1/4" title).
  3. Treats a schedule as DRAFT if its post title says DRAFT, or a line right
     above that table says DRAFT. Final schedules always win over drafts.
  4. Saves everything to docs/data/schedule.json (so past weeks stay on the
     calendars after the posts scroll off the News page).
  5. Writes one .ics calendar per group, plus "All groups" and "Meets", and a
     subscribe page (docs/index.html). GitHub Pages publishes the docs folder.

Usage:
  python swim_sync.py              # update the calendars in ./docs
  python swim_sync.py --dry-run    # print what it found, write nothing
"""

import argparse
import hashlib
import html
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------- settings --
TEAM = "Aquawolves"
CONTACT_EMAIL = "david.birks@me.com"   # shown on the subscribe page for questions

# (calendar name, file name, how the coach writes it, calendar color)
# Longer names first, so "National Prep" is never read as "Nationals".
GROUPS = [
    ("Nationals",     "nationals",     [r"nationals", r"nats"],       "#B3261E"),
    ("National Prep", "national-prep", [r"national\s*prep", r"np"],   "#6A1B9A"),
    ("Seniors",       "seniors",       [r"seniors?"],                 "#00695C"),
    ("Gold",          "gold",          [r"gold"],                     "#C89B0C"),
    ("Cobalt",        "cobalt",        [r"cobalt"],                   "#1446A0"),
    ("Silver",        "silver",        [r"silver"],                   "#8A939C"),
    ("Blue",          "blue",          [r"blue"],                     "#2F80ED"),
    ("Bronze",        "bronze",        [r"bronze"],                   "#A0612B"),
]
ALL_CAL = ("All groups", "all-groups", "#0B2545")
MEETS_CAL = ("Meets", "meets", "#E4572E")

LOCATIONS = {
    "cherry creek": ("Cherry Creek HS Pool", "9300 E Union Ave, Greenwood Village, CO 80111"),
    "sundance": ("Sundance Hills Swim & Tennis", "5626 S Galena St, Greenwood Village, CO 80111"),
    "lowry": ("Lowry Pool", "775 Akron Way, Building #65, Denver, CO 80230"),
}

BASE = "https://www.gomotionapp.com"
NEWS_URL = f"{BASE}/team/csawst/page/news"
EVENTS_URL = f"{BASE}/team/csawst/page/meet-info/events#/team-events/upcoming"
MAX_POSTS = 12              # how many recent News posts to read each run
KEEP_DAYS = 120             # how long past practices stay on the calendars
TZ = ZoneInfo("America/Denver")
UID_DOMAIN = "aquawolves-calendars"
HEADERS = {"User-Agent": "Mozilla/5.0 (Aquawolves volunteer calendar)"}
OUT = Path("docs")

DAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6}

# "6:30-8pm", "11-1pm", "645-8pm", "9 to 11am"
TIME_RE = re.compile(
    r"(?<![\d/])(\d{1,2})(?::?(\d{2}))?\s*(am|pm)?\s*(?:[-‐‑‒–—―−~]|to)\s*"
    r"(\d{1,2})(?::?(\d{2}))?\s*(am|pm)?(?![\d/])",
    re.I,
)
GROUP_RES = [(name, re.compile(r"\b(?:" + "|".join(pats) + r")\b", re.I))
             for name, _, pats, _ in GROUPS]


# ------------------------------------------------------------------ models --
@dataclass
class Day:
    """Everything the coach posted for one date, from one table of one post."""
    day: date
    draft: bool
    post_id: int
    title: str
    url: str
    practices: list = field(default_factory=list)   # dicts, see parse_row()
    meet: bool = False

    def priority(self):
        return (not self.draft, self.post_id)       # final beats draft, newer beats older


# --------------------------------------------------------------- web pages --
class SiteError(Exception):
    """The team site didn't return the page (blocked, down, or unreachable)."""


def get(url: str) -> str:
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
    except requests.RequestException as e:
        raise SiteError(f"couldn't reach {url}: {type(e).__name__}: {e}")
    if r.status_code != 200:
        h = r.headers
        clues = {k: h.get(k) for k in ("Server", "Retry-After", "cf-ray", "cf-mitigated",
                                       "x-amzn-waf-action", "x-iinfo", "Content-Type") if h.get(k)}
        body = " ".join(BeautifulSoup(r.text[:5000], "html.parser").get_text(" ").split())[:300]
        raise SiteError(f"HTTP {r.status_code} from {url}\n  headers: {clues}\n  page says: {body!r}")
    return r.text


SITE_STATUS = Path("docs") / "data" / "site_status.json"
ALERT_AFTER = timedelta(hours=24)   # email (fail the run) only if the site has been unreachable this long


def site_trouble(err: SiteError, now: datetime):
    """Record a failed fetch. Calendars are left untouched. Fails the run (so
    GitHub emails) only once the site has been unreachable for ALERT_AFTER."""
    try:
        status = json.loads(SITE_STATUS.read_text())
    except Exception:
        status = {}
    first = status.get("first_failure") or now.isoformat()
    status = {"first_failure": first, "last_failure": now.isoformat(),
              "failures": status.get("failures", 0) + 1, "last_error": str(err)[:1000]}
    SITE_STATUS.parent.mkdir(parents=True, exist_ok=True)
    SITE_STATUS.write_text(json.dumps(status, indent=1) + "\n")
    since = now - datetime.fromisoformat(first)
    print(f"Couldn't read the team site (failure #{status['failures']}, "
          f"first at {datetime.fromisoformat(first):%a %m/%d %-I:%M %p}).\n{err}\n"
          "Calendars were left exactly as they were.")
    if since >= ALERT_AFTER:
        sys.exit(f"The team site has been unreachable for {since.days}d {since.seconds // 3600}h. "
                 "See the error above.")
    print("Not alerting yet: this is often temporary. Will try again next run.")


def site_ok():
    if SITE_STATUS.exists():
        SITE_STATUS.unlink()
        print("Team site is reachable again.")


def recent_posts():
    """[(post_id, url)] for the newest News posts, newest first."""
    soup = BeautifulSoup(get(NEWS_URL), "html.parser")
    posts = {}
    for a in soup.find_all("a", href=True):
        m = re.search(r"/team/csawst/page/news/(\d+)/[^/?#\"]+", a["href"])
        if m:
            posts[int(m.group(1))] = BASE + m.group(0)
    return sorted(posts.items(), reverse=True)[:MAX_POSTS]


# ----------------------------------------------------------- date helpers --
def nearest_date(month: int, day: int, today: date):
    """m/d with no year -> the date with that m/d closest to today."""
    options = []
    for y in (today.year - 1, today.year, today.year + 1):
        try:
            options.append(date(y, month, day))
        except ValueError:
            pass
    return min(options, key=lambda d: abs((d - today).days)) if options else None


def week_start_from_title(title: str, today: date):
    """Date in a title like 'Schedule Week of 11/16', or None."""
    m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", title)
    if not m:
        return None
    month, day = int(m.group(1)), int(m.group(2))
    if m.group(3):
        y = int(m.group(3))
        try:
            return date(y + 2000 if y < 100 else y, month, day)
        except ValueError:
            return None
    return nearest_date(month, day, today)


def weekday_of(label: str):
    label = label.strip().lower()
    return next((v for k, v in DAYS.items() if label.startswith(k[:3])), None)


def row_date(label: str, week_start, today: date):
    """'Monday 12/21' -> that date. 'Monday' -> Monday of the title's week."""
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b", label)
    if m:
        d = nearest_date(int(m.group(1)), int(m.group(2)), today)
        if d:
            return d
    wd = weekday_of(label)
    if wd is not None and week_start is not None:
        return week_start + timedelta(days=(wd - week_start.weekday()) % 7)
    return None


# ------------------------------------------------------------ table reading --
def to_minutes(hour: int, minute: int, mer: str) -> int:
    return (hour % 12 + (12 if mer == "pm" else 0)) * 60 + minute


def parse_time_range(text: str):
    """'6:30-8pm' -> (start_min, end_min, match). Handles '11-1pm' and '645-8pm'."""
    for m in TIME_RE.finditer(text):
        sh, sm, smer, eh, em, emer = m.groups()
        sh, eh, sm, em = int(sh), int(eh), int(sm or 0), int(em or 0)
        if not (1 <= sh <= 12 and 1 <= eh <= 12 and sm < 60 and em < 60):
            continue
        emer = (emer or "pm").lower()            # no am/pm written -> evening
        end = to_minutes(eh, em, emer)
        if smer:
            start = to_minutes(sh, sm, smer.lower())
        else:
            start = to_minutes(sh, sm, emer)
            if start >= end:                     # "11-1pm" -> 11am to 1pm
                start = to_minutes(sh, sm, "am" if emer == "pm" else "pm")
        if end <= start:
            continue
        return start, end, m
    return None


def find_groups(line: str):
    return [name for name, rx in GROUP_RES if rx.search(line)]


def strip_groups(text: str) -> str:
    for _, rx in GROUP_RES:
        text = rx.sub(" ", text)
    text = re.sub(r"(?:^|(?<=\s))(?:and|&|\+|,|/)(?=\s|$)", " ", text, flags=re.I)
    text = re.sub(r"^[\s+&,/\-]+|[\s+&,/\-]+$", "", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def match_location(header: str):
    h = header.lower()
    for key, val in LOCATIONS.items():
        if key in h:
            return val
    return (header.strip().title() or "Pool TBD", "")


def cell_lines(cell):
    """Split a cell into lines at <br> and block tags only (the site's editor
    sometimes splits one line, e.g. '5:15-6:30pm' + 'Silver', into pieces)."""
    for br in cell.find_all("br"):
        br.replace_with("\n")
    for block in cell.find_all(["p", "div", "li"]):
        block.insert_after("\n")
    text = cell.get_text("")
    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\u00ad", "")
    lines = []
    for line in text.split("\n"):
        line = " ".join(line.replace("*", "").split())
        if line:
            lines.append(line)
    return lines


def weekday_rows(table):
    return [r for r in table.find_all("tr")
            if r.find(["td", "th"]) and weekday_of(r.find(["td", "th"]).get_text(" ", strip=True)) is not None]


def is_schedule_table(table):
    """A schedule grid: two+ rows starting with a weekday, or one such row under
    a header that says "Day" or names a pool."""
    n = len(weekday_rows(table))
    if n >= 2:
        return True
    first = table.find("tr")
    header = first.get_text(" ", strip=True).lower() if first else ""
    return n == 1 and (re.search(r"\bday\b", header) is not None
                       or any(k in header for k in LOCATIONS))


def text_between(table, prev_table, limit=300):
    """Text between the previous table and this one (closest `limit` chars)."""
    parts, total = [], 0
    for el in table.previous_elements:
        if el is prev_table:
            break
        if isinstance(el, str) and el.strip():
            parts.append(el.strip())
            total += len(el.strip())
            if total >= limit:
                break
    return " ".join(reversed(parts))[-limit:]


def parse_post(post_id: int, url: str, page_html: str, today: date):
    """Return (title, [Day], notes) for one News post."""
    soup = BeautifulSoup(page_html, "html.parser")
    h1 = soup.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else url.rsplit("/", 1)[-1]
    post_draft = bool(re.search(r"\bdraft\b", title, re.I))
    week_start = week_start_from_title(title, today)

    tables = [t for t in soup.find_all("table") if is_schedule_table(t)]
    days, notes, prev = [], [], None
    for i, table in enumerate(tables, start=1):
        rows = table.find_all("tr")
        header = rows[0].get_text(" ", strip=True)
        # Text above the FIRST table is the coach's intro (it may mention a
        # draft of a later week), so only the header counts there.
        between = text_between(table, prev) if prev is not None else ""
        draft = post_draft or bool(re.search(r"\bdraft\b", header + " " + between, re.I))
        prev = table

        columns = [c.get_text(" ", strip=True) for c in rows[0].find_all(["td", "th"])]
        undated, before = 0, len(days)
        for row in rows:
            cells = row.find_all(["td", "th"])
            if not cells or weekday_of(cells[0].get_text(" ", strip=True)) is None:
                continue
            label = cells[0].get_text(" ", strip=True)
            d = row_date(label, week_start, today)
            if d is None:
                undated += 1
                continue
            days.append(parse_row(d, cells, columns, draft, post_id, title, url))
        kind = "DRAFT" if draft else "final"
        n = len(days) - before
        if n == 0 and undated:
            notes.append(f"table {i}: {kind}, rows have no dates (season template?), skipped")
        else:
            first = days[before].day if n else None
            last = days[-1].day if n else None
            span = f" ({first:%m/%d}-{last:%m/%d})" if n else ""
            notes.append(f"table {i}: {kind}, {n} dated days{span}")
    return title, days, notes


def parse_row(d, cells, columns, draft, post_id, title, url) -> Day:
    entry = Day(d, draft, post_id, title, url)
    day_notes = []
    for col, cell in enumerate(cells[1:], start=1):
        loc, address = match_location(columns[col] if col < len(columns) else "")
        for line in cell_lines(cell):
            # "MEET", "Sprint meet at VMAC" -- but not "except meet days"
            if re.search(r"\bmeets?\b", line, re.I) and not re.search(r"\bexcept\b", line, re.I):
                entry.meet = True
            groups = find_groups(line)
            if not groups:
                continue
            parsed = parse_time_range(line)
            if not parsed:
                day_notes.append((groups, line))
                continue
            start, end, m = parsed
            details = strip_groups(line.replace(m.group(0), " "))
            for g in groups:
                entry.practices.append({
                    "group": g, "start": start, "end": end, "location": loc,
                    "address": address, "details": details, "notes": [],
                })
    for groups, note in day_notes:          # e.g. "DIVE FOR TREATS for Gold, Silver and Bronze"
        for p in entry.practices:
            if p["group"] in groups and note not in p["notes"]:
                p["notes"].append(note)
    entry.practices.sort(key=lambda p: (p["start"], p["group"]))
    return entry


# ----------------------------------------------------------- saved state ----
def load_store(path: Path):
    try:
        return json.loads(path.read_text())
    except Exception:
        return {"days": {}}


def day_record(entry: Day):
    return {
        "draft": entry.draft, "post_title": entry.title, "post_url": entry.url,
        "post_id": entry.post_id, "meet": entry.meet, "practices": entry.practices,
    }


def fingerprint(rec) -> str:
    keep = {k: v for k, v in rec.items() if k not in ("updated", "meet_info")}
    return hashlib.sha1(json.dumps(keep, sort_keys=True).encode()).hexdigest()


def merge_into_store(store, entries, today: date, now_iso: str):
    """Newest info wins per date; final beats draft. Returns a change log."""
    best = {}
    for e in entries:
        if e.day not in best or e.priority() > best[e.day].priority():
            best[e.day] = e

    days = store.setdefault("days", {})
    log = []
    for d, e in sorted(best.items()):
        key = d.isoformat()
        rec = day_record(e)
        old = days.get(key)
        if old and fingerprint(old) == fingerprint(rec):
            continue
        rec["updated"] = now_iso
        if old and old.get("meet_info") and rec["meet"]:
            rec["meet_info"] = old["meet_info"]
        days[key] = rec
        log.append(f"{'updated' if old else 'added'} {d:%a %m/%d}"
                   f"{' (DRAFT)' if e.draft else ''}")

    # A future DRAFT day that no current post mentions anymore was withdrawn.
    for key in list(days):
        d = date.fromisoformat(key)
        if days[key].get("draft") and d >= today and d not in best:
            del days[key]
            log.append(f"removed withdrawn draft {d:%a %m/%d}")
        elif d < today - timedelta(days=KEEP_DAYS):
            del days[key]
    return log


# ------------------------------------------------------------------- meets --
def lookup_meets(store, today: date):
    """Add names/locations from the team Events page to upcoming meet days."""
    todo = [k for k, r in store["days"].items()
            if r.get("meet") and date.fromisoformat(k) >= today and not r.get("meet_info")]
    if not todo:
        return
    try:
        import meet_lookup                      # optional helper (uses a headless browser)
        cards = meet_lookup.fetch_event_cards(EVENTS_URL, HEADERS)
    except Exception as e:
        print(f"Note: couldn't read the Events page ({type(e).__name__}); meets keep basic info.")
        return
    for key in todo:
        info = meet_lookup.match(date.fromisoformat(key), cards, today)
        if info:
            store["days"][key]["meet_info"] = info


# ------------------------------------------------------------ .ics writing --
def ics_text(s: str) -> str:
    return (s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
             .replace("\r\n", "\\n").replace("\n", "\\n"))


def fold(line: str) -> str:
    """RFC 5545: lines over 75 bytes continue on the next line after a space."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    out, limit = [], 75
    while len(raw) > limit:
        cut = limit
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:   # don't split a character
            cut -= 1
        out.append(raw[:cut].decode("utf-8"))
        raw = raw[cut:]
        limit = 74
    out.append(raw.decode("utf-8"))
    return "\r\n ".join(out)


def utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def stamp(iso: str) -> str:
    try:
        return utc(datetime.fromisoformat(iso))
    except Exception:
        return "20260101T000000Z"


def practice_event(key, rec, p, n, slug, with_group_in_uid=True):
    d = date.fromisoformat(key)
    midnight = datetime.combine(d, datetime.min.time(), TZ)
    start = midnight + timedelta(minutes=p["start"])
    end = midnight + timedelta(minutes=p["end"])
    title = f"{p['group']} practice"
    if rec["draft"]:
        title = f"DRAFT – {title}"
    desc = []
    if rec["draft"]:
        desc.append("Tentative: from Coach's DRAFT schedule. Times may change "
                    "when the final schedule is posted.")
    if p["details"]:
        desc.append(p["details"][0].upper() + p["details"][1:])
    desc += p["notes"]
    desc.append(f"Posted in: {rec['post_title']} ({rec['post_url']})")
    where = f"{p['location']}, {p['address']}" if p["address"] else p["location"]
    return [
        "BEGIN:VEVENT",
        f"UID:{d:%Y%m%d}-{slug}-{n}@{UID_DOMAIN}",
        f"DTSTAMP:{stamp(rec.get('updated', ''))}",
        f"DTSTART:{utc(start)}",
        f"DTEND:{utc(end)}",
        f"SUMMARY:{ics_text(title)}",
        f"LOCATION:{ics_text(where)}",
        f"DESCRIPTION:{ics_text(chr(10).join(desc))}",
        f"STATUS:{'TENTATIVE' if rec['draft'] else 'CONFIRMED'}",
        f"URL:{rec['post_url']}",
        "END:VEVENT",
    ]


def meet_event(key, rec):
    d = date.fromisoformat(key)
    info = rec.get("meet_info") or {}
    title = f"Swim meet: {info['name']}" if info.get("name") else "Swim meet"
    if rec["draft"]:
        title = f"DRAFT – {title}"
    desc = []
    if rec["draft"]:
        desc.append("Tentative: from Coach's DRAFT schedule.")
    if info.get("details"):
        desc.append(info["details"])
    desc += [f"Meet info: {info.get('link') or EVENTS_URL}",
             f"Posted in: {rec['post_title']} ({rec['post_url']})"]
    lines = [
        "BEGIN:VEVENT",
        f"UID:{d:%Y%m%d}-meet@{UID_DOMAIN}",
        f"DTSTAMP:{stamp(rec.get('updated', ''))}",
        f"DTSTART;VALUE=DATE:{d:%Y%m%d}",
        f"DTEND;VALUE=DATE:{d + timedelta(days=1):%Y%m%d}",
        f"SUMMARY:{ics_text(title)}",
        f"DESCRIPTION:{ics_text(chr(10).join(desc))}",
        "TRANSP:TRANSPARENT",
        f"STATUS:{'TENTATIVE' if rec['draft'] else 'CONFIRMED'}",
    ]
    if info.get("location"):
        lines.append(f"LOCATION:{ics_text(info['location'])}")
    return lines + ["END:VEVENT"]


def calendar(name, desc, color, events):
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//{TEAM}//Practice Calendars//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{ics_text(f'{TEAM} – {name}')}",
        f"X-WR-CALDESC:{ics_text(desc)}",
        "X-WR-TIMEZONE:America/Denver",
        f"X-APPLE-CALENDAR-COLOR:{color}",
        f"COLOR:{color}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    for ev in events:
        lines += ev
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold(l) for l in lines) + "\r\n"


def build_calendars(store):
    """{file name: .ics text}"""
    days = sorted(store["days"].items())
    desc = ("Practice times from Coach's posts on the Aquawolves News page. "
            "DRAFT events are tentative. Volunteer-run; check the team site if in doubt.")
    files = {}
    all_events = []
    for name, slug, _, color in GROUPS:
        events = []
        for key, rec in days:
            mine = [p for p in rec["practices"] if p["group"] == name]
            for n, p in enumerate(mine, start=1):
                events.append(practice_event(key, rec, p, n, slug))
        all_events += events
        files[f"{slug}.ics"] = calendar(name, desc, color, events)
    files[f"{ALL_CAL[1]}.ics"] = calendar(ALL_CAL[0], desc, ALL_CAL[2], all_events)
    meets = [meet_event(k, r) for k, r in days if r.get("meet")]
    files[f"{MEETS_CAL[1]}.ics"] = calendar(
        MEETS_CAL[0], "Meet days from Coach's schedule posts.", MEETS_CAL[2], meets)
    return files


# --------------------------------------------------------- subscribe page --
def site_url():
    if os.environ.get("SITE_URL"):
        return os.environ["SITE_URL"].rstrip("/") + "/"
    repo = os.environ.get("GITHUB_REPOSITORY", "your-github-name/AquawolvesCalendar")
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name}/"


def next_practice_text(store, group, today):
    for key, rec in sorted(store["days"].items()):
        d = date.fromisoformat(key)
        if d < today:
            continue
        for p in rec["practices"]:
            if p["group"] == group:
                t = lambda m: datetime(2000, 1, 1, m // 60, m % 60).strftime("%-I:%M%p").lower()
                draft = " · draft" if rec["draft"] else ""
                return f"Next: {d:%a %-m/%-d}, {t(p['start'])}–{t(p['end'])} · {p['location']}{draft}"
    return "No upcoming practices posted yet"


def build_page(store, today):
    base = site_url()
    cards = []
    cals = [(n, s, c) for n, s, _, c in GROUPS] + [ALL_CAL, MEETS_CAL]
    for name, slug, color in cals:
        https = f"{base}{slug}.ics"
        webcal = "webcal://" + https.split("://", 1)[1]
        google = "https://calendar.google.com/calendar/r?cid=" + quote(webcal, safe="")
        outlook = ("https://outlook.live.com/calendar/0/addfromweb?url=" + quote(https, safe="")
                   + "&name=" + quote(f"{TEAM} – {name}", safe=""))
        if name == ALL_CAL[0]:
            sub = "Every group in one calendar (handy for coaches)"
        elif name == MEETS_CAL[0]:
            sub = "Meet days from the schedule"
        else:
            sub = next_practice_text(store, name, today)
        cards.append(f"""
      <li class="cal" style="--c:{color}">
        <div class="cal-head"><span class="dot"></span><h2>{html.escape(name)}</h2></div>
        <p class="next">{html.escape(sub)}</p>
        <div class="btns">
          <a class="btn primary" href="{webcal}">Subscribe on iPhone / Mac</a>
          <a class="btn" href="{google}" target="_blank" rel="noopener">Google</a>
          <a class="btn" href="{outlook}" target="_blank" rel="noopener">Outlook</a>
          <button class="btn copy" data-url="{https}">Copy link</button>
        </div>
      </li>""")

    # Link to the newest post the calendars are using (highest post id)
    latest = max(store["days"].values(), key=lambda r: r.get("post_id", 0), default=None)
    latest_html = ""
    if latest:
        latest_html = (f'Latest schedule: <a href="{html.escape(latest["post_url"])}" target="_blank" '
                       f'rel="noopener">{html.escape(latest["post_title"])}</a>')
    changed = max((r.get("updated", "") for r in store["days"].values()), default="")
    changed_txt = ""
    if changed:
        try:
            changed_txt = f"Calendars last changed {datetime.fromisoformat(changed).astimezone(TZ):%a %b %-d, %-I:%M %p}."
        except Exception:
            pass

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{TEAM} Practice Calendars</title>
<style>
  :root {{ --ink:#0B2545; --muted:#5B6B7F; --bg:#F4F7FA; --card:#fff; --line:#DDE4EC; --accent:#0E7C86; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font:16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         color:var(--ink); background:var(--bg); }}
  header {{ background:linear-gradient(160deg,#0B2545 0%,#13315C 55%,#0E7C86 100%); color:#fff; padding:40px 20px 56px; }}
  .wrap {{ max-width:880px; margin:0 auto; }}
  header h1 {{ margin:0 0 6px; font-size:30px; letter-spacing:-.3px; }}
  header p {{ margin:0; opacity:.85; max-width:560px; }}
  main {{ margin-top:-32px; padding:0 16px 40px; }}
  .how {{ background:var(--card); border:1px solid var(--line); border-radius:14px; padding:16px 18px; margin-bottom:18px; font-size:15px; }}
  .how b {{ color:var(--ink); }}
  .how p {{ margin:0 0 8px; }}
  .tips {{ margin:0; padding-left:18px; }}
  .tips li {{ margin:6px 0; }}
  .meta {{ margin:10px 0 0; padding-top:10px; border-top:1px solid var(--line); color:var(--muted); font-size:14px; }}
  .meta + .meta {{ margin-top:4px; padding-top:0; border-top:0; }}
  .meta a {{ color:var(--accent); font-weight:600; }}
  .pick {{ font-weight:700; color:#fff; background:var(--accent); border-radius:6px; padding:1px 7px; white-space:nowrap; }}
  ul.grid {{ list-style:none; padding:0; margin:0; display:grid; gap:14px; grid-template-columns:repeat(auto-fill,minmax(260px,1fr)); }}
  .cal {{ background:var(--card); border:1px solid var(--line); border-top:4px solid var(--c); border-radius:14px; padding:16px; }}
  .cal-head {{ display:flex; align-items:center; gap:10px; }}
  .dot {{ width:14px; height:14px; border-radius:50%; background:var(--c); flex:none; }}
  .cal h2 {{ margin:0; font-size:19px; }}
  .next {{ margin:6px 0 14px; color:var(--muted); font-size:14px; min-height:42px; }}
  .btns {{ display:grid; grid-template-columns:repeat(3,1fr); gap:8px; }}
  .btn {{ font-family:inherit; font-size:14px; font-weight:600; line-height:1; padding:11px 8px; border-radius:9px;
          border:1px solid var(--line); background:#fff; color:var(--ink); text-decoration:none; cursor:pointer;
          text-align:center; white-space:nowrap; }}
  .btn.primary {{ grid-column:1 / -1; background:var(--ink); border-color:var(--ink); color:#fff; padding:13px 8px; }}
  .btn:hover {{ border-color:var(--ink); }}
  .note {{ color:var(--muted); font-size:14px; margin-top:22px; }}
  .draft {{ display:inline-block; font-weight:700; font-size:12px; letter-spacing:.4px; color:#8A5A00; background:#FFF3D6;
            border:1px solid #F2D58C; border-radius:6px; padding:1px 6px; }}
</style>
</head>
<body>
<header><div class="wrap">
  <h1>{TEAM} Practice Calendars</h1>
  <p>Subscribe to your swimmer's group and practices show up on your phone, and update when Coach posts changes.</p>
</div></header>
<main><div class="wrap">
  <div class="how">
    <p>Pick your swimmer's group below. Events marked <span class="draft">DRAFT</span> come from Coach's tentative
    schedule and switch to final automatically.</p>
    <ul class="tips">
      <li><b>iPhone:</b> tap <b>Subscribe on iPhone / Mac</b>, then <b>Subscribe</b>. Nothing else to set; your phone checks for changes on its own.</li>
      <li><b>Mac:</b> click <b>Subscribe on iPhone / Mac</b>. In the box that opens, set <b>Auto-refresh</b> to
      <span class="pick">Every hour</span> (it starts on Every week, which can leave you days behind) and <b>Location</b> to <b>iCloud</b> so it syncs to your phone.
      Already subscribed? Right-click the calendar, choose <b>Get Info</b>, and change Auto-refresh.</li>
      <li><b>Google Calendar:</b> tap <b>Google</b> on a computer. Google has no refresh setting and checks on its own schedule,
      so changes can take up to a day to appear. For same-day changes, check the team site.</li>
    </ul>
    <p class="meta">{html.escape(changed_txt)}</p>
    <p class="meta">{latest_html}</p>
    <p class="meta">Schedules come from Coach's posts on the <a href="{NEWS_URL}" target="_blank" rel="noopener">Aquawolves News page</a>. This is a volunteer-run convenience;
    if anything looks off, the team site is the source of truth. Questions? Email
    <a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a>.</p>
  </div>
  <ul class="grid">{''.join(cards)}
  </ul>
</div></main>
<script>
  document.querySelectorAll('.copy').forEach(function (b) {{
    b.addEventListener('click', function () {{
      var url = b.dataset.url, done = function () {{ b.textContent = 'Copied!'; setTimeout(function () {{ b.textContent = 'Copy link'; }}, 1800); }};
      if (navigator.clipboard) {{ navigator.clipboard.writeText(url).then(done, function () {{ prompt('Copy this link:', url); }}); }}
      else {{ prompt('Copy this link:', url); }}
    }});
  }});
</script>
</body>
</html>
"""


# -------------------------------------------------------------------- main --
def write_if_changed(path: Path, text: str) -> bool:
    data = text.encode("utf-8")
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True


def fmt_min(m):
    return datetime(2000, 1, 1, m // 60, m % 60).strftime("%-I:%M%p")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print what was found, write nothing")
    args = ap.parse_args()

    now = datetime.now(TZ)
    today = now.date()
    now_iso = now.replace(microsecond=0).isoformat()

    entries, schedule_posts, unreadable = [], 0, []
    try:
        pages = [(pid, url, get(url)) for pid, url in recent_posts()]
    except SiteError as err:
        site_trouble(err, now)
        return
    site_ok()
    for post_id, url, page in pages:
        title, days, notes = parse_post(post_id, url, page, today)
        if not notes:
            if re.search(r"\bschedule\b", title, re.I):
                unreadable.append(title)
            continue
        schedule_posts += 1
        print(f"Post: {title}\n  {url}")
        for n in notes:
            print(f"  - {n}")
        entries += days

    store_path = OUT / "data" / "schedule.json"
    store = load_store(store_path)
    changes = merge_into_store(store, entries, today, now_iso)
    lookup_meets(store, today)

    print("\nUpcoming (next 14 days):")
    for key, rec in sorted(store["days"].items()):
        d = date.fromisoformat(key)
        if not (today <= d <= today + timedelta(days=14)):
            continue
        tag = "DRAFT " if rec["draft"] else ""
        if rec.get("meet"):
            name = (rec.get("meet_info") or {}).get("name", "")
            print(f"  {d:%a %m/%d}  {tag}MEET {name}")
        for p in rec["practices"]:
            print(f"  {d:%a %m/%d}  {tag}{fmt_min(p['start'])}-{fmt_min(p['end'])}  "
                  f"{p['group']:<13} {p['location']}")
    print("\nChanges: " + ("; ".join(changes) if changes else "none"))

    if schedule_posts == 0:
        print("No schedule grids in the recent posts (off-season?). Calendars left as they are.")

    upcoming = [k for k in store["days"] if date.fromisoformat(k) >= today]
    if unreadable:
        print(f"\nWARNING: couldn't find a schedule grid in: {'; '.join(unreadable)}")

    if args.dry_run:
        print("\n(dry run: nothing written)")
        return

    files = build_calendars(store)
    written = [n for n, text in files.items() if write_if_changed(OUT / n, text)]
    written += ["index.html"] if write_if_changed(OUT / "index.html", build_page(store, today)) else []
    store_text = json.dumps(store, indent=1, sort_keys=True) + "\n"
    written += ["data/schedule.json"] if write_if_changed(store_path, store_text) else []
    # Weekly heartbeat so GitHub sees activity and keeps the schedule running.
    year, week, _ = today.isocalendar()
    write_if_changed(OUT / "data" / "heartbeat.txt", f"checked week {year}-W{week:02d}\n")
    write_if_changed(OUT / ".nojekyll", "")

    print(f"\nFiles changed: {', '.join(written) if written else 'none'}")
    base = site_url()
    print(f"\nSubscribe page: {base}")
    for name, slug, *_ in GROUPS + [ALL_CAL + (None,), MEETS_CAL + (None,)]:
        print(f"  {name:<14} {base}{slug}.ics")

    if unreadable and not upcoming:
        # Failing on purpose makes GitHub email you: a schedule post exists
        # but couldn't be read, and the calendars have nothing coming up.
        sys.exit("A schedule post couldn't be read and no upcoming practices are on the "
                 "calendars. The post's layout may have changed; check the log above.")


if __name__ == "__main__":
    main()
