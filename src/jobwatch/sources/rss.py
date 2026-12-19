"""RSS/Atom sources.

Preferred over browser scraping wherever a board publishes a feed. A feed is
offered *for* machine consumption, so using it needs no justification, it is
an order of magnitude cheaper than driving a browser, and its structure is
far more stable than rendered HTML.

Jobindex, the largest Danish board, publishes feeds for saved searches, which
is why the Danish market is reachable here without scraping anything.
"""

from __future__ import annotations

import html
import re
import time
import urllib.request
from datetime import date
from typing import Any

import feedparser

from ..models import Job, normalise_text
from .base import USER_AGENT, Source


def _entry_date(entry: Any) -> date | None:
    """Best-effort publication date.

    Feeds disagree about which field carries the date and some omit it, so a
    missing date is normal and must not drop the entry: `posted` is display
    metadata, not part of the job's identity.
    """
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = getattr(entry, key, None)
        if parsed:
            try:
                return date(parsed.tm_year, parsed.tm_mon, parsed.tm_mday)
            except (ValueError, AttributeError):
                continue
    return None


def _entry_company(entry: Any, fallback: str) -> str:
    """Company name, which feeds scatter across several fields.

    Falls back to the source name rather than failing, because Job requires a
    company and dropping an otherwise-valid vacancy over a missing byline
    would be the wrong trade.
    """
    for key in ("author", "publisher", "source"):
        value = getattr(entry, key, None)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, dict) and value.get("title"):
            return str(value["title"])
    tags = getattr(entry, "tags", None) or []
    for tag in tags:
        term = tag.get("term") if isinstance(tag, dict) else None
        if term:
            return str(term)
    return fallback


def _entry_description(entry: Any) -> str:
    """The ad body: Atom `content` when present, else the RSS summary.

    Teamtailor publishes the full ad; Jobindex a teaser. Either is enough
    for the language check, which is what needs it.
    """
    best = ""
    for item in getattr(entry, "content", None) or []:
        value = item.get("value", "") if isinstance(item, dict) else ""
        if len(value) > len(best):
            best = value
    summary = getattr(entry, "summary", None)
    if isinstance(summary, str) and len(summary) > len(best):
        best = summary
    return best


_BRACKET_TAGS = re.compile(r"Tags:\s*((?:\[[^\]]+\]\s*)+)\s*$")


def _bracket_tags(summary: str) -> tuple[str, ...]:
    """"... Tags: [QA & CS] [Full Time]" at the end of a summary, as tags."""
    match = _BRACKET_TAGS.search(summary.strip()) if isinstance(summary, str) else None
    return tuple(re.findall(r"\[([^\]]+)\]", match.group(1))) if match else ()


# A "where" that is not a place: "Anywhere", "CET ± 2 hours", "Europe",
# "San Francisco, CA or Remote". Marked remote so the location filter keeps
# it when "Remote" is configured, and the ranking can weigh the restriction.
_NOT_A_PLACE = re.compile(
    r"anywhere|remote|±|\butc|\bgmt|\b[a-z]?[ecmp][sd]?t\b|europe|america|latam|asia|pacific|emea",
    re.I,
)


def _place_or_remote(where: str) -> str:
    where = normalise_text(where)
    if not where:
        return ""
    if where.lower() == "anywhere":
        return "Remote (Worldwide)"
    return f"Remote ({where})" if _NOT_A_PLACE.search(where) else where


def split_title_company(title: str) -> tuple[str, str]:
    """Split a "<job title>, <company>" title into its two halves.

    Jobindex encodes the employer at the end of the title and puts a broad
    job *category* in the author field, so reading `author` as the company
    labels every Danish listing "Systemudvikling og programmering". Found by
    running against the live feed; no fixture would have revealed it, because
    I wrote the fixture from what I assumed the format was.

    Splits on the LAST comma, so titles that legitimately contain commas
    ("...kvalitet, koordinering og automatisering, Danske Spil A/S") still
    resolve correctly. A company name containing a comma would defeat this;
    that is an accepted limitation of a heuristic, not a bug to chase.

    Returns (title, company). Company is empty when there is no comma, which
    lets the caller fall back rather than inventing an employer.
    """
    text = normalise_text(title)
    if "," not in text:
        return text, ""
    head, _, tail = text.rpartition(",")
    head, tail = head.strip(), tail.strip()
    # Refuse implausible splits rather than mangling a legitimate title.
    if not head or not tail or len(tail) > 60:
        return text, ""
    return head, tail


class RSSSource(Source):
    """Reads jobs from any RSS or Atom feed.

    company_in_title: set for feeds that append the employer to the title
    (Jobindex does). Off by default because most feeds do not.

    employer_feed: set for a feed that belongs to ONE employer (a studio's own
    careers page). Every job is then that employer's, whatever the entry's
    byline says: a Squarespace jobs page credits each post to the staff member
    who wrote it, so the author field holds a person's name, not the company.
    """

    def __init__(
        self,
        name: str,
        url: str,
        default_company: str = "",
        company_in_title: bool = False,
        company_before_colon: bool = False,
        title_pattern: str = "",
        employer_feed: bool = False,
    ) -> None:
        self.name = name
        self.url = url
        self.default_company = default_company or name
        self.company_in_title = company_in_title
        self.employer_feed = employer_feed
        #: We Work Remotely titles read "Company: Job title".
        self.company_before_colon = company_before_colon
        #: A regex with named groups `company`, `title` and optionally
        #: `location`, for feeds that write a sentence instead of a title.
        #: Work With Indies: "<company> is hiring a <title> to work from <where>".
        self.title_pattern = re.compile(title_pattern) if title_pattern else None

    def fetch(self) -> str:
        request = urllib.request.Request(self.url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode("utf-8", errors="replace")
        time.sleep(self.rate_limit_seconds)
        return payload

    def parse(self, payload: str) -> list[Job]:
        feed = feedparser.parse(payload)
        places = teamtailor_places(payload) if "<tt:location>" in payload else {}
        jobs: list[Job] = []
        for entry in feed.entries:
            title = getattr(entry, "title", "")
            link = getattr(entry, "link", "")
            if not title or not link:
                continue
            tags = tuple(
                t.get("term", "") for t in (getattr(entry, "tags", None) or [])
                if isinstance(t, dict) and t.get("term")
            ) + _bracket_tags(getattr(entry, "summary", "") or "")

            company = ""
            location = ""
            match = self.title_pattern.fullmatch(title.strip()) if self.title_pattern else None
            if match:
                parts = match.groupdict()
                company, title = parts.get("company") or "", parts.get("title") or title
                location = _place_or_remote(parts.get("location") or "")
            elif self.company_before_colon and ": " in title:
                company, _, title = title.partition(": ")
            elif self.company_in_title:
                title, company = split_title_company(title)
            if self.employer_feed:
                company = self.default_company
            elif not company:
                company = _entry_company(entry, self.default_company)

            try:
                jobs.append(
                    Job(
                        title=title,
                        company=company,
                        url=link,
                        source=self.name,
                        location=location or places.get(link, "") or normalise_location(entry),
                        posted=_entry_date(entry),
                        tags=tags,
                        description=_entry_description(entry),
                    )
                )
            except ValueError:
                # Job's own validation rejected it (no title or company after
                # normalisation). Skip the entry, keep the rest of the feed.
                continue
        return jobs


# Place names scanned for when a feed publishes no location field at all.
#
# Ordered longest-first so "Kongens Lyngby" is found before "Lyngby" and
# "Frederiksberg" before "Frederiksborg" would ever be reached. Danish and
# English spellings both appear because feeds mix them freely, and the
# Swedish side is here because Malmo is 35 minutes from Copenhagen and is the
# same labour market for an EU citizen.
LOCATION_HINTS: tuple[str, ...] = (
    "Kongens Lyngby", "Copenhagen", "Kobenhavn", "Kobenhavn", "Kobenhavn V",
    "Frederiksberg", "Frederiksborg", "Hillerod", "Roskilde", "Ballerup",
    "Glostrup", "Brondby", "Taastrup", "Herlev", "Soborg", "Horsholm",
    "Kolding", "Esbjerg", "Randers", "Horsens", "Silkeborg", "Vejle",
    "Aalborg", "Alborg", "Aarhus", "Arhus", "Odense", "Viborg", "Lyngby",
    "Helsingborg", "Stockholm", "Gothenburg", "Goteborg", "Lund", "Malmo",
    "Jylland", "Jutland", "Sjaelland", "Zealand", "Fyn", "Funen",
)
# Towns and regions only. The list used to end with "Denmark", "Danmark",
# "Sweden", "Sverige", "Remote" and "Hybrid", and each of them hid vacancies:
# an ad saying "en af Danmarks største" was labelled "Danmark", and a location
# filter made of town names then dropped it, where the same ad with no label
# would have been kept. 13 of 123 listings in one run of a Copenhagen-only
# search went that way. A country or a way of working cannot place a job in a
# town, so it is no better than no guess, and it is not guessed.


def _location_from_text(*fragments: str) -> str:
    """First place name found in any fragment, or "".

    A HEURISTIC, and worth naming as one. Jobindex, which is most of the
    Danish volume here, publishes no location element at all: not in
    `location`, not in `where`, not in `region`. The choice is between an
    empty column on most rows and a guess read out of the text the feed does
    publish.

    A guess is the better trade because of how this value is used. It is shown
    so a human can tell Copenhagen from Aalborg at a glance, and it is
    deliberately not part of `Job.fingerprint`. It IS read by the location
    filter, though: the filter skips a job with no location and tests one that
    has any, guessed or not. So a guess can hide a vacancy an empty field would
    have shown, which is why only towns and regions are guessed (see the note
    under LOCATION_HINTS) and anything vaguer is left empty.

    First match wins rather than collecting all of them, because a job listed
    in three offices is still one job and the point is a rough orientation,
    not an accurate address.
    """
    for fragment in fragments:
        if not fragment:
            continue
        lowered = fragment.lower()
        for hint in LOCATION_HINTS:
            if hint.lower() in lowered:
                return hint
    return ""


_ITEM = re.compile(r"<item\b[^>]*>(.*?)</item>", re.S)
_TT_LOCATION = re.compile(r"<tt:location>(.*?)</tt:location>", re.S)


def _element(block: str, tag: str) -> str:
    m = re.search(rf"<{tag}>(.*?)</{tag}>", block, re.S)
    return normalise_text(html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1)))) if m else ""


def teamtailor_places(payload: str) -> dict[str, str]:
    """Every place of every job in a Teamtailor feed, by job link.

    Teamtailor gives each office of a job its own <tt:location>. The feed
    parser keeps one value per element name, so of a job open in Stockholm,
    Uppsala and Växjö it remembers Växjö alone, and the location filter then
    drops a job that Stockholm would have kept. The feed text is read
    instead: "Stockholm, Sweden; Uppsala, Sweden; Växjö, Sweden". A job
    marked fully remote gets "Remote" as one more place.
    """
    places: dict[str, str] = {}
    for item in _ITEM.findall(payload):
        link = _element(item, "link")
        found = []
        for block in _TT_LOCATION.findall(item):
            town = _element(block, "tt:city") or _element(block, "tt:name")
            found.append(", ".join(p for p in (town, _element(block, "tt:country")) if p))
        if _element(item, "remoteStatus") == "fully":
            found.append("Remote")
        if link and any(found):
            places[link] = "; ".join(dict.fromkeys(p for p in found if p))
    return places


def normalise_location(entry: Any) -> str:
    """Pull a location out of whichever field the feed happens to use.

    Tries the structured fields first and only then falls back to reading the
    text, so a feed that does the right thing is never second-guessed.
    """
    for key in ("location", "where", "region"):
        value = getattr(entry, key, None)
        if isinstance(value, str) and value.strip():
            return value

    summary = getattr(entry, "summary", None)
    title = getattr(entry, "title", None)
    return _location_from_text(
        summary if isinstance(summary, str) else "",
        title if isinstance(title, str) else "",
    )
