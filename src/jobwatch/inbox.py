"""A page on your own machine for adverts no feed can bring: paste one, get the verdict.

    python -m jobwatch inbox          opens http://127.0.0.1:8765/

Some of the best places to find a job may not be read by a program at all. A
network whose terms forbid automated reading, a closed group, an advert a
friend forwards: the only reader allowed there is a person. This is that
person's way into the same pipeline the feeds go through. You copy the advert
in your browser, paste it here, and it is scored by the same language check
and ranking as a feed's jobs, against the same history ("you applied to this
in September").

What it deliberately does not do:

* It fetches nothing. The link you give is kept as a label and never opened,
  so pasting an advert from a site cannot turn into this tool reading that
  site.
* It listens on 127.0.0.1 only, checks the Host header, and every form carries
  a token made when the server started. Another page open in the same browser
  cannot post an advert into your tracker.
* It records nothing until you press Keep or Skip, the same rule as the GUI:
  looking at a verdict must not change what a later run reports.

Keep writes two things: a row in the store (status `new`, so the job is on the
worklist `stats` prints) and the advert's text in a folder next to the
database, in the format `capture` uses. The text is kept because the store
holds no ad text, and the advert is the thing you need again when you write
the application. Like ads/, that folder stays on your machine.

http.server rather than a web framework for the reason the GUI is tkinter: it
ships with CPython. One page, one form, three buttons.
"""

from __future__ import annotations

import html
import logging
import secrets
import urllib.parse
import webbrowser
from dataclasses import dataclass, replace
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Iterable, Mapping

from . import capture
from .dedupe import group_listings
from .language import LanguageProfile
from .models import DESCRIPTION_LIMIT, Job
from .ranking import Ranked, RankingSettings, rank_jobs
from .report import HEADINGS
from .store import JobStore

log = logging.getLogger(__name__)

DEFAULT_PORT = 8765

#: An advert is a few thousand characters. Anything near this is not one.
MAX_BODY = 1_000_000

#: Stands in for the employer while an advert is only being looked at. A Job
#: needs a company, and guessing one from pasted text would be wrong often
#: enough to mislead; recording asks for the real name instead.
UNKNOWN_COMPANY = "employer not given"

SOURCE = "inbox"
_TITLE_LIMIT = 120
#: How far down a paste the title is looked for, and how long a line may be
#: and still be one. A copied job page opens with a few short lines (employer,
#: title, town) before the first sentence.
_TITLE_LINES = 6
_TITLE_LINE_LIMIT = 80


@dataclass(frozen=True)
class Paste:
    """What the form sent, trimmed. Nothing here is trusted or guessed yet."""

    text: str = ""
    title: str = ""
    company: str = ""
    url: str = ""
    location: str = ""

    @classmethod
    def from_form(cls, form: Mapping[str, str]) -> "Paste":
        def field(name: str) -> str:
            return " ".join(str(form.get(name, "")).split())

        url = field("url")
        # The link ends up in an href and in the store. Anything that is not a
        # web address is dropped here, once, instead of escaped everywhere.
        if not url.lower().startswith(("http://", "https://")):
            url = ""
        return cls(text=str(form.get("text", "")).strip(), title=field("title"),
                   company=field("company"), url=url, location=field("location"))


def guess_title(text: str, keywords: Iterable[str] = ()) -> str:
    """A starting point for you to correct: which opening line is the job title.

    A copied job page rarely starts with the title; the employer's name is as
    often the first line. So among the opening lines, a short one holding one
    of your search keywords wins, and the first line is the fallback.
    """
    lines = [" ".join(line.split()) for line in text.splitlines()]
    lines = [line for line in lines if line][:_TITLE_LINES]
    if not lines:
        return ""
    wanted = [str(k).lower().strip() for k in keywords if str(k).strip()]
    for line in lines:
        if len(line) <= _TITLE_LINE_LIMIT and any(k in line.lower() for k in wanted):
            return line
    return lines[0][:_TITLE_LIMIT]


def build_job(paste: Paste, keywords: Iterable[str] = ()) -> Job:
    """The Job a paste describes. Raises ValueError when there is no title to be had."""
    return Job(title=paste.title or guess_title(paste.text, keywords),
               company=paste.company or UNKNOWN_COMPANY,
               url=paste.url, source=SOURCE, location=paste.location,
               description=paste.text)


def _first(words, haystack: str) -> str:
    """The first of `words` found in `haystack`, as the config spells it, or ""."""
    for word in words or ():
        needle = str(word).lower().strip()
        if needle and needle in haystack:
            return str(word).strip()
    return ""


def filter_notes(job: Job, config: Mapping) -> list[str]:
    """What the feed filter would have said about this job, in words.

    A feed's job that fails the filter is dropped before anyone sees it. A
    pasted one was chosen by a person, so it is scored anyway, and the
    filter's opinion is shown beside the score instead of acted on. Same
    rules and same order as `sources.base.filter_jobs`; a test holds the two
    together.
    """
    notes: list[str] = []
    company = "" if job.company == UNKNOWN_COMPANY else job.company.lower()
    words = f"{job.title} {' '.join(job.tags)}".lower()

    hit = _first(config.get("exclude_companies"), company)
    if hit:
        notes.append(f"the employer is on your exclusion list ('{hit}')")
    hit = _first(config.get("exclude_keywords"), f"{words} {company}")
    if hit:
        notes.append(f"'{hit}' is on your exclusion list")
    keywords = [k for k in config.get("keywords") or () if str(k).strip()]
    if keywords and not _first(keywords, words):
        notes.append("none of your search keywords is in the title")
    locations = [loc for loc in config.get("locations") or () if str(loc).strip()]
    if locations and job.location and not _first(
            locations, f"{job.location} {' '.join(job.tags)}".lower()):
        notes.append(f"{job.location} is not in your location list")
    return notes


@dataclass(frozen=True)
class Verdict:
    ranked: Ranked
    #: The feed filter's objections, if any. Shown, never acted on.
    filter_notes: tuple[str, ...] = ()
    title_guessed: bool = False
    truncated: bool = False

    @property
    def job(self) -> Job:
        return self.ranked.job


def assess(paste: Paste, config: Mapping, store: JobStore | None = None,
           today: date | None = None) -> Verdict:
    """Score a pasted advert exactly as a feed's job is scored. Records nothing."""
    job = build_job(paste, config.get("keywords") or ())
    [ranked] = rank_jobs([job], RankingSettings.from_config(config), store, today)
    return Verdict(ranked=ranked, filter_notes=tuple(filter_notes(job, config)),
                   title_guessed=not paste.title,
                   truncated=len(paste.text) > DESCRIPTION_LIMIT)


@dataclass(frozen=True)
class Outcome:
    """What pressing Keep or Skip did, or why it did nothing."""

    ok: bool
    message: str
    path: Path | None = None


def record(paste: Paste, status: str, store: JobStore, out: Path,
           profile: LanguageProfile, today: date | None = None) -> Outcome:
    """Put a pasted advert in the store, as `new` (keep) or `skipped`.

    Refuses without a title and an employer typed or confirmed by you: they
    are the job's identity, and a row recorded under a guessed first line
    could never be found again, or matched when the same job turns up in a
    feed. Refuses to touch a vacancy you already acted on, because "skipped"
    written over "applied" would quietly remove an application from the
    response rate.
    """
    if status not in ("new", "skipped"):
        raise ValueError(f"the inbox records 'new' or 'skipped', not {status!r}")
    if not paste.title or not paste.company:
        return Outcome(False, "Fill in the title and the employer before recording. "
                              "They are how this job is found again.")
    job = build_job(paste)
    label = f"{job.company}: {job.title}"
    current = store.statuses_by_vacancy([job.vacancy_key]).get(job.vacancy_key)
    if current and current != "new":
        return Outcome(False, f"Already on record as {current}: {label}. Nothing was changed; "
                              "use `jobwatch mark` if the status is wrong.")
    store.mark_seen([job])
    if status == "skipped":
        store.set_status(job.fingerprint, "skipped", "from the inbox", on=today)
        return Outcome(True, f"Recorded as skipped: {label}.")
    [vacancy] = group_listings([job])
    path = capture.path_for(vacancy, out)
    capture.save([vacancy], out, profile, today)
    where = "Already on the worklist" if current else "On the worklist"
    return Outcome(True, f"{where}: {label}. Advert text saved to {path}.", path)


# --- the page ------------------------------------------------------------------------------

_STYLE = """
:root { --bg:#fbfaf7; --fg:#1d1d1b; --muted:#66655f; --line:#d9d6cd; --field:#fff;
        --good:#2e6b3a; --maybe:#8a5a00; --bad:#8b2f2f; --accent:#274c77; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#17181a; --fg:#e8e6df; --muted:#a09d94; --line:#3a3b3e; --field:#202124;
          --good:#8fce9b; --maybe:#e3b55c; --bad:#e58e8e; --accent:#9cc0ea; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font:16px/1.5 system-ui, "Segoe UI", sans-serif; }
main { max-width:860px; margin:0 auto; padding:24px 16px 48px; }
h1 { font-size:1.3rem; margin:0 0 4px; }
h2 { font-size:1.15rem; margin:0 0 6px; }
p { margin:6px 0; } ul { margin:6px 0; padding-left:20px; }
.muted { color:var(--muted); font-size:.92rem; }
.box { border:1px solid var(--line); border-left-width:5px; border-radius:6px;
       padding:12px 14px; margin:16px 0; overflow-wrap:anywhere; }
.viable { border-left-color:var(--good); } .viable h2 { color:var(--good); }
.long-shot { border-left-color:var(--maybe); } .long-shot h2 { color:var(--maybe); }
.unviable { border-left-color:var(--bad); } .unviable h2 { color:var(--bad); }
.done { border-left-color:var(--good); } .error { border-left-color:var(--bad); }
label { display:block; font-size:.92rem; color:var(--muted); margin-top:12px; }
textarea, input[type=text] { width:100%; padding:8px; border:1px solid var(--line);
       border-radius:6px; background:var(--field); color:var(--fg); font:inherit; }
textarea { min-height:300px; resize:vertical; }
.row { display:grid; grid-template-columns:1fr 1fr; gap:0 16px; }
@media (max-width:600px) { .row { grid-template-columns:1fr; } }
.buttons { margin-top:16px; display:flex; flex-wrap:wrap; gap:8px; }
button { font:inherit; padding:8px 14px; border-radius:6px; border:1px solid var(--line);
         background:var(--field); color:var(--fg); cursor:pointer; }
button.primary { background:var(--accent); border-color:var(--accent); color:var(--bg); }
"""


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def render_verdict(verdict: Verdict) -> str:
    a, job = verdict.ranked.assessment, verdict.job
    where = f" [{_e(job.location)}]" if job.location else ""
    employer = "" if job.company == UNKNOWN_COMPANY else f"<strong>{_e(job.company)}</strong>: "
    lines = [
        f'<section class="box {a.tier.replace(" ", "-")}">',
        f"<h2>{_e(HEADINGS[a.tier])} · {a.score}</h2>",
        f"<p>{employer}{_e(job.title)}{where}</p>",
        f"<p>Language: {_e(a.language.label)}</p>",
    ]
    if a.reasons:
        lines.append("<ul>" + "".join(f"<li>{_e(r)}</li>" for r in a.reasons) + "</ul>")
    if a.history:
        lines.append(f"<p>History: {_e(a.history)}</p>")
    if a.similar_to:
        lines.append(f"<p>Possible duplicate of: {_e('; '.join(a.similar_to))}</p>")
    if verdict.filter_notes:
        lines.append("<p>A feed would not have shown you this one: "
                     f"{_e('; '.join(verdict.filter_notes))}.</p>")
    if verdict.title_guessed:
        lines.append('<p class="muted">The title is a guess from the advert\'s opening lines. '
                     "If it is wrong, correct it below and assess again: the words in the title "
                     "carry most of the score.</p>")
    if verdict.truncated:
        lines.append(f'<p class="muted">Only the first {DESCRIPTION_LIMIT:,} characters were '
                     "read.</p>")
    lines.append("</section>")
    return "\n".join(lines)


def render_page(token: str, paste: Paste = Paste(), verdict: Verdict | None = None,
                outcome: Outcome | None = None, error: str = "") -> str:
    """The whole page. Every value that came from outside goes through `_e`."""
    parts = []
    if error:
        parts.append(f'<section class="box error"><p>{_e(error)}</p></section>')
    if outcome is not None:
        kind = "done" if outcome.ok else "error"
        parts.append(f'<section class="box {kind}"><p>{_e(outcome.message)}</p></section>')
    if verdict is not None:
        parts.append(render_verdict(verdict))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>jobwatch inbox</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
<h1>jobwatch inbox</h1>
<p class="muted">Paste an advert you found yourself. It is scored like a feed's jobs and
recorded only when you press Keep or Skip.</p>
{''.join(parts)}
<form method="post" action="/" accept-charset="utf-8">
<input type="hidden" name="token" value="{_e(token)}">
<label for="text">Advert text</label>
<textarea id="text" name="text" autofocus>{_e(paste.text)}</textarea>
<div class="row">
<div><label for="title">Job title</label>
<input type="text" id="title" name="title" value="{_e(paste.title)}"></div>
<div><label for="company">Employer</label>
<input type="text" id="company" name="company" value="{_e(paste.company)}"></div>
<div><label for="url">Link to the advert (kept as a label, never opened)</label>
<input type="text" id="url" name="url" value="{_e(paste.url)}"></div>
<div><label for="location">Town</label>
<input type="text" id="location" name="location" value="{_e(paste.location)}"></div>
</div>
<div class="buttons">
<button class="primary" name="action" value="assess">Assess</button>
<button name="action" value="keep">Keep on the worklist</button>
<button name="action" value="skip">Record as skipped</button>
</div>
</form>
<p class="muted">This page is served by your own computer and reads no website.</p>
</main>
</body>
</html>
"""


# --- requests ------------------------------------------------------------------------------

class Inbox:
    """Turns a submitted form into a page. No sockets, so tests call it directly."""

    def __init__(self, config: Mapping, db_path: str | Path, out: Path,
                 today: Callable[[], date] = date.today, token: str | None = None) -> None:
        self.config = config
        self.db_path = str(db_path)
        self.out = Path(out)
        self.today = today
        self.token = token or secrets.token_urlsafe(24)

    def get(self) -> str:
        return render_page(self.token)

    def post(self, form: Mapping[str, str]) -> tuple[int, str]:
        """(HTTP status, page) for one submitted form."""
        if not secrets.compare_digest(str(form.get("token", "")), self.token):
            return 403, render_page(self.token, error="This page is out of date: the inbox was "
                                    "restarted since it was loaded. Paste the advert again.")
        paste = Paste.from_form(form)
        if not paste.text and not paste.title:
            return 200, render_page(self.token, paste, error="Paste the advert text first.")
        try:
            build_job(paste, self.config.get("keywords") or ())
        except ValueError:
            # An opening line that is only board decoration ("(remote)") leaves no title.
            return 200, render_page(self.token, paste, error="Type the job title: the "
                                    "advert's first line is not one.")
        action = form.get("action", "assess")
        today = self.today()
        with JobStore(self.db_path) as store:
            # Assessed BEFORE anything is recorded, for the reason `run` ranks
            # before it records: afterwards the job would be its own history.
            verdict = assess(paste, self.config, store, today)
            outcome = None
            if action in ("keep", "skip"):
                outcome = record(paste, "new" if action == "keep" else "skipped", store,
                                 self.out, LanguageProfile.from_config(self.config), today)
        if outcome is not None and outcome.ok:
            # Done with this advert: an empty form, ready for the next one.
            return 200, render_page(self.token, Paste(), verdict, outcome)
        # The guessed title is put in its field, so it can be seen and corrected.
        shown = replace(paste, title=verdict.job.title)
        return 200, render_page(self.token, shown, verdict, outcome)


class _Handler(BaseHTTPRequestHandler):
    server_version = "jobwatch-inbox"

    def _send(self, status: int, body: str) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def _refused(self) -> bool:
        """True (and answered) unless this is the one page, asked for by its own name.

        The Host check is what stops another website from reaching this
        server through a domain name it points at 127.0.0.1.
        """
        if self.headers.get("Host", "") not in self.server.allowed_hosts:   # type: ignore[attr-defined]
            self._send(403, "<!doctype html><title>Refused</title><p>Refused.</p>")
            return True
        if self.path.split("?", 1)[0] != "/":
            self._send(404, "<!doctype html><title>Not found</title><p>Not found.</p>")
            return True
        return False

    def do_GET(self) -> None:                                               # noqa: N802
        if not self._refused():
            self._send(200, self.server.inbox.get())                        # type: ignore[attr-defined]

    def do_POST(self) -> None:                                              # noqa: N802
        if self._refused():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            # Answered without reading the body, so the connection cannot be reused.
            self.close_connection = True
            self._send(413,"<!doctype html><title>Too large</title><p>Too large.</p>")
            return
        raw = self.rfile.read(length).decode("utf-8", "replace")
        form = {key: values[-1] for key, values in
                urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
        self._send(*self.server.inbox.post(form))                           # type: ignore[attr-defined]

    def log_message(self, format: str, *args: object) -> None:              # noqa: A002
        log.debug("inbox: " + format, *args)


def make_server(inbox: Inbox, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """A server bound to 127.0.0.1 only. Port 0 picks a free one (tests)."""
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    bound = server.server_address[1]
    server.inbox = inbox                                                    # type: ignore[attr-defined]
    server.allowed_hosts = {f"127.0.0.1:{bound}", f"localhost:{bound}"}     # type: ignore[attr-defined]
    return server


def serve(config: Mapping, db_path: str, out: Path, port: int = DEFAULT_PORT,
          open_browser: bool = True) -> int:
    """Run the inbox until Ctrl+C."""
    try:
        server = make_server(Inbox(config, db_path, out), port)
    except OSError as exc:
        log.error("inbox: cannot listen on 127.0.0.1:%d (%s). If an inbox is already open, "
                  "use that one, or pick another port with --port.", port, exc)
        return 1
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"jobwatch inbox: {url}")
    print(f"  records into {db_path}, saves advert text in {out}")
    print("  Ctrl+C to stop")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
