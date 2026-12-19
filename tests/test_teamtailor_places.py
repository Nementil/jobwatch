"""Teamtailor feeds: a job's places are read from the feed text, all of them."""
from jobwatch.sources import RSSSource, filter_jobs
from jobwatch.sources.rss import teamtailor_places

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:tt="https://teamtailor.com/locations">
<channel><title>Jobs</title>
<item>
  <title>Customer Support Agent</title>
  <description>&lt;p&gt;Answer customers.&lt;/p&gt;</description>
  <link>https://jobs.example.se/jobs/1000001-customer-support-agent</link>
  <remoteStatus>none</remoteStatus>
  <tt:locations>
    <tt:location><tt:name/><tt:address>103 16</tt:address><tt:city>Stockholm</tt:city><tt:country>Sweden</tt:country></tt:location>
    <tt:location><tt:name>Malmö</tt:name><tt:city>Malmö</tt:city><tt:country>Sweden</tt:country></tt:location>
    <tt:location><tt:name>Växjö</tt:name><tt:city>Vaxjo</tt:city><tt:country>Sweden</tt:country></tt:location>
  </tt:locations>
</item>
<item>
  <title>QA Tester</title>
  <description>Test things.</description>
  <link>https://jobs.example.se/jobs/1000002-qa-tester</link>
  <remoteStatus>fully</remoteStatus>
  <tt:locations>
    <tt:location><tt:name>Head office</tt:name><tt:city/><tt:country>Sweden</tt:country></tt:location>
  </tt:locations>
</item>
<item>
  <title>Trainer</title>
  <description>No office on this one.</description>
  <link>https://jobs.example.se/jobs/1000003-trainer</link>
  <remoteStatus>none</remoteStatus>
  <tt:locations/>
</item>
</channel></rss>"""


def test_every_office_of_a_job_is_kept_not_only_the_last():
    places = teamtailor_places(FEED)
    assert places["https://jobs.example.se/jobs/1000001-customer-support-agent"] == (
        "Stockholm, Sweden; Malmö, Sweden; Vaxjo, Sweden")


def test_a_fully_remote_job_says_so_and_a_nameless_town_falls_back_to_the_office_name():
    assert teamtailor_places(FEED)["https://jobs.example.se/jobs/1000002-qa-tester"] == (
        "Head office, Sweden; Remote")


def test_a_job_with_no_office_is_left_to_the_usual_guess():
    assert "https://jobs.example.se/jobs/1000003-trainer" not in teamtailor_places(FEED)


def test_the_source_puts_the_places_on_the_job_and_the_filter_reads_them():
    jobs = RSSSource("staffing", "https://jobs.example.se/jobs.rss", default_company="Staffing").parse(FEED)
    assert jobs[0].location == "Stockholm, Sweden; Malmö, Sweden; Vaxjo, Sweden"
    assert [j.title for j in filter_jobs(jobs[:1], [], ["Malmö"])] == ["Customer Support Agent"]
    assert filter_jobs(jobs[:1], [], ["Lund"]) == []


def test_a_feed_that_is_not_teamtailor_is_untouched():
    assert teamtailor_places("<rss><channel><item><link>https://x.invalid/1</link></item></channel></rss>") == {}
