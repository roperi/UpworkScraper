import json

import pytest
from selenium.common.exceptions import WebDriverException

from upwork_scraper.responses import BACKGROUND_LOG_LIMIT, ResponseRecorder

FEED_URL = "https://www.upwork.com/nx/s/find-work/best-matches"
API_URL = "https://www.upwork.com/api/example"


def _entry(method, params):
    return {"message": json.dumps({"message": {"method": method, "params": params}})}


def _response(url, status, kind="Document", headers=None):
    return _entry(
        "Network.responseReceived",
        {"type": kind, "response": {"url": url, "status": status, "headers": headers or {}}},
    )


def _redirect(url, status, kind="Document"):
    return _entry(
        "Network.requestWillBeSent",
        {"type": kind, "redirectResponse": {"url": url, "status": status, "headers": {}}},
    )


class LogDriver:
    """Each get_log call consumes one batch, as Chrome's performance log does."""

    def __init__(self, *batches):
        self.batches = list(batches)

    def get_log(self, _log_type):
        return self.batches.pop(0) if self.batches else []


class Logger:
    def __init__(self):
        self.lines = []

    def info(self, message, *args):
        self.lines.append(message % args)

    warning = info


def _lines(*batches):
    logger = Logger()
    ResponseRecorder().finish(LogDriver(*batches), logger)
    return logger.lines


def test_document_lines_report_status_url_and_cloudflare_headers():
    headers = {"CF-Ray": "abc-XYZ", "cf-mitigated": "challenge", "Retry-After": "60"}

    lines = _lines(
        [_response(FEED_URL, 403, headers=headers), {"message": "not json"}, {"other": 1}]
    )

    assert lines == [
        f"Response 403 for {FEED_URL} (cf-ray=abc-XYZ, cf-mitigated=challenge, retry-after=60)"
    ]


def test_documents_from_other_hosts_are_not_recorded():
    logger = Logger()
    recorder = ResponseRecorder()

    recorder.finish(
        LogDriver(
            [
                _response("https://example.com/", 200),
                _response("https://upwork.com.example.com/", 200),
                _response("https://notupwork.com/", 200),
            ]
        ),
        logger,
    )

    assert logger.lines == []
    assert recorder.page_served() is None


def test_refused_background_response_is_logged_without_sensitive_parts():
    url = "https://user:pass@www.upwork.com/api/example?token=SECRET#frag"
    headers = {
        "cf-ray": "abc-XYZ",
        "cf-mitigated": "block",
        "retry-after": "30",
        "set-cookie": "session=SECRET",
        "cookie": "session=SECRET",
        "x-other": "SECRET",
    }

    lines = _lines([_response(url, 403, "XHR", headers)])

    assert lines == [
        "Refused background response 403 for https://www.upwork.com/api/example "
        "(cf-ray=abc-XYZ, cf-mitigated=block, retry-after=30)"
    ]


def test_only_refused_statuses_from_upwork_hosts_are_logged():
    lines = _lines(
        [
            _response(f"{API_URL}/a", 401, "XHR"),
            _response("https://api.upwork.com/b", 429, "Fetch"),
            _response("https://upwork.com/c", 403, "Script"),
            _response(f"{API_URL}/ok", 200, "XHR"),
            _response(f"{API_URL}/missing", 404, "XHR"),
            _response(f"{API_URL}/error", 500, "XHR"),
            _response("https://example.com/third-party", 403, "XHR"),
            _response("https://notupwork.com/d", 403, "XHR"),
        ]
    )

    assert [line.split(" (")[0] for line in lines] == [
        f"Refused background response 401 for {API_URL}/a",
        "Refused background response 429 for https://api.upwork.com/b",
        "Refused background response 403 for https://upwork.com/c",
    ]


def test_background_lines_are_capped_per_run_and_the_rest_counted_once():
    batch = [_response(f"{API_URL}/{n}", 403, "XHR") for n in range(BACKGROUND_LOG_LIMIT - 5)]
    driver = LogDriver(batch, batch, [])
    logger = Logger()
    recorder = ResponseRecorder()

    recorder.log(driver, logger)
    recorder.log(driver, logger)
    recorder.finish(driver, logger)

    assert len(logger.lines) == BACKGROUND_LOG_LIMIT + 1
    assert logger.lines[-1] == "10 more refused background responses not logged"


def test_history_accumulates_across_drains_without_logging_twice():
    driver = LogDriver([_response(FEED_URL, 200)], [], [_response(FEED_URL, 403)])
    logger = Logger()
    recorder = ResponseRecorder()

    recorder.log(driver, logger)
    recorder.drain(driver)
    recorder.finish(driver, logger)

    assert recorder.page_served() is True
    assert [line.split(" for ")[0] for line in logger.lines] == ["Response 200", "Response 403"]


def test_page_served_distinguishes_refused_served_and_unknown():
    def served(*entries):
        recorder = ResponseRecorder()
        recorder.drain(LogDriver(list(entries)))
        return recorder.page_served()

    assert served() is None
    assert served(_response(API_URL, 200, "XHR")) is None
    assert served(_response(FEED_URL, 403)) is False
    assert served(_response(FEED_URL, 200), _response(FEED_URL, 403)) is True
    assert served(_redirect(FEED_URL, 302), _response(FEED_URL, 403)) is True
    assert served(_redirect(API_URL, 302, "XHR"), _response(FEED_URL, 403)) is False
    # Only a history made entirely of 403s supports saying nothing got through.
    assert served(_response(FEED_URL, 403), _response(FEED_URL, 403)) is False
    for status in (404, 429, 500):
        assert served(_response(FEED_URL, status)) is None
        assert served(_response(FEED_URL, status), _response(FEED_URL, 403)) is None
        assert served(_response(FEED_URL, 403), _response(FEED_URL, status)) is None
        assert served(_response(FEED_URL, status), _response(FEED_URL, 200)) is True


def test_unavailable_performance_log_is_ignored():
    class Driver:
        def get_log(self, _log_type):
            raise WebDriverException("no performance log")

    logger = Logger()
    recorder = ResponseRecorder()

    recorder.finish(Driver(), logger)
    recorder.finish(None, logger)

    assert logger.lines == []
    assert recorder.page_served() is None


def _sent(request_id, url, kind="Fetch"):
    return _entry(
        "Network.requestWillBeSent",
        {"requestId": request_id, "type": kind, "request": {"url": url}},
    )


def _extra(request_id, status=403, headers=None):
    return _entry(
        "Network.responseReceivedExtraInfo",
        {"requestId": request_id, "statusCode": status, "headers": headers or {}},
    )


def _received(request_id, url, status=403, kind="Fetch"):
    return _entry(
        "Network.responseReceived",
        {
            "requestId": request_id,
            "type": kind,
            "response": {"url": url, "status": status, "headers": {}},
        },
    )


def _logged(*batches):
    """Drain and log each batch in turn, as successive calls during a run do."""

    driver = LogDriver(*batches)
    logger = Logger()
    recorder = ResponseRecorder()
    for _batch in batches:
        recorder.log(driver, logger)
    recorder.finish(driver, logger)
    return logger.lines


REFUSED_LINE = (
    f"Refused background response 403 for {API_URL} (cf-ray=-, cf-mitigated=-, retry-after=-)"
)


def test_refusal_rejected_for_cors_is_logged_from_extra_info():
    headers = {"CF-Ray": "abc-XYZ", "cf-mitigated": "block", "set-cookie": "session=SECRET"}

    lines = _logged(
        [
            _sent("1", f"{API_URL}?token=SECRET"),
            _extra("1", 403, headers),
            _entry("Network.loadingFailed", {"requestId": "1", "errorText": "net::ERR_FAILED"}),
        ]
    )

    assert lines == [
        f"Refused background response 403 for {API_URL} "
        "(cf-ray=abc-XYZ, cf-mitigated=block, retry-after=-)"
    ]


@pytest.mark.parametrize("extra_first", [True, False])
@pytest.mark.parametrize("split", [True, False])
def test_a_request_reported_by_both_events_is_logged_once(extra_first, split):
    events = [_extra("1"), _received("1", API_URL)]
    if not extra_first:
        events.reverse()
    first, second = events
    sent = _sent("1", API_URL)
    batches = ([sent, first], [second]) if split else ([sent, first, second],)

    assert _logged(*batches) == [REFUSED_LINE]


@pytest.mark.parametrize("extra_first", [True, False])
@pytest.mark.parametrize("split", [True, False])
def test_documents_never_appear_as_background_lines(extra_first, split):
    events = [_extra("1"), _received("1", FEED_URL, kind="Document")]
    if not extra_first:
        events.reverse()
    first, second = events
    sent = _sent("1", FEED_URL, "Document")
    batches = ([sent, first], [second]) if split else ([sent, first, second],)

    assert [line.split(" for ")[0] for line in _logged(*batches)] == ["Response 403"]


def test_extra_info_waits_for_the_request_that_names_its_url():
    assert _logged([_extra("1")], [_sent("1", API_URL)]) == [REFUSED_LINE]


def test_extra_info_for_a_redirected_request_uses_the_final_url():
    lines = _logged(
        [_sent("1", "https://www.upwork.com/old"), _extra("1", 302), _extra("1")]
        + [_sent("1", API_URL)]
    )

    assert lines == [REFUSED_LINE]


def test_extra_info_is_filtered_by_status_host_and_known_url():
    assert (
        _logged(
            [
                _sent("1", API_URL),
                _extra("1", 200),
                _sent("2", "https://example.com/third-party"),
                _extra("2"),
                _extra("3"),
            ]
        )
        == []
    )
