"""Job boards that publish a sitemap of job pages carrying schema.org JobPosting data.

Some boards have no feed and no API, and still publish everything a reader
needs for machines: a sitemap listing every job page with the date it last
changed, and on each page a `<script type="application/ld+json">` block of
type JobPosting (title, employer, town, date, advert text). Search engines
read exactly these two things, which is why they are there and why they stay
stable while the visible page is redesigned.

gastrojob.dk is the example that motivated this module: Denmark's hospitality
board, WordPress, an empty RSS feed, no jobs API, and a robots.txt that allows
everything.

A sitemap can list hundreds of pages and fetching all of them daily would be
rude, so the same restraint as SuccessFactorsSource applies: only pages whose
address has a `query` word are fetched, newest first, at most `detail_limit`
of them, with the usual delay between requests. Give the source a
`min_interval_hours:` of 24 in the config; nothing on such a board changes
faster than that.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from typing import Any, Iterator

from ..models import Job
from .ats import _COUNTRY_CODES, _fetch_json
from .base import Source
from .boards import parse_date

_URL_ENTRY = re.compile(r"<url>(.*?)</url>", re.S)
_LOC = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S)
_LASTMOD = re.compile(r"<lastmod>\s*(.*?)\s*</lastmod>", re.S)
# Some sites write the "+" of the type as an HTML entity (jobdanmark.dk: "ld&#x2B;json").
_LD_JSON = re.compile(
    r"<script[^>]*type\s*=\s*[\"']application/ld(?:\+|&#x2B;|&#43;|&plus;)json[\"'][^>]*>(.*?)</script>",
    re.S | re.I)
_TAG = re.compile(r"<[^>]+>")


def _plain(value: Any) -> str:
    """Text of a field that may hold HTML, entities, or nothing."""
    if not isinstance(value, str):
        return ""
    return " ".join(html.unescape(_TAG.sub(" ", html.unescape(value))).split())


def _postings(node: Any) -> Iterator[dict]:
    """Every JobPosting object in a decoded ld+json block.

    The block is a single object, a list of them, or a wrapper with "@graph"
    (Yoast and other SEO plugins put the page's own objects there).
    """
    if isinstance(node, list):
        for item in node:
            yield from _postings(item)
    elif isinstance(node, dict):
        kind = node.get("@type")
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            yield node
        yield from _postings(node.get("@graph"))


def _name(value: Any) -> str:
    """A schema.org value that is either text or an object with a name."""
    if isinstance(value, dict):
        return _plain(value.get("name"))
    return _plain(value)


def _place(value: Any) -> str:
    """ "København, Denmark" from one jobLocation entry."""
    if not isinstance(value, dict):
        return _plain(value)
    address = value.get("address")
    if not isinstance(address, dict):
        return _plain(address) or _plain(value.get("name"))
    country = _name(address.get("addressCountry"))
    parts = [_plain(address.get("addressLocality")), _COUNTRY_CODES.get(country.upper(), country)]
    return ", ".join(p for p in parts if p)


class JobPostingSitemapSource(Source):
    """A sitemap of job pages, each read through its JobPosting block.

    url:           the sitemap that lists the job pages.
    query:         words, any of which must start a word of a page's address
                   ("tjener" keeps .../erfaren-tjener-soeges/). Write them as
                   the address spells them: Danish boards turn ø into "oe".
                   Empty keeps every job page. A prefilter, not the filter:
                   the real title goes through the keyword filter afterwards.
    path:          what a job page's address contains, to leave out the
                   sitemap's other pages. "/job/" by default. A list keeps a
                   page that contains any of them, which is how one place is
                   picked on a site that puts the town in the address
                   (Workday: ["/job/Ballerup/", "/job/Copenhagen/"]).
    detail_limit:  the most pages fetched in one run, newest first.
    """

    def __init__(self, name: str, query: str = "", url: str = "", company: str = "",
                 path: str | list[str] = "/job/", detail_limit: int = 40) -> None:
        if not url:
            raise KeyError("url")
        self.name = name
        self.url = url
        self.company = company
        self.path = path
        self.paths = tuple(p for p in ([path] if isinstance(path, str) else path) if p)
        self.words = tuple(w.lower() for w in str(query).replace(",", " ").split())
        self.detail_limit = int(detail_limit)

    def wanted(self, url: str) -> bool:
        if self.paths and not any(p in url for p in self.paths):
            return False
        slug = urllib.parse.unquote(url.rstrip("/").rsplit("/", 1)[-1]).lower()
        tokens = [t for t in re.split(r"[^a-z0-9]+", slug) if t]
        return not self.words or any(t.startswith(w) for t in tokens for w in self.words)

    def job_urls(self, sitemap: str) -> list[str]:
        """Wanted job pages, the most recently changed first."""
        dated: list[tuple[str, str]] = []
        for entry in _URL_ENTRY.findall(sitemap):
            loc = _LOC.search(entry)
            if not loc:
                continue
            url = html.unescape(loc.group(1))
            if self.wanted(url):
                modified = _LASTMOD.search(entry)
                dated.append((modified.group(1) if modified else "", url))
        # ISO dates sort as text. A page with no date sorts last, and the sort
        # is stable, so undated pages keep the sitemap's own order.
        dated.sort(key=lambda pair: pair[0], reverse=True)
        return [url for _, url in dated]

    def fetch(self) -> str:
        sitemap = _fetch_json(self.url, self.rate_limit_seconds)
        pages: dict[str, str] = {}
        for url in self.job_urls(sitemap)[: self.detail_limit]:
            try:
                pages[url] = _fetch_json(url, self.rate_limit_seconds)
            except OSError:
                continue          # one unreachable page costs that job, not the run
        return json.dumps(pages)

    @staticmethod
    def posting(page: str) -> dict | None:
        """The page's JobPosting object, or None when it has none."""
        for block in _LD_JSON.findall(page):
            try:
                # strict=False: real pages put raw line breaks inside the text.
                data = json.loads(block, strict=False)
            except ValueError:
                continue          # a broken block costs that block only
            for found in _postings(data):
                return found
        return None

    def parse_page(self, url: str, page: str) -> Job | None:
        posting = self.posting(page)
        if posting is None:
            return None
        places = posting.get("jobLocation")
        places = places if isinstance(places, list) else [places]
        location = "; ".join(p for p in (_place(place) for place in places if place) if p)
        if posting.get("jobLocationType") == "TELECOMMUTE":
            location = f"{location}; Remote" if location else "Remote"
        kinds = posting.get("employmentType")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        try:
            return Job(
                title=_plain(posting.get("title")),
                company=(_name(posting.get("hiringOrganization")) or self.company
                         or urllib.parse.urlsplit(self.url).netloc),
                url=url,
                source=self.name,
                location=location,
                posted=parse_date(posting.get("datePosted")),
                tags=tuple(k for k in kinds if isinstance(k, str) and k),
                # Left as written: Job turns paragraphs and list items into
                # lines, which the language check reads one clause at a time.
                description=(posting.get("description")
                             if isinstance(posting.get("description"), str) else ""),
            )
        except ValueError:
            return None

    def parse(self, payload: str) -> list[Job]:
        pages = json.loads(payload)
        if not isinstance(pages, dict):
            return []
        jobs = [self.parse_page(url, page) for url, page in pages.items() if isinstance(page, str)]
        return [j for j in jobs if j is not None]
