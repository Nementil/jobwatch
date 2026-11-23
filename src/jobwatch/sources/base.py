"""Source protocol.

The single most important structural decision in this project lives here:
every source splits into `fetch()` (does IO, untestable without a network)
and `parse()` (pure, fully testable against a saved fixture).

That split is what makes the parsers unit-testable. Test suites that drive a
live site instead are slow, flaky, and fail for reasons unrelated to the code
under test, which trains everyone to ignore red. Here the live checks are a
handful of separately-marked tests whose only job is to detect that a board
changed its markup; the parsing logic they guard is covered offline.
"""

from __future__ import annotations

import http.client
import logging
import time
import urllib.error
from abc import ABC, abstractmethod
from typing import Sequence

from ..models import Job

log = logging.getLogger(__name__)

# Sent on every request. A scraper that does not identify itself or offer a
# way to be contacted is indistinguishable from an abusive one, and will
# eventually be blocked on that basis alone.
USER_AGENT = (
    "jobwatch/0.1 (personal job-search monitor; "
    "+https://github.com/Nementil/jobwatch)"
)


def is_transient(exc: BaseException) -> bool:
    """True for a failure worth one more attempt: the network, not the request.

    A dropped connection, a timeout or a truncated body ("IncompleteRead") on a
    slow line says nothing about the source, and the next attempt usually
    succeeds. A 404 or 403 will fail the same way again, so only rate limiting
    and server errors count among HTTP statuses.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(exc, (urllib.error.URLError, http.client.IncompleteRead,
                            TimeoutError, ConnectionError))


class Source(ABC):
    """A place jobs come from."""

    name: str = "unnamed"
    #: Seconds to wait between requests. Never set this to 0.
    rate_limit_seconds: float = 2.0
    #: Pause before the single retry after a transient network failure.
    retry_delay_seconds: float = 5.0
    #: Least time between two real fetches. A source class sets this when the
    #: board itself states a limit; `fetchcache.apply_limit` sets it per source
    #: otherwise. 0 means "always fetch". See fetchcache.py.
    min_interval_seconds: float = 0.0
    #: True when the interval is the board's own (terms, feed ttl) rather than
    #: this tool's courtesy default. `--refresh` never overrides a hard one.
    min_interval_hard: bool = False
    #: The run's FetchCache. None (the default) means no saved copies at all:
    #: every collect() fetches, which is what a test or a library caller wants.
    fetch_cache = None
    #: True after collect() when the jobs came from the saved copy.
    served_from_cache: bool = False

    @abstractmethod
    def fetch(self) -> str:
        """Return raw payload (HTML, XML). Performs IO."""

    @abstractmethod
    def parse(self, payload: str) -> list[Job]:
        """Turn a raw payload into Jobs. Pure: no IO, no clock, no randomness."""

    def collect(self) -> list[Job]:
        """fetch + parse, with failure isolated to this source.

        A source that raises must not take the whole run down with it. One
        board changing its markup should cost you that board's listings for
        one run, not the other five boards and the report.

        A transient network failure gets one retry after a short pause: on a
        slow connection a large response can be cut off mid-download, and the
        second attempt nearly always succeeds. Anything else fails at once.

        When the run has a fetch cache and this source was fetched less than
        its interval ago, the saved copy is parsed and the network is left
        alone (fetchcache.py). Only a successful fetch is saved.
        """
        payload = self._saved_payload()
        self.served_from_cache = payload is not None
        if payload is None:
            try:
                payload = self.fetch()
            except Exception as exc:
                if not is_transient(exc):
                    log.exception("%s: fetch failed", self.name)
                    return []
                log.warning("%s: %s; retrying once in %.0fs", self.name,
                            type(exc).__name__, self.retry_delay_seconds)
                time.sleep(self.retry_delay_seconds)
                try:
                    payload = self.fetch()
                except Exception:
                    log.exception("%s: fetch failed after a retry", self.name)
                    return []
            self._save_payload(payload)
        try:
            jobs = self.parse(payload)
        except Exception:
            log.exception("%s: parse failed", self.name)
            return []
        log.info("%s: parsed %d jobs", self.name, len(jobs))
        return jobs

    # -- saved copies (fetchcache.py) ---------------------------------------

    def cache_key(self) -> str:
        """What a saved copy is filed under: the fetch URL, else the name.

        The URL, so that two config entries reading the same address share one
        copy and one interval (a trial config next to the real one), and a
        changed query is a different address and is fetched afresh.
        """
        try:
            url = getattr(self, "url", "")
        except Exception:               # a url property that needs more config
            url = ""
        return url if isinstance(url, str) and url else f"name:{self.name}"

    def _saved_payload(self) -> str | None:
        if self.fetch_cache is None or self.min_interval_seconds <= 0:
            return None
        from .fetchcache import describe

        hit = self.fetch_cache.saved(self.cache_key(), self.min_interval_seconds)
        if hit is None:
            return None
        payload, age = hit
        log.info("%s: fetched %s ago, at most one fetch per %s%s; using the saved copy",
                 self.name, describe(age), describe(self.min_interval_seconds),
                 " (the board's own limit)" if self.min_interval_hard else "")
        return payload

    def _save_payload(self, payload: str) -> None:
        if self.fetch_cache is None or not isinstance(payload, str):
            return
        try:
            self.fetch_cache.store(self.cache_key(), payload)
        except OSError:
            # A cache that cannot be written must not cost the run its jobs.
            log.warning("%s: could not save the response for reuse", self.name, exc_info=True)


def filter_jobs(
    jobs: Sequence[Job],
    keywords: Sequence[str],
    locations: Sequence[str] = (),
    exclude_keywords: Sequence[str] = (),
    exclude_companies: Sequence[str] = (),
) -> list[Job]:
    """Keyword and location filter, with exclusions.

    Empty `keywords` means "keep everything" rather than "keep nothing".
    The opposite reading is a footgun: a config with a typo'd key would
    silently report zero jobs and look like a quiet market.

    EXCLUSION BEATS INCLUSION, always. A pharma validation role whose title
    happens to contain "test" matches the keyword list and must still be
    dropped, so the exclusion runs first and there is no way for an inclusion
    to rescue an excluded job. The alternative (whichever matched more
    strongly wins) is unpredictable from the config file, and a filter you
    cannot predict from its config is one you stop trusting.

    Why this exists at all: a Danish search for QA returns two unrelated
    professions under one word. Roughly half of it is pharmaceutical quality
    assurance -- GxP, validation, batch release -- which wants a life-sciences
    degree and GMP experience, and is invisible to a keyword filter because it
    genuinely is quality assurance. Without an exclusion list that half has to
    be read and discarded by hand on every single run.
    """
    out = []
    for job in jobs:
        if exclude_companies and job.company_matches(exclude_companies):
            continue
        if exclude_keywords and job.matches(exclude_keywords, include_company=True):
            continue
        if keywords and not job.matches(keywords):
            continue
        # Location filtering is skipped entirely for a job whose `location`
        # field is empty. Absence of evidence is not evidence of absence, and
        # several real feeds (Jobindex among them) never populate it, so
        # excluding on missing data reported 0 of 27 genuine matches on a live
        # run: indistinguishable from a quiet market, and the exact failure
        # this filter must never have.
        #
        # The emptiness test is on `job.location` specifically, NOT on the
        # combined haystack. Jobindex fills `tags` with job CATEGORIES
        # ("systemudvikling og programmering"), so a haystack-level check is
        # non-empty while still carrying no location at all, which is how the
        # first attempt at this fix silently failed to fix anything.
        if locations and job.location:
            hay = f"{job.location} {' '.join(job.tags)}".lower()
            if not any(loc.lower().strip() in hay for loc in locations if loc.strip()):
                continue
        out.append(job)
    return out
