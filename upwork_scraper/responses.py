"""Record Upwork responses from Chrome's performance log."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

UPWORK_HOST = "upwork.com"
REFUSED_STATUSES = frozenset({401, 403, 429})
LOGGED_HEADERS = ("cf-ray", "cf-mitigated", "retry-after")
DOCUMENT_LOG_LIMIT = 4
BACKGROUND_LOG_LIMIT = 20
SUMMARY_GROUP_LIMIT = 10
# Clock readings outside 0..this are treated as unknown rather than formatted.
LATEST_CLOCK_VALUE = 4e9


@dataclass
class _CappedGroup:
    """What the summary needs of one group, whatever the number of refusals."""

    count: int = 0
    first: float | None = None
    last: float | None = None
    # Step names in force at the response times; None stands for unknown.
    steps: set[str | None] = field(default_factory=set)

    def add(self, when: float | None, step: str | None) -> None:
        self.count += 1
        self.steps.add(step)
        if when is not None:
            self.first = when if self.first is None else min(self.first, when)
            self.last = when if self.last is None else max(self.last, when)


class ResponseRecorder:
    """Accumulate one run's Upwork responses.

    Reading the performance log consumes its entries, so a single recorder must
    do all the reading and keep what later decisions need.

    Response times come from the events themselves. The timestamp of a log entry
    says when the driver read the event, which can be much later.
    """

    def __init__(self, host: str = UPWORK_HOST, clock: Callable[[], float] = time.time):
        self.host = host
        self._clock = clock
        self._steps: list[tuple[float, str]] = []
        self._page_statuses: set[int] = set()
        self._documents: list[dict] = []
        self._refused: list[dict] = []
        self._background_logged = 0
        # Refusals over the line cap, grouped by status and sanitized URL.
        self._capped: dict[tuple[int, str], _CappedGroup] = {}
        # Per request ID: the latest URL, type and clock pair (wall and monotonic),
        # refusals seen only as extra information so far, the monotonic time of a
        # failure, and requests that need no further background line.
        self._requests: dict[str, tuple[str, str | None, object, object]] = {}
        self._unmatched: dict[str, dict] = {}
        self._failed: dict[str, object] = {}
        self._settled: set[str] = set()

    def step(self, name: str) -> None:
        """Note that a run step starts now."""

        started = _clock_value(self._clock())
        if started is not None:
            self._steps.append((started, name))

    def _step_at(self, when: float | None) -> str | None:
        if when is None:
            return None
        return next((name for start, name in reversed(self._steps) if start <= when), None)

    def drain(self, driver) -> None:
        """Read new entries; an unavailable log leaves the run unaffected."""

        if driver is None:
            return
        try:
            # Read it all here: a missing or broken result must fail inside the guard.
            entries = list(driver.get_log("performance"))
        except Exception:
            # Diagnostics only: a dead or unsupporting driver must not replace
            # the error that is being reported.
            return
        for entry in entries:
            try:
                message = json.loads(entry["message"])["message"]
                self._record(message["method"], message["params"])
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        self._match_unmatched()

    def _record(self, method: str, params: dict) -> None:
        request_id = params.get("requestId")
        if method == "Network.requestWillBeSent":
            # Redirects are reported here and never as a received response.
            redirect = params.get("redirectResponse")
            if redirect and params.get("type") == "Document" and self._ours(redirect["url"]):
                self._page_statuses.add(redirect["status"])
            if request_id is not None:
                self._requests[request_id] = (
                    params["request"]["url"],
                    params.get("type"),
                    params.get("wallTime"),
                    params.get("timestamp"),
                )
                self._failed.pop(request_id, None)
        elif method == "Network.responseReceivedExtraInfo":
            # A response that Chrome rejects, for CORS for instance, is reported
            # only here: with a status and headers, but without a URL or type.
            if request_id is not None and params["statusCode"] in REFUSED_STATUSES:
                self._unmatched[request_id] = _record_of(params["statusCode"], params)
        elif method == "Network.responseReceived":
            self._received(request_id, params)
        elif method == "Network.loadingFailed":
            if request_id is not None:
                self._failed[request_id] = params.get("timestamp")

    def _received(self, request_id: str | None, params: dict) -> None:
        response = params["response"]
        url, status = response["url"], response["status"]
        if not self._ours(url):
            return
        record = {"url": url, **_record_of(status, response)}
        request = None if request_id is None else self._requests.get(request_id)
        record["time"] = _wall_time(request, params.get("timestamp"))
        if params.get("type") == "Document":
            self._page_statuses.add(status)
            self._documents.append(record)
            if request_id is not None:
                self._settled.add(request_id)
        elif status in REFUSED_STATUSES:
            self._add_refused(request_id, record)

    def _match_unmatched(self, final: bool = False) -> None:
        """Record the refusals known only from extra information.

        A response Chrome rejects has no time of its own, so each one waits for
        its failure event, which has one, or for the end of the run.
        """

        for request_id in list(self._unmatched):
            if request_id in self._settled:
                del self._unmatched[request_id]
                continue
            if request_id not in self._requests or not (final or request_id in self._failed):
                continue
            record = self._unmatched.pop(request_id)
            request = self._requests[request_id]
            url, kind = request[:2]
            if kind != "Document" and self._ours(url):
                when = _wall_time(request, self._failed.get(request_id))
                self._add_refused(request_id, {"url": url, **record, "time": when})

    def _add_refused(self, request_id: str | None, record: dict) -> None:
        if request_id is not None:
            if request_id in self._settled:
                return
            self._settled.add(request_id)
        self._refused.append(record)

    def _ours(self, url: str) -> bool:
        hostname = urlsplit(url).hostname or ""
        return hostname == self.host or hostname.endswith(f".{self.host}")

    def page_served(self) -> bool | None:
        """Classify the page loads seen so far.

        ``True``: one was answered with 2xx/3xx. ``False``: some were recorded
        and every one was a 403. ``None``: neither, so nothing can be claimed.
        """

        if any(200 <= status < 400 for status in self._page_statuses):
            return True
        return False if self._page_statuses == {403} else None

    def log(self, driver, logger: logging.Logger) -> None:
        """Log what has arrived since the last call.

        Cloudflare reports its verdict in the response, so these lines say
        whether a load was refused, challenged, or served.
        """

        self.drain(driver)
        self._write(logger)

    def _write(self, logger: logging.Logger) -> None:
        for record in self._documents[-DOCUMENT_LOG_LIMIT:]:
            logger.info(
                "Response %s for %s (%s)",
                record["status"],
                record["url"],
                self._described(record),
            )
        self._documents.clear()
        for record in self._refused:
            if self._background_logged >= BACKGROUND_LOG_LIMIT:
                group = (record["status"], _without_secrets(record["url"]))
                when = record["time"]
                self._capped.setdefault(group, _CappedGroup()).add(when, self._step_at(when))
                continue
            self._background_logged += 1
            logger.info(
                "Refused background response %s for %s (%s)",
                record["status"],
                _without_secrets(record["url"]),
                self._described(record),
            )
        self._refused.clear()

    def finish(self, driver, logger: logging.Logger) -> None:
        """Log the remainder at the end of a run, with a summary of those over the cap."""

        self.drain(driver)
        self._match_unmatched(final=True)
        self._write(logger)
        self._summarise(logger)

    def _summarise(self, logger: logging.Logger) -> None:
        if not self._capped:
            return
        # Largest groups first; equal ones stay in the order they appeared.
        groups = sorted(self._capped.items(), key=lambda item: item[1].count, reverse=True)
        self._capped = {}
        logger.info(
            "%d more refused background responses not logged",
            sum(group.count for _key, group in groups),
        )
        for (status, url), group in groups[:SUMMARY_GROUP_LIMIT]:
            logger.info(
                "Not logged: %s x%d for %s (first=%s, last=%s, steps=%s)",
                status,
                group.count,
                url,
                _shown(group.first),
                _shown(group.last),
                self._steps_seen(group.steps),
            )
        rest = groups[SUMMARY_GROUP_LIMIT:]
        if rest:
            logger.info(
                "Not logged: %d more in %d other groups",
                sum(group.count for _key, group in rest),
                len(rest),
            )

    def _steps_seen(self, seen: set[str | None]) -> str:
        """These steps in run order, unknown last."""

        names = [name for _start, name in self._steps if name in seen]
        return ", ".join([*dict.fromkeys(names), *(["-"] if None in seen else [])])

    def _described(self, record: dict) -> str:
        when = record["time"]
        return f"{_details(record)}, time={_shown(when)}, step={self._step_at(when) or '-'}"


def _record_of(status: int, source: dict) -> dict:
    """Keep the status and the logged headers; nothing else is retained."""

    headers = {key.lower(): value for key, value in (source.get("headers") or {}).items()}
    return {"status": status, **{header: headers.get(header) for header in LOGGED_HEADERS}}


def _clock_value(value: object) -> float | None:
    # The comparison also rejects NaN, and is safe for integers of any size.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if 0 <= value < LATEST_CLOCK_VALUE else None


def _wall_time(request: tuple | None, monotonic: object) -> float | None:
    """Convert an event's monotonic time using its request's clock pair."""

    if request is None:
        return None
    wall, sent = _clock_value(request[2]), _clock_value(request[3])
    when = _clock_value(monotonic)
    if wall is None or sent is None or when is None:
        return None
    return _clock_value(wall + (when - sent))


def _shown(when: float | None) -> str:
    """Local time of day to the millisecond."""

    return "-" if when is None else datetime.fromtimestamp(when).strftime("%H:%M:%S.%f")[:-3]


def _details(record: dict) -> str:
    return ", ".join(f"{header}={record.get(header) or '-'}" for header in LOGGED_HEADERS)


def _without_secrets(url: str) -> str:
    """Keep scheme, host and path only: no userinfo, query string or fragment."""

    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.hostname}{parsed.path}"
