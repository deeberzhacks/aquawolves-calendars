"""
Optional helper: look up meet names and locations on the team's Events page.

The Events page is drawn by JavaScript, so this opens it in a headless browser
(Playwright). If anything here fails, the calendars still update; meets just
show as "Swim meet" without a name.
"""

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

TZ = ZoneInfo("America/Denver")

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DATE_RE = re.compile(
    r"\b(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<d1>\d{1,2})"
    r"(?:\s*[-–—]\s*(?P<d1b>\d{1,2})\b(?!:))?(?:st|nd|rd|th)?(?:,?\s+(?P<y1>\d{4}))?"
    r"|\b(?P<m2>\d{1,2})/(?P<d2>\d{1,2})(?:/(?P<y2>\d{2,4}))?\b",
    re.I,
)

# Runs inside the rendered Events page: returns one {text, href} per event "card"
# (the largest block that holds a date and a link but not another event's links).
CARDS_JS = r"""
() => {
  const dateRe = /\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b|\b\d{1,2}\/\d{1,2}\b/i;
  const linksIn = el => el.querySelectorAll('a[href]').length + (el.tagName === 'A' ? 1 : 0);
  const out = [], seen = new Set();
  for (const el of document.querySelectorAll('body *')) {
    if (['SCRIPT', 'STYLE', 'NOSCRIPT', 'NAV', 'HEADER', 'FOOTER'].includes(el.tagName)) continue;
    const t = (el.innerText || '').trim();
    if (!t || t.length > 1200 || !dateRe.test(t)) continue;
    const link = el.tagName === 'A' ? el : el.querySelector('a[href]');
    if (!link) continue;
    const parent = el.parentElement;
    if (parent) {
      const pt = (parent.innerText || '').trim();
      if (pt.length <= 1200 && linksIn(parent) === linksIn(el)) continue;  // parent is the same card
    }
    if (seen.has(t)) continue;
    seen.add(t);
    out.push({ text: t, href: link.href });
  }
  return out;
}
"""


# Keys the team site might use for an event's fields in its data feed
NAME_KEYS = ("eventname", "name", "title", "summary", "meetname", "description")
START_KEYS = ("startdate", "start", "eventstartdate", "startdatetime", "begindate", "fromdate", "date")
END_KEYS = ("enddate", "end", "eventenddate", "enddatetime", "todate")
PLACE_KEYS = ("location", "locationname", "venue", "facility", "facilityname", "address", "city")


def as_date(v):
    """Turn a date-ish value from JSON (ISO text, m/d/yyyy, or epoch) into a date."""
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 1e9:
        secs = v / 1000 if v > 1e11 else v
        return datetime.fromtimestamp(secs, TZ).date()
    if isinstance(v, str):
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", v)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", v)
        if m:
            return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    return None


def pick(d, keys, want_date=False):
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        v = low.get(k)
        if v in (None, "", [], {}):
            continue
        if want_date:
            dv = as_date(v)
            if dv:
                return dv
        elif isinstance(v, str):
            text = BeautifulSoup(v, "html.parser").get_text(" ", strip=True)
            if text:
                return text[:200]
        elif isinstance(v, dict):              # e.g. {"location": {"name": ...}}
            inner = pick(v, ("name", "title", "address", "city"))
            if inner:
                return inner
    return None


def events_from_json(obj, found=None):
    """Walk any JSON shape and collect things that look like dated, named events."""
    found = [] if found is None else found
    if isinstance(obj, dict):
        start = pick(obj, START_KEYS, want_date=True)
        name = pick(obj, NAME_KEYS)
        if start and name:
            end = pick(obj, END_KEYS, want_date=True) or start
            if end < start:
                end = start
            place = pick(obj, PLACE_KEYS) or ""
            link = next((v for k, v in obj.items() if isinstance(v, str) and v.startswith("http")
                         and str(k).lower() in ("url", "link", "eventurl", "detailurl")), "")
            text = f"{name}\n{start:%b %d, %Y} - {end:%b %d, %Y}"
            if place:
                text += f"\n{place}"
            found.append({"text": text, "href": link, "place": place})
        for v in obj.values():
            if isinstance(v, (dict, list)):
                events_from_json(v, found)
    elif isinstance(obj, list):
        for v in obj:
            events_from_json(v, found)
    return found


def card_date_range(text: str, today: date):
    """Earliest and latest date mentioned in an event card, or None."""
    # Use only the first date mentioned (plus a "- <date>" right after it), so
    # things like entry deadlines elsewhere in the card don't stretch the range.
    found = list(DATE_RE.finditer(text))
    cluster = found[:1]
    if len(found) > 1 and re.fullmatch(r"\s*(?:[-–—]|to|through|thru)\s*"
                                       r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s*)?",
                                       text[found[0].end():found[1].start()], re.I):
        cluster.append(found[1])
    days = []
    for m in cluster:
        if m.group("mon"):
            month = MONTHS[m.group("mon").lower()[:3]]
            nums = [int(m.group("d1"))] + ([int(m.group("d1b"))] if m.group("d1b") else [])
            year = int(m.group("y1")) if m.group("y1") else None
        else:
            month, nums = int(m.group("m2")), [int(m.group("d2"))]
            y = m.group("y2")
            year = (int(y) + 2000 if len(y) == 2 else int(y)) if y else None
        for d in nums:
            try:
                if year:
                    days.append(date(year, month, d))
                else:
                    opts = [date(y, month, d) for y in (today.year - 1, today.year, today.year + 1)]
                    days.append(min(opts, key=lambda x: abs((x - today).days)))
            except ValueError:
                continue
    return (min(days), max(days)) if days else None


def fetch_event_cards(events_url, headers):
    """Return event 'cards' ({text, href, place}) from the Events page."""
    from playwright.sync_api import sync_playwright

    data_responses, data_cards = [], []

    def on_response(r):
        if "json" in (r.headers.get("content-type") or "") and "gomotionapp.com" in r.url:
            data_responses.append(r)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(user_agent=headers["User-Agent"])
        page.on("response", on_response)
        page.goto(events_url, wait_until="load", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        page.wait_for_timeout(5000)
        for r in data_responses:
            try:
                data_cards += events_from_json(r.json())
            except Exception:
                continue
        cards = page.evaluate(CARDS_JS)
        browser.close()
    print(f"Events page: {len(data_cards)} events from its data, {len(cards)} from the page.")
    return data_cards + cards


def match(day: date, cards, today: date):
    """Info for the event covering `day`, or None."""
    for card in cards:
        rng = card_date_range(card["text"], today)
        if rng and rng[0] <= day <= rng[1] and (rng[1] - rng[0]).days <= 7:
            lines = [l.strip() for l in card["text"].split("\n") if l.strip()]
            name = next((l for l in lines if not DATE_RE.fullmatch(l) and len(l) > 3), "")
            return {"name": name[:120], "location": card.get("place", "")[:200],
                    "link": card.get("href", ""), "details": "\n".join(lines)[:600]}
    return None
