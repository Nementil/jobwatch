"""Finding an employer's own job feed from one of its links.

    python -m jobwatch discover https://jobs.lever.co/somestudio/1234-abc
    python -m jobwatch discover https://www.somecompany.com/careers --company "Some Company"
    python -m jobwatch discover                  every employer already applied to

A good job usually turns up first on an aggregator or in an advert pasted by
hand. The employer behind it will hire again, and its own board lists the next
opening before any aggregator does, so the employer is worth a source of its
own. Writing that source by hand means recognising which hiring system the
link belongs to and remembering the shape of its feed. This does both.

Three steps, the first two without a network:

1. The link itself often names the system: jobs.lever.co/<slug>,
   <slug>.teamtailor.com, <tenant>.wd3.myworkdayjobs.com/<site>.
2. If not, the careers page does, in the links and scripts it loads.
3. A careers page on the employer's own domain names nothing, but two systems
   leave a shape behind: Teamtailor job links look like /jobs/123456-title and
   Recruitee ones like /o/title, and both serve their feed on that domain.

Every candidate is then read once through the same source class a run would
use, so what is printed is an entry that returned jobs today, not a guess.

With no link, the store is the list: every vacancy marked applied (or further)
has shown it was worth the time, so each of their links goes through step 1
and the employers not yet in the config are printed.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

import yaml

from .sources.base import USER_AGENT

#: Statuses that mean "this one was worth applying to".
WORTHWHILE = ("applied", "interview", "offer", "rejected")

#: Boards that list many employers. A link to one says nothing about the
#: employer's own system, and the first three forbid automated reading, so
#: discover never opens them.
AGGREGATORS = ("linkedin.com", "indeed.com", "glassdoor.com", "facebook.com", "jobindex.dk",
               "it-jobbank.dk", "thehub.io", "arbetsformedlingen.se", "workwithindies.com",
               "jobicy.com", "remotive.com", "remoteok.com", "himalayas.app", "jobbank.gc.ca",
               "welcometothejungle.com", "gamesjobsdirect.com", "hitmarker.net")


def is_aggregator(url: str) -> bool:
    """True for a link to a multi-employer board (arbeitnow has one domain per country)."""
    host = urllib.parse.urlsplit(url if "//" in url else "//" + url).netloc.lower()
    return ".arbeitnow." in "." + host or any(
        host == site or host.endswith("." + site) for site in AGGREGATORS)


#: First labels that are the system's own pages, never an employer.
_NOT_A_SLUG = {"www", "app", "api", "jobs", "careers", "career", "embed", "j", "company",
               "support", "help", "blog", "status", "cdn", "assets", "static", "login"}


@dataclass(frozen=True, eq=False)
class Board:
    """One employer feed: the hiring system and the config keys that read it.

    Two boards are the same when they point at the same feed, whatever the
    link they were read from.
    """

    system: str
    entry: Mapping[str, Any]
    #: What a human still has to decide before the entry is good (a query, a place).
    note: str = ""
    #: The employer as the link spells it, for a name when none is given.
    label: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return entry_key(self.entry)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Board) and self.key == other.key

    def __hash__(self) -> int:
        return hash(self.key)


def entry_key(entry: Mapping[str, Any]) -> tuple[str, str]:
    """What makes two config entries the same feed: the type and where it points.

    Compared without case, scheme or a trailing slash, so a slug written
    "Ubisoft2" and a link spelling it "ubisoft2" are one employer.
    """
    kind = str(entry.get("type", "rss"))
    where = entry.get("slug") or entry.get("base_url") or entry.get("url") or ""
    where = re.sub(r"^https?://", "", str(where).lower()).split("?")[0].rstrip("/")
    return kind, where


def _slug(system: str, kind: str) -> Callable[[re.Match], Board | None]:
    def build(m: re.Match) -> Board | None:
        slug = urllib.parse.unquote(m.group(1))
        if slug.lower() in _NOT_A_SLUG:
            return None
        return Board(system, {"type": kind, "slug": slug}, label=slug)
    return build


def _teamtailor(m: re.Match) -> Board | None:
    if m.group(1).lower() in _NOT_A_SLUG:
        return None
    return Board("Teamtailor", {"type": "rss", "url": f"https://{m.group(1)}.teamtailor.com/jobs.rss"},
                 label=m.group(1))


def _bamboohr(m: re.Match) -> Board | None:
    if m.group(1).lower() in _NOT_A_SLUG:
        return None
    base = f"https://{m.group(1)}.bamboohr.com/careers"
    return Board("BambooHR", {"type": "json", "url": f"{base}/list", "items": "result",
                              "title_field": "jobOpeningName", "url_template": base + "/{id}",
                              "location_field": "location.city"}, label=m.group(1))


def _workday(m: re.Match) -> Board | None:
    host, site = m.group(1), m.group(2)
    return Board(
        "Workday",
        {"type": "sitemap", "url": f"https://{host}/{site}/siteMap.xml", "path": "/job/",
         "query": "", "detail_limit": 10, "min_interval_hours": 24},
        note=("every job worldwide is listed: narrow it with `query:` (title words, as the "
              'address spells them) or `path:` (a town, e.g. "/job/Ballerup/"). Workday answers '
              "429 after a few quick requests, so keep `detail_limit` low"),
        label=site)


def _hr_manager(m: re.Match) -> Board | None:
    alias = m.group(1)
    return Board("HR Manager", {
        "type": "json",
        "url": f"https://recruiter-api.hr-manager.net/jobportal.svc/{alias}/positionlist/json/",
        "items": "Items", "title_field": "Name", "url_template": "{AdvertisementUrl}",
        "location_field": "PositionLocation.Name", "description_field": "ShortDescription"},
        label=alias)


def _oracle(m: re.Match) -> Board | None:
    host, site = m.group(1), m.group(2)
    return Board("Oracle Recruiting", {
        "type": "json",
        "url": (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
                "?onlyData=true&expand=requisitionList.secondaryLocations"
                f"&finder=findReqs;siteNumber={site},limit=100,sortBy=POSTING_DATES_DESC"),
        "items": "items.0.requisitionList", "title_field": "Title",
        "url_template": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{{Id}}",
        "location_field": "PrimaryLocation", "description_field": "ShortDescriptionStr"},
        label=site)


#: (pattern, builder). Tried in order against a link, and against a page's source.
_RULES: tuple[tuple[re.Pattern, Callable[[re.Match], Board | None]], ...] = tuple(
    (re.compile(pattern, re.I), build) for pattern, build in (
        (r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([\w-]+)",
         _slug("Greenhouse", "greenhouse")),
        (r"jobs\.(?:eu\.)?lever\.co/([\w-]+)", _slug("Lever", "lever")),
        (r"jobs\.ashbyhq\.com/([\w%.-]+)", _slug("Ashby", "ashby")),
        (r"apply\.workable\.com/([\w-]+)", _slug("Workable", "workable")),
        (r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", _slug("SmartRecruiters", "smartrecruiters")),
        (r"([\w-]+)\.breezy\.hr", _slug("Breezy", "breezy")),
        (r"([\w-]+)\.recruitee\.com", _slug("Recruitee", "recruitee")),
        (r"([\w-]+)\.easycruit\.com", _slug("EasyCruit", "easycruit")),
        (r"([\w-]+)\.teamtailor\.com", _teamtailor),
        (r"([\w-]+)\.bamboohr\.com", _bamboohr),
        (r"([\w-]+\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", _workday),
        (r"hr-manager\.net/[^\s\"'<>]*?[?&;]customer=([\w-]+)", _hr_manager),
        (r"recruiter-api\.hr-manager\.net/jobportal\.svc/([\w-]+)", _hr_manager),
        (r"([\w.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)", _oracle),
    ))


def from_url(url: str) -> Board | None:
    """The feed a link names by itself, or None. No network."""
    for pattern, build in _RULES:
        m = pattern.search(url)
        board = build(m) if m else None
        if board is not None:
            return board
    return None


def from_html(page: str) -> list[Board]:
    """Every feed a page's source points at, in the order the rules list them."""
    found: list[Board] = []
    for pattern, build in _RULES:
        for m in pattern.finditer(page):
            board = build(m)
            if board is not None and board not in found:
                found.append(board)
    return found


def from_shape(url: str, page: str = "") -> list[Board]:
    """Feeds a careers page on the employer's own domain may serve.

    These are candidates, not findings: nothing in the page proves them, so the
    caller has to read each one before believing it.
    """
    parts = urllib.parse.urlsplit(url)
    if not parts.netloc:
        return []
    origin = f"{parts.scheme or 'https'}://{parts.netloc}"
    labels = parts.netloc.lower().split(".")
    label = labels[-2] if len(labels) > 1 else labels[0]      # jobs.example.com -> example
    text = page.lower()
    found: list[Board] = []
    if re.search(r"/jobs/\d{5,}-", parts.path + " " + page) or "teamtailor" in text:
        found.append(Board("Teamtailor (own domain)", {"type": "rss", "url": f"{origin}/jobs.rss"},
                           label=label))
    if re.match(r"/o/[\w-]+", parts.path) or "recruitee" in text:
        found.append(Board("Recruitee (own domain)",
                           {"type": "recruitee", "slug": label, "base_url": origin}, label=label))
    if "successfactors" in text or "rmkcdn" in text or "jobs2web" in text:
        found.append(Board(
            "SAP SuccessFactors",
            {"type": "successfactors", "base_url": origin, "query": "test qa software support"},
            note="`query:` is a starting point: words a job's address must contain", label=label))
    return found


def get(url: str) -> tuple[str, str]:
    """(address after redirects, page source). One request, identified as jobwatch."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.geturl(), response.read(3_000_000).decode("utf-8", errors="replace")


def find(url: str, fetch: Callable[[str], tuple[str, str]] = get) -> list[Board]:
    """Candidate feeds for one link, best first. Fetches the page only if the link is not enough."""
    board = from_url(url)
    if board is not None:
        return [board]
    if is_aggregator(url):
        return []
    try:
        final, page = fetch(url)
    except urllib.error.HTTPError:
        # A job that has closed answers 404 or 410. Its address may still show
        # the shape of the board it was on, which is all step 3 needs.
        return from_shape(url)
    board = from_url(final)
    if board is not None:
        return [board]
    found = from_html(page)
    for candidate in from_shape(final, page):
        if candidate not in found:
            found.append(candidate)
    return found


def count_jobs(entry: Mapping[str, Any]) -> int:
    """How many jobs the entry returns right now, read the way a run reads it.

    A sitemap source would fetch up to forty job pages to answer that, which is
    too much for a check, so for those the job pages its sitemap lists are
    counted instead.
    """
    from .cli import build_sources
    from .sources.ats import _fetch_json

    built = build_sources({"sources": [{"name": "discover", "company": "discover", **entry}]})
    if not built:
        raise ValueError("the entry does not build a source")
    source = built[0]
    if entry.get("type") == "sitemap":
        return len(source.job_urls(_fetch_json(source.url, 0)))
    if entry.get("type") == "successfactors":
        return len(source.job_urls(_fetch_json(f"{source.base_url}/sitemap.xml", 0)))
    return len(source.parse(source.fetch()))


def source_name(text: str) -> str:
    """A config `name:` from a company name or a slug: lower case, words joined by "-"."""
    plain = text.lower().translate(str.maketrans("æøåäöüéèáàíóúñçß", "eoaaoueeaaiounc" + "s"))
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "employer"


def render(board: Board, company: str = "", name: str = "") -> str:
    """The entry as config text, ready to paste under `sources:`."""
    entry = dict(board.entry)
    label = company or board.label or str(entry.get("slug") or "employer")
    ordered = {"name": name or source_name(label), "type": entry.pop("type")}
    ordered.update(entry)
    ordered["company"] = company or label
    ordered["enabled"] = True
    text = yaml.safe_dump([ordered], sort_keys=False, allow_unicode=True, width=1000)
    return "".join("  " + line + "\n" for line in text.splitlines())


def known_keys(config: Mapping[str, Any]) -> set[tuple[str, str]]:
    """The feeds a config already reads, switched off or not."""
    return {entry_key(entry) for entry in config.get("sources", []) if isinstance(entry, Mapping)}


_COMPANY_FORM = re.compile(r"\b(a/s|aps|ab|as|oy|gmbh|ag|inc|ltd|llc|sa|srl|spa|bv|group|studios?)\b\.?")


def _employer(name: str) -> str:
    """A company name without its legal form, for comparing two spellings of it."""
    return " ".join(_COMPANY_FORM.sub(" ", name.lower()).replace(",", " ").split())


def known_employers(config: Mapping[str, Any]) -> set[str]:
    """Employers a config already has a source for, by `company:` and by `name:`."""
    names: set[str] = set()
    for entry in config.get("sources", []):
        if isinstance(entry, Mapping):
            names.update(_employer(str(entry.get(k) or "").replace("-", " ")) for k in ("company", "name"))
    return names - {""}


def _is_known(who: str, employers: set[str]) -> bool:
    """True when a config name is this employer, or the first words of it.

    A source is usually named by the short form ("paradox") while a board
    spells the employer out ("Paradox Interactive"). Very short names are
    compared whole, since "ab" starts too many companies.
    """
    return who in employers or any(len(name) > 3 and who.startswith(name + " ") for name in employers)


@dataclass(frozen=True)
class Lead:
    """An employer from the store: the feed its link names, or none."""

    company: str
    url: str
    board: Board | None


def from_rows(rows: Iterable[Mapping[str, Any]], config: Mapping[str, Any]) -> list[Lead]:
    """One lead per employer the config has no source for yet. No network.

    Leads whose link names a feed, or has the shape of one, come first. An
    employer whose links show nothing (an aggregator's page, the employer's
    own site) follows without a feed, so it can be listed for a human to look up.
    """
    keys, employers = known_keys(config), known_employers(config)
    feeds: dict[str, Lead] = {}
    plain: dict[str, Lead] = {}
    covered: set[str] = set()
    for row in rows:
        company, url = str(row["company"] or "").strip(), str(row["url"] or "").strip()
        who = _employer(company)
        if not who:
            continue
        board = from_url(url) if url else None
        if board is None and url and not is_aggregator(url):
            # The address alone can show the board's shape (step 3, no page needed).
            board = next(iter(from_shape(url)), None)
        if _is_known(who, employers) or (board is not None and board.key in keys):
            covered.add(who)
        elif board is None:
            plain.setdefault(who, Lead(company, url, None))
        elif board.key not in {lead.board.key for lead in feeds.values()}:
            feeds.setdefault(who, Lead(company, url, board))
    leads = [lead for who, lead in feeds.items() if who not in covered]
    return leads + [lead for who, lead in plain.items() if who not in covered and who not in feeds]
