"""`jobwatch inbox`: an advert pasted by hand goes through the feeds' pipeline.

The adverts are invented and shaped like real ones. The last class talks to a
real server on a free port of 127.0.0.1, which is still offline.
"""

from __future__ import annotations

import http.client
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from threading import Thread

import pytest

from jobwatch import capture
from jobwatch.inbox import (UNKNOWN_COMPANY, Inbox, Paste, assess, build_job, filter_notes,
                            guess_title, make_server, record)
from jobwatch.language import DEFAULT_PROFILE
from jobwatch.models import Job
from jobwatch.sources import filter_jobs
from jobwatch.store import JobStore

TODAY = date(2026, 11, 25)
CONFIG = {
    "keywords": ["QA", "test"],
    "exclude_keywords": ["senior"],
    "exclude_companies": ["Novo Nordisk"],
    "locations": ["Copenhagen", "København"],
}
ENGLISH_AD = """QA Engineer
Acme Robotics is looking for a QA Engineer for its Copenhagen office.
Our working language is English and Danish is not required.
You will write and run test cases with Playwright."""
DANISH_AD = """Softwaretester
Vi søger en softwaretester til vores team i København.
Du taler og skriver flydende dansk."""


def paste(text=ENGLISH_AD, **fields) -> Paste:
    return Paste.from_form({"text": text, **fields})


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "inbox.db")


@pytest.fixture
def inbox(db, tmp_path):
    return Inbox(CONFIG, db, tmp_path / "kept", today=lambda: TODAY, token="t0ken")


def form(action="assess", token="t0ken", **fields):
    return {"token": token, "action": action, "text": ENGLISH_AD, **fields}


# --- reading the form ----------------------------------------------------------------------

class TestPaste:
    def test_fields_are_trimmed_and_the_advert_keeps_its_lines(self):
        p = Paste.from_form({"text": "\n  QA Engineer\nSecond line\n", "title": "  QA   Engineer ",
                             "company": " Acme ", "location": " Copenhagen "})
        assert (p.title, p.company, p.location) == ("QA Engineer", "Acme", "Copenhagen")
        assert p.text == "QA Engineer\nSecond line"

    @pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///C:/x", "acme.example/jobs"])
    def test_a_link_that_is_not_a_web_address_is_dropped(self, url):
        assert paste(url=url).url == ""

    def test_a_web_address_is_kept(self):
        assert paste(url="https://acme.example/jobs/1").url == "https://acme.example/jobs/1"

    def test_the_title_defaults_to_the_first_line_with_text(self):
        assert guess_title("\n\n   QA   Engineer  \nAcme") == "QA Engineer"
        assert build_job(paste()).title == "QA Engineer"
        assert build_job(paste(title="Test Engineer")).title == "Test Engineer"

    def test_a_short_opening_line_with_a_search_keyword_is_preferred(self):
        copied = "Acme Robotics\nQA Engineer\nCopenhagen\n\nYou will test our robots every day."
        assert guess_title(copied, ["QA", "test"]) == "QA Engineer"
        assert guess_title(copied) == "Acme Robotics"                   # no keywords: first line
        assert assess(paste(copied), CONFIG, today=TODAY).job.title == "QA Engineer"

    def test_a_sentence_or_a_line_far_down_is_not_taken_for_the_title(self):
        long_line = "We test everything we build, and " + "we are proud of it, " * 5
        assert guess_title(f"Acme\n{long_line}", ["test"]) == "Acme"
        far = "Acme\n" + "About us\n" * 6 + "QA Engineer"
        assert guess_title(far, ["QA"]) == "Acme"

    def test_no_employer_is_a_placeholder_not_a_guess(self):
        assert build_job(paste()).company == UNKNOWN_COMPANY


# --- the verdict ---------------------------------------------------------------------------

class TestAssess:
    def test_a_pasted_advert_is_scored_like_a_feed_job(self):
        verdict = assess(paste(company="Acme Robotics"), CONFIG, today=TODAY)
        a = verdict.ranked.assessment
        assert a.tier == "viable" and a.language.level == "ok"
        assert any("'QA' in title" in reason for reason in a.reasons)
        assert verdict.job.source == "inbox"

    def test_a_language_you_lack_is_caught_from_the_pasted_text(self):
        a = assess(paste(DANISH_AD), CONFIG, today=TODAY).ranked.assessment
        assert a.tier == "unviable" and a.language.level == "blocked"

    def test_it_says_when_the_title_was_only_a_guess(self):
        assert assess(paste(), CONFIG, today=TODAY).title_guessed
        assert not assess(paste(title="QA Engineer"), CONFIG, today=TODAY).title_guessed

    def test_assessing_records_nothing(self, db):
        with JobStore(db) as store:
            assess(paste(company="Acme"), CONFIG, store, TODAY)
            assert store.count() == 0

    def test_history_is_looked_up(self, db):
        with JobStore(db) as store:
            job = Job(title="QA Engineer", company="Acme Robotics ApS", url="https://x.dk/1",
                      source="jobindex")
            store.mark_seen([job])
            store.set_status(job.fingerprint, "applied", on=date(2026, 9, 3))
            a = assess(paste(company="Acme Robotics"), CONFIG, store, TODAY).ranked.assessment
        assert a.tier == "unviable" and "applied 2026-09-03" in a.history


class TestFilterNotes:
    CASES = [
        Job(title="QA Engineer", company="Acme", url="", source="inbox", location="Copenhagen"),
        Job(title="QA Engineer", company="Acme", url="", source="inbox"),            # no town
        Job(title="Senior QA Engineer", company="Acme", url="", source="inbox"),
        Job(title="QA Engineer", company="Novo Nordisk A/S", url="", source="inbox"),
        Job(title="Gameplay Programmer", company="Acme", url="", source="inbox"),
        Job(title="QA Engineer", company="Acme", url="", source="inbox", location="Aarhus"),
        Job(title="QA Engineer", company="Senior Living ApS", url="", source="inbox"),
    ]

    @pytest.mark.parametrize("job", CASES, ids=str)
    def test_a_note_exactly_when_the_feed_filter_would_drop_the_job(self, job):
        kept = filter_jobs([job], CONFIG["keywords"], CONFIG["locations"],
                           CONFIG["exclude_keywords"], CONFIG["exclude_companies"])
        assert bool(filter_notes(job, CONFIG)) == (kept == [])

    def test_the_note_names_what_decided_it(self):
        job = Job(title="Senior QA Engineer", company="Acme", url="", source="inbox",
                  location="Aarhus")
        notes = " | ".join(filter_notes(job, CONFIG))
        assert "'senior'" in notes and "Aarhus is not in your location list" in notes

    def test_the_placeholder_employer_is_not_matched_against_exclusions(self):
        config = {"exclude_keywords": ["employer"]}
        assert filter_notes(build_job(paste()), config) == []

    def test_an_empty_config_objects_to_nothing(self):
        assert filter_notes(self.CASES[2], {}) == []


# --- keeping and skipping ------------------------------------------------------------------

class TestRecord:
    def keep(self, store, tmp_path, status="new", **fields):
        fields = {"title": "QA Engineer", "company": "Acme Robotics", **fields}
        return record(paste(**fields), status, store, tmp_path / "kept", DEFAULT_PROFILE, TODAY)

    def test_keep_puts_the_job_on_the_worklist_and_saves_the_advert(self, store, tmp_path):
        outcome = self.keep(store, tmp_path, url="https://acme.example/jobs/1")
        assert outcome.ok and outcome.path.exists()
        [row] = store.by_status("new")
        assert (row["company"], row["title"], row["source"]) == (
            "Acme Robotics", "QA Engineer", "inbox")
        saved = capture.load(outcome.path)
        assert "Danish is not required" in saved.text
        assert saved.meta["url"] == "https://acme.example/jobs/1"

    def test_skip_records_the_status_and_saves_no_file(self, store, tmp_path):
        outcome = self.keep(store, tmp_path, status="skipped")
        assert outcome.ok and outcome.path is None
        assert store.status_counts()["skipped"] == 1
        assert not (tmp_path / "kept").exists()

    @pytest.mark.parametrize("missing", ["title", "company"])
    def test_nothing_is_recorded_without_a_title_and_an_employer(self, store, tmp_path, missing):
        outcome = self.keep(store, tmp_path, **{missing: ""})
        assert not outcome.ok and store.count() == 0

    def test_a_job_you_applied_to_is_left_alone(self, store, tmp_path):
        job = Job(title="QA Engineer", company="Acme Robotics ApS", url="https://x.dk/1",
                  source="jobindex")
        store.mark_seen([job])
        store.set_status(job.fingerprint, "applied")
        outcome = self.keep(store, tmp_path, status="skipped")
        assert not outcome.ok and "applied" in outcome.message
        assert store.status_counts()["applied"] == 1 and store.count() == 1

    def test_keeping_a_job_a_feed_already_found_adds_its_text(self, store, tmp_path):
        store.mark_seen([Job(title="QA Engineer", company="Acme Robotics", url="https://x.dk/1",
                             source="jobindex")])
        outcome = self.keep(store, tmp_path)
        assert outcome.ok and outcome.message.startswith("Already on the worklist")
        assert outcome.path.exists() and store.vacancy_count() == 1

    def test_keeping_twice_is_one_row_and_one_file(self, store, tmp_path):
        self.keep(store, tmp_path)
        self.keep(store, tmp_path)
        assert store.count() == 1 and len(list((tmp_path / "kept").glob("*.txt"))) == 1

    def test_only_new_and_skipped_can_be_recorded(self, store, tmp_path):
        with pytest.raises(ValueError):
            self.keep(store, tmp_path, status="applied")


# --- one form in, one page out -------------------------------------------------------------

class TestInbox:
    def test_the_empty_page_has_the_form_and_its_token(self, inbox):
        page = inbox.get()
        assert '<textarea id="text" name="text"' in page and 'value="t0ken"' in page

    def test_assess_shows_the_verdict_and_keeps_the_fields(self, inbox, db):
        status, page = inbox.post(form(company="Acme Robotics"))
        assert status == 200 and "Worth applying" in page
        assert 'name="title" value="QA Engineer"' in page       # the guess, shown to be corrected
        assert "Danish is not required" in page                  # the advert is still in the box
        with JobStore(db) as store:
            assert store.count() == 0

    def test_keep_records_and_empties_the_form(self, inbox, db):
        status, page = inbox.post(form("keep", title="QA Engineer", company="Acme Robotics"))
        assert status == 200 and "On the worklist: Acme Robotics: QA Engineer" in page
        assert "Worth applying" in page                          # the verdict from before recording
        assert "Danish is not required" not in page
        with JobStore(db) as store:
            assert store.status_counts()["new"] == 1

    def test_keep_without_an_employer_changes_nothing_and_keeps_the_text(self, inbox, db):
        _, page = inbox.post(form("keep", title="QA Engineer"))
        assert "Fill in the title and the employer" in page and "Danish is not required" in page
        with JobStore(db) as store:
            assert store.count() == 0

    def test_skip_is_recorded(self, inbox, db):
        inbox.post(form("skip", title="QA Engineer", company="Acme Robotics"))
        with JobStore(db) as store:
            assert store.status_counts()["skipped"] == 1

    def test_a_form_without_the_token_is_refused(self, inbox, db):
        status, page = inbox.post(form("keep", token="", title="QA", company="Acme"))
        assert status == 403 and "out of date" in page
        with JobStore(db) as store:
            assert store.count() == 0

    def test_an_empty_paste_asks_for_text(self, inbox):
        _, page = inbox.post(form(text="   "))
        assert "Paste the advert text first" in page

    def test_a_first_line_that_is_no_title_asks_for_one(self, inbox):
        _, page = inbox.post(form(text="(remote)"))
        assert "Type the job title" in page

    def test_pasted_markup_is_shown_as_text(self, inbox):
        _, page = inbox.post(form(text='QA </textarea><script>alert(1)</script>',
                                  company='"><script>x</script>', title="QA <b>"))
        assert "<script>" not in page and "&lt;script&gt;" in page


# --- over HTTP -----------------------------------------------------------------------------

@pytest.fixture
def served(inbox):
    server = make_server(inbox, port=0)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def request(url, fields=None, headers=None):
    data = urllib.parse.urlencode(fields).encode("utf-8") if fields is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8")


class TestServer:
    def test_it_listens_on_this_computer_only(self, inbox):
        server = make_server(inbox, port=0)
        try:
            assert server.server_address[0] == "127.0.0.1"
        finally:
            server.server_close()

    def test_a_pasted_advert_round_trips_with_its_accents(self, served, db):
        assert request(served + "/")[0] == 200
        status, page = request(served + "/", form(
            "keep", text=DANISH_AD, title="Softwaretester", company="Søstrene Grene"))
        assert status == 200 and "Søstrene Grene: Softwaretester" in page
        assert "Probably not viable" in page
        with JobStore(db) as store:
            assert [r["company"] for r in store.by_status("new")] == ["Søstrene Grene"]

    def test_another_host_name_is_refused(self, served, db):
        status, _ = request(served + "/", form("keep", title="QA", company="Acme"),
                            headers={"Host": "evil.example"})
        assert status == 403
        with JobStore(db) as store:
            assert store.count() == 0

    def test_other_paths_do_not_exist(self, served):
        assert request(served + "/favicon.ico")[0] == 404

    def test_an_oversized_body_is_refused_before_it_is_read(self, served):
        # Only the headers are sent: the answer must not wait for the megabytes they announce.
        host = served.removeprefix("http://")
        conn = http.client.HTTPConnection(host, timeout=5)
        try:
            conn.putrequest("POST", "/")
            conn.putheader("Content-Type", "application/x-www-form-urlencoded")
            conn.putheader("Content-Length", "50000000")
            conn.endheaders()
            assert conn.getresponse().status == 413
        finally:
            conn.close()
