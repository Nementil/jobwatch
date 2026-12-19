"""The two no-feed careers-page sources: a site's own JSON list, and a watched page."""

from __future__ import annotations

import json

from jobwatch.config import collect_matching
from jobwatch.sources import CustomJSONSource, PageWatchSource


TROPHY_SHAPE = json.dumps({"data": {"jobs": [
    {"id": 7, "position": "QA Tester", "description": "<p>Test <b>our</b> games</p>",
     "pdf": "qa-tester.pdf", "status": "published"},
    {"id": 8, "description": "no title on this row"},
]}})


class TestCustomJSON:
    def make(self, **kw):
        return CustomJSONSource("trophy", "https://x.invalid/ajax/content/get-jobs", "Trophy Games",
                                items="data.jobs", title_field="position", **kw)

    def test_reads_the_list_at_the_dotted_path(self):
        jobs = self.make(url_template="https://x.invalid/file/{pdf}").parse(TROPHY_SHAPE)
        assert [j.title for j in jobs] == ["QA Tester"]
        assert jobs[0].company == "Trophy Games"
        assert jobs[0].url == "https://x.invalid/file/qa-tester.pdf"
        assert jobs[0].description == "Test our games"

    def test_without_a_template_every_job_links_to_the_page(self):
        jobs = self.make(page_url="https://x.invalid/careers").parse(TROPHY_SHAPE)
        assert jobs[0].url == "https://x.invalid/careers"

    def test_a_row_missing_a_template_field_costs_only_that_row(self):
        payload = json.dumps({"data": {"jobs": [{"position": "A"}, {"position": "B", "pdf": "b.pdf"}]}})
        jobs = self.make(url_template="https://x.invalid/file/{pdf}").parse(payload)
        assert [j.title for j in jobs] == ["B"]

    def test_empty_list_and_wrong_shape_are_zero_jobs(self):
        assert self.make().parse(json.dumps({"data": {"jobs": []}})) == []
        assert self.make().parse(json.dumps({"data": "maintenance"})) == []


WIX_EMPTY = ("<html><script>var x='There are currently no open positions'</script><body><p>"
             "There are currently   no open positions.</p><p>Unsolicited applications ...</p></body></html>")
WIX_HIRING = "<html><body><h2>Game Programmer</h2><p>We are hiring!</p></body></html>"


class TestPageWatch:
    def make(self):
        return PageWatchSource("flashbulb", "https://x.invalid/blank", "Flashbulb Games",
                               empty_text="There are currently no open positions")

    def test_silent_while_the_sentence_is_on_the_page(self):
        # Whitespace differences in the page do not break the match.
        assert self.make().parse(WIX_EMPTY) == []

    def test_reports_once_the_sentence_is_gone(self):
        jobs = self.make().parse(WIX_HIRING)
        assert len(jobs) == 1
        assert jobs[0].url == "https://x.invalid/blank"
        assert "Flashbulb Games" in jobs[0].title

    def test_text_inside_a_script_does_not_count_as_the_sentence(self):
        page = "<html><script>'There are currently no open positions'</script><body>Hiring</body></html>"
        assert len(self.make().parse(page)) == 1

    def test_refuses_to_run_without_the_sentence(self):
        import pytest
        with pytest.raises(ValueError):
            PageWatchSource("x", "https://x.invalid", "X", empty_text="  ")


class TestPerSourceKeywords:
    def test_an_empty_keyword_list_lets_the_notice_through(self):
        notice = PageWatchSource("fb", "https://x.invalid", "Flashbulb Games", empty_text="none open")
        notice.collect = lambda: notice.parse(WIX_HIRING)          # no network
        notice.locations = []
        strict = PageWatchSource("fb2", "https://y.invalid", "Other", empty_text="none open")
        strict.collect = lambda: strict.parse(WIX_HIRING)
        strict.locations = []
        notice.keywords = []
        matched, collected = collect_matching({"keywords": ["qa"]}, sources=[notice, strict])
        assert collected == 2
        assert [j.company for j in matched] == ["Flashbulb Games"]


class TestNestedFields:
    """Feeds from hiring systems nest more than a studio's own endpoint does."""

    def test_a_number_in_the_path_steps_into_a_list(self):
        # Oracle Recruiting wraps its one search result in a list.
        payload = json.dumps({"items": [{"requisitionList": [
            {"Id": "432", "Title": "IT Officer", "PrimaryLocation": "Copenhagen, Denmark",
             "ShortDescriptionStr": "Runs the office IT."}]}]})
        [job] = CustomJSONSource(
            "oracle", "https://x.invalid/api", "Acme", items="items.0.requisitionList",
            title_field="Title", location_field="PrimaryLocation",
            description_field="ShortDescriptionStr",
            url_template="https://x.invalid/sites/acme/job/{Id}").parse(payload)
        assert (job.title, job.location, job.url) == (
            "IT Officer", "Copenhagen, Denmark", "https://x.invalid/sites/acme/job/432")
        assert job.description == "Runs the office IT."

    def test_a_field_can_be_a_path_into_the_job(self):
        # HR Manager puts the town inside an object.
        payload = json.dumps({"Items": [
            {"Name": "IT Supporter", "AdvertisementUrl": "https://x.invalid/ad?id=1",
             "PositionLocation": {"Name": "København"}},
            {"Name": "No place on this one", "AdvertisementUrl": "https://x.invalid/ad?id=2",
             "PositionLocation": None}]})
        jobs = CustomJSONSource("hr", "https://x.invalid/api", "Acme", items="Items", title_field="Name",
                                location_field="PositionLocation.Name",
                                url_template="{AdvertisementUrl}").parse(payload)
        assert [(j.title, j.location) for j in jobs] == [
            ("IT Supporter", "København"), ("No place on this one", "")]

    def test_a_path_that_leads_nowhere_is_zero_jobs(self):
        source = CustomJSONSource("x", "https://x.invalid/api", "Acme", items="items.3.requisitionList")
        assert source.parse(json.dumps({"items": [{"requisitionList": [{"title": "A"}]}]})) == []
        assert source.parse(json.dumps({"items": "not a list"})) == []


def test_a_source_that_refuses_its_settings_is_skipped_not_fatal(caplog):
    from jobwatch.cli import build_sources
    built = build_sources({"sources": [
        {"name": "empty-page", "type": "pagewatch", "url": "https://x.invalid", "empty_text": " "},
        {"name": "fine", "type": "json", "url": "https://x.invalid/api", "company": "Acme"}]})
    assert [s.name for s in built] == ["fine"]
    assert "empty-page" in caplog.text
