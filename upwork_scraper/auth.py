"""Upwork authentication workflow."""

from __future__ import annotations

import time
from collections.abc import Callable
from urllib.parse import urlsplit

from selenium.common.exceptions import (
    InvalidSessionIdException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

from .config import Settings

LOGIN_URL = "https://www.upwork.com/ab/account-security/login"
BEST_MATCHES_URL = "https://www.upwork.com/nx/find-work/best-matches"
PASSWORD_STEP_TIMEOUT = 30
FEED_READY_TIMEOUT = 45

# Upwork's current login form uses ``#username_username``; older sessions and
# A/B variants still expose ``#login_username``.
USERNAME_FIELD_IDS = ("username_username", "login_username")
PASSWORD_FIELD_IDS = ("login_password",)
USERNAME_SUBMIT_IDS = ("username_password_continue",)
PASSWORD_SUBMIT_IDS = ("login_control_continue",)
SUBMIT_LABELS = {"Continue", "Log in", "Sign in"}
TURNSTILE_RESPONSE_SELECTOR = 'input[name="cf-turnstile-response"]'
CLOUDFLARE_CHALLENGE_JS = """
const interstitial = document.querySelector(
  '.up-challenge-container, #challenge-form, #cf-challenge-running, .cf-browser-verification'
);
if (interstitial) return true;
const title = (document.title || '').toLowerCase();
return title.includes('just a moment') || title === 'challenge - upwork';
"""


BLOCKED_PAGE_JS = """
const title = (document.title || '').toLowerCase();
if (title.includes('attention required') || title.includes('access denied')) return true;
// Cloudflare's block page is a few kilobytes of plain HTML. Bail out on large
// documents first so checking a loaded feed does not pay for a layout pass.
const text = ((document.body && document.body.textContent) || '').toLowerCase();
if (text.length > 50000) return false;
return text.includes('you have been blocked')
  || text.includes('unable to access upwork.com')
  || text.includes('why have i been blocked');
"""
_BLOCK_PAGE = 'its "You have been blocked" page'
_RETRY_ADVICE = (
    "Do not retry immediately: each attempt extends the block. Wait several minutes, then run once."
)
FIRST_LOAD_BLOCKED_MESSAGE = (
    "Cloudflare refused the first load: it would not pass {url} through to Upwork and "
    f"returned {_BLOCK_PAGE}. The request never reached Upwork, so this is bot "
    "scoring rejecting this automated browser session, not a login or page problem. "
    f"{_RETRY_ADVICE} If Upwork loads normally in your own Chrome on this machine, the "
    "network is fine and only the automation session is being penalised."
)
LATER_LOAD_BLOCKED_MESSAGE = (
    "Upwork answered an earlier page request, then a later load was refused: Cloudflare "
    f"returned {_BLOCK_PAGE} at {{url}}. The cause is not known; the response lines in this log "
    f"show what was refused. {_RETRY_ADVICE}"
)
UNKNOWN_LOAD_BLOCKED_MESSAGE = (
    f"Cloudflare returned {_BLOCK_PAGE} at {{url}}. It is not known whether an earlier "
    f"request reached Upwork. {_RETRY_ADVICE}"
)


def blocked_message(url: str, page_served: bool | None) -> str:
    """Describe a refusal according to ``ResponseRecorder.page_served()``."""

    if page_served is None:
        template = UNKNOWN_LOAD_BLOCKED_MESSAGE
    elif page_served:
        template = LATER_LOAD_BLOCKED_MESSAGE
    else:
        template = FIRST_LOAD_BLOCKED_MESSAGE
    return template.format(url=url)


class UpworkBlockedError(RuntimeError):
    """Raised when Cloudflare refuses to serve Upwork to the automated browser."""

    def __init__(self, url: str):
        super().__init__(blocked_message(url, None))
        self.url = url


JOB_TILE_COUNT_JS = """
const tiles = document.querySelectorAll('[data-test="job-tile"], .job-tile').length;
if (tiles) return tiles;
return Array.from(document.querySelectorAll('a[href*="/jobs/"]'))
  .filter(anchor => /_~02\\d+/.test(anchor.getAttribute('href') || '')).length;
"""
# Readiness needs evidence on the page, not merely in the document: a layout box
# and no visibility:hidden. Off-screen elements count. Hidden tiles must not
# mask the link fallback.
RENDERED_TILE_COUNT_JS = """
const rendered = el => el.getClientRects().length > 0
  && getComputedStyle(el).visibility !== 'hidden';
const tiles = Array.from(document.querySelectorAll('[data-test="job-tile"], .job-tile'))
  .filter(rendered).length;
if (tiles) return tiles;
return Array.from(document.querySelectorAll('a[href*="/jobs/"]'))
  .filter(anchor => /_~02\\d+/.test(anchor.getAttribute('href') || '') && rendered(anchor))
  .length;
"""


def job_tile_count(driver) -> int:
    """Count rendered feed entries without parsing their contents."""

    count = driver.execute_script(JOB_TILE_COUNT_JS)
    return count if isinstance(count, int) else 0


def _job_tile_rendered(driver) -> bool:
    try:
        return bool(driver.execute_script(RENDERED_TILE_COUNT_JS))
    except InvalidSessionIdException:
        raise
    except WebDriverException:
        # A navigation can destroy the execution context mid-check.
        return False


def _blocked_page(driver) -> bool:
    """Report whether Upwork served Cloudflare's hard block page.

    Unlike an interstitial challenge, this page cannot clear itself: no widget,
    cookie, or reload will recover it.
    """

    try:
        return bool(driver.execute_script(BLOCKED_PAGE_JS))
    except InvalidSessionIdException:
        raise
    except WebDriverException:
        # A navigation can destroy the execution context mid-check.
        return False


def ensure_not_blocked(driver) -> None:
    """Fail fast with an actionable message instead of scraping a block page."""

    if _blocked_page(driver):
        try:
            url = driver.current_url
        except WebDriverException:
            url = BEST_MATCHES_URL
        raise UpworkBlockedError(url)


def _visible_button(driver, button_ids=()):
    for button_id in button_ids:
        button = _visible_element_by_id(driver, button_id)
        if button is None:
            continue
        try:
            if button.is_enabled():
                return button
        except StaleElementReferenceException:
            continue
    for button in driver.find_elements(By.CSS_SELECTOR, "form button"):
        try:
            if (
                button.is_displayed()
                and button.is_enabled()
                and button.text.strip() in SUBMIT_LABELS
            ):
                return button
        except StaleElementReferenceException:
            continue
    return None


def _visible_element(driver, element_ids):
    for element_id in element_ids:
        element = _visible_element_by_id(driver, element_id)
        if element is not None:
            return element
    return None


def _cloudflare_challenge(driver) -> bool:
    """Report whether Cloudflare is still showing its interstitial page."""

    try:
        return bool(driver.execute_script(CLOUDFLARE_CHALLENGE_JS))
    except InvalidSessionIdException:
        raise
    except WebDriverException:
        # A navigation can destroy the execution context mid-check.
        return False


def _turnstile_token(driver) -> str | None:
    """Return the Turnstile token, or ``None`` when the widget is absent."""

    tokens = driver.find_elements(By.CSS_SELECTOR, TURNSTILE_RESPONSE_SELECTOR)
    if not tokens:
        return None
    try:
        return (tokens[0].get_attribute("value") or "").strip()
    except StaleElementReferenceException:
        # Cloudflare can replace the widget while the check completes.
        return ""


def _submit_ready(driver, button_ids):
    """Return an enabled submit button once Turnstile has issued its token."""

    button = _visible_button(driver, button_ids)
    if button is None or _turnstile_token(driver) == "":
        return None
    return button


def _wait_for_submit(driver, button_ids, timeout: int, logger):
    """Wait for Upwork's invisible Turnstile check before submitting a step.

    The redesigned form keeps its submit button disabled until Cloudflare's
    widget produces ``cf-turnstile-response``. Clicking while the check is
    running leaves the form on the same step and later times out.
    """

    deadline = time.monotonic() + timeout
    challenge_reported = False
    while time.monotonic() < deadline:
        ensure_not_blocked(driver)
        button = _submit_ready(driver, button_ids)
        if button is not None:
            return button
        if _turnstile_token(driver) == "" and not challenge_reported:
            logger("Cloudflare is verifying the browser; waiting for the check to finish")
            challenge_reported = True
        time.sleep(0.5)
    raise TimeoutException(
        "Cloudflare verification did not finish within "
        f"{timeout} seconds; current URL: {driver.current_url}"
    )


def _wait_for_login_field(driver, timeout: int, logger):
    """Wait out Cloudflare and return the first login step.

    Returns ``True`` when the persistent profile is already authenticated and
    the username field element otherwise.
    """

    deadline = time.monotonic() + timeout
    challenge_reported = False
    while time.monotonic() < deadline:
        ensure_not_blocked(driver)
        if _authenticated(driver):
            return True
        if _cloudflare_challenge(driver):
            if not challenge_reported:
                logger("Cloudflare is verifying the browser; waiting for the login page")
                challenge_reported = True
        else:
            field = _visible_element(driver, USERNAME_FIELD_IDS)
            if field is not None:
                return field
        time.sleep(0.5)
    raise TimeoutException(
        "Upwork did not display the login form within "
        f"{timeout} seconds; current URL: {driver.current_url}"
    )


def _dismiss_cookie_consent(driver) -> None:
    """Dismiss the consent overlay on a fresh automation profile."""

    for _ in range(10):
        buttons = driver.find_elements(
            By.XPATH,
            "//button[normalize-space()='Reject All' or normalize-space()='Accept All']",
        )
        consent = next(
            (
                button
                for button in buttons
                if button.is_displayed() and button.text.strip() in {"Reject All", "Accept All"}
            ),
            None,
        )
        if consent is not None:
            # The consent controls can be below the viewport and Selenium's
            # coordinate click can be intercepted by the fixed overlay itself.
            driver.execute_script("arguments[0].click()", consent)
            return
        time.sleep(0.5)


def _retry_on_invalid_state(driver, element_ids, use_element, attempts: int = 4):
    """Run ``use_element(element)`` while Upwork settles the login page.

    A field can be briefly covered by consent or spinner overlays, making it
    visible but not interactable. Refreshing the element and retrying a few
    times recovers from this without failing the whole run.
    """

    last_error: Exception | None = None
    label = "/".join(element_ids)
    for attempt in range(attempts):
        element = _visible_element(driver, element_ids)
        if element is None:
            last_error = RuntimeError(f"{label} is no longer visible")
        else:
            try:
                return use_element(element)
            except UpworkBlockedError:
                raise
            except Exception as exc:
                last_error = exc
        # A block page removes the form, which must not read as a form problem.
        ensure_not_blocked(driver)
        if attempt < attempts - 1:
            time.sleep(1.5)
    raise last_error  # type: ignore[misc]


def _click_submit(driver, field, button_ids, timeout: int, logger) -> None:
    button = _wait_for_submit(driver, button_ids, timeout, logger)
    if button is not None:
        button.click()
    else:
        field.send_keys(Keys.ENTER)


def _on_login_path(driver) -> bool:
    return "/account-security/login" in urlsplit(driver.current_url).path


def _authenticated(driver) -> bool:
    try:
        if _blocked_page(driver):
            # The block page is not a login page, but treating it as an
            # authenticated session makes the scraper silently scrape it.
            return False
        parsed_url = urlsplit(driver.current_url)
        hostname = parsed_url.hostname or ""
        if hostname != "upwork.com" and not hostname.endswith(".upwork.com"):
            return False
        if "/account-security/login" in parsed_url.path:
            return False
        return not any(e.is_displayed() for e in driver.find_elements(By.ID, "login_password"))
    except StaleElementReferenceException:
        return False
    except InvalidSessionIdException as exc:
        raise RuntimeError("Chrome closed the browser session during authentication") from exc


def _at_best_matches(driver) -> bool:
    # Upwork redirects the public path to its session-scoped counterpart
    # (/nx/s/...), so both forms mean "already on Best Matches".
    path = urlsplit(driver.current_url).path.rstrip("/")
    return path in ("/nx/find-work/best-matches", "/nx/s/find-work/best-matches")


def _go_to_best_matches(driver) -> None:
    # A 403 block page is served at the requested URL, so the address alone
    # cannot tell a loaded feed from a refusal.
    ensure_not_blocked(driver)
    # A redirect to the login path is left to the login flow: requesting the
    # feed from there would send one more request, possibly after a refusal.
    if _at_best_matches(driver) or _on_login_path(driver):
        return
    driver.get(BEST_MATCHES_URL)
    ensure_not_blocked(driver)


def _open_best_matches(driver, settings: Settings):
    """Open Best Matches and wait for evidence of what it actually shows.

    The address alone proves nothing, because the page can still leave for the
    login path. Returns ``True`` once a job tile renders, the username field if
    a login form appears instead, and ``False`` if the feed address shows
    neither in time. On the login path the wait lasts as long as the login
    flow's own, since it may need manual verification.
    """

    _go_to_best_matches(driver)
    deadline = time.monotonic() + FEED_READY_TIMEOUT
    redirected = False
    while True:
        ensure_not_blocked(driver)
        field = _visible_element(driver, USERNAME_FIELD_IDS)
        if field is not None:
            return field
        on_login_path = _on_login_path(driver)
        if on_login_path and not redirected:
            redirected = True
            deadline = time.monotonic() + settings.verification_timeout
        if not on_login_path and _at_best_matches(driver) and _job_tile_rendered(driver):
            return True
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if on_login_path:
        raise TimeoutException(
            "Upwork did not display the login form within "
            f"{settings.verification_timeout} seconds; current URL: {driver.current_url}"
        )
    return False


def _visible_element_by_id(driver, element_id: str):
    try:
        return next((e for e in driver.find_elements(By.ID, element_id) if e.is_displayed()), None)
    except InvalidSessionIdException:
        raise
    except WebDriverException:
        # The document can be replaced while Cloudflare reloads the page.
        return None


def _body_text(driver) -> str:
    try:
        return driver.find_element(By.TAG_NAME, "body").text
    except Exception:
        return ""


def _login_warning(text: str) -> str | None:
    markers = (
        "technical difficulties",
        "incorrect",
        "abnormal behavior",
        "unusual activity",
        "suspicious activity",
    )
    return next((marker for marker in markers if marker in text), None)


def login(driver, settings: Settings, logger: Callable[[str], None]) -> bool:
    """Authenticate and open Best Matches.

    Returns ``True`` once a job tile confirms the session and ``False`` when the
    feed address showed no evidence either way.
    """

    if _authenticated(driver):
        login_step = _open_best_matches(driver, settings)
    else:
        # Open the target page directly. A persistent profile is normally still
        # signed in, and routing through the login page makes the browser follow
        # a redirect and then start a second top-level navigation within a
        # second, which Cloudflare scores as automation. An expired session
        # simply redirects here to the login form, where the flow below continues.
        ensure_not_blocked(driver)
        driver.get(BEST_MATCHES_URL)
        ensure_not_blocked(driver)
        try:
            login_step = _wait_for_login_field(driver, settings.verification_timeout, logger)
        except TimeoutException:
            ensure_not_blocked(driver)
            if _at_best_matches(driver) or _on_login_path(driver):
                raise
            # Neither the feed nor the login page came back; retry on the latter.
            driver.get(LOGIN_URL)
            login_step = _wait_for_login_field(driver, settings.verification_timeout, logger)
        if login_step is True:
            login_step = _open_best_matches(driver, settings)

    if isinstance(login_step, bool):
        return login_step

    _dismiss_cookie_consent(driver)

    _retry_on_invalid_state(
        driver,
        USERNAME_FIELD_IDS,
        lambda field: (field.clear(), field.send_keys(settings.username)),
    )
    _retry_on_invalid_state(
        driver,
        USERNAME_FIELD_IDS,
        lambda field: _click_submit(
            driver, field, USERNAME_SUBMIT_IDS, settings.verification_timeout, logger
        ),
    )

    password = None
    if settings.password is not None:

        def password_step_or_block(current_driver):
            ensure_not_blocked(current_driver)
            return _authenticated(current_driver) or _visible_element(
                current_driver, PASSWORD_FIELD_IDS
            )

        try:
            password_step = WebDriverWait(driver, PASSWORD_STEP_TIMEOUT).until(
                password_step_or_block
            )
            if password_step is not True:
                password = password_step
        except TimeoutException:
            logger(
                "Upwork did not display a password field; complete Google, Apple, "
                "or another login step in the visible browser"
            )
    else:
        logger(
            "No UPWORK_PASSWORD is configured; complete Google, Apple, password, "
            "or two-step verification in the visible browser"
        )

    if password is not None:
        _retry_on_invalid_state(
            driver,
            PASSWORD_FIELD_IDS,
            lambda field: (field.clear(), field.send_keys(settings.password)),
        )
        _retry_on_invalid_state(
            driver,
            PASSWORD_FIELD_IDS,
            lambda field: _click_submit(
                driver, field, PASSWORD_SUBMIT_IDS, settings.verification_timeout, logger
            ),
        )

    deadline = time.monotonic() + settings.verification_timeout
    reported_warning: str | None = None
    challenge_reported = False
    while time.monotonic() < deadline:
        ensure_not_blocked(driver)
        if _authenticated(driver):
            result = _open_best_matches(driver, settings)
            if isinstance(result, bool):
                return result
            # The feed turned back into a login form; keep waiting on it.
        if not challenge_reported and _cloudflare_challenge(driver):
            logger("Cloudflare is verifying the browser; waiting for it to finish")
            challenge_reported = True
        text = _body_text(driver).lower()
        warning = _login_warning(text)
        if warning is not None and warning != reported_warning:
            logger(
                "Upwork displayed a login/security warning "
                f"({warning}); waiting for manual resolution"
            )
            reported_warning = warning
        time.sleep(1)
    ensure_not_blocked(driver)
    raise TimeoutException(
        f"Authentication did not complete within {settings.verification_timeout} seconds; "
        f"current URL: {driver.current_url}"
    )
