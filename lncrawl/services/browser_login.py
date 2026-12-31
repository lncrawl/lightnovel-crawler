"""Signing in to a site in a browser window, for somebody who is at this machine.

Some sites ask for a picture puzzle or a browser check, so a name and a password cannot sign in
from here. Their login is a cookie or a token, and copying one out of the developer tools is where
most people stop. Here they sign in the way they always do, and it is saved as their login of that
site.

The window opens where the server runs, so its routes are for an admin who is at that machine,
in the desktop app or in a browser on the computer of `lncrawl server`. Turning Browser Crawling
off turns this off too.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import threading
from typing import Literal

from scraper import Aborted, extract_host, pick_chromium, sign_in
from scraper.browser import has_display

from ..context import ctx
from ..core.diagnosis import explain
from ..core.spec import BrowserLoginPage, SpecCrawler
from ..exceptions import ServerErrors
from ..server.models import BrowserLogin, LoginData

logger = logging.getLogger(__name__)

# How long a window may stay open. It is closed after that, and read as it is.
SIGN_IN_TIMEOUT = 15 * 60

# How long to wait at exit for the window to close and its profile to be deleted
_CLOSE_WAIT = 15


@dataclass
class _Attempt:
    user_id: str
    host: str
    page: BrowserLoginPage
    chosen: bool = False
    status: Literal["waiting", "saved", "failed", "cancelled"] = "waiting"
    error: str = ""
    done: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def view(self) -> BrowserLogin:
        return BrowserLogin(host=self.host, status=self.status, error=self.error)


class BrowserLoginService:
    """One window at a time, because there is one person at the machine to use it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._attempt: _Attempt | None = None

    def hosts(self) -> list[str]:
        """The sites that can be signed in to this way. None without a screen and a browser."""
        if not ctx.config.browser.can_use_browser or not has_display() or not pick_chromium():
            return []
        hosts = {extract_host(item.domain) for item in ctx.sources.list(can_login=True)}
        return sorted(host for host in hosts if self._page(host))

    def current(self) -> BrowserLogin | None:
        """The sign-in that is open, or how the last one ended."""
        with self._lock:
            return self._attempt.view() if self._attempt else None

    def start(self, user_id: str, host: str, username: str = "") -> BrowserLogin:
        """Open the window. *username* says what the login is for, where the site has several."""
        host = extract_host(host.strip())
        page = self._page(host) if ctx.config.browser.can_use_browser else None
        if page is None:
            raise ServerErrors.invalid_input.with_extra(f"{host} has no sign-in with a browser")
        if username:
            page = page._replace(username=ctx.site_logins.known_username(host, username))
        with self._lock:
            open_one = self._attempt
            if open_one and open_one.status == "waiting":
                # The page was loaded again, or the button pressed twice.
                if open_one.host == host and open_one.user_id == user_id:
                    return open_one.view()
                raise ServerErrors.browser_login_open.with_extra(open_one.host)
            attempt = _Attempt(user_id=user_id, host=host, page=page, chosen=bool(username))
            attempt.thread = threading.Thread(
                target=self._run,
                args=(attempt,),
                name=f"browser-login-{host}",
                daemon=True,
            )
            self._attempt = attempt
            attempt.thread.start()
            return attempt.view()

    def finish(self) -> BrowserLogin | None:
        """The person says they have signed in, so the window need not be closed by hand.

        It is the only way to tell on macOS, where a browser runs on after its last window.
        """
        with self._lock:
            if self._attempt:
                self._attempt.done.set()
            return self._attempt.view() if self._attempt else None

    def cancel(self) -> None:
        with self._lock:
            if self._attempt and self._attempt.status == "waiting":
                self._attempt.cancelled.set()
                self._attempt.status = "cancelled"

    def close(self) -> None:
        """Cancel, and wait for it: the profile holds a login until the window has let go of it."""
        self.cancel()
        attempt = self._attempt
        if attempt and attempt.thread and attempt.thread.is_alive():
            attempt.thread.join(_CLOSE_WAIT)

    # ------------------------------------------------------------------ #

    def _page(self, host: str) -> BrowserLoginPage | None:
        try:
            crawler = ctx.sources.get_crawler(host)
            return crawler.browser_login() if issubclass(crawler, SpecCrawler) else None
        except Exception:
            # One hook that does not load must not hide the other sites.
            logger.debug(f"No sign-in with a browser for {host}", exc_info=True)
            return None

    def _run(self, attempt: _Attempt) -> None:
        error = ""
        try:
            page = attempt.page
            found = sign_in(
                page.url,
                timeout=SIGN_IN_TIMEOUT,
                done=attempt.done,
                signal=attempt.cancelled,
                local_storage=bool(page.storage),
            )
            password = page.password(found, found.local_storage)
            if attempt.cancelled.is_set():
                return
            # Whoever passed the check of the site to sign in need not pass it again for a
            # download.
            if found.clearance:
                ctx.scraper.keep_clearance(page.url, found.clearance)
            if password:
                login = LoginData(username=page.username, password=password)
                ctx.site_logins.renew(attempt.user_id, attempt.host, login, attempt.chosen)
            else:
                error = (
                    f"{attempt.host} did not leave a login in the window."
                    " Sign in before you close it, or enter the login by hand."
                )
        except Aborted:
            return
        except Exception as e:
            logger.error(f"Could not sign in to {attempt.host}: {e}", exc_info=True)
            error = explain(e, advise=ctx.scraper.advice) or str(e) or "The browser failed"
        with self._lock:
            if attempt.status == "waiting":
                attempt.error = error
                attempt.status = "failed" if error else "saved"
