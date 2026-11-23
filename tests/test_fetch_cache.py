"""A source is fetched at most once per interval; in between, its saved copy is parsed.

The clock is injected, so "six hours later" is an assignment, not a wait.
"""

from __future__ import annotations

import pytest

from jobwatch import cli
from jobwatch.config import collect_matching
from jobwatch.models import Job
from jobwatch.sources.base import Source
from jobwatch.sources.fetchcache import FetchCache, apply_limit, attach, describe, settings

HOUR = 3600.0


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Counting(Source):
    """Counts its fetches and returns a payload naming the fetch number."""

    def __init__(self, name="board", url="https://board.invalid/api?q=qa", fail=None):
        self.name = name
        self.url = url
        self.fail = fail
        self.calls = 0

    def fetch(self) -> str:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return f"payload-{self.calls}"

    def parse(self, payload: str) -> list[Job]:
        return [Job(title=f"QA Tester ({payload})", company="X",
                    url="https://x.invalid/1", source=self.name)]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def cache(tmp_path, clock) -> FetchCache:
    return FetchCache(tmp_path / "cache", clock=clock)


def limited(cache, hours=6.0, **kw) -> Counting:
    src = Counting(**kw)
    src.fetch_cache = cache
    src.min_interval_seconds = hours * HOUR
    return src


class TestInterval:
    def test_second_collect_inside_the_interval_does_not_fetch(self, cache, clock):
        src = limited(cache)
        first = src.collect()
        clock.advance(5 * HOUR)
        second = src.collect()
        assert src.calls == 1
        assert second == first                      # parsed from the saved copy
        assert src.served_from_cache is True

    def test_fetches_again_once_the_interval_has_passed(self, cache, clock):
        src = limited(cache)
        src.collect()
        clock.advance(6 * HOUR)                     # exactly the limit: allowed again
        jobs = src.collect()
        assert src.calls == 2
        assert "payload-2" in jobs[0].title
        assert src.served_from_cache is False

    def test_a_new_fetch_starts_a_new_interval(self, cache, clock):
        src = limited(cache)
        src.collect()
        clock.advance(7 * HOUR)
        src.collect()                               # second real fetch
        clock.advance(5 * HOUR)
        src.collect()                               # 5 h after the second one: saved copy
        assert src.calls == 2

    def test_without_a_cache_every_collect_fetches(self):
        src = Counting()
        src.min_interval_seconds = 6 * HOUR
        src.collect()
        src.collect()
        assert src.calls == 2

    def test_zero_interval_always_fetches_but_still_saves(self, cache, clock):
        src = limited(cache, hours=0)
        src.collect()
        src.collect()
        assert src.calls == 2
        assert cache.age(src.cache_key()) == 0.0


class TestWhatIsSaved:
    def test_a_failed_fetch_is_not_saved_and_starts_no_interval(self, cache):
        src = limited(cache, fail=ValueError("404-like"))
        assert src.collect() == []
        assert cache.age(src.cache_key()) is None
        src.fail = None
        assert len(src.collect()) == 1              # next run goes to the network
        assert src.calls == 2

    def test_a_failure_keeps_the_previous_copy(self, cache, clock):
        src = limited(cache)
        src.collect()
        clock.advance(7 * HOUR)
        src.fail = ValueError("down")
        assert src.collect() == []                  # the run reports the failure...
        clock.advance(1 * HOUR)
        assert cache.saved(src.cache_key(), 24 * HOUR)[0] == "payload-1"   # ...the copy survives

    def test_a_payload_that_fails_to_parse_is_still_saved(self, cache):
        class BadParse(Counting):
            def parse(self, payload):
                raise ValueError("markup changed")

        src = BadParse()
        src.fetch_cache = cache
        src.min_interval_seconds = HOUR
        assert src.collect() == []
        assert src.collect() == []
        assert src.calls == 1                       # the parser can be fixed against the copy

    def test_a_corrupt_file_is_the_same_as_never_fetched(self, cache):
        src = limited(cache)
        src.collect()
        for path in cache.directory.iterdir():
            path.write_text("{not json", encoding="utf-8")
        src.collect()
        assert src.calls == 2


class TestKey:
    def test_same_url_under_two_names_shares_one_copy(self, cache):
        real = limited(cache, name="remotive")
        trial = limited(cache, name="remotive-trial")       # a trial config, same address
        real.collect()
        trial.collect()
        assert (real.calls, trial.calls) == (1, 0)

    def test_a_changed_query_is_a_different_address(self, cache):
        qa = limited(cache, url="https://board.invalid/api?q=qa")
        test = limited(cache, url="https://board.invalid/api?q=test")
        qa.collect()
        test.collect()
        assert (qa.calls, test.calls) == (1, 1)

    def test_a_source_without_a_url_is_filed_under_its_name(self, cache):
        src = limited(cache, url="")
        assert src.cache_key() == "name:board"
        src.collect()
        src.collect()
        assert src.calls == 1


class TestLimits:
    """Where a source's interval comes from, and what --refresh may lift."""

    class Declared(Counting):
        min_interval_seconds = 6 * HOUR             # "the board says four times a day"

    def test_soft_default_for_a_source_with_no_limit_of_its_own(self):
        src = Counting()
        apply_limit(src, {}, {})
        assert (src.min_interval_seconds, src.min_interval_hard) == (1 * HOUR, False)

    def test_the_default_is_configurable(self):
        src = Counting()
        apply_limit(src, {}, {"fetch": {"default_min_interval_hours": 3}})
        assert src.min_interval_seconds == 3 * HOUR

    def test_a_limit_declared_by_the_source_class_is_hard(self):
        src = self.Declared()
        apply_limit(src, {}, {})
        assert (src.min_interval_seconds, src.min_interval_hard) == (6 * HOUR, True)

    def test_the_config_entry_sets_a_hard_limit(self):
        src = Counting()
        apply_limit(src, {"min_interval_hours": 24}, {})
        assert (src.min_interval_seconds, src.min_interval_hard) == (24 * HOUR, True)

    def test_the_config_may_raise_a_boards_limit_but_not_lower_it(self):
        raised, lowered = self.Declared(), self.Declared()
        apply_limit(raised, {"min_interval_hours": 12}, {})
        apply_limit(lowered, {"min_interval_hours": 1}, {})
        assert raised.min_interval_seconds == 12 * HOUR
        assert lowered.min_interval_seconds == 6 * HOUR

    def test_refresh_lifts_the_soft_default_only(self, cache):
        soft, hard = Counting(name="soft", url="https://a.invalid"), self.Declared(name="hard", url="https://b.invalid")
        for src in (soft, hard):
            apply_limit(src, {}, {})
        attach([soft, hard], {}, refresh=False, cache=cache)
        soft.collect(), hard.collect()

        soft2, hard2 = Counting(name="soft", url="https://a.invalid"), self.Declared(name="hard", url="https://b.invalid")
        for src in (soft2, hard2):
            apply_limit(src, {}, {})
        attach([soft2, hard2], {}, refresh=True, cache=cache)
        soft2.collect(), hard2.collect()
        assert soft2.calls == 1                     # fetched again on request
        assert hard2.calls == 0                     # the board's limit stands

    def test_disabled_in_config_attaches_nothing(self):
        src = Counting()
        assert attach([src], {"fetch": {"enabled": False}}) is None
        assert src.fetch_cache is None

    def test_settings_defaults(self):
        conf = settings({})
        assert conf["enabled"] is True and conf["default_min_interval_hours"] == 1.0

    @pytest.mark.parametrize("kind, hours", [
        ("remotive", 6), ("remoteok", 6), ("jobicy", 6), ("himalayas", 24), ("arbeitnow", 6),
    ])
    def test_the_remote_boards_carry_their_own_limit(self, kind, hours):
        (src,) = cli.build_sources({"sources": [{"name": kind, "type": kind, "query": "qa"}]})
        assert (src.min_interval_seconds, src.min_interval_hard) == (hours * HOUR, True)

    def test_an_rss_entry_takes_its_limit_from_the_config(self):
        (src,) = cli.build_sources({"sources": [
            {"name": "feed", "type": "rss", "url": "https://x.invalid/rss", "min_interval_hours": 24},
        ]})
        assert (src.min_interval_seconds, src.min_interval_hard) == (24 * HOUR, True)


class TestRunWiring:
    def test_a_real_run_reuses_the_copy_and_says_so(self, monkeypatch, tmp_path, caplog):
        built: list[Counting] = []

        def build(config):
            src = Counting()
            apply_limit(src, {}, config)
            built.append(src)
            return [src]

        monkeypatch.setattr(cli, "build_sources", build)
        config = {"keywords": ["QA"], "fetch": {"cache_dir": str(tmp_path / "c")}}
        first, _ = collect_matching(config)
        with caplog.at_level("WARNING"):
            second, _ = collect_matching(config)
        assert [s.calls for s in built] == [1, 0]
        assert second == first
        assert "1 source(s) were read from saved copies" in caplog.text

    def test_sources_passed_in_by_the_caller_get_no_cache(self):
        src = Counting()
        collect_matching({"keywords": ["QA"]}, sources=[src])
        collect_matching({"keywords": ["QA"]}, sources=[src])
        assert src.calls == 2 and src.fetch_cache is None


@pytest.mark.parametrize("seconds, text", [
    (40 * 60, "40 min"), (20, "1 min"), (6 * HOUR, "6 h"), (24 * HOUR, "24 h"), (3 * 86400, "3 days"),
])
def test_describe(seconds, text):
    assert describe(seconds) == text
