import pytest
from selenium.common.exceptions import TimeoutException, WebDriverException

from upwork_scraper import auth
from upwork_scraper.auth import (
    BEST_MATCHES_URL,
    LOGIN_URL,
    USERNAME_FIELD_IDS,
    USERNAME_SUBMIT_IDS,
    _authenticated,
    _login_warning,
    _visible_button,
    _visible_element,
    _wait_for_login_field,
    _wait_for_submit,
)
from upwork_scraper.config import Settings


class FakeElement:
    def __init__(self, text="", displayed=True, enabled=True, value=""):
        self.text = text
        self._displayed = displayed
        self._enabled = enabled
        self.value = value

    def is_displayed(self):
        return self._displayed

    def is_enabled(self):
        return self._enabled

    def get_attribute(self, name):
        return self.value if name == "value" else None


class FakeDriver:
    def __init__(self, url, buttons=None, fields=None, redirect_url=None):
        self.current_url = url
        self.buttons = buttons or []
        self.fields = fields or {}
        self.redirect_url = redirect_url
        self.visited_urls = []
        self.challenge = False
        self.tokens = []
        self.body_text = ""
        self.blocked = False
        self.tiles = 1
        self.hidden_tiles = 0

    def get(self, url):
        self.visited_urls.append(url)
        if url == LOGIN_URL and self.redirect_url is not None:
            self.current_url = self.redirect_url
        else:
            self.current_url = url

    def find_elements(self, by, selector):
        if by == "id":
            element = self.fields.get(selector)
            return [element] if element is not None else []
        if selector == "form button":
            return self.buttons
        if selector == auth.TURNSTILE_RESPONSE_SELECTOR:
            return self.tokens
        return []

    def find_element(self, by, selector):
        if selector == "body":
            return FakeElement(text=self.body_text)
        raise AssertionError(f"unexpected find_element({by!r}, {selector!r})")

    def execute_script(self, script, *_args):
        if script == auth.CLOUDFLARE_CHALLENGE_JS:
            if isinstance(self.challenge, list):
                return self.challenge.pop(0)
            return self.challenge
        if script == auth.BLOCKED_PAGE_JS:
            return self.blocked
        if script == auth.JOB_TILE_COUNT_JS:
            return self.tiles + self.hidden_tiles
        if script == auth.RENDERED_TILE_COUNT_JS:
            return self.tiles
        return None


def test_visible_button_ignores_hidden_and_disabled_controls():
    driver = FakeDriver(
        LOGIN_URL,
        buttons=[
            FakeElement("Continue", displayed=False),
            FakeElement("Continue", enabled=False),
            FakeElement("Continue"),
        ],
    )

    assert _visible_button(driver) is driver.buttons[2]


def test_visible_button_prefers_current_upwork_submit_id():
    button = FakeElement("Continue")
    driver = FakeDriver(
        LOGIN_URL,
        buttons=[FakeElement("Continue with Google")],
        fields={"username_password_continue": button},
    )

    assert _visible_button(driver, USERNAME_SUBMIT_IDS) is button


def test_visible_element_accepts_redesigned_username_field():
    username = FakeElement()
    driver = FakeDriver(LOGIN_URL, fields={"username_username": username})

    assert _visible_element(driver, USERNAME_FIELD_IDS) is username


def test_wait_for_login_field_returns_username_after_cloudflare(monkeypatch):
    monkeypatch.setattr(auth.time, "sleep", lambda _seconds: None)
    username = FakeElement()
    driver = FakeDriver(
        LOGIN_URL,
        fields={"username_username": username},
        redirect_url=None,
    )
    driver.challenge = [True, False]

    assert _wait_for_login_field(driver, timeout=10, logger=lambda _message: None) is username


def test_wait_for_submit_waits_for_turnstile_token(monkeypatch):
    monkeypatch.setattr(auth.time, "sleep", lambda _seconds: None)
    button = FakeElement("Continue")
    driver = FakeDriver(LOGIN_URL, buttons=[button])
    driver.tokens = [FakeElement(value="")]

    def issue_token(_seconds):
        driver.tokens[0].value = "token"

    monkeypatch.setattr(auth.time, "sleep", issue_token)

    assert _wait_for_submit(driver, USERNAME_SUBMIT_IDS, 10, lambda _message: None) is button


def test_wait_for_submit_raises_without_turnstile_token():
    driver = FakeDriver(LOGIN_URL, buttons=[FakeElement("Continue")])
    driver.tokens = [FakeElement(value="")]

    try:
        _wait_for_submit(driver, USERNAME_SUBMIT_IDS, 0, lambda _message: None)
    except Exception as exc:
        assert "Cloudflare" in str(exc)
    else:
        raise AssertionError("expected a timeout while Turnstile is unresolved")


def test_authenticated_requires_leaving_login_page():
    login_driver = FakeDriver(
        LOGIN_URL,
        fields={"login_password": FakeElement(displayed=False)},
    )
    authenticated_driver = FakeDriver(
        BEST_MATCHES_URL,
        fields={},
    )

    assert not _authenticated(login_driver)
    assert _authenticated(authenticated_driver)


def test_authenticated_rejects_external_provider_page():
    provider_driver = FakeDriver("https://accounts.google.com/signin")

    assert not _authenticated(provider_driver)


def test_login_reuses_authenticated_profile_on_best_matches(monkeypatch):
    driver = FakeDriver(BEST_MATCHES_URL)
    settings = Settings(username="user@example.com", password="secret", first_name="FirstName")

    auth.login(driver, settings, lambda _message: None)

    assert driver.visited_urls == []


def test_login_navigates_authenticated_profile_to_best_matches(monkeypatch):
    driver = FakeDriver("https://www.upwork.com/nx/find-work/home")
    settings = Settings(username="user@example.com", password="secret", first_name="FirstName")

    auth.login(driver, settings, lambda _message: None)

    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_login_opens_best_matches_directly_for_a_signed_in_profile(monkeypatch):
    """A persistent session must not route through the login page first."""

    driver = FakeDriver("about:blank", redirect_url=BEST_MATCHES_URL)
    settings = Settings(username="user@example.com", password="secret", first_name="FirstName")

    def unexpected_cookie_scan(_driver):
        raise AssertionError("authenticated redirects must skip cookie scanning")

    monkeypatch.setattr(auth, "_dismiss_cookie_consent", unexpected_cookie_scan)

    auth.login(driver, settings, lambda _message: None)

    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_login_falls_back_to_the_login_page_when_the_feed_is_unavailable(monkeypatch):
    monkeypatch.setattr(auth.time, "sleep", lambda _seconds: None)

    class UnreachableFeedDriver(FakeDriver):
        def get(self, url):
            self.visited_urls.append(url)

    driver = UnreachableFeedDriver("about:blank")
    settings = Settings(
        username="user@example.com",
        password="secret",
        first_name="FirstName",
        verification_timeout=0,
    )

    try:
        auth.login(driver, settings, lambda _message: None)
    except TimeoutException:
        pass
    else:
        raise AssertionError("expected a timeout without a feed or login form")

    assert driver.visited_urls == [BEST_MATCHES_URL, LOGIN_URL]


def test_login_warning_detects_security_interstitials():
    assert _login_warning("We detected abnormal behavior") == "abnormal behavior"
    assert _login_warning("The account has unusual activity") == "unusual activity"
    assert _login_warning("Normal login page") is None


def test_at_best_matches_accepts_the_session_scoped_redirect_url():
    assert auth._at_best_matches(FakeDriver("https://www.upwork.com/nx/find-work/best-matches"))
    assert auth._at_best_matches(FakeDriver("https://www.upwork.com/nx/s/find-work/best-matches"))
    assert not auth._at_best_matches(FakeDriver("https://www.upwork.com/nx/find-work/home"))


def test_blocked_page_is_not_treated_as_authenticated():
    driver = FakeDriver(BEST_MATCHES_URL)
    driver.blocked = True

    assert auth._blocked_page(driver) is True
    assert _authenticated(driver) is False


def test_login_fails_fast_when_cloudflare_blocks_the_login_page():
    driver = FakeDriver(LOGIN_URL)
    driver.blocked = True
    settings = Settings(username="user@example.com", password="secret", first_name="FirstName")

    try:
        auth.login(driver, settings, lambda _message: None)
    except auth.UpworkBlockedError as exc:
        assert exc.url == LOGIN_URL
        assert driver.visited_urls == []
    else:
        raise AssertionError("expected UpworkBlockedError while Cloudflare blocks the network")


def test_go_to_best_matches_fails_fast_when_cloudflare_blocks():
    class BlockingDriver(FakeDriver):
        def get(self, url):
            super().get(url)
            self.blocked = True

    driver = BlockingDriver("https://www.upwork.com/nx/find-work/home")

    try:
        auth._go_to_best_matches(driver)
    except auth.UpworkBlockedError:
        pass
    else:
        raise AssertionError("expected UpworkBlockedError from the block page")


LOGIN_REDIRECT_URL = f"{LOGIN_URL}?redir=%2Fnx%2Ffind-work%2Fbest-matches"


def test_no_navigation_after_the_login_redirect_is_refused(monkeypatch):
    """The feed address redirects to a refused login load before any tile renders."""

    class RedirectingDriver(FakeDriver):
        redirected = False

        def find_elements(self, by, selector):
            elements = super().find_elements(by, selector)
            if selector == "login_password" and not self.redirected:
                # The page leaves just after the address-based session check.
                self.redirected = True
                self.current_url = LOGIN_REDIRECT_URL
            return elements

    driver = RedirectingDriver("about:blank")
    settings = Settings(username="user@example.com", password="secret", first_name="FirstName")

    def block_page_arrives(_seconds):
        driver.blocked = driver.redirected

    monkeypatch.setattr(auth.time, "sleep", block_page_arrives)
    refused = False

    try:
        auth.login(driver, settings, lambda _message: None)
    except auth.UpworkBlockedError:
        refused = True

    assert driver.visited_urls == [BEST_MATCHES_URL]
    assert refused


class PollingDriver(FakeDriver):
    """Apply one scripted page change on each wait between polls."""

    def __init__(self, monkeypatch, *changes, url="about:blank"):
        super().__init__(url)
        self.tiles = 0
        self.changes = list(changes)
        monkeypatch.setattr(auth.time, "sleep", self.advance)

    def advance(self, _seconds):
        if self.changes:
            for name, value in self.changes.pop(0).items():
                setattr(self, name, value)


def _settings(**kwargs):
    return Settings(username="user@example.com", password=None, first_name="FirstName", **kwargs)


def test_login_is_confirmed_once_a_job_tile_renders(monkeypatch):
    driver = PollingDriver(monkeypatch, {}, {"tiles": 3})

    assert auth.login(driver, _settings(), lambda _message: None) is True
    assert driver.changes == []
    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_feed_address_without_evidence_is_unconfirmed(monkeypatch):
    monkeypatch.setattr(auth, "FEED_READY_TIMEOUT", 0)
    driver = PollingDriver(monkeypatch)

    assert auth.login(driver, _settings(), lambda _message: None) is False
    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_tiles_that_are_not_rendered_do_not_confirm_the_session(monkeypatch):
    monkeypatch.setattr(auth, "FEED_READY_TIMEOUT", 0)
    driver = PollingDriver(monkeypatch)
    driver.hidden_tiles = 2

    assert auth.login(driver, _settings(), lambda _message: None) is False


def test_redirect_to_a_login_form_runs_the_login_flow(monkeypatch):
    class Button(FakeElement):
        def click(self):
            driver.current_url, driver.fields, driver.tiles = BEST_MATCHES_URL, {}, 1

    class UsernameField(FakeElement):
        typed = ""

        def clear(self):
            pass

        def send_keys(self, keys):
            self.typed += keys

    username = UsernameField()
    driver = PollingDriver(
        monkeypatch,
        {"current_url": LOGIN_REDIRECT_URL},
        {},
        {"fields": {"username_username": username, "username_password_continue": Button()}},
    )

    assert auth.login(driver, _settings(), lambda _message: None) is True
    assert username.typed == "user@example.com"
    assert driver.visited_urls == [BEST_MATCHES_URL]


def _fake_clock(monkeypatch, driver, changes=None):
    """Advance time only on sleeps, applying each change once its second is reached."""

    now = [0.0]
    pending = sorted((changes or {}).items())

    def sleep(seconds):
        now[0] += seconds
        while pending and pending[0][0] <= now[0]:
            for name, value in pending.pop(0)[1].items():
                setattr(driver, name, value)

    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(auth.time, "sleep", sleep)
    return now


def _redirected_driver(monkeypatch, changes=None):
    """The feed address turns into the login path one second after loading."""

    driver = FakeDriver("about:blank")
    driver.tiles = 0
    changes = {1: {"current_url": LOGIN_REDIRECT_URL}, **(changes or {})}
    return driver, _fake_clock(monkeypatch, driver, changes)


def test_login_form_may_take_the_verification_timeout_after_a_redirect(monkeypatch):
    class Button(FakeElement):
        def click(self):
            driver.current_url, driver.fields, driver.tiles = BEST_MATCHES_URL, {}, 1

    class UsernameField(FakeElement):
        def clear(self):
            pass

        def send_keys(self, _keys):
            pass

    form = {"username_username": UsernameField(), "username_password_continue": Button()}
    driver, now = _redirected_driver(monkeypatch, {90: {"fields": form}})

    assert auth.login(driver, _settings(verification_timeout=100), lambda _message: None) is True
    assert now[0] >= 90
    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_block_page_long_after_a_redirect_is_a_refusal(monkeypatch):
    driver, _now = _redirected_driver(monkeypatch, {90: {"blocked": True}})

    with pytest.raises(auth.UpworkBlockedError):
        auth.login(driver, _settings(verification_timeout=100), lambda _message: None)

    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_redirect_without_form_or_block_times_out_without_navigating(monkeypatch):
    driver, now = _redirected_driver(monkeypatch)

    with pytest.raises(TimeoutException, match="login form within 100 seconds"):
        auth.login(driver, _settings(verification_timeout=100), lambda _message: None)

    # Counted from the moment the login path was seen.
    assert 101 <= now[0] <= 102
    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_no_login_page_fallback_from_the_login_path(monkeypatch):
    class RedirectingDriver(FakeDriver):
        def get(self, url):
            self.visited_urls.append(url)
            self.current_url = LOGIN_REDIRECT_URL

    driver = RedirectingDriver("about:blank")

    with pytest.raises(TimeoutException):
        auth.login(driver, _settings(verification_timeout=0), lambda _message: None)

    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_tile_check_survives_a_replaced_document(monkeypatch):
    class ReplacedDocumentDriver(PollingDriver):
        failures = 1

        def execute_script(self, script, *args):
            if script == auth.RENDERED_TILE_COUNT_JS and self.failures:
                self.failures -= 1
                raise WebDriverException("execution context destroyed")
            return super().execute_script(script, *args)

    driver = ReplacedDocumentDriver(monkeypatch, {"tiles": 1})
    driver.tiles = 1

    assert auth.login(driver, _settings(), lambda _message: None) is True


class CredentialDriver(FakeDriver):
    """A login form whose steps lead to a password step and then a wait."""

    def __init__(self, block_on):
        super().__init__("about:blank", redirect_url=None)
        self.tiles = 0
        self.block_on = block_on
        driver = self

        class Field(FakeElement):
            def clear(self):
                driver.reach(f"fill {self.text}")

            def send_keys(self, _keys):
                pass

        class Button(FakeElement):
            def click(self):
                if self.value == "username":
                    driver.fields = {
                        "login_password": Field("password"),
                        "login_control_continue": Button("Continue", value="password"),
                    }
                driver.reach(f"submit {self.value}")

        self.form = {
            "username_username": Field("username"),
            "username_password_continue": Button("Continue", value="username"),
        }

    def get(self, url):
        self.visited_urls.append(url)
        self.current_url, self.fields = LOGIN_REDIRECT_URL, self.form

    def reach(self, step):
        if step == self.block_on:
            self.show_block_page()

    def show_block_page(self):
        # The block page carries none of the form.
        self.blocked, self.fields, self.tokens = True, {}, []


def _expect_refusal(monkeypatch, driver, password="secret"):
    now = _fake_clock(monkeypatch, driver)
    settings = Settings(
        username="user@example.com",
        password=password,
        first_name="FirstName",
        verification_timeout=100,
    )
    with pytest.raises(auth.UpworkBlockedError):
        auth.login(driver, settings, lambda _message: None)
    assert driver.visited_urls == [BEST_MATCHES_URL]
    return now


@pytest.mark.parametrize(
    "step", ["fill username", "submit username", "fill password", "submit password"]
)
def test_block_page_during_a_credential_step_is_a_refusal(monkeypatch, step):
    driver = CredentialDriver(block_on=step)

    now = _expect_refusal(monkeypatch, driver)

    # Noticed at once, not after a step's timeout (consent dismissal takes 5 s).
    assert now[0] < 10


@pytest.mark.parametrize("button_id", ["username_password_continue", "login_control_continue"])
def test_block_page_while_a_submit_button_is_awaited_is_a_refusal(monkeypatch, button_id):
    """Turnstile has not issued its token when the block page replaces the form."""

    class VerifyingDriver(CredentialDriver):
        pending_block = False

        def find_elements(self, by, selector):
            if selector == button_id and selector in self.fields:
                self.tokens = [FakeElement(value="")]
                self.pending_block = True
            return super().find_elements(by, selector)

    driver = VerifyingDriver(block_on=None)
    clock = _fake_clock(monkeypatch, driver)
    tick = auth.time.sleep

    def block_on_next_wait(seconds):
        tick(seconds)
        if driver.pending_block:
            driver.show_block_page()

    settings = Settings(
        username="user@example.com",
        password="secret",
        first_name="FirstName",
        verification_timeout=100,
    )
    monkeypatch.setattr(auth.time, "sleep", block_on_next_wait)

    with pytest.raises(auth.UpworkBlockedError):
        auth.login(driver, settings, lambda _message: None)

    assert clock[0] < 10
    assert driver.visited_urls == [BEST_MATCHES_URL]


def test_block_page_as_the_final_wait_expires_is_a_refusal(monkeypatch):
    driver = CredentialDriver(block_on=None)
    now = _fake_clock(monkeypatch, driver)
    tick = auth.time.sleep

    def block_at_the_deadline(seconds):
        tick(seconds)
        # 5 s of consent dismissal, then the whole verification timeout.
        if now[0] >= 105:
            driver.show_block_page()

    monkeypatch.setattr(auth.time, "sleep", block_at_the_deadline)
    settings = Settings(
        username="user@example.com",
        password=None,
        first_name="FirstName",
        verification_timeout=100,
    )

    with pytest.raises(auth.UpworkBlockedError):
        auth.login(driver, settings, lambda _message: None)

    assert driver.visited_urls == [BEST_MATCHES_URL]
