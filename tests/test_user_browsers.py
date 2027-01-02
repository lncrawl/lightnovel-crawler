"""Pages that a user's own browser fetches when a site refuses this server."""

import asyncio
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests
from scraper import TierUnavailable
from scraper.pacing import Pacer
from scraper.transport import Transport

from lncrawl.config import BrowserConfig
from lncrawl.context import ctx
from lncrawl.server.models import BrowserNews, BrowserPage
from lncrawl.services.network import user_browsers
from lncrawl.services.network.user_browsers import UserBrowserService

SITE = "https://example.com"
URL = f"{SITE}/novel/1"
PAGE = BrowserPage(
    status=200,
    url=URL,
    headers={"content-type": "text/html; charset=utf-8", "content-encoding": "br"},
    body=b64encode("<h1>Ünlocked</h1>".encode()).decode(),
)


@pytest.fixture
def browsers(monkeypatch) -> UserBrowserService:
    service = UserBrowserService()
    monkeypatch.setitem(ctx.__dict__, "user_browsers", service)
    monkeypatch.setattr(BrowserConfig, "user_browsers", True)
    monkeypatch.setattr(user_browsers, "WAIT", 0.5)
    monkeypatch.setattr(user_browsers, "_CHECK_EVERY", 0.01)
    return service


async def _stays() -> bool:
    return False


async def _left() -> bool:
    return True


def ask(service: UserBrowserService, user: str, *sites: str, is_gone=_stays) -> BrowserNews:
    return asyncio.run(
        service.next_errand(
            user,
            list(sites),
            is_gone,
        )
    )


def serve(service: UserBrowserService, user: str, page: BrowserPage = PAGE) -> str:
    """Be the browser of *user* for one page. Returns the address it was asked for."""
    for _ in range(20):
        news = ask(service, user, SITE)
        if news.errand:
            service.deliver(user, news.errand.id, page)
            return news.errand.url
    raise AssertionError("nothing was asked for")


def test_a_browser_is_not_used_until_it_is_turned_on(browsers, monkeypatch):
    ask(browsers, "me", SITE)
    monkeypatch.setattr(BrowserConfig, "user_browsers", False)
    assert browsers.tier("me") is None
    assert ask(browsers, "me", SITE) == BrowserNews(enabled=False)


def test_there_is_a_way_only_while_the_web_app_is_open(browsers, monkeypatch):
    assert browsers.tier("me") is None
    ask(browsers, "me", SITE)
    assert browsers.tier("me") is not None
    assert browsers.tier("somebody else") is None
    assert browsers.tier(None) is None
    monkeypatch.setattr(user_browsers, "GONE_AFTER", 0.0)
    assert browsers.tier("me") is None


def test_the_page_comes_back_as_the_site_sent_it(browsers):
    ask(browsers, "me", SITE)
    with ThreadPoolExecutor() as pool:
        response = pool.submit(browsers.fetch, "me", URL)
        assert serve(browsers, "me") == URL
        found = response.result(5)
    assert (found.status_code, found.url, found.text) == (200, URL, "<h1>Ünlocked</h1>")
    assert "content-encoding" not in found.headers


def test_the_browser_of_another_user_gets_and_gives_nothing(browsers):
    ask(browsers, "me", SITE)
    with ThreadPoolExecutor() as pool:
        response = pool.submit(browsers.fetch, "me", URL)
        assert ask(browsers, "somebody else", SITE).errand is None
        news = ask(browsers, "me", SITE)
        assert news.errand is not None
        browsers.deliver("somebody else", news.errand.id, BrowserPage(status=200))
        assert not response.done()
        browsers.deliver("me", news.errand.id, PAGE)
        assert response.result(5).text == "<h1>Ünlocked</h1>"


def test_a_site_that_is_not_allowed_is_told_once(browsers):
    ask(browsers, "me")
    with pytest.raises(TierUnavailable, match="may not open"):
        browsers.fetch("me", URL)
    assert ask(browsers, "me").wanted == [SITE]
    assert ask(browsers, "me").wanted == []


def test_an_errand_is_not_given_to_a_page_that_was_closed(browsers):
    ask(browsers, "me", SITE)
    with ThreadPoolExecutor() as pool:
        response = pool.submit(browsers.fetch, "me", URL)
        assert ask(browsers, "me", SITE, is_gone=_left).errand is None
        serve(browsers, "me")
        assert response.result(5).ok


@pytest.mark.parametrize(
    "page",
    [BrowserPage(error="It did not open"), BrowserPage(), BrowserPage(status=200, body="%")],
    ids=["an error", "nothing", "not base64"],
)
def test_what_is_no_page_is_not_taken_for_one(browsers, page):
    ask(browsers, "me", SITE)
    with ThreadPoolExecutor() as pool:
        response = pool.submit(browsers.fetch, "me", URL)
        serve(browsers, "me", page)
        with pytest.raises(TierUnavailable):
            response.result(5)


def test_a_crawl_does_not_wait_for_a_browser_that_left(browsers, monkeypatch):
    ask(browsers, "me", SITE)
    monkeypatch.setattr(user_browsers, "GONE_AFTER", 1.5)
    with pytest.raises(TierUnavailable, match="no page of the web app"):
        browsers.fetch("me", URL)


class _Checked(Transport):
    """A site that gives this server a check, and never a page."""

    asked = 0

    def send(self, method: str, url: str, **kwargs) -> requests.Response:
        self.asked += 1
        response = requests.Response()
        response.status_code = 403
        response.url = url
        response.headers.update(
            {"cf-mitigated": "challenge", "server": "cloudflare", "content-type": "text/html"}
        )
        response._content = b"<title>Just a moment...</title>"
        return response


def test_a_page_behind_a_check_is_asked_for_in_the_browser_of_the_user(browsers, monkeypatch):
    settings = ctx.scraper._crawl_settings()
    site = _Checked()
    monkeypatch.setattr(
        ctx.scraper,
        "_crawl_settings",
        lambda: {**settings, "transport": site, "browser": None, "public_only": False},
    )
    # Its random pause before a request is at times longer than the test waits.
    monkeypatch.setattr(Pacer, "wait", lambda *_: 0.0)
    ask(browsers, "me", SITE)
    with (
        ThreadPoolExecutor() as pool,
        ctx.scraper.open(SITE, warmup=False, user_id="me") as scraper,
    ):
        response = pool.submit(scraper.fetch, "GET", URL)
        assert serve(browsers, "me") == URL
        assert response.result(10).text == "<h1>Ünlocked</h1>"
    assert site.asked == 1
