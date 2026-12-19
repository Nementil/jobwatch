"""discover: which feed a link, a page or the store's applied jobs point at. No network."""
import urllib.error

import pytest
import yaml

from jobwatch import discover
from jobwatch.cli import build_sources
from jobwatch.discover import Board, entry_key, find, from_html, from_rows, from_shape, from_url, render


class TestFromUrl:
    @pytest.mark.parametrize("url, kind, slug", [
        ("https://boards.greenhouse.io/gamestudio/jobs/123", "greenhouse", "gamestudio"),
        ("https://job-boards.eu.greenhouse.io/reviewsco/jobs/8000003", "greenhouse", "reviewsco"),
        ("https://boards.greenhouse.io/embed/job_board/js?for=toolmaker", "greenhouse", "toolmaker"),
        ("https://jobs.lever.co/snowstudio/11111111-aaaa/apply", "lever", "snowstudio"),
        ("https://jobs.ashbyhq.com/acmecare/22222222-bbbb", "ashby", "acmecare"),
        ("https://apply.workable.com/localizers/j/ABC123/", "workable", "localizers"),
        ("https://jobs.smartrecruiters.com/ShopCo/744000000000001-test-engineer?oga=true",
         "smartrecruiters", "ShopCo"),
        ("https://smallstudio.breezy.hr/p/abc-gameplay-programmer", "breezy", "smallstudio"),
        ("https://translators.recruitee.com/o/qa-engineer", "recruitee", "translators"),
        ("https://headsetco.easycruit.com/vacancy/1000001/200001?iso=gb", "easycruit", "headsetco"),
    ])
    def test_a_slug_system_is_read_from_the_link(self, url, kind, slug):
        assert from_url(url).entry == {"type": kind, "slug": slug}

    def test_teamtailor_becomes_an_rss_feed(self):
        board = from_url("https://ioi.teamtailor.com/jobs/1234567-qa-tester")
        assert board.entry == {"type": "rss", "url": "https://ioi.teamtailor.com/jobs.rss"}
        assert board.label == "ioi"

    def test_workday_becomes_the_site_sitemap_with_a_warning_to_narrow_it(self):
        board = from_url("https://acme.wd3.myworkdayjobs.com/en-US/AcmeCareers/job/Ballerup/QA_R10001")
        assert board.entry["type"] == "sitemap"
        assert board.entry["url"] == "https://acme.wd3.myworkdayjobs.com/AcmeCareers/siteMap.xml"
        assert board.entry["path"] == "/job/" and "narrow" in board.note

    def test_hr_manager_needs_the_customer_alias_not_the_number(self):
        assert from_url("https://candidate.hr-manager.net/ApplicationInit.aspx?cid=1970&ProjectId=1") is None
        board = from_url("https://candidate.hr-manager.net/vacancies/list.aspx?customer=fashionco")
        assert board.entry["url"].endswith("/jobportal.svc/fashionco/positionlist/json/")
        assert board.entry["location_field"] == "PositionLocation.Name"

    def test_oracle_recruiting_keeps_the_host_and_the_site(self):
        board = from_url("https://fa-x.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/acme/job/432")
        assert "siteNumber=acme," in board.entry["url"]
        assert board.entry["items"] == "items.0.requisitionList"
        assert board.entry["url_template"].endswith("/sites/acme/job/{Id}")

    @pytest.mark.parametrize("url", [
        "https://www.jobindex.dk/vis-job/h1000001",
        "https://careers.golftech.com/o/support-specialist-5",
        "https://app.teamtailor.com/companies/abc",
        "https://www.recruitee.com/pricing",
        "https://apply.workable.com/j/ABC123",
        "",
    ])
    def test_an_aggregator_an_own_domain_or_the_system_itself_names_nothing(self, url):
        assert from_url(url) is None


class TestFromHtml:
    PAGE = """<html><body>
      <a href="https://jobs.lever.co/somestudio/1">QA</a> <a href="https://jobs.lever.co/somestudio/2">Dev</a>
      <script src="https://boards.greenhouse.io/embed/job_board/js?for=othercorp"></script>
      <iframe src="https://candidate.hr-manager.net/vacancies/list.aspx?customer=acme&amp;uiculture=da">
    </body></html>"""

    def test_every_feed_once(self):
        found = from_html(self.PAGE)
        assert [b.system for b in found] == ["Greenhouse", "Lever", "HR Manager"]
        assert found[1].entry["slug"] == "somestudio"

    def test_a_page_with_no_system_gives_nothing(self):
        assert from_html("<html><a href='/jobs/qa'>QA</a></html>") == []


class TestFromShape:
    def test_a_teamtailor_job_link_on_an_own_domain(self):
        [board] = from_shape("https://karriere.lotteri.dk/jobs/8793175-tester")
        assert board.entry == {"type": "rss", "url": "https://karriere.lotteri.dk/jobs.rss"}
        assert board.label == "lotteri"

    def test_a_recruitee_job_link_on_an_own_domain(self):
        [board] = from_shape("https://careers.golftech.com/o/support-specialist-5")
        assert board.entry == {"type": "recruitee", "slug": "golftech",
                               "base_url": "https://careers.golftech.com"}

    def test_successfactors_is_read_from_the_page_source(self):
        [board] = from_shape("https://jobs.medico.com/job/Test-Engineer/10803-en_GB",
                             '<script src="https://rmkcdn.successfactors.com/x.js">')
        assert board.entry["type"] == "successfactors" and board.entry["base_url"] == "https://jobs.medico.com"

    def test_an_ordinary_page_has_no_shape(self):
        assert from_shape("https://www.example.com/careers", "<html>We are hiring</html>") == []


class TestFind:
    def test_a_link_that_names_its_system_is_not_fetched(self):
        def never(url):
            raise AssertionError("fetched")
        assert find("https://jobs.lever.co/rpgstudio/abc", never)[0].entry["slug"] == "rpgstudio"

    def test_a_redirect_to_the_system_is_followed(self):
        boards = find("https://www.jobs.invalid/go/123",
                      lambda url: ("https://headsetco.easycruit.com/vacancy/1/2", "<html></html>"))
        assert boards[0].entry == {"type": "easycruit", "slug": "headsetco"}

    def test_the_page_source_comes_before_the_shape(self):
        page = '<a href="https://acme.teamtailor.com/jobs">jobs</a>'
        boards = find("https://www.acme.invalid/careers", lambda url: (url, page))
        assert boards[0].entry["url"] == "https://acme.teamtailor.com/jobs.rss"
        assert boards[1].entry["url"] == "https://www.acme.invalid/jobs.rss"      # the candidate

    def test_a_closed_job_still_shows_the_shape_of_its_board(self):
        def gone(url):
            raise urllib.error.HTTPError(url, 410, "Gone", None, None)
        [board] = find("https://career.labgroup.com/jobs/8000001-helpdesk-supporter", gone)
        assert board.entry["url"] == "https://career.labgroup.com/jobs.rss"


class TestRender:
    def test_the_text_is_a_config_entry_that_builds_a_source(self):
        text = render(from_url("https://jobs.ashbyhq.com/acmecare/abc"), company="Acme Care")
        [entry] = yaml.safe_load(text)
        assert entry == {"name": "acme-care", "type": "ashby", "slug": "acmecare",
                         "company": "Acme Care", "enabled": True}
        assert len(build_sources({"sources": [entry]})) == 1

    def test_without_a_company_the_link_names_it(self):
        [entry] = yaml.safe_load(render(from_url("https://candidate.hr-manager.net/x?customer=fashionco")))
        assert entry["name"] == "fashionco" and entry["company"] == "fashionco"
        assert entry["url_template"] == "{AdvertisementUrl}"

    def test_a_company_name_becomes_a_plain_source_name(self):
        assert discover.source_name("Køb & Strøm A/S") == "kob-strom-a-s"

    def test_every_entry_discover_writes_builds(self):
        links = ["https://x.bamboohr.com/careers", "https://acme.wd3.myworkdayjobs.com/AcmeCareers",
                 "https://fa-x.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/acme/job/1",
                 "https://ioi.teamtailor.com/jobs", "https://headsetco.easycruit.com/vacancy/1/2"]
        entries = [yaml.safe_load(render(from_url(link)))[0] for link in links]
        assert len(build_sources({"sources": entries})) == len(links)


class TestFromRows:
    CONFIG = {"sources": [
        {"name": "golftech", "type": "recruitee", "slug": "golftech", "company": "Golftech"},
        {"name": "bigstudio-malmo", "type": "smartrecruiters", "slug": "BigStudio2", "city": "Malmö"},
        {"name": "grand strategy", "type": "rss", "url": "https://grand-strategy.teamtailor.com/jobs.rss"},
    ]}

    def rows(self, *pairs):
        return [{"company": company, "url": url} for company, url in pairs]

    def test_a_new_employer_whose_link_names_a_feed_is_a_lead(self):
        [lead] = from_rows(self.rows(("Acme Care", "https://jobs.ashbyhq.com/acmecare/abc")), self.CONFIG)
        assert lead.company == "Acme Care" and lead.board.entry["slug"] == "acmecare"

    def test_an_employer_the_config_reads_is_left_out_by_feed_or_by_name(self):
        rows = self.rows(
            ("Big Studio Malmö", "https://jobs.smartrecruiters.com/bigstudio2/744-qc-tester"),
            ("Golftech A/S", "https://careers.golftech.com/o/support-specialist-5"),
            ("Grand Strategy Interactive", "https://www.jobindex.dk/vis-job/h1"),
        )
        assert from_rows(rows, self.CONFIG) == []

    def test_one_employer_applied_to_twice_is_one_lead(self):
        rows = self.rows(("Slotmaker", "https://jobs.ashbyhq.com/slotmaker/1"),
                         ("Slotmaker", "https://jobs.ashbyhq.com/slotmaker/2"))
        assert len(from_rows(rows, {})) == 1

    def test_a_link_that_names_nothing_is_listed_after_the_feeds_without_one(self):
        rows = self.rows(("Returnsco", ""), ("Headsetco", "https://headsetco.easycruit.com/vacancy/1/2"),
                         ("Dronetest ApS", "https://www.jobindex.dk/vis-job/r1000002"))
        leads = from_rows(rows, {})
        assert [(lead.company, lead.board is not None) for lead in leads] == [
            ("Headsetco", True), ("Returnsco", False), ("Dronetest ApS", False)]

    def test_a_feed_found_on_any_link_wins_over_a_link_that_names_nothing(self):
        rows = self.rows(("Medisoft", "https://www.arbeitnow.fr/jobs/companies/medisoft/x"),
                         ("Medisoft", "https://jobs.ashbyhq.com/medisoft/df73"))
        [lead] = from_rows(rows, {})
        assert lead.board is not None


def test_two_spellings_of_one_feed_are_the_same_entry():
    assert entry_key({"type": "smartrecruiters", "slug": "BigStudio2"}) == entry_key(
        {"type": "smartrecruiters", "slug": "bigstudio2"})
    assert entry_key({"url": "https://ioi.teamtailor.com/jobs.rss"}) == entry_key(
        {"type": "rss", "url": "http://ioi.teamtailor.com/jobs.rss/"})
    assert Board("A", {"type": "lever", "slug": "x"}) == Board("B", {"type": "lever", "slug": "X"})


class TestAggregators:
    @pytest.mark.parametrize("url", [
        "https://www.linkedin.com/jobs/view/4000000001", "https://www.jobindex.dk/vis-job/h1000001",
        "https://www.arbeitnow.fr/jobs/companies/medisoft/x", "https://thehub.io/jobs/6b16"])
    def test_a_job_board_link_is_never_opened(self, url):
        def never(link):
            raise AssertionError("fetched")
        assert discover.is_aggregator(url) and find(url, never) == []

    def test_an_employer_site_is_not_a_job_board(self):
        assert not discover.is_aggregator("https://careers.travelpartnergroup.com/jobs/8000002-x")
        assert not discover.is_aggregator("https://www.notlinkedin.com.example/jobs")

    def test_the_shape_of_an_own_site_link_is_enough_for_a_lead(self):
        rows = [{"company": "Travel Partner Group",
                 "url": "https://careers.travelpartnergroup.com/jobs/8000002-operations-coordinator"},
                {"company": "Audio Maker", "url": "https://www.linkedin.com/jobs/view/4000000002"}]
        tour, shure = from_rows(rows, {})
        assert tour.board.entry["url"] == "https://careers.travelpartnergroup.com/jobs.rss"
        assert shure.board is None
