"""Shared fixtures.

Every fixture here is offline. The suite must run with no network, because a
test suite that needs the internet is a test suite people learn to skip.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from jobwatch.models import Job
from jobwatch.store import JobStore

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def no_retry_pause(monkeypatch):
    """A simulated network failure is retried once; the real 5 s pause would
    only make the offline suite slow, never more correct."""
    from jobwatch.sources.base import Source

    monkeypatch.setattr(Source, "retry_delay_seconds", 0.0)


@pytest.fixture(autouse=True)
def fetch_cache_in_tmp(monkeypatch, tmp_path):
    """A run saves each source's response for reuse. In a test that copy goes
    to a throwaway folder: never into the real `.jobwatch/fetch-cache`, where
    it would be served to the next real run as if a board had said it."""
    from jobwatch.sources import fetchcache

    monkeypatch.setattr(fetchcache, "DEFAULT_DIR", tmp_path / "fetch-cache")


@pytest.fixture
def store() -> JobStore:
    """An isolated in-memory store. No filesystem side effects, no cleanup."""
    with JobStore(":memory:") as s:
        yield s


@pytest.fixture
def sample_job() -> Job:
    return Job(
        title="QA Automation Engineer",
        company="Example ApS",
        url="https://example.com/jobs/1",
        source="testboard",
        location="Copenhagen",
        posted=date(2026, 8, 20),
    )


@pytest.fixture
def jobs() -> list[Job]:
    return [
        Job(title="QA Automation Engineer", company="Airtame",
            url="https://example.com/1", source="thehub", location="Copenhagen"),
        Job(title="Softwaretester", company="FOSS",
            url="https://example.com/2", source="jobindex", location="Hillerød"),
        Job(title="Gameplay Programmer", company="IO Interactive",
            url="https://example.com/3", source="thehub", location="Copenhagen"),
    ]


@pytest.fixture
def rss_payload() -> str:
    return (FIXTURES / "jobindex_sample.xml").read_text(encoding="utf-8")


@pytest.fixture
def browser_payload() -> str:
    return (FIXTURES / "thehub_extracted.json").read_text(encoding="utf-8")
