"""Sitemap + JobPosting boards: offline tests against responses shaped like gastrojob.dk's.

The fixtures keep the real structure (a Yoast "@graph" block ahead of the JobPosting
block, HTML and raw line breaks inside the description) with invented employers.
"""
import json
from datetime import date
from pathlib import Path

import pytest

from jobwatch.cli import build_sources
from jobwatch.sources.sitemap import JobPostingSitemapSource

FIXTURES = Path(__file__).parent / "fixtures"
SITEMAP = (FIXTURES / "jobposting_sitemap.xml").read_text(encoding="utf-8")
PAGE = (FIXTURES / "jobposting_page.html").read_text(encoding="utf-8")
BASE = "https://jobs.example.dk"
SITEMAP_URL = f"{BASE}/job-sitemap.xml"
DISHWASHER = f"{BASE}/job/opvasker-til-travl-restaurant-paa-vesterbro/"


def source(query="opvasker tjener koekkenmedhjaelper", **kw):
    return JobPostingSitemapSource("board", query=query, url=SITEMAP_URL, **kw)


def slugs(urls):
    return [u.rstrip("/").rsplit("/", 1)[-1] for u in urls]


# --- which pages get fetched ---------------------------------------------------------------

def test_only_job_pages_whose_address_has_a_wanted_word_are_kept():
    kept = slugs(source().job_urls(SITEMAP))
    assert "opvasker-til-travl-restaurant-paa-vesterbro" in kept
    assert "koekkenmedhjaelper-soeges-til-kantine" in kept
    assert "kok-til-cafe-i-koebenhavn" not in kept        # no wanted word
    assert "stillinger" not in kept                         # the listing page, not a job


def test_a_word_matches_the_start_of_a_word_in_the_address():
    src = source("tjener")
    assert src.wanted(f"{BASE}/job/erfaren-tjener-soeges-til-restaurant/")
    assert src.wanted(f"{BASE}/job/tjenere-til-sommeren/")             # prefix
    assert not src.wanted(f"{BASE}/job/overtjener-til-hotel/")         # mid-word


def test_newest_first_and_undated_pages_last():
    assert slugs(source().job_urls(SITEMAP)) == [
        "opvasker-til-travl-restaurant-paa-vesterbro",     # 23 Nov
        "erfaren-tjener-soeges-til-restaurant",            # 20 Nov
        "koekkenmedhjaelper-soeges-til-kantine",           # 2 Oct
        "tjener-uden-dato",                                # no <lastmod>
    ]


def test_no_query_keeps_every_job_page_and_path_can_be_changed():
    assert len(source("").job_urls(SITEMAP)) == 6
    assert source("", path="/stillinger").job_urls(SITEMAP) == [f"{BASE}/stillinger/"]


def test_fetch_reads_the_sitemap_then_at_most_detail_limit_pages(monkeypatch):
    calls = []

    def fake_fetch(url, delay):
        calls.append(url)
        return SITEMAP if url == SITEMAP_URL else PAGE

    monkeypatch.setattr("jobwatch.sources.sitemap._fetch_json", fake_fetch)
    payload = json.loads(source(detail_limit=2).fetch())
    assert calls[0] == SITEMAP_URL and len(calls) == 3
    assert list(payload) == calls[1:]
    assert calls[1] == DISHWASHER                          # the newest page comes first


def test_an_unreachable_page_costs_that_job_only(monkeypatch):
    def fake_fetch(url, delay):
        if url == SITEMAP_URL:
            return SITEMAP
        if "tjener" in url:
            raise OSError("timed out")
        return PAGE

    monkeypatch.setattr("jobwatch.sources.sitemap._fetch_json", fake_fetch)
    payload = json.loads(source().fetch())
    assert DISHWASHER in payload and not any("tjener" in url for url in payload)


# --- reading a job page --------------------------------------------------------------------

def test_fields_come_from_the_jobposting_block():
    [job] = source().parse(json.dumps({DISHWASHER: PAGE}))
    assert job.title == "Opvasker til travl restaurant på Vesterbro"
    assert job.company == "Restaurant Eksempel"
    assert job.location == "København, Denmark"            # "DK" spelled out for location filters
    assert job.posted == date(2026, 11, 23)
    assert job.tags == ("part_time",)
    assert job.url == DISHWASHER.rstrip("/")               # the model normalises URLs


def test_description_is_plain_text_ready_for_the_language_check():
    [job] = source().parse(json.dumps({DISHWASHER: PAGE}))
    assert "<" not in job.description and "&" not in job.description
    assert "Du kan kommunikere på dansk eller engelsk" in job.description


def test_the_page_object_ahead_of_the_posting_is_not_mistaken_for_it():
    # The first ld+json block is the SEO plugin's graph (WebPage, WebSite), no job in it.
    assert JobPostingSitemapSource.posting(PAGE)["@type"] == "JobPosting"


@pytest.mark.parametrize("wrapper", [
    '{"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, %s]}',
    '[{"@type": "BreadcrumbList"}, %s]',
])
def test_a_posting_inside_a_graph_or_a_list_is_found(wrapper):
    posting = '{"@type": "JobPosting", "title": "Tjener", "hiringOrganization": "Cafe X"}'
    page = f'<script type="application/ld+json">{wrapper % posting}</script>'
    [job] = source().parse(json.dumps({DISHWASHER: page}))
    assert (job.title, job.company) == ("Tjener", "Cafe X")


def test_company_falls_back_to_the_config_then_the_host():
    page = '<script type="application/ld+json">{"@type": "JobPosting", "title": "Tjener"}</script>'
    [named] = source(company="Board Ltd").parse(json.dumps({DISHWASHER: page}))
    [bare] = source().parse(json.dumps({DISHWASHER: page}))
    assert (named.company, bare.company) == ("Board Ltd", "jobs.example.dk")


def test_several_places_and_remote_work_are_all_in_the_location():
    page = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "Tjener", '
            '"hiringOrganization": "Cafe X", "jobLocationType": "TELECOMMUTE", "jobLocation": ['
            '{"address": {"addressLocality": "Aarhus", "addressCountry": {"name": "DK"}}}, '
            '{"address": {"addressLocality": "Odense"}}]}</script>')
    [job] = source().parse(json.dumps({DISHWASHER: page}))
    assert job.location == "Aarhus, Denmark; Odense; Remote"


def test_pages_without_a_usable_posting_are_dropped_not_fatal():
    broken = '<script type="application/ld+json">{"@type": "JobPosting", </script>'
    untitled = '<script type="application/ld+json">{"@type": "JobPosting"}</script>'
    for page in ("<html>maintenance</html>", broken, untitled):
        assert source().parse(json.dumps({DISHWASHER: page})) == []
    assert source().parse("[]") == []


# --- configuration -------------------------------------------------------------------------

def test_config_builds_it_and_a_missing_url_is_reported(caplog):
    [src] = build_sources({"sources": [{"name": "board", "type": "sitemap", "url": SITEMAP_URL,
                                        "company": "Board", "query": "opvasker, tjener",
                                        "detail_limit": 5, "min_interval_hours": 24}]})
    assert isinstance(src, JobPostingSitemapSource)
    assert (src.url, src.words, src.detail_limit, src.path) == (
        SITEMAP_URL, ("opvasker", "tjener"), 5, "/job/")
    assert src.cache_key() == SITEMAP_URL                  # one saved copy per sitemap
    assert build_sources({"sources": [{"name": "x", "type": "sitemap"}]}) == []
    assert "url" in caplog.text


def test_constructor_requires_a_url():
    with pytest.raises(KeyError):
        JobPostingSitemapSource("board")


def test_a_list_of_paths_keeps_a_page_that_has_any_of_them():
    """Workday puts the town in the address: /job/<town>/<title>_<number>."""
    base = "https://acme.wd3.myworkdayjobs.com/Careers/job"
    sitemap = "".join(f"<url><loc>{base}/{town}/Test-Engineer_R{n}</loc></url>"
                      for n, town in enumerate(("Ballerup", "MN-Shakopee", "Copenhagen")))
    src = JobPostingSitemapSource("wd", url=f"{base}/siteMap.xml",
                                  path=["/job/Ballerup/", "/job/Copenhagen/"])
    assert src.job_urls(sitemap) == [f"{base}/Ballerup/Test-Engineer_R0", f"{base}/Copenhagen/Test-Engineer_R2"]
    [built] = build_sources({"sources": [{"name": "wd", "type": "sitemap", "url": f"{base}/siteMap.xml",
                                          "path": ["/job/Ballerup/"]}]})
    assert built.job_urls(sitemap) == [f"{base}/Ballerup/Test-Engineer_R0"]


@pytest.mark.parametrize("plus", ["+", "&#x2B;", "&#43;", "&plus;"])
def test_the_plus_of_the_block_type_may_be_written_as_an_entity(plus):
    page = (f'<script type="application/ld{plus}json">'
            '{"@type": "JobPosting", "title": "IT-Supporter", '
            '"hiringOrganization": {"name": "Moment A/S"}}</script>')
    [job] = JobPostingSitemapSource("board", url="https://x.invalid/sitemap").parse(
        json.dumps({"https://x.invalid/job/it-supporter": page}))
    assert (job.title, job.company) == ("IT-Supporter", "Moment A/S")


def test_description_keeps_one_statement_per_line():
    """Flattened to one line, "... ikke et krav" ran into "Du behersker dansk" and
    the ad read as "Danish not required"."""
    from jobwatch.language import BLOCKED, assess_language
    posting = {"@type": "JobPosting", "title": "QA Assistant",
               "hiringOrganization": {"name": "Handelsfirma"},
               "description": "&lt;ul&gt;&lt;li&gt;Erfaring fra studiejob kan være en fordel men "
                              "ikke et krav&lt;/li&gt;&lt;li&gt;Du behersker dansk og engelsk i "
                              "skrift og tale&lt;/li&gt;&lt;/ul&gt;"}
    page = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    [job] = source().parse(json.dumps({"https://example.dk/job/qa-assistant": page}))
    assert job.description.splitlines() == [
        "Erfaring fra studiejob kan være en fordel men ikke et krav",
        "Du behersker dansk og engelsk i skrift og tale"]
    assert assess_language(job.description).level == BLOCKED
