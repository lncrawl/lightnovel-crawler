"""What is saved when the browser extension hands over the login of a site."""

from types import SimpleNamespace

from helpers import add_user
import pytest

from lncrawl.context import ctx
from lncrawl.exceptions import ServerError
from lncrawl.server.models import LoginData
from lncrawl.services.crawling.login import BrowserLoginPage, LoginForm

HOST = "example.com"
URL = f"https://{HOST}/"
PAGE = BrowserLoginPage(
    url=f"{URL}login",
    username="Read",
    cookie="session",
)
MODES = LoginForm(usernames={"Read": "Read only", "Spend": "Unlock with keys"})


@pytest.fixture
def site(monkeypatch):
    """A site that is signed in to on *page*, or only by hand without one."""

    def make(page: BrowserLoginPage | None = PAGE, can_login: bool = True) -> None:
        crawler = SimpleNamespace(
            browser_login=lambda: page,
            login_form=lambda: MODES,
            can_check_login=lambda: False,
        )
        source = SimpleNamespace(
            url=URL,
            language="en",
            can_login=can_login,
            is_disabled=False,
        )
        monkeypatch.setattr(ctx.sources, "get_crawler", lambda host: crawler)
        monkeypatch.setattr(ctx.sources, "get_source", lambda host: source)

    return make


def signed_in(user_id: str, password: str, username: str = ""):
    return ctx.site_logins.signed_in(
        user_id,
        HOST,
        LoginData(username=username, password=password),
    )


def test_the_extension_is_told_where_the_login_is(site):
    site()
    found = signed_in(add_user().id, "secret").sign_in
    assert found is not None
    assert (found.url, found.cookie, found.storage_key) == (PAGE.url, "session", "")


def test_a_login_gets_the_usual_username_of_the_site(site):
    site()
    user = add_user()
    signed_in(user.id, "secret")
    login = ctx.site_logins.in_use(user.id, URL)
    assert login is not None
    assert (login.username, login.password) == ("Read", "secret")


def test_signing_in_again_renews_every_login_of_the_account(site):
    site()
    user = add_user()
    signed_in(user.id, "old")
    signed_in(user.id, "old", "spend")
    shown = signed_in(user.id, "new")
    assert {login.username for login in shown.logins} == {"Read", "Spend"}
    for name in ("Read", "Spend"):
        ctx.site_logins.use(user.id, HOST, name)
        login = ctx.site_logins.in_use(user.id, URL)
        assert login is not None and login.password == "new"


def test_signing_in_again_does_not_change_which_login_is_in_use(site):
    site()
    user = add_user()
    signed_in(user.id, "old", "Spend")
    signed_in(user.id, "new")
    login = ctx.site_logins.in_use(user.id, URL)
    assert login is not None
    assert (login.username, login.password) == ("Spend", "new")


@pytest.mark.parametrize(
    "made, password, username",
    [
        ({"page": None}, "secret", ""),
        ({"can_login": False}, "secret", ""),
        ({}, "", ""),
        ({}, "secret", "Admin"),
    ],
    ids=["by hand only", "no login", "nothing read", "unknown username"],
)
def test_what_is_not_a_login_of_the_site_is_refused(site, made, password, username):
    site(**made)
    user = add_user()
    with pytest.raises(ServerError):
        signed_in(user.id, password, username)
    assert ctx.site_logins.in_use(user.id, URL) is None
