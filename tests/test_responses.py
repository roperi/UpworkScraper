import json
import pickle
from datetime import datetime

import pytest
from selenium.common.exceptions import WebDriverException

from upwork_scraper.responses import (
    BACKGROUND_LOG_LIMIT,
    SUMMARY_GROUP_LIMIT,
    ResponseRecorder,
)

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
        f"Response 403 for {FEED_URL} "
        "(cf-ray=abc-XYZ, cf-mitigated=challenge, retry-after=60, time=-, step=-)"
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
        "(cf-ray=abc-XYZ, cf-mitigated=block, retry-after=30, time=-, step=-)"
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

    assert len(logger.lines) == BACKGROUND_LOG_LIMIT + 11
    assert logger.lines[BACKGROUND_LOG_LIMIT] == "10 more refused background responses not logged"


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
    f"Refused background response 403 for {API_URL} "
    "(cf-ray=-, cf-mitigated=-, retry-after=-, time=-, step=-)"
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
        "(cf-ray=abc-XYZ, cf-mitigated=block, retry-after=-, time=-, step=-)"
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


# --- response time and step -----------------------------------------------------------

# Invented values: Chrome's wall clock and monotonic clock at the moment of a request.
WALL = 1_000_000_000.0
MONO = 500.0


def _clock_time(offset):
    return datetime.fromtimestamp(WALL + offset).strftime("%H:%M:%S.%f")[:-3]


def _timed_sent(request_id, url=API_URL, offset=0.0, kind="Fetch"):
    return _entry(
        "Network.requestWillBeSent",
        {
            "requestId": request_id,
            "type": kind,
            "request": {"url": url},
            "wallTime": WALL + offset,
            "timestamp": MONO + offset,
        },
    )


def _timed_received(request_id, offset, url=API_URL, status=403, kind="Fetch"):
    return _entry(
        "Network.responseReceived",
        {
            "requestId": request_id,
            "type": kind,
            "timestamp": MONO + offset,
            "response": {"url": url, "status": status, "headers": {}},
        },
    )


def _failed(request_id, offset):
    return _entry("Network.loadingFailed", {"requestId": request_id, "timestamp": MONO + offset})


def _stepped(*steps):
    """A recorder whose steps start at the given offsets, by an injected clock."""

    now = [0.0]
    recorder = ResponseRecorder(clock=lambda: now[0])
    for name, offset in steps:
        now[0] = WALL + offset
        recorder.step(name)
    return recorder


STEPS = (("authentication", 0), ("scrolling", 10), ("snapshot", 20))


def _suffixes(lines):
    """The status and the time and step of each response line."""

    return [
        (line.split(" for ")[0].split()[-1], line.split("retry-after=-, ")[1]) for line in lines
    ]


def _when(offset, step):
    return f"time={_clock_time(offset)}, step={step})"


UNKNOWN = "time=-, step=-)"


def test_lines_drained_late_carry_their_own_time_and_step():
    logger = Logger()
    recorder = _stepped(*STEPS)
    batch = [
        _timed_sent("d", FEED_URL, 1, "Document"),
        _timed_received("d", 1.25, FEED_URL, 200, "Document"),
        _timed_sent("a", offset=2),
        _timed_received("a", 12.5),
        _timed_sent("b", offset=3),
        _timed_received("b", 20),
    ]
    # The log entry's own timestamp is when chromedriver read the event; ignore it.
    for entry in batch:
        entry["timestamp"] = int((WALL + 99) * 1000)

    recorder.finish(LogDriver(batch), logger)

    assert _suffixes(logger.lines) == [
        ("200", _when(1.25, "authentication")),
        ("403", _when(12.5, "scrolling")),
        ("403", _when(20, "snapshot")),
    ]


def test_a_response_before_the_first_step_has_a_time_and_no_step():
    logger = Logger()
    recorder = _stepped(("authentication", 10))

    recorder.finish(LogDriver([_timed_sent("a"), _timed_received("a", 1.5)]), logger)

    assert _suffixes(logger.lines) == [("403", _when(1.5, "-"))]


def test_a_redirected_request_uses_its_latest_clock_pair():
    logger = Logger()
    recorder = _stepped(*STEPS)
    # A wall clock adjustment between the hops: only the latest pair is right.
    old = _entry(
        "Network.requestWillBeSent",
        {
            "requestId": "a",
            "type": "Fetch",
            "request": {"url": "https://www.upwork.com/old"},
            "wallTime": WALL - 50,
            "timestamp": MONO,
        },
    )

    recorder.finish(
        LogDriver([old, _timed_sent("a", offset=11), _timed_received("a", 12.5)]), logger
    )

    assert _suffixes(logger.lines) == [("403", _when(12.5, "scrolling"))]


def test_a_request_spanning_two_drains_keeps_its_clock_pair():
    logger = Logger()
    recorder = _stepped(*STEPS)
    driver = LogDriver([_timed_sent("a", offset=9)], [_timed_received("a", 10.5)])

    recorder.log(driver, logger)
    recorder.finish(driver, logger)

    assert _suffixes(logger.lines) == [("403", _when(10.5, "scrolling"))]


@pytest.mark.parametrize("failed_first", [True, False])
def test_a_cors_only_refusal_takes_its_time_from_the_failure(failed_first):
    logger = Logger()
    recorder = _stepped(*STEPS)
    events = [_extra("a"), _failed("a", 12.5)]
    if failed_first:
        events.reverse()

    recorder.log(LogDriver([_timed_sent("a", offset=9), *events]), logger)

    assert _suffixes(logger.lines) == [("403", _when(12.5, "scrolling"))]


def test_a_cors_only_refusal_is_held_until_the_failure_arrives_and_written_once():
    logger = Logger()
    recorder = _stepped(*STEPS)
    driver = LogDriver(
        [_timed_sent("a", offset=9), _extra("a")], [_failed("a", 10.5)], [_extra("a")]
    )

    recorder.log(driver, logger)
    assert logger.lines == []
    recorder.log(driver, logger)
    assert _suffixes(logger.lines) == [("403", _when(10.5, "scrolling"))]
    recorder.finish(driver, logger)
    assert len(logger.lines) == 1


@pytest.mark.parametrize("driver_dies", [False, True])
def test_a_held_refusal_is_written_at_finish_without_a_time(driver_dies):
    class DeadDriver:
        def get_log(self, _log_type):
            raise WebDriverException("gone")

    logger = Logger()
    recorder = _stepped(*STEPS)
    recorder.log(LogDriver([_timed_sent("a", offset=9), _extra("a")]), logger)

    # The send time is known, but it is not when the response arrived.
    recorder.finish(DeadDriver() if driver_dies else None, logger)
    recorder.finish(None, logger)

    assert _suffixes(logger.lines) == [("403", UNKNOWN)]


def test_a_held_refusal_is_replaced_by_the_response_that_follows():
    logger = Logger()
    recorder = _stepped(*STEPS)
    driver = LogDriver([_timed_sent("a", offset=9), _extra("a")], [_timed_received("a", 10.5)])

    recorder.log(driver, logger)
    recorder.log(driver, logger)
    recorder.finish(driver, logger)

    assert _suffixes(logger.lines) == [("403", _when(10.5, "scrolling"))]


@pytest.mark.parametrize(
    "bad",
    [None, "12", True, float("nan"), float("inf"), -1e30, 10**400, [], {}],
    ids=["none", "text", "bool", "nan", "inf", "negative", "huge", "list", "dict"],
)
@pytest.mark.parametrize("field", ["wallTime", "sent", "received", "failed"])
def test_unusable_clock_values_leave_time_and_step_unknown(field, bad):
    sent = {"requestId": "a", "type": "Fetch", "request": {"url": API_URL}}
    sent.update(wallTime=WALL, timestamp=MONO)
    if field == "wallTime":
        sent["wallTime"] = bad
    if field == "sent":
        sent["timestamp"] = bad
    when = bad if field == "received" else MONO + 1
    received = {
        "requestId": "a",
        "type": "Fetch",
        "timestamp": when,
        "response": {"url": API_URL, "status": 403},
    }
    events = [_entry("Network.requestWillBeSent", sent)]
    if field == "failed":
        events += [
            _extra("a"),
            _entry("Network.loadingFailed", {"requestId": "a", "timestamp": bad}),
        ]
    else:
        events.append(_entry("Network.responseReceived", received))
    logger = Logger()

    _stepped(*STEPS).finish(LogDriver(events), logger)

    assert _suffixes(logger.lines) == [("403", UNKNOWN)]


def test_timed_lines_still_carry_no_sensitive_parts():
    url = "https://user:pass@www.upwork.com/api/example?token=SECRET#frag"
    headers = {"set-cookie": "SECRET", "cookie": "SECRET", "x-other": "SECRET"}
    logger = Logger()

    _stepped(*STEPS).finish(
        LogDriver([_timed_sent("a", url, 1), _extra("a", 403, headers), _failed("a", 2.5)]), logger
    )

    assert logger.lines == [
        f"Refused background response 403 for {API_URL} "
        f"(cf-ray=-, cf-mitigated=-, retry-after=-, {_when(2.5, 'authentication')}"
    ]


# --- capped refusals ------------------------------------------------------------------


def _refusals(prefix, offset, url=API_URL, status=403):
    """A timed refusal as two events."""

    return [_timed_sent(prefix, url, offset), _timed_received(prefix, offset, url, status)]


def _filled_cap():
    return [event for n in range(BACKGROUND_LOG_LIMIT) for event in _refusals(f"cap{n}", 1)]


def _summary(recorder, *batches):
    """Finish a run whose first batch fills the cap; return what follows the lines."""

    driver = LogDriver(_filled_cap(), *batches)
    logger = Logger()
    recorder.log(driver, logger)
    for _batch in batches:
        recorder.log(driver, logger)
    recorder.finish(driver, logger)
    recorder.finish(driver, logger)
    return logger.lines[BACKGROUND_LOG_LIMIT:]


def test_capped_refusals_are_summarised_by_status_and_path():
    other = "https://api.upwork.com/other"

    lines = _summary(
        _stepped(*STEPS),
        [
            # Out of time order, to show that first and last are not arrival order.
            *_refusals("a", 21.5, f"{API_URL}?token=SECRET#frag"),
            *_refusals("b", 11.25, "https://user:pass@www.upwork.com/api/example?x=SECRET"),
            *_refusals("c", 12, status=429),
            *_refusals("d", 13, other),
        ],
        [*_refusals("e", 14), _received("f", other)],
    )

    assert lines == [
        "6 more refused background responses not logged",
        f"Not logged: 403 x3 for {API_URL} "
        f"(first={_clock_time(11.25)}, last={_clock_time(21.5)}, steps=scrolling, snapshot)",
        f"Not logged: 403 x2 for {other} "
        f"(first={_clock_time(13)}, last={_clock_time(13)}, steps=scrolling, -)",
        f"Not logged: 429 x1 for {API_URL} "
        f"(first={_clock_time(12)}, last={_clock_time(12)}, steps=scrolling)",
    ]


def test_the_summary_is_bounded():
    batch = []
    for n in range(SUMMARY_GROUP_LIMIT + 3):
        batch += _refusals(f"g{n}", 2, f"{API_URL}/{n}")
    batch += _refusals("again", 3, f"{API_URL}/{SUMMARY_GROUP_LIMIT + 2}")

    lines = _summary(_stepped(*STEPS), batch)

    assert len(lines) == SUMMARY_GROUP_LIMIT + 2
    # The largest group is kept even though it appeared last.
    assert f"403 x2 for {API_URL}/{SUMMARY_GROUP_LIMIT + 2} " in lines[1]
    assert lines[-1] == "Not logged: 3 more in 3 other groups"


def test_held_refusals_over_the_cap_reach_the_summary_once():
    lines = _summary(
        _stepped(*STEPS), [_timed_sent("held", offset=2), _extra("held")], [_extra("held")]
    )

    assert lines == [
        "1 more refused background responses not logged",
        f"Not logged: 403 x1 for {API_URL} (first=-, last=-, steps=-)",
    ]


def test_capped_state_does_not_grow_with_the_number_of_refusals():
    recorder = _stepped(*STEPS)
    recorder.log(LogDriver(_filled_cap()), Logger())

    def retained_after(count):
        # Without request IDs, each response is a separate refusal.
        batch = [_response(API_URL, 403, "XHR") for _ in range(count)]
        recorder.log(LogDriver(batch), Logger())
        return len(pickle.dumps(recorder._capped))

    few = retained_after(1)
    many = retained_after(1000)

    # A counter may take a few more bytes; one value per refusal would take hundreds.
    assert many - few < 20


def test_a_group_with_known_and_unknown_times_keeps_both():
    lines = _summary(
        _stepped(*STEPS),
        [_received("u1", API_URL), *_refusals("a", 22), _received("u2", API_URL)],
        [*_refusals("b", 2)],
    )

    assert lines == [
        "4 more refused background responses not logged",
        f"Not logged: 403 x4 for {API_URL} "
        f"(first={_clock_time(2)}, last={_clock_time(22)}, steps=authentication, snapshot, -)",
    ]


# --- unusable performance log ---------------------------------------------------------


def _broken_midway():
    yield _timed_received("a", 3)
    raise WebDriverException("log lost")


@pytest.mark.parametrize(
    "result", [lambda: None, lambda: 5, _broken_midway], ids=["none", "number", "broken-midway"]
)
def test_an_unusable_log_result_is_treated_as_unavailable(result):
    class BrokenDriver:
        def get_log(self, _log_type):
            return result()

    logger = Logger()
    recorder = _stepped(*STEPS)
    recorder.log(LogDriver([_timed_sent("held", offset=2), _extra("held")]), logger)

    recorder.drain(BrokenDriver())
    recorder.log(BrokenDriver(), logger)
    assert logger.lines == []
    recorder.finish(BrokenDriver(), logger)

    # What was recorded before is still written; nothing comes from the broken log.
    assert _suffixes(logger.lines) == [("403", UNKNOWN)]
    assert recorder.page_served() is None
