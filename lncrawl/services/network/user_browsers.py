"""Pages that a user's own browser fetches, for the downloads of that user.

A site that turns this server away lets its readers in, and the user is one of them: with the
address of a home, a real browser, and a check that they passed. So a page that was refused here is
asked for there.

The browser extension (`extension/` in lncrawl-web) opens the pages, and the web app carries them. An
open page of it asks for the next errand, which waits here for up to `WAIT` seconds, and brings back
what came. With no page open there is no browser, and the crawl goes on without.

A browser works only for its own user, and opens only the sites that the user allowed. What it brings
back is its word alone, and is saved for everybody who reads the novel. That is why User Browsers is
off until an administrator turns it on.
"""

from __future__ import annotations

import asyncio
from base64 import b64decode
import binascii
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import threading
from time import monotonic
from uuid import uuid4

import requests
from requests.structures import CaseInsensitiveDict
from requests.utils import get_encoding_from_headers
from scraper import Layer, TierUnavailable, extract_base
from scraper.tiers import Call, Tier
from scraper.utils.signals import AbortSignal, check

from ...context import ctx
from ...server.models import BrowserErrand, BrowserNews, BrowserPage

logger = logging.getLogger(__name__)

# Seconds that a page of the web app waits for an errand. A server that is stopped waits as long.
WAIT = 10.0

# Seconds without a question after which a browser counts as gone
GONE_AFTER = WAIT + 15.0

# Seconds for one page. The browser can have to pass a check of the site first.
ERRAND_LIMIT = 75.0

_CHECK_EVERY = 0.2

# What the browser has undone already, and would be undone again
_BODY_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}


@dataclass
class _Errand:
    url: str
    accept: str
    id: str = field(default_factory=lambda: uuid4().hex)
    done: threading.Event = field(default_factory=threading.Event)
    page: BrowserPage | None = None


@dataclass
class _Browsers:
    """Those of one user, who can have the web app open on several devices."""

    asked_at: float = 0.0
    #: When a browser that may open this site asked last.
    sites: dict[str, float] = field(default_factory=dict)
    #: Sites that refused this server, and that no browser may open yet. Each is told once.
    wanted: set[str] = field(default_factory=set)
    waiting: list[_Errand] = field(default_factory=list)
    out: dict[str, _Errand] = field(default_factory=dict)


class UserBrowserTier(Tier):
    """Asks for a page after a plain request was refused, and before this server starts a browser."""

    name = "user_browser"
    cost = 50
    reach = frozenset(
        {
            Layer.IP_REPUTATION,
            Layer.TLS_FINGERPRINT,
            Layer.BROWSER_JS,
            Layer.MANAGED_CHALLENGE,
            Layer.TURNSTILE,
            Layer.BOT_FIGHT,
            Layer.SUPER_BOT_FIGHT,
            Layer.UNDER_ATTACK,
            Layer.AI_BOT_BLOCKER,
        }
    )

    def __init__(self, user_id: str) -> None:
        self._user_id = user_id

    def send(self, call: Call) -> requests.Response:
        if call.method.upper() != "GET" or not call.url.startswith("https://"):
            raise TierUnavailable(
                self.name,
                "your browser only opens pages with https",
                call.url,
            )
        accept = call.merged_headers().get("accept") or "*/*"
        return ctx.user_browsers.fetch(
            self._user_id,
            call.url,
            accept=accept,
            signal=call.signal,
        )


class UserBrowserService:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._users: dict[str, _Browsers] = {}

    def tier(self, user_id: str | None) -> UserBrowserTier | None:
        """The browser of this user as a way to get a page, while there is one."""
        if not user_id or not ctx.config.browser.user_browsers:
            return None
        with self._lock:
            user = self._users.get(user_id)
            here = user is not None and monotonic() - user.asked_at < GONE_AFTER
        return UserBrowserTier(user_id) if here else None

    def fetch(
        self,
        user_id: str,
        url: str,
        accept: str = "*/*",
        signal: AbortSignal | None = None,
    ) -> requests.Response:
        """Wait until the browser of the user has brought *url*."""
        site = extract_base(url).rstrip("/")
        errand = _Errand(url=url, accept=accept)
        with self._lock:
            user = self._users.setdefault(user_id, _Browsers())
            allowed = monotonic() - user.sites.get(site, float("-inf")) < GONE_AFTER
            if allowed:
                user.waiting.append(errand)
            else:
                user.wanted.add(site)
        if not allowed:
            raise self._unavailable(
                url,
                f"your browser may not open {site} yet. Allow it in the browser extension",
            )
        try:
            started = monotonic()
            while not errand.done.wait(_CHECK_EVERY):
                check(signal)
                waited = monotonic() - started
                if waited > ERRAND_LIMIT:
                    raise self._unavailable(url, "your browser did not bring the page in time")
                if waited > GONE_AFTER and errand in user.waiting:
                    raise self._unavailable(url, "no page of the web app is open in your browser")
        finally:
            with self._lock:
                user.out.pop(errand.id, None)
                if errand in user.waiting:
                    user.waiting.remove(errand)
        return self._read(url, errand.page)

    async def next_errand(
        self,
        user_id: str,
        sites: list[str],
        is_gone: Callable[[], Awaitable[bool]],
    ) -> BrowserNews:
        """Wait for something to do for a browser that may open *sites*."""
        if not ctx.config.browser.user_browsers:
            return BrowserNews(enabled=False)
        with self._lock:
            user = self._users.setdefault(user_id, _Browsers())
            user.asked_at = monotonic()
            user.sites.update(dict.fromkeys(sites, user.asked_at))
        until = monotonic() + WAIT
        while monotonic() < until:
            # An errand given to a page that was closed would be lost.
            if await is_gone():
                break
            with self._lock:
                errand = self._take(user, sites)
                wanted = sorted(user.wanted.difference(sites))
                user.wanted.clear()
            if errand or wanted:
                return BrowserNews(enabled=True, errand=errand, wanted=wanted)
            await asyncio.sleep(_CHECK_EVERY)
        return BrowserNews(enabled=True)

    def deliver(self, user_id: str, errand_id: str, page: BrowserPage) -> None:
        """Hand over what a browser brought. Too late is no error."""
        with self._lock:
            user = self._users.get(user_id)
            errand = user.out.pop(errand_id, None) if user else None
        if errand:
            errand.page = page
            errand.done.set()

    @staticmethod
    def _take(user: _Browsers, sites: list[str]) -> BrowserErrand | None:
        for errand in user.waiting:
            if extract_base(errand.url).rstrip("/") in sites:
                user.waiting.remove(errand)
                user.out[errand.id] = errand
                return BrowserErrand(
                    id=errand.id,
                    url=errand.url,
                    accept=errand.accept,
                )
        return None

    def _read(self, url: str, page: BrowserPage | None) -> requests.Response:
        if page is None or page.error or not page.status:
            reason = page.error if page else ""
            raise self._unavailable(url, f"your browser could not open the page. {reason}".strip())
        response = requests.Response()
        try:
            response._content = b64decode(page.body, validate=True)
        except binascii.Error:
            raise self._unavailable(url, "your browser sent a page that cannot be read") from None
        response.status_code = page.status
        response.url = page.url or url
        response.headers = CaseInsensitiveDict(
            {k: v for k, v in page.headers.items() if k.lower() not in _BODY_HEADERS}
        )
        response.encoding = get_encoding_from_headers(response.headers)
        response.request = requests.Request("GET", url).prepare()
        return response

    @staticmethod
    def _unavailable(url: str, detail: str) -> TierUnavailable:
        return TierUnavailable(
            UserBrowserTier.name,
            detail,
            url,
        )
