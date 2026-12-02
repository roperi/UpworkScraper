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
        self._served = False
        self._seen_document = False
        self._documents: list[dict] = []
        self._refused: list[dict] = []
        self._background_logged = 0
        self._background_dropped = 0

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

    def _record(self, method: str, params: dict) -> None:
        if method == "Network.requestWillBeSent":
            # Redirects are reported here and never as a received response.
            redirect = params.get("redirectResponse")
            if redirect and params.get("type") == "Document" and self._ours(redirect["url"]):
                self._served = self._served or 300 <= redirect["status"] < 400
            return
        if method != "Network.responseReceived":
            return
        response = params["response"]
        url, status = response["url"], response["status"]
        if not self._ours(url):
            return
        headers = {key.lower(): value for key, value in (response.get("headers") or {}).items()}
        record = {"url": url, "status": status}
        record.update({header: headers.get(header) for header in LOGGED_HEADERS})
        if params.get("type") == "Document":
            self._seen_document = True
            self._served = self._served or 200 <= status < 400
            self._documents.append(record)
        elif status in REFUSED_STATUSES:
            self._refused.append(record)

    def _ours(self, url: str) -> bool:
        hostname = urlsplit(url).hostname or ""
        return hostname == self.host or hostname.endswith(f".{self.host}")

    def page_served(self) -> bool | None:
        """Whether Upwork answered a page load with 2xx/3xx; ``None`` if unknown."""

        if self._served:
            return True
        return False if self._seen_document else None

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


def _details(record: dict) -> str:
    return ", ".join(f"{header}={record.get(header) or '-'}" for header in LOGGED_HEADERS)


def _without_secrets(url: str) -> str:
    """Keep scheme, host and path only: no userinfo, query string or fragment."""

    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.hostname}{parsed.path}"
