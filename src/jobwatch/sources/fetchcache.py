"""A saved copy of each source's last response, and a limit on how often to ask again.

Why this exists: working on the collector means running it many times in an
afternoon, and every run used to hit every board. Some boards say how often
they may be read (Remotive: four times a day; Himalayas refreshes once a day;
Jobindex's feed carries a 24-hour `<ttl>`). Being told that and fetching
anyway is exactly the behaviour that gets a polite client blocked.

So a source may be fetched at most once per interval. Inside the interval,
`Source.collect` parses the saved copy instead: the run still works, parsers
and ranking can be changed and re-run all day, and the board sees one request.

Two kinds of interval, and the difference matters:

* a HARD limit comes from the board (its terms, its feed's ttl) and is set on
  the source class or in that source's config entry. Nothing overrides it.
* the SOFT default applies to every other source. It is a courtesy, and
  `jobwatch run --refresh` skips it when you want today's listings now.

The limit is per fetch URL, not per board: two sources reading the same board
with different queries count separately, so keep one source per limited board.

Only a successful fetch is saved. A failure leaves the previous copy in place
and does not start a new interval, so the next run tries the network again.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

DEFAULT_DIR = Path(".jobwatch") / "fetch-cache"
#: Soft default for a source with no limit of its own, in hours.
DEFAULT_SOFT_HOURS = 1.0


def describe(seconds: float) -> str:
    """A duration the way a person says it: '40 min', '6 h', '2 days'."""
    if seconds < 90 * 60:
        return f"{max(1, round(seconds / 60))} min"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.0f} h"
    return f"{seconds / 86400:.0f} days"


class FetchCache:
    """One JSON file per fetch URL: when it was fetched, and what came back."""

    def __init__(self, directory: str | Path = DEFAULT_DIR,
                 clock: Callable[[], float] = time.time) -> None:
        self.directory = Path(directory)
        self.clock = clock

    def _path(self, key: str) -> Path:
        return self.directory / (hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".json")

    def _read(self, key: str) -> dict | None:
        try:
            record = json.loads(self._path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Missing, unreadable or half-written: the same as never fetched.
            return None
        if not isinstance(record, dict) or record.get("key") != key:
            return None
        if not isinstance(record.get("payload"), str):
            return None
        if not isinstance(record.get("fetched_at"), (int, float)):
            return None
        return record

    def age(self, key: str) -> float | None:
        """Seconds since `key` was last fetched, or None if it never was."""
        record = self._read(key)
        return None if record is None else max(0.0, self.clock() - record["fetched_at"])

    def saved(self, key: str, max_age_seconds: float) -> tuple[str, float] | None:
        """(payload, age) if `key` was fetched less than `max_age_seconds` ago."""
        if max_age_seconds <= 0:
            return None
        record = self._read(key)
        if record is None:
            return None
        age = max(0.0, self.clock() - record["fetched_at"])
        if age >= max_age_seconds:
            return None
        return record["payload"], age

    def store(self, key: str, payload: str) -> None:
        """Remember `payload` as fetched now. Written whole or not at all."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"key": key, "fetched_at": self.clock(), "payload": payload}),
                       encoding="utf-8")
        os.replace(tmp, path)


def settings(config: dict) -> dict:
    """The `fetch:` section of the config with its defaults filled in. Pure."""
    section = config.get("fetch") or {}
    return {
        "enabled": bool(section.get("enabled", True)),
        "cache_dir": str(section.get("cache_dir", DEFAULT_DIR)),
        "default_min_interval_hours": float(
            section.get("default_min_interval_hours", DEFAULT_SOFT_HOURS)),
    }


def apply_limit(source, entry: dict, config: dict) -> None:
    """Decide one source's interval from its config entry, its class, or the default.

    Sets `min_interval_seconds` and `min_interval_hard` on the source. No IO.
    Order: the entry's own `min_interval_hours` (hard), then a limit the source
    class declares because the board states one (hard), then the soft default.
    A config entry may RAISE a board's own limit but never lower it.
    """
    declared = float(getattr(type(source), "min_interval_seconds", 0.0) or 0.0)
    own = entry.get("min_interval_hours")
    if own is not None:
        source.min_interval_seconds = max(float(own) * 3600.0, declared)
        source.min_interval_hard = True
    elif declared > 0:
        source.min_interval_seconds = declared
        source.min_interval_hard = True
    else:
        source.min_interval_seconds = settings(config)["default_min_interval_hours"] * 3600.0
        source.min_interval_hard = False


def attach(sources, config: dict, refresh: bool = False,
           cache: FetchCache | None = None) -> FetchCache | None:
    """Give every source the run's cache. `refresh` lifts the soft default only."""
    conf = settings(config)
    if not conf["enabled"]:
        return None
    cache = cache or FetchCache(conf["cache_dir"])
    for source in sources:
        source.fetch_cache = cache
        if refresh and not getattr(source, "min_interval_hard", False):
            source.min_interval_seconds = 0.0
    return cache
