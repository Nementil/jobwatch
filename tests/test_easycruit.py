"""EasyCruit vacancy export: offline tests against a trimmed real response, employer renamed."""
from datetime import date
from pathlib import Path

from jobwatch.cli import build_sources
from jobwatch.sources import EasyCruitSource

FIXTURE = (Path(__file__).parent / "fixtures" / "easycruit_sample.xml").read_text(encoding="utf-8")


def test_fields_of_a_vacancy():
    job = EasyCruitSource("ec", "headsetco").parse(FIXTURE)[0]
    assert job.title == "1st Line IT Supporter"
    assert job.company == "Headsetco Group"
    assert job.location == "Hvidovre, Copenhagen, Denmark"
    assert job.url == "https://headsetco.easycruit.com/vacancy/3688013/230527"
    assert job.posted == date(2026, 12, 17)
    assert job.tags == ("global it",)


def test_english_version_is_preferred_over_the_first_one():
    titles = [j.title for j in EasyCruitSource("ec", "headsetco").parse(FIXTURE)]
    assert "Sales Coordinator" in titles and "Salgskoordinator" not in titles


def test_a_vacancy_with_no_version_costs_only_itself():
    assert len(EasyCruitSource("ec", "headsetco").parse(FIXTURE)) == 2


def test_company_from_the_config_wins():
    assert EasyCruitSource("ec", "headsetco", company="Headsetco").parse(FIXTURE)[0].company == "Headsetco"


def test_feed_address_and_broken_payload():
    source = EasyCruitSource("ec", "otherco")
    assert source.url == "https://otherco.easycruit.com/export/xml/vacancy/list.xml"
    assert source.parse("<html>not the export</html") == []


def test_config_builds_it_from_a_slug():
    [src] = build_sources({"sources": [{"name": "headsetco", "type": "easycruit", "slug": "headsetco"}]})
    assert isinstance(src, EasyCruitSource) and src.slug == "headsetco"
