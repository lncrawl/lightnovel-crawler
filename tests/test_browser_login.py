"""What is saved as the login after somebody signed in to a site in a browser window."""

from types import SimpleNamespace

from helpers import add_user
import pytest
from scraper import SignedIn

from lncrawl.config import BrowserConfig
from lncrawl.context import ctx
from lncrawl.services.crawling import browser_login
from lncrawl.services.crawling.login import BrowserLoginPage

HOST = "example.com"
URL = f"https://{HOST}/"

COOKIE = {"cookie": "session"}
JSON_FIELD = {"storage": "oidc.user:", "field": "access_token"}
PLAIN = {"storage_key": "jwt_token"}


@pytest.fixture
def sign_in(monkeypatch):
    """Sign in on a page of which *declared* says what the login is, and *left* what it kept."""

    def run(declared: dict[str, str], cookies: dict[str, str], left: dict[str, str]):
        page = BrowserLoginPage(url=URL, username="token", **declared)
        crawler = SimpleNamespace(browser_login=lambda: page)

        def window(url: str, *, local_storage: bool = False, **kwargs) -> SignedIn:
            return SignedIn(cookies, left if local_storage else {})

        monkeypatch.setattr(BrowserConfig, "can_use_browser", True)
        monkeypatch.setattr(ctx.sources, "get_crawler", lambda host: crawler)
        monkeypatch.setattr(ctx.site_logins, "_can_login", lambda host: False)
        monkeypatch.setattr(browser_login, "sign_in", window)
        user = add_user()
        ctx.browser_login.start(user.id, HOST)
        ctx.browser_login._attempt.thread.join(10)
        return ctx.browser_login.current(), ctx.site_logins.in_use(user.id, URL)

    return run


@pytest.mark.parametrize(
    "declared, cookies, left",
    [
        (COOKIE, {"session": "secret"}, {}),
        (JSON_FIELD, {}, {"oidc.user:site": '{"access_token": "secret"}'}),
        (PLAIN, {}, {"jwt_token": "secret"}),
    ],
    ids=["cookie", "json", "plain"],
)
def test_the_login_is_saved_from_where_the_site_keeps_it(sign_in, declared, cookies, left):
    result, login = sign_in(declared, cookies, left)
    assert result.status == "saved", result.error
    assert (login.username, login.password) == ("token", "secret")


@pytest.mark.parametrize("declared", [COOKIE, JSON_FIELD, PLAIN], ids=["cookie", "json", "plain"])
def test_nothing_is_saved_when_nobody_signed_in(sign_in, declared):
    result, login = sign_in(declared, {"visitor": "1"}, {"jwt_token_theme": "dark"})
    assert result.status == "failed"
    assert login is None
