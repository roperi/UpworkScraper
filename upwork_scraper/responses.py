"""Record Upwork responses from Chrome's performance log."""

from __future__ import annotations

import json
import logging
from urllib.parse import urlsplit

UPWORK_HOST = "upwork.com"
REFUSED_STATUSES = frozenset({401, 403, 429})
LOGGED_HEADERS = ("cf-ray", "cf-mitigated", "retry-after")
DOCUMENT_LOG_LIMIT = 4
BACKGROUND_LOG_LIMIT = 20


class ResponseRecorder:
    """Accumulate one run's Upwork responses.

    Reading the performance log consumes its entries, so a single recorder must
    do all the reading and keep what later decisions need.
    """

    def __init__(self, host: str = UPWORK_HOST):
        self.host = host
        self._page_statuses: set[int] = set()
        self._documents: list[dict] = []
        self._refused: list[dict] = []
        self._background_logged = 0
        self._background_dropped = 0
        # Per request ID: the latest URL and type, refusals seen only as extra
        # information so far, and requests that need no further background line.
        self._requests: dict[str, tuple[str, str | None]] = {}
        self._unmatched: dict[str, dict] = {}
        self._settled: set[str] = set()

    def drain(self, driver) -> None:
        """Read new entries; an unavailable log leaves the run unaffected."""

        if driver is None:
            return
        try:
            entries = driver.get_log("performance")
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
                self._requests[request_id] = (params["request"]["url"], params.get("type"))
        elif method == "Network.responseReceivedExtraInfo":
            # A response that Chrome rejects, for CORS for instance, is reported
            # only here: with a status and headers, but without a URL or type.
            if request_id is not None and params["statusCode"] in REFUSED_STATUSES:
                self._unmatched[request_id] = _record_of(params["statusCode"], params)
        elif method == "Network.responseReceived":
            self._received(request_id, params)

    def _received(self, request_id: str | None, params: dict) -> None:
        response = params["response"]
        url, status = response["url"], response["status"]
        if not self._ours(url):
            return
        record = {"url": url, **_record_of(status, response)}
        if params.get("type") == "Document":
            self._page_statuses.add(status)
            self._documents.append(record)
            if request_id is not None:
                self._settled.add(request_id)
        elif status in REFUSED_STATUSES:
            self._add_refused(request_id, record)

    def _match_unmatched(self) -> None:
        """Name the refusals known only from extra information, once possible."""

        for request_id in [key for key in self._unmatched if key in self._requests]:
            record = self._unmatched.pop(request_id)
            url, kind = self._requests[request_id]
            if kind != "Document" and self._ours(url):
                self._add_refused(request_id, {"url": url, **record})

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
        for record in self._documents[-DOCUMENT_LOG_LIMIT:]:
            logger.info(
                "Response %s for %s (%s)", record["status"], record["url"], _details(record)
            )
        self._documents.clear()
        for record in self._refused:
            if self._background_logged >= BACKGROUND_LOG_LIMIT:
                self._background_dropped += 1
                continue
            self._background_logged += 1
            logger.info(
                "Refused background response %s for %s (%s)",
                record["status"],
                _without_secrets(record["url"]),
                _details(record),
            )
        self._refused.clear()

    def finish(self, driver, logger: logging.Logger) -> None:
        """Log the remainder at the end of a run, with the count over the cap."""

        self.log(driver, logger)
        if self._background_dropped:
            logger.info("%d more refused background responses not logged", self._background_dropped)
            self._background_dropped = 0


def _record_of(status: int, source: dict) -> dict:
    """Keep the status and the logged headers; nothing else is retained."""

    headers = {key.lower(): value for key, value in (source.get("headers") or {}).items()}
    return {"status": status, **{header: headers.get(header) for header in LOGGED_HEADERS}}


def _details(record: dict) -> str:
    return ", ".join(f"{header}={record.get(header) or '-'}" for header in LOGGED_HEADERS)


def _without_secrets(url: str) -> str:
    """Keep scheme, host and path only: no userinfo, query string or fragment."""

    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.hostname}{parsed.path}"
