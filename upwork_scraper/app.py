"""Application orchestration."""

from __future__ import annotations

import json
import logging
import queue
import random
import re
import signal
import sqlite3
import sys
import threading
import time
from argparse import ArgumentParser
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from .auth import (
    FEED_READY_TIMEOUT,
    UpworkBlockedError,
    blocked_message,
    ensure_not_blocked,
    job_tile_count,
    login,
)
from .browser import discover_browser, launch_driver
from .config import ConfigurationError, load_settings, validate_proxy_server
from .database import connect_to_db, create_db, resolve_database_path
from .formatting import format_description
from .job_helpers import parse_job_details
from .responses import ResponseRecorder

SCROLL_STEPS = 12
SCROLL_PAUSE_SECONDS = 0.5
JOB_COUNT_STABLE_POLLS = 3
JOB_COUNT_STABLE_TIMEOUT = 30
MAX_FORMAT_CALLS = 50
MAX_PARALLEL_FORMAT_CALLS = 4
FORMAT_HEARTBEAT_SECONDS = 15
FORMAT_POLL_SECONDS = 0.2
SNAPSHOT_DIR = Path(__file__).resolve().parents[1] / "log" / "snapshots"


@dataclass(frozen=True)
class ScrapeCounts:
    """Database outcomes for one scrape run."""

    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    failed: int = 0
    skipped: int = 0
    # Parse-quality figures; informational, so they do not affect equality.
    without_skills: int = field(default=0, compare=False)
    without_proposals: int = field(default=0, compare=False)

    @property
    def processed(self) -> int:
        return self.inserted + self.updated + self.unchanged + self.failed

    @property
    def parsed(self) -> int:
        return self.processed - self.failed


@dataclass(frozen=True)
class RepairCounts:
    """Outcomes of filling empty skills/proposals on stored rows from snapshots."""

    repaired: int = 0
    unchanged: int = 0
    missing: int = 0
    failed: int = 0


def _logger(level: str) -> logging.Logger:
    logger = logging.getLogger("upwork_scraper")
    logger.setLevel(getattr(logging, level, logging.INFO))
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
        logger.addHandler(handler)
        log_dir = Path(__file__).resolve().parents[1] / "log"
        log_dir.mkdir(exist_ok=True)
        file_handler = logging.FileHandler(log_dir / "upwork_best_matches_scraper.log")
        file_handler.setFormatter(logging.Formatter("[%(levelname)s] %(asctime)s %(message)s"))
        logger.addHandler(file_handler)
    return logger


def _enable_response_logging(driver) -> None:
    """Start collecting document responses from Chrome's performance log.

    The launch options already request performance logging; enabling the
    network domain makes sure every document response is reported even when a
    navigation is short-circuited by a redirect or a refusal.
    """

    try:
        driver.execute_cdp_cmd("Network.enable", {})
    except WebDriverException:
        pass


def _formatting_status(settings, no_format: bool) -> str:
    if no_format or not settings.formatting_enabled:
        return "description formatting: disabled"
    return f"description formatting: enabled (model={settings.openrouter_model})"


def _arguments(argv: list[str] | None):
    parser = ArgumentParser(description="Scrape Upwork Best Matches once")
    parser.add_argument("--check-config", action="store_true", help="validate settings and browser")
    parser.add_argument("--database", help="SQLite database path")
    parser.add_argument("--browser-path", help="browser executable path")
    parser.add_argument("--proxy-server", help="proxy URL or host:port")
    parser.add_argument(
        "--validate-login",
        action="store_true",
        help="validate live Upwork login without scraping or writing jobs",
    )
    parser.add_argument(
        "--from-snapshot",
        help="load jobs from a saved log/snapshots/*.json file instead of scraping Upwork",
    )
    parser.add_argument(
        "--repair-from-snapshot",
        nargs="+",
        metavar="SNAPSHOT",
        help=(
            "fill empty job_tags and job_proposals of stored jobs from saved "
            "log/snapshots/*.json files; never overwrites a non-empty value or adds jobs. "
            "Pass snapshots oldest first (the first non-empty value found for a job is kept)"
        ),
    )
    parser.add_argument(
        "--no-format",
        action="store_true",
        help="skip the optional OpenRouter description formatting for this run",
    )
    parser.add_argument("--verification-timeout", type=int)
    parser.add_argument("--log-level")
    return parser.parse_args(argv)


_JOB_TILES_JS = """
const tiles = Array.from(document.querySelectorAll('[data-test="job-tile"], .job-tile'));
return {
  tiles: tiles.map(tile => {
    const link = tile.querySelector('a[href*="/jobs/"]');
    const tracker = tile.querySelector('[data-ev-opening_uid]');
    const title = tile.querySelector('[data-test="job-title"]');
    return {
      href: link ? link.getAttribute('href') : null,
      uid: tracker ? tracker.getAttribute('data-ev-opening_uid') : null,
      title: title ? title.textContent.trim() : null,
    };
  }),
  // Fallback for variants whose tiles carry no data-test/class hooks: the job
  // links themselves are the canonical URLs and are always rendered.
  links: Array.from(document.querySelectorAll('a[href*="/jobs/"]'))
    .map(anchor => anchor.getAttribute('href'))
    .filter(href => href && /_~02\\d+/.test(href)),
};
"""


def _job_urls(driver) -> list[str]:
    """Collect canonical job URLs from the feed, in document order."""

    return _urls_from_found(driver.execute_script(_JOB_TILES_JS) or {})


def _urls_from_found(found: dict) -> list[str]:
    urls = [
        url for url in (_tile_job_url(tile) for tile in found.get("tiles", [])) if url is not None
    ]
    if urls:
        return urls

    fallback: list[str] = []
    for href in found.get("links", []):
        url = _absolute_job_url(href)
        if url is not None and url not in fallback:
            fallback.append(url)
    return fallback


def _absolute_job_url(href: str) -> str | None:
    """Normalize a rendered job link to a canonical absolute URL."""

    href = (href or "").strip()
    if not href:
        return None
    parsed = urlsplit(href)
    if parsed.netloc and parsed.hostname not in {"upwork.com", "www.upwork.com"}:
        return None
    # Feed markup has used both root-relative URLs and URLs nested under an
    # /nx/... route. Keep the canonical job path and discard tracking data.
    match = re.search(r"(?:^|/)jobs/(.+)$", parsed.path)
    if not match:
        return None
    return f"https://www.upwork.com/jobs/{match.group(1)}"


def _tile_job_url(tile: dict) -> str | None:
    """Return the canonical job URL for one feed tile, or ``None``."""

    url = _absolute_job_url(tile.get("href") or "")
    if url is not None:
        return url

    uid = tile.get("uid")
    title = tile.get("title")
    if not uid or not title:
        return None
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")
    return f"https://www.upwork.com/jobs/{slug}_~02{uid}"


def _feed_container(driver):
    """Return the scrollable job-feed container, falling back to window scroll."""

    return driver.execute_script(
        """
        const candidates = Array.from(document.querySelectorAll('div, main, section'))
          .filter(n => n.scrollHeight > n.clientHeight + 100 && n.clientHeight > 300);
        if (!candidates.length) return null;
        candidates.sort((a, b) => b.scrollHeight - a.scrollHeight);
        return candidates[0];
        """
    )


def _scroll_feed(driver, container) -> None:
    """Send a real mouse-wheel event; synthesized scrollTop does not trigger
    the feed's lazy loader, but Chromium's wheel input does."""

    if container is None:
        driver.execute_script("window.scrollBy(0, window.innerHeight);")
        return
    rect = driver.execute_script(
        "const r = arguments[0].getBoundingClientRect();"
        "return {x: r.x + r.width / 2, y: Math.max(r.y + r.height / 2, 0)};",
        container,
    )
    driver.execute_cdp_cmd(
        "Input.dispatchMouseEvent",
        {"type": "mouseWheel", "x": rect["x"], "y": rect["y"], "deltaX": 0, "deltaY": 600},
    )


def _scroll_offset(driver, container) -> int:
    """Report the real scroll position so the log reflects actual movement."""

    if container is None:
        return driver.execute_script("return Math.round(window.scrollY);")
    return driver.execute_script("return Math.round(arguments[0].scrollTop);", container)


def _wait_for_feed(driver, logger: logging.Logger) -> None:
    """Wait for the feed to render before sending any input.

    Sending wheel events into the blank shell that loads first is both useless
    (there is nothing to scroll) and a strong automation signal, so wait for
    the first tile instead of scrolling on a timer.
    """

    deadline = time.monotonic() + FEED_READY_TIMEOUT
    while time.monotonic() < deadline:
        ensure_not_blocked(driver)
        if job_tile_count(driver):
            return
        time.sleep(0.5)
    logger.warning("No job tiles rendered after %d seconds; scrolling anyway", FEED_READY_TIMEOUT)


def _load_job_list(driver, logger: logging.Logger) -> None:
    """Scroll through results and wait briefly for lazy-loaded jobs to settle."""

    _wait_for_feed(driver, logger)

    previous_offset = -1
    stalled = 0
    for step in range(1, SCROLL_STEPS + 1):
        # Cloudflare can swap in its block page after an initial success, so
        # check every step instead of scrolling twenty seconds of nothing.
        ensure_not_blocked(driver)
        # The feed renders asynchronously, so the scroll container may not
        # exist yet on the first steps. Rediscover it every step instead of
        # caching a None/decoy and silently no-op'ing the rest of the run.
        container = _feed_container(driver)
        _scroll_feed(driver, container)
        time.sleep(random.uniform(SCROLL_PAUSE_SECONDS, SCROLL_PAUSE_SECONDS * 2))
        offset = _scroll_offset(driver, container)
        logger.info(
            "Loading jobs: scroll %d/%d; %d job links visible; offset %d",
            step,
            SCROLL_STEPS,
            len(_job_urls(driver)),
            offset,
        )
        # A wheel event on an already-scrolled-to-bottom feed is pure synthetic
        # input, so stop once two consecutive steps move nothing.
        stalled = stalled + 1 if offset == previous_offset else 0
        previous_offset = offset
        if stalled >= 2:
            logger.info("Feed reached the bottom after %d scrolls", step)
            break

    container = _feed_container(driver)
    if container is not None:
        driver.execute_script("arguments[0].scrollTop = arguments[0].scrollHeight;", container)
    else:
        driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
    footer_visible = EC.visibility_of_element_located((By.TAG_NAME, "footer"))

    def footer_or_block(current_driver):
        # The block page can replace the feed after the last scroll step.
        ensure_not_blocked(current_driver)
        return footer_visible(current_driver)

    WebDriverWait(driver, 120).until(footer_or_block)
    previous_count = -1
    stable_polls = 0

    def stable_job_count(current_driver) -> bool:
        nonlocal previous_count, stable_polls
        ensure_not_blocked(current_driver)
        current_count = len(_job_urls(current_driver))
        if current_count == previous_count:
            stable_polls += 1
        else:
            previous_count = current_count
            stable_polls = 1
        return stable_polls >= JOB_COUNT_STABLE_POLLS

    WebDriverWait(driver, JOB_COUNT_STABLE_TIMEOUT, poll_frequency=1).until(stable_job_count)
    logger.info("Job list loaded: %d job links visible", previous_count)


def _save_snapshot(driver, logger: logging.Logger, reason: str) -> dict:
    """Capture the loaded feed once and persist it to disk before parsing.

    Everything later parsing needs (tiles, links, text) comes from this single
    capture, so a page that changes or a parser that fails cannot cost a run's
    worth of scrolling. The raw HTML is kept for offline troubleshooting.
    """

    found = driver.execute_script(_JOB_TILES_JS) or {}
    try:
        found["text"] = driver.execute_script(
            "const m = Array.from(document.querySelectorAll('main > div')).pop();"
            "return m ? m.innerText : document.body.innerText;"
        )
        found["url"] = driver.current_url
        html = driver.page_source
    except WebDriverException as exc:
        logger.warning("Could not capture full page for snapshot: %s", exc)
        html = ""
    try:
        directory = SNAPSHOT_DIR
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        (directory / f"best-matches-{stamp}.json").write_text(
            json.dumps({"reason": reason, **found}, indent=2, default=str)
        )
        (directory / f"best-matches-{stamp}.html").write_text(html)
        logger.info("Saved feed snapshot to %s/best-matches-%s.*", directory, stamp)
    except OSError as exc:
        logger.warning("Could not write feed snapshot: %s", exc)
    return found


def _posts_and_urls(snapshot: dict, first_name: str | None) -> tuple[list[str], list[str]]:
    text = snapshot.get("text") or ""
    if first_name:
        text = text.split(first_name)[0]
    return text.split("Posted")[1:], _urls_from_found(snapshot)


def _log_parse_quality(counts: ScrapeCounts, logger: logging.Logger) -> None:
    """Report posts parsed without skills or proposals; warn when most lack them."""

    if not counts.parsed:
        return
    for label, missing in (
        ("skills", counts.without_skills),
        ("proposal bucket", counts.without_proposals),
    ):
        message = "%d of %d parsed posts have no %s"
        if missing * 2 > counts.parsed:
            logger.warning(
                message + "; the feed layout may have changed, so check the parser",
                missing,
                counts.parsed,
                label,
            )
        else:
            logger.info(message, missing, counts.parsed, label)


def _is_empty_tags(value: str | None) -> bool:
    if value is None or not value.strip():
        return True
    try:
        parsed = json.loads(value)
    except ValueError:
        return False
    return isinstance(parsed, list) and not parsed


def _is_empty_proposals(value: str | None) -> bool:
    return value is None or value.strip() in {"", "Proposals:"}


def _repair_from_snapshot(
    job_posts: list[str], job_urls: list[str], cursor, logger: logging.Logger
) -> RepairCounts:
    """Fill empty skills and proposal buckets of stored jobs from snapshot posts.

    Only ``job_tags`` and ``job_proposals`` are touched, only when the stored
    value is empty, and only for jobs that already exist.
    """

    repaired = unchanged = missing = failed = 0
    for index in range(min(len(job_posts), len(job_urls))):
        try:
            details = parse_job_details(job_posts[index].split("\n"), job_url=job_urls[index])
            cursor.execute(
                "SELECT job_tags, job_proposals FROM jobs WHERE job_id = ?", (details["job_id"],)
            )
            existing = cursor.fetchall()
            if not existing:
                missing += 1
                continue
            changed = False
            for stored_tags, stored_proposals in existing:
                new_tags = stored_tags
                if _is_empty_tags(stored_tags) and not _is_empty_tags(details["job_tags"]):
                    new_tags = details["job_tags"]
                new_proposals = stored_proposals
                if _is_empty_proposals(stored_proposals) and details["job_proposals"]:
                    new_proposals = details["job_proposals"]
                if (new_tags, new_proposals) != (stored_tags, stored_proposals):
                    cursor.execute(
                        "UPDATE jobs SET job_tags = ?, job_proposals = ? "
                        "WHERE job_id = ? AND job_tags IS ? AND job_proposals IS ?",
                        (
                            new_tags,
                            new_proposals,
                            details["job_id"],
                            stored_tags,
                            stored_proposals,
                        ),
                    )
                    changed = True
            if changed:
                repaired += 1
            else:
                unchanged += 1
        except Exception as exc:
            failed += 1
            logger.warning("Repair of job %d failed: %s", index + 1, exc)
    return RepairCounts(repaired, unchanged, missing, failed)


def _process_jobs(
    job_posts: list[str],
    job_urls: list[str],
    cursor,
    logger,
    inserted_ids: list[str] | None = None,
) -> ScrapeCounts:
    """Parse and persist posts, retaining progress when one post fails.

    When ``inserted_ids`` is given, the ``job_id`` of every newly inserted row is appended.
    """

    if len(job_posts) != len(job_urls):
        logger.warning(
            "Job result mismatch: %d parsed posts and %d job links; processing %d pairs",
            len(job_posts),
            len(job_urls),
            min(len(job_posts), len(job_urls)),
        )

    inserted = 0
    updated = 0
    unchanged = 0
    failed = 0
    without_skills = 0
    without_proposals = 0
    skipped = max(0, len(job_posts) - len(job_urls))
    processable = min(len(job_posts), len(job_urls))
    for index in range(processable):
        post = job_posts[index]
        try:
            details = parse_job_details(post.split("\n"), job_url=job_urls[index])
            without_skills += _is_empty_tags(details["job_tags"])
            without_proposals += _is_empty_proposals(details["job_proposals"])
            cursor.execute("SELECT job_proposals FROM jobs WHERE job_id = ?", (details["job_id"],))
            existing = cursor.fetchone()
            if existing is not None:
                stored_proposals = existing[0] or ""
                scraped_proposals = details["job_proposals"] or ""
                # An empty scraped bucket means it could not be read, so it must
                # never replace a stored value.
                if stored_proposals == scraped_proposals or not scraped_proposals:
                    unchanged += 1
                else:
                    cursor.execute(
                        "UPDATE jobs SET job_proposals = ?, updated_at = ? WHERE job_id = ?",
                        (details["job_proposals"], datetime.now(), details["job_id"]),
                    )
                    updated += 1
            else:
                cursor.execute(
                    "INSERT INTO jobs (job_id, job_url, job_title, posted_date, "
                    "job_description, job_tags, job_proposals) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        details["job_id"],
                        job_urls[index],
                        details["job_title"],
                        details["posted_date"],
                        details["job_description"],
                        details["job_tags"],
                        details["job_proposals"],
                    ),
                )
                inserted += 1
                if inserted_ids is not None:
                    inserted_ids.append(details["job_id"])
        except Exception as exc:
            failed += 1
            logger.warning("Job %d/%d failed: %s", index + 1, processable, exc)
        if (index + 1) % 5 == 0 or index + 1 == processable:
            logger.info(
                "Processed %d/%d jobs (%d inserted, %d updated, %d unchanged, %d failed)",
                index + 1,
                len(job_posts),
                inserted,
                updated,
                unchanged,
                failed,
            )
    counts = ScrapeCounts(
        inserted, updated, unchanged, failed, skipped, without_skills, without_proposals
    )
    _log_parse_quality(counts, logger)
    return counts


def _close_browser(driver, logger: logging.Logger) -> None:
    if driver is None:
        return
    try:
        driver.quit()
    except Exception:
        logger.warning("Browser was already closed")


@contextmanager
def _interrupt_flag() -> Iterator[list[bool]]:
    """Record Ctrl+C instead of raising, so that a database write is never cut short.

    The yielded list becomes non-empty on SIGINT. A caller's own handler, or an
    ignored signal, is left alone.
    """

    interrupted: list[bool] = []
    if (
        threading.current_thread() is not threading.main_thread()
        or signal.getsignal(signal.SIGINT) is not signal.default_int_handler
    ):
        yield interrupted
        return
    signal.signal(signal.SIGINT, lambda *_: interrupted.append(True))
    try:
        yield interrupted
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler)


def _format_worker(
    pending: queue.SimpleQueue, done: queue.SimpleQueue, stop: threading.Event, settings
) -> None:
    """Make model calls for queued jobs. HTTP only: the database stays on the main thread."""

    while not stop.is_set():
        try:
            job_id, text = pending.get_nowait()
        except queue.Empty:
            return
        result = error = None
        usage: list[dict[str, int]] = []
        try:
            result = format_description(
                text,
                api_key=settings.openrouter_api_key,
                model=settings.openrouter_model,
                on_usage=usage.append,
                cancelled=stop.is_set,
            )
        except BaseException as exc:  # always report back, or the main thread waits forever
            error = type(exc).__name__
        done.put((job_id, result, usage, error))


def _format_new_jobs(job_ids: list[str], conn, cursor, settings, logger) -> None:
    """Store a model-formatted description for jobs inserted in this run.

    Calls run in parallel and each result is committed as it arrives. Best effort:
    a failure leaves the column NULL and never affects the scrape. Ctrl+C stops
    the step without waiting for calls in flight.
    """

    formatted = 0
    tokens: Counter[str] = Counter()
    to_format = job_ids[:MAX_FORMAT_CALLS]
    skipped = len(job_ids) - len(to_format)
    pending: queue.SimpleQueue = queue.SimpleQueue()
    done: queue.SimpleQueue = queue.SimpleQueue()
    stop = threading.Event()
    total = 0
    for job_id in to_format:
        try:
            row = cursor.execute(
                "SELECT job_description FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None or not row[0]:
                continue
            pending.put((job_id, row[0]))
            total += 1
        except Exception as exc:
            logger.warning("Formatting job failed: %s", type(exc).__name__)

    completed = 0
    started = last_line = time.monotonic()
    with _interrupt_flag() as interrupted:
        if total:
            logger.info(
                "Formatting %d job descriptions (up to %d at a time); scraped jobs are already "
                "saved, so it is safe to interrupt with Ctrl+C",
                total,
                MAX_PARALLEL_FORMAT_CALLS,
            )
        # Daemon threads, not concurrent.futures: its workers are joined at interpreter
        # exit, so a call blocked in HTTP would keep an interrupted run alive.
        for _ in range(min(MAX_PARALLEL_FORMAT_CALLS, total)):
            threading.Thread(
                target=_format_worker, args=(pending, done, stop, settings), daemon=True
            ).start()

        while completed < total:
            if interrupted:
                stop.set()
            try:
                # Once stopped, only collect the results that have already arrived.
                job_id, result, usage, error = done.get(
                    block=not stop.is_set(), timeout=FORMAT_POLL_SECONDS
                )
            except queue.Empty:
                if stop.is_set():
                    break
                now = time.monotonic()
                if now - last_line >= FORMAT_HEARTBEAT_SECONDS:
                    logger.info(
                        "Still formatting: %d/%d completed (%.0f s elapsed)",
                        completed,
                        total,
                        now - started,
                    )
                    last_line = now
                continue
            completed += 1
            for counts in usage:
                tokens.update(counts)
            if error is not None:
                logger.warning("Formatting job failed: %s", error)
            if result is not None:
                try:
                    cursor.execute(
                        "UPDATE jobs SET job_description_formatted = ? WHERE job_id = ?",
                        (result, job_id),
                    )
                    conn.commit()
                    formatted += 1
                except Exception as exc:
                    conn.rollback()
                    logger.warning("Formatting job failed: %s", type(exc).__name__)
            last_line = time.monotonic()
            logger.info(
                "Description formatting progress: %d/%d completed (%.0f s elapsed)",
                completed,
                total,
                last_line - started,
            )
    if stop.is_set() and completed < total:
        logger.warning(
            "Formatting interrupted: %d of %d jobs left unformatted; scraped jobs and "
            "completed results are saved",
            total - completed,
            total,
        )

    if skipped:
        logger.info(
            "Description formatting call cap reached: %d new jobs left unformatted", skipped
        )
    detail = ", ".join(
        f"{name} {tokens[f'{name}_tokens']}"
        for name in ("prompt", "completion", "reasoning")
        if f"{name}_tokens" in tokens
    )
    logger.info(
        "Description formatting: %d attempted, %d formatted, %d rejected or failed, "
        "%d skipped by cap, %d tokens%s, %.1f s elapsed",
        completed,
        formatted,
        completed - formatted,
        skipped,
        tokens["total_tokens"],
        f" ({detail})" if detail else "",
        time.monotonic() - started,
    )


def _repair_main(snapshot_paths: list[str], settings, logger: logging.Logger) -> bool:
    """Repair stored rows from saved snapshots without a browser or login."""

    try:
        snapshots = [
            _posts_and_urls(json.loads(Path(path).read_text()), settings.first_name)
            for path in snapshot_paths
        ]
    except (OSError, ValueError):
        logger.exception("Could not read snapshot")
        return False
    if not resolve_database_path(settings.database_path).is_file():
        logger.error("Database %s does not exist; nothing to repair", settings.database_path)
        return False

    conn, cursor = connect_to_db(settings.database_path)
    try:
        total = RepairCounts()
        for path, (job_posts, job_urls) in zip(snapshot_paths, snapshots, strict=True):
            result = _repair_from_snapshot(job_posts, job_urls, cursor, logger)
            logger.info(
                "Repair from %s: %d repaired, %d unchanged, %d not in database, %d failed",
                path,
                result.repaired,
                result.unchanged,
                result.missing,
                result.failed,
            )
            total = RepairCounts(
                total.repaired + result.repaired,
                total.unchanged + result.unchanged,
                total.missing + result.missing,
                total.failed + result.failed,
            )
        conn.commit()
        logger.info(
            "Repair completed: %d rows repaired, %d unchanged, %d not in database, %d failed",
            total.repaired,
            total.unchanged,
            total.missing,
            total.failed,
        )
        return True
    except (OSError, ValueError, sqlite3.Error):
        conn.rollback()
        logger.exception("Snapshot repair failed")
        return False
    finally:
        cursor.close()
        conn.close()


def main(argv: list[str] | None = None) -> bool:
    args = _arguments(argv)
    try:
        settings = load_settings()
        if args.database:
            settings = replace(settings, database_path=Path(args.database))
        if args.browser_path:
            settings = replace(settings, browser_executable_path=args.browser_path)
        if args.proxy_server:
            settings = replace(settings, proxy_server=validate_proxy_server(args.proxy_server))
        if args.verification_timeout is not None:
            if args.verification_timeout <= 0:
                raise ConfigurationError("--verification-timeout must be greater than zero")
            settings = replace(settings, verification_timeout=args.verification_timeout)
        if args.log_level:
            settings = replace(settings, log_level=args.log_level.upper())
        logger = _logger(settings.log_level)
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return False

    if args.check_config:
        try:
            browser = discover_browser(settings.browser_executable_path)
            print(f"Configuration is valid; browser={browser.executable} version={browser.version}")
            print(_formatting_status(settings, args.no_format))
            return True
        except Exception as exc:
            print(f"Configuration error: {exc}", file=sys.stderr)
            return False

    if args.validate_login:
        driver = None
        recorder = ResponseRecorder()
        try:
            driver, browser = launch_driver(settings)
            logger.info("Using %s (%s)", browser.executable, browser.version)
            _enable_response_logging(driver)
            logger.info("Validating Upwork login")
            recorder.step("authentication")
            confirmed = login(driver, settings, lambda message: logger.warning(message))
            recorder.log(driver, logger)
            if not confirmed:
                logger.error(
                    "Upwork login validation failed: authentication is unconfirmed "
                    "(no job tile rendered)"
                )
                return False
            logger.info("Upwork login validation succeeded")
            return True
        except UpworkBlockedError as exc:
            recorder.log(driver, logger)
            logger.error("%s", blocked_message(exc.url, recorder.page_served()))
            return False
        except Exception:
            recorder.log(driver, logger)
            logger.exception("Login validation failed")
            return False
        finally:
            recorder.finish(driver, logger)
            _close_browser(driver, logger)

    if args.repair_from_snapshot:
        return _repair_main(args.repair_from_snapshot, settings, logger)

    if args.from_snapshot:
        conn, cursor = connect_to_db(settings.database_path)
        try:
            create_db(conn, cursor)
            snapshot = json.loads(Path(args.from_snapshot).read_text())
            job_posts, job_urls = _posts_and_urls(snapshot, settings.first_name)
            logger.info(
                "Loaded %d job posts and %d job links from snapshot", len(job_posts), len(job_urls)
            )
            counts = _process_jobs(job_posts, job_urls, cursor, logger)
            conn.commit()
            logger.info(
                "Snapshot import completed: %d inserted, %d updated, %d unchanged, %d failed",
                counts.inserted,
                counts.updated,
                counts.unchanged,
                counts.failed,
            )
            return True
        except (OSError, ValueError):
            logger.exception("Snapshot import failed")
            return False
        finally:
            cursor.close()
            conn.close()

    conn, cursor = connect_to_db(settings.database_path)
    driver = None
    recorder = ResponseRecorder()
    try:
        create_db(conn, cursor)
        driver, browser = launch_driver(settings)
        logger.info("Using %s (%s)", browser.executable, browser.version)
        _enable_response_logging(driver)
        logger.info("Checking Upwork authentication")
        recorder.step("authentication")
        if login(driver, settings, lambda message: logger.warning(message)):
            logger.info("Upwork authentication ready")
        else:
            # Carry on so that changed markup still leaves a snapshot to inspect.
            logger.warning("Upwork authentication is unconfirmed: no job tile rendered; continuing")
        recorder.log(driver, logger)

        recorder.step("scrolling")
        _load_job_list(driver, logger)
        recorder.log(driver, logger)

        recorder.step("snapshot")
        ensure_not_blocked(driver)
        snapshot = _save_snapshot(driver, logger, "after job list load")
        # Everything else works from the snapshot, so the browser is no longer needed.
        recorder.finish(driver, logger)
        _close_browser(driver, logger)
        driver = None
        job_posts, job_urls = _posts_and_urls(snapshot, settings.first_name)
        logger.info("Parsed %d job posts and found %d job links", len(job_posts), len(job_urls))
        if not job_urls:
            # Reporting success here would hide both a block page and a changed
            # feed markup behind "0 jobs processed".
            raise RuntimeError(
                "No job links were found on the Best Matches feed; the page markup may have "
                "changed, or Upwork served an unexpected page"
            )
        new_job_ids: list[str] = []
        counts = _process_jobs(job_posts, job_urls, cursor, logger, new_job_ids)
        # Save the scraped jobs before the slow, optional formatting step.
        conn.commit()
        if settings.formatting_enabled and not args.no_format and new_job_ids:
            _format_new_jobs(new_job_ids, conn, cursor, settings, logger)
        logger.info(
            "Scraping completed: %d job posts processed (%d inserted, %d updated, "
            "%d unchanged, %d failed, %d skipped); database commit succeeded",
            counts.processed,
            counts.inserted,
            counts.updated,
            counts.unchanged,
            counts.failed,
            counts.skipped,
        )
        return True
    except UpworkBlockedError as exc:
        recorder.log(driver, logger)
        logger.error("%s", blocked_message(exc.url, recorder.page_served()))
        return False
    except Exception:
        recorder.log(driver, logger)
        logger.exception("Scraping failed")
        return False
    finally:
        recorder.finish(driver, logger)
        _close_browser(driver, logger)
        cursor.close()
        conn.close()


def cli() -> int:
    """Run the packaged command with conventional process exit statuses."""

    return 0 if main() else 1
