"""The logins that users keep for the sites they download from.

Each is the user's own, and used only for that user's downloads. A login can spend what the
account holds, such as the keys and karma that unlock a chapter, so nobody else's job may use it.
What it downloads is still stored once for the novel, and every user can read it.

A user can keep several for a site and one of them is in use. They differ by username, which for
some sites is not a name but says what the login may do: wuxiaworld.com takes the same token to
only read, to spend keys, or to spend karma.
"""

from __future__ import annotations

import json
import logging
import re
from threading import Event, Lock, Timer
from time import monotonic

from pydantic import BaseModel
from scraper import LAYERS, Aborted, Stance, blocking_layer, extract_host
from sqlmodel import Session, col, select

from ...context import ctx
from ...dao import Secret
from ...exceptions import ServerError, ServerErrors
from ...server.models import (
    LoginChoice,
    LoginData,
    LoginSite,
    LoginTest,
    SignInPage,
    SiteLogin,
)
from ...utils.time_utils import current_timestamp
from ..network.diagnosis import describe
from ..network.scraper_setup import PERSON_TIMEOUT
from .login import BrowserLoginPage, LoginForm

logger = logging.getLogger(__name__)

PREFIX = "site-login:"

# Seconds for each request of a test, and for all of it. Somebody is waiting for the answer. The
# time to pass a check in a window comes on top.
TEST_TIMEOUT = 30.0
TEST_LIMIT = 60.0

_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:\d+)?")


class _Login(LoginData):
    saved_at: int


class _Kept(BaseModel):
    """What is stored, encrypted, for one user and one site."""

    #: The username of the login in use. Empty when that one was forgotten.
    active: str = ""
    logins: list[_Login] = []

    def find(self, username: str) -> _Login | None:
        return next((login for login in self.logins if login.username == username), None)

    def put(self, login: _Login) -> None:
        """Add *login* and use it, or replace the one with its username and leave what is in use."""
        if not self.find(login.username):
            self.active = login.username
        others = [item for item in self.logins if item.username != login.username]
        self.logins = [*others, login]

    def forget(self, username: str) -> None:
        # No other takes its place. Which one to use is for the user to say, because another may
        # spend what this one did not.
        self.logins = [login for login in self.logins if login.username != username]
        if self.active == username:
            self.active = ""


class SiteLoginService:
    def __init__(self) -> None:
        self._lock = Lock()
        # What stops each running test, by its user, site and username.
        self._tests: dict[tuple[str, str, str], Event] = {}

    def sites(self, user_id: str) -> list[LoginSite]:
        """Every site that can use a login, and then those with a login that nothing uses."""
        prefix = _name(user_id, "")
        with ctx.db.session() as sess:
            secrets = sess.exec(
                select(Secret)
                .where(Secret.user_id == user_id)
                .where(col(Secret.name).startswith(prefix, autoescape=True))
            ).all()
        kept = {secret.name[len(prefix) :]: self._read(secret) for secret in secrets}
        known = sorted(item.domain for item in ctx.sources.list(can_login=True))
        unused = sorted(host for host in kept if host not in known and kept[host].logins)
        return [self._describe(host, kept.get(host)) for host in [*known, *unused]]

    def in_use(self, user_id: str, url: str) -> LoginData | None:
        """The login that *user_id* uses for the site of *url*, if there is one."""
        with ctx.db.session() as sess:
            kept = self._load(sess, user_id, url)
        return kept.find(kept.active)

    def save(self, user_id: str, host: str, login: LoginData) -> LoginSite:
        host = _host(host)
        if not _HOST.fullmatch(host):
            raise ServerErrors.invalid_input
        # Any user can save one, so only for a site that has a use for it.
        if not self._can_login(host):
            raise ServerErrors.invalid_input.with_extra(f"{host} has no login")
        username = self.known_username(host, login.username)
        with ctx.db.session() as sess:
            kept = self._load(sess, user_id, host, lock=True)
            password = login.password
            if not password and kept.logins:
                # The same account with another username, as a site can have it.
                password = (kept.find(kept.active) or kept.logins[-1]).password
            if not username or not password:
                raise ServerErrors.invalid_input
            now = current_timestamp()
            kept.put(_Login(username=username, password=password, saved_at=now))
            self._store(sess, user_id, host, kept)
        return self._describe(host, kept)

    def renew(self, user_id: str, host: str, login: LoginData, chosen: bool = False) -> LoginSite:
        """Save the login of somebody who just signed in to the site.

        Where a site has several usernames for one account, all the logins with the password of
        the one in use get the new one, and what is in use stays so. The username of *login* is
        for the first time, when there is none in use, or for when it was *chosen*.
        """
        with ctx.db.session() as sess:
            kept = self._load(sess, user_id, host, lock=True)
            used = kept.find(kept.active)
            old = [item for item in kept.logins if used and item.password == used.password]
            now = current_timestamp()
            chosen = chosen or not used
            names = {item.username for item in old} | ({login.username} if chosen else set())
            for username in sorted(names):
                kept.put(_Login(username=username, password=login.password, saved_at=now))
            if chosen:
                kept.active = login.username
            self._store(sess, user_id, host, kept)
        return self._describe(_host(host), kept)

    def signed_in(self, user_id: str, host: str, login: LoginData) -> LoginSite:
        """Save what the browser extension read after somebody signed in to the site.

        The username of *login* is empty unless the user chose what the login is for.
        """
        host = _host(host)
        page = self.sign_in_page(host) if self._can_login(host) else None
        if page is None:
            raise ServerErrors.invalid_input.with_extra(f"{host} has no sign-in with a browser")
        if not login.password:
            raise ServerErrors.invalid_input
        username = page.username
        if login.username:
            username = self.known_username(host, login.username)
        return self.renew(
            user_id,
            host,
            LoginData(username=username, password=login.password),
            chosen=bool(login.username),
        )

    def sign_in_page(self, host: str) -> BrowserLoginPage | None:
        try:
            return ctx.sources.get_crawler(host).browser_login()
        except Exception:
            # One hook that does not load must not hide the other sites.
            logger.debug(f"No sign-in with a browser for {host}", exc_info=True)
            return None

    def use(self, user_id: str, host: str, username: str) -> LoginSite:
        with ctx.db.session() as sess:
            kept = self._load(sess, user_id, host, lock=True)
            if not kept.find(username):
                raise ServerErrors.no_such_login
            kept.active = username
            self._store(sess, user_id, host, kept)
        return self._describe(_host(host), kept)

    def forget(self, user_id: str, host: str, username: str) -> LoginSite:
        with ctx.db.session() as sess:
            kept = self._load(sess, user_id, host, lock=True)
            kept.forget(username)
            self._store(sess, user_id, host, kept)
        return self._describe(_host(host), kept)

    def test(
        self,
        user_id: str,
        host: str,
        username: str,
        here: bool = False,
        window: bool = False,
    ) -> LoginTest:
        """Ask the site itself whether it takes a login. It need not be the one in use.

        A site can first check that a person is asking. With *here* there is one at this machine,
        and then the answer says that a *window* would help, or the window is opened.
        """
        with ctx.db.session() as sess:
            kept = self._load(sess, user_id, host)
        login = kept.find(username)
        if not login:
            raise ServerErrors.no_such_login
        here = here and ctx.scraper.can_ask_person
        window = window and here
        passed = False

        key = (user_id, _host(host), username)
        stop = Event()
        with self._lock:
            before, self._tests[key] = self._tests.get(key), stop
        if before:
            before.set()
        started = monotonic()
        allowed = TEST_LIMIT + (PERSON_TIMEOUT if window else 0)
        limit = Timer(allowed, stop.set)
        limit.daemon = True
        limit.start()
        try:
            try:
                self._ask_site(host, login, stop)
            except Exception as e:
                if not window or not _wants_person(e):
                    raise
                ctx.scraper.ask_person(getattr(e, "url", "") or f"https://{key[1]}/", stop)
                passed = True
                self._ask_site(host, login, stop)
            return LoginTest(works=True)
        except ServerError:
            raise
        except Aborted:
            if monotonic() - started < allowed:
                return LoginTest(works=False, message="The test was stopped.")
            return LoginTest(
                works=False,
                message=f"The site gave no answer in {allowed:.0f} seconds."
                " Check your token or try again later.",
            )
        except ValueError as e:
            # The hook's own words, which say what the site made of the login.
            message = str(e)
            return LoginTest(works=False, message=message[:1].upper() + message[1:])
        except Exception as e:
            logger.info(f"Could not test a login of {host}: {e}")
            if not _wants_person(e):
                reason = describe(e, advise=ctx.scraper.advice)
                return LoginTest(works=False, message=f"The site could not be asked. {reason}")
            if passed:
                message = "You passed the check, but the site asks for it again. Try again later."
            elif window:
                message = "The window closed before the site let you in. Test again for a new one."
            else:
                message = (
                    "The site wants to check that you are a person before it answers. This says"
                    " nothing about your login, but a download from here meets the same check."
                )
            return LoginTest(
                works=False, message=f"Not tested. {message}", needs_person=here and not window
            )
        finally:
            limit.cancel()
            with self._lock:
                if self._tests.get(key) is stop:
                    del self._tests[key]

    def _ask_site(self, host: str, login: LoginData, stop: Event) -> None:
        # A probe opens no browser. One that has to answer a check first can take minutes and then
        # fail, with the login never looked at. A check that was passed before is remembered.
        crawler = ctx.sources.init_crawler(
            ctx.sources.get_source(_host(host)).url, timeout=TEST_TIMEOUT, probe=True
        )
        crawler.scraper.signal = stop
        try:
            if not crawler.can_check_login():
                raise ServerErrors.invalid_input.with_extra(f"{host} has no test for a login")
            crawler.login(login.username, login.password)
            crawler.check_login()
        finally:
            crawler.close()

    def stop_test(self, user_id: str, host: str, username: str) -> None:
        """Stop testing a login. Does nothing when no test of it is running."""
        with self._lock:
            stop = self._tests.get((user_id, _host(host), username))
        if stop:
            stop.set()

    def adopt_shared(self, admin_id: str) -> None:
        # Older versions kept one login for a site, for every user, as `site-login:{host}`.
        # It was the administrator who saved it, so it becomes theirs. This runs at every start,
        # not as a migration, because a SQLite database never runs one; and so a login saved by
        # an older version run again on this database is taken in too.
        with ctx.db.session() as sess:
            shared = sess.exec(
                select(Secret)
                .where(col(Secret.name).startswith(PREFIX, autoescape=True))
                .where(col(Secret.name).not_like("%/%"))
            ).all()
            for secret in shared:
                host = secret.name[len(PREFIX) :]
                kept = self._load(sess, admin_id, host)
                older = self._read(secret)
                if not older.logins:
                    continue
                login = older.logins[0]
                if all(login.saved_at > own.saved_at for own in kept.logins):
                    kept.put(login)
                    kept.active = login.username
                    self._store(sess, admin_id, host, kept, commit=False)
                sess.delete(secret)
            sess.commit()
            if shared:
                logger.info(f"Gave {len(shared)} shared site logins to the administrator")

    # ------------------------------------------------------------------ #

    def _describe(self, host: str, kept: _Kept | None) -> LoginSite:
        site = LoginSite(host=host, url=f"https://{host}/")
        if kept:
            site.logins = [
                SiteLogin(
                    username=login.username,
                    saved_at=login.saved_at,
                    in_use=login.username == kept.active,
                )
                for login in sorted(kept.logins, key=lambda login: login.saved_at)
            ]
        if self._can_login(host):
            source = ctx.sources.get_source(host)
            site.url = source.url
            site.language = source.language
            site.can_login = True
            form, site.can_test = self._hook(host)
            site.password_label = form.password
            site.help = form.help
            site.note = form.note
            site.choices = [
                LoginChoice(username=username, label=label)
                for username, label in form.usernames.items()
            ]
            page = self.sign_in_page(host)
            if page:
                site.sign_in = SignInPage(**page._asdict())
        return site

    def _can_login(self, host: str) -> bool:
        try:
            source = ctx.sources.get_source(host)
        except ServerError:
            return False
        return source.can_login and not source.is_disabled

    def _hook(self, host: str) -> tuple[LoginForm, bool]:
        """What the site's login asks for, and whether it can be tested."""
        try:
            crawler = ctx.sources.get_crawler(host)
            return crawler.login_form(), crawler.can_check_login()
        except Exception:
            # One hook that does not load must not hide the other sites.
            logger.warning(f"The login of {host} cannot be described", exc_info=True)
        return LoginForm(), False

    def known_username(self, host: str, username: str) -> str:
        """*username* the way the site's login spells it, where it names the ones it takes."""
        username = " ".join(username.split())
        known = self._hook(host)[0].usernames
        if not known:
            return username
        for name in known:
            if name.lower() == username.lower():
                return name
        raise ServerErrors.invalid_input.with_extra(f"{host} takes only: {', '.join(known)}")

    def _load(self, sess: Session, user_id: str, host: str, lock: bool = False) -> _Kept:
        # Locked for a change, where the database can, so that two at once do not lose one.
        name = _name(user_id, _host(host))
        secret = sess.get(Secret, name, with_for_update=True if lock else None)
        return self._read(secret) if secret and secret.user_id == user_id else _Kept()

    def _store(
        self,
        sess: Session,
        user_id: str,
        host: str,
        kept: _Kept,
        commit: bool = True,
    ) -> None:
        name = _name(user_id, _host(host))
        secret = sess.get(Secret, name)
        if kept.logins:
            value = ctx.secrets.encrypt(kept.model_dump_json().encode())
            if not secret:
                secret = Secret(name=name, user_id=user_id, value=value)
            secret.value = value
            secret.created_at = max(login.saved_at for login in kept.logins)
            sess.add(secret)
        elif secret:
            sess.delete(secret)
        if commit:
            sess.commit()

    def _read(self, secret: Secret) -> _Kept:
        # A value that cannot be read was written with another key. It is skipped, not raised,
        # so that one lost login does not stop a download or empty the list.
        try:
            data = json.loads(ctx.secrets.decrypt(secret.value))
            if "logins" in data:
                return _Kept.model_validate(data)
            # One login for a site is all that older versions kept.
            login = _Login.model_validate({**data, "saved_at": secret.created_at})
            return _Kept(active=login.username, logins=[login])
        except Exception:
            logger.warning(f"The login saved as '{secret.name}' cannot be read")
            return _Kept()


def _wants_person(error: Exception) -> bool:
    """Whether a site turned a request away with a check that only a person can pass."""
    if getattr(error, "wants_person", ""):
        return True
    layer = blocking_layer(error)
    return layer is not None and LAYERS[layer].stance is Stance.SOLVE


def _host(url_or_host: str) -> str:
    return (extract_host(url_or_host.strip()) or "").lower()


def _name(user_id: str, host: str) -> str:
    # A host holds no `/`, so the owner and the site cannot run into each other.
    return f"{PREFIX}{user_id}/{host}"
