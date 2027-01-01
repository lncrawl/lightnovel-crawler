"""The settings of the app: their names, what they do, and their defaults.

Only definitions are here. `utils/settings_store.py` reads and saves them, and
`utils/settings_values.py` checks a value.
"""

from __future__ import annotations

from functools import cached_property
import os
from pathlib import Path
from typing import Annotated, Any

import dotenv

from . import profiles
from .utils import proxy_tools
from .utils.proxy_tools import ProxyExit
from .utils.settings_store import Hidden, Section, Sensitive, SettingsStore
from .utils.settings_values import at_least, one_of, web_address

ROOT_DIR = Path(__file__).parent.absolute()
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"


class Config(SettingsStore):
    """Every section of the settings, in the order of the settings page."""

    def __init__(self) -> None:
        dotenv.load_dotenv()
        super().__init__()

    def load(self, file: Path | None = None) -> None:
        """Read *file*, or else the one that `LNCRAWL_CONFIG` names, or else that of the profile."""
        named = os.getenv("LNCRAWL_CONFIG")
        self.open(file or (Path(named) if named else profiles.current() / "config.json"))

    @cached_property
    def app(self):
        """Application Settings."""
        return AppConfig(self)

    @cached_property
    def server(self):
        """Server Settings."""
        return ServerConfig(self)

    @cached_property
    def crawler(self):
        """Crawler Settings."""
        return CrawlerConfig(self)

    @cached_property
    def browser(self):
        """Browser Settings."""
        return BrowserConfig(self)

    @cached_property
    def proxy(self):
        """Proxy Settings."""
        return ProxyConfig(self)

    @cached_property
    def scheduler(self):
        """Scheduler Settings."""
        return SchedulerConfig(self)

    @cached_property
    def translator(self):
        """Translator Settings."""
        return TranslatorConfig(self)

    @cached_property
    def calibre(self):
        """Calibre Conversion Settings."""
        return CalibreConfig(self)

    @cached_property
    def mail(self):
        """Mail Settings."""
        return MailConfig(self)

    @cached_property
    def sponsor(self):
        """Sponsorship Settings."""
        return SponsorConfig(self)

    @cached_property
    def db(self):
        """Database Settings."""
        return DatabaseConfig(self)


# ------------------------------------------------------------------ #
#                            App Section                             #
# ------------------------------------------------------------------ #
class AppConfig(Section):
    section = "app"
    name = "Lightnovel Crawler"

    @cached_property
    def version(self) -> str:
        return (ROOT_DIR / "VERSION").read_text(encoding="utf8").strip()

    @cached_property
    def app_dir(self) -> Path:
        return profiles.current()

    @property
    def github_token(self) -> Annotated[str, Sensitive]:
        """GitHub Token.

        Lets the app open pull requests for sources. Create one at
        github.com/settings/personal-access-tokens.
        """
        return self._get("github_token", "")

    @github_token.setter
    def github_token(self, v: str) -> None:
        self._set("github_token", v)

    @property
    def admin_email(self) -> str:
        """Admin Email.

        Sign-in name of the built-in administrator. Default: `admin`.
        """
        return self._get("admin_email", DEFAULT_ADMIN_USERNAME)

    @admin_email.setter
    def admin_email(self, v: str) -> None:
        self._set("admin_email", v)

    @property
    def admin_password(self) -> Annotated[str, Sensitive]:
        """Admin Password.

        Default: `admin`. Choose a strong one on a shared or public server.
        """
        return self._get("admin_password", DEFAULT_ADMIN_PASSWORD)

    @admin_password.setter
    def admin_password(self, v: str) -> None:
        self._set("admin_password", v)


# ------------------------------------------------------------------ #
#                           Server Section                           #
# ------------------------------------------------------------------ #
class ServerConfig(Section):
    section = "server"

    @property
    def base_url(self) -> str:
        """Base URL.

        Address where users reach the app, used for the links in emails. Default:
        `http://localhost:8181`.
        """
        return self._get("base_url", "http://localhost:8181").strip("/")

    @base_url.setter
    def base_url(self, v: str) -> None:
        self._set("base_url", v)

    @property
    def token_secret(self) -> Annotated[str, Sensitive, Hidden]:
        """JWT Token Secret.

        The key that signed login sessions before 4.16.0. It is copied to the database at the
        first start, and has no effect after that.
        """
        return self._get("token_secret", "")

    @token_secret.setter
    def token_secret(self, v: str) -> None:
        self._set("token_secret", v)

    @property
    def token_expiry_minutes(self) -> int:
        """Token Expiry.

        Minutes a sign-in stays valid. Default: `10080`, one week.
        """
        return self._get("token_expiry_minutes", lambda: 7 * 24 * 60)

    @token_expiry_minutes.setter
    def token_expiry_minutes(self, v: int) -> None:
        self._set("token_expiry_minutes", v)

    @property
    def session_max_lifetime_minutes(self) -> int:
        """Session Lifetime.

        Minutes after which a user has to sign in again, however active. `0` means never. Default:
        `43200`, 30 days.
        """
        return self._get("session_max_lifetime_minutes", lambda: 30 * 24 * 60)

    @session_max_lifetime_minutes.setter
    def session_max_lifetime_minutes(self, v: int) -> None:
        self._set("session_max_lifetime_minutes", v)


# ------------------------------------------------------------------ #
#                          Crawler Section                           #
# ------------------------------------------------------------------ #
class CrawlerConfig(Section):
    section = "crawler"

    @cached_property
    def synced_specs(self) -> Path:
        """Where the published declarative specs are downloaded to."""
        return profiles.current() / "sources-v2"

    @cached_property
    def bundled_specs(self) -> Path:
        """The published declarative specs as they were when this build was made."""
        return ROOT_DIR / "specs.zip"

    @cached_property
    def local_edits(self) -> Path:
        """Where the sources added or edited on this server are kept. No sync touches it."""
        return profiles.current() / "sources-local"

    # Not cached: the synced copy does not exist until the first download finishes.
    @property
    def spec_sources(self) -> Path | None:
        """The definitions repository holding declarative specs, or None.

        Synced into the app directory. A sibling checkout is preferred when present, which is what
        a contributor working on both has.

        A candidate must hold both `specs/` and `base/`, so that an unrelated folder of the same
        name does not answer for the definitions repository.
        """
        configured = os.getenv("LNCRAWL_SPECS_PATH")
        candidates = [Path(configured)] if configured else []
        candidates.append(ROOT_DIR.parent.parent / "sources")
        candidates.append(self.synced_specs)
        for candidate in candidates:
            if (candidate / "specs").is_dir() and (candidate / "base").is_dir():
                return candidate
        return None

    @property
    def ignore_images(self) -> bool:
        """Ignore Images.

        Download chapters without their pictures. Off by default.
        """
        return self._get("ignore_images", False)

    @ignore_images.setter
    def ignore_images(self, v: bool) -> None:
        self._set("ignore_images", v)

    @property
    def auto_artifacts(self) -> bool:
        """Auto Artifacts.

        Make an e-book when a full download, an update or a full translation finishes, for every
        user. On by default.
        """
        return self._get("auto_artifacts", True)

    @auto_artifacts.setter
    def auto_artifacts(self, v: bool) -> None:
        self._set("auto_artifacts", v)

    @property
    def fetch_search_results(self) -> bool:
        """Fetch Search Results.

        Also fetch every novel that a search by title finds. One search can add hundreds to the
        Novels page. Off by default.
        """
        return self._get("fetch_search_results", False)

    @fetch_search_results.setter
    def fetch_search_results(self, v: bool) -> None:
        self._set("fetch_search_results", v)

    @property
    def generic_fallback(self) -> bool:
        """Unsupported Sites.

        Try to read a link of a site that has no crawler. The book **can miss chapters**, so check
        the result. Off by default.
        """
        return self._get("generic_fallback", False)

    @generic_fallback.setter
    def generic_fallback(self, v: bool) -> None:
        self._set("generic_fallback", v)

    @property
    def use_archive(self) -> bool:
        """Web Archive.

        Read pages from the Wayback Machine, which can rescue a novel from a dead site. The first
        visit to **every** site then gets an old copy. Off by default.
        """
        return self._get("use_archive", False)

    @use_archive.setter
    def use_archive(self, v: bool) -> None:
        self._set("use_archive", v)

    @property
    def archive_max_age(self) -> float:
        """Archive Max Age.

        Oldest copy to accept, in seconds. `0` accepts any age. Default: `0`.
        """
        return self._get("archive_max_age", 0.0)

    @archive_max_age.setter
    def archive_max_age(self, v: float) -> None:
        self._set("archive_max_age", at_least("archive_max_age", v, 0.0))

    @property
    def max_sessions_per_exit(self) -> int:
        """Requests Per Site.

        Requests to one site at a time from one address. More is faster, but gets blocked sooner.
        Default: `2`.
        """
        return self._get("max_sessions_per_exit", 2)

    @max_sessions_per_exit.setter
    def max_sessions_per_exit(self, v: int) -> None:
        self._set("max_sessions_per_exit", at_least("max_sessions_per_exit", v, 1))

    @property
    def max_attempts(self) -> int:
        """Max Attempts.

        Tries for one page before giving up. Default: `5`.
        """
        return self._get("max_attempts", 5)

    @max_attempts.setter
    def max_attempts(self, v: int) -> None:
        self._set("max_attempts", at_least("max_attempts", v, 1))

    @property
    def app_name(self) -> str:
        """Crawler Name.

        Name given to a site that challenges every browser but lets in a program that says what it
        is. Blank never asks that way. Default: `lncrawl`.
        """
        return self._get("app_name", "lncrawl")

    @app_name.setter
    def app_name(self, name: str) -> None:
        from scraper.config import checked_name

        # Here, so that the settings page says what is wrong with it. The scraper would only
        # say so when the next crawler is built, for every source at once.
        self._set("app_name", checked_name((name or "").strip()))

    @property
    def impersonate(self) -> str:
        """Fingerprint.

        Browser that requests look like, such as `chrome` or `firefox`. Blank lets the crawler
        choose, which is best while a browser solves challenges.
        """
        return self._get("impersonate", "")

    @impersonate.setter
    def impersonate(self, name: str) -> None:
        self._set("impersonate", name)

    @property
    def allow_private_addresses(self) -> bool:
        """Allow Local Network.

        Lets **every user** read `localhost` and your network through the crawler. Turn on only if
        you are the only user, or if your VPN or DNS gives sites private addresses. Off by
        default.
        """
        return self._get("allow_private_addresses", False)

    @allow_private_addresses.setter
    def allow_private_addresses(self, v: bool) -> None:
        self._set("allow_private_addresses", v)


# ------------------------------------------------------------------ #
#                          Browser Section                           #
# ------------------------------------------------------------------ #
# This section and the two after it are saved under `crawler`, where their settings were
# before they had sections of their own. Another name would lose what people have set.
class BrowserConfig(Section):
    section = "crawler"

    @property
    def can_use_browser(self) -> bool:
        """Browser Crawling.

        Use a real browser for sites that need JavaScript or show a challenge. On by default.
        """
        return self._get("can_use_browser", True)

    @can_use_browser.setter
    def can_use_browser(self, v: bool) -> None:
        self._set("can_use_browser", v)

    @property
    def user_browsers(self) -> bool:
        """User Browsers.

        When a site blocks this server, open its pages in the browser of the user who downloads,
        if they have the browser extension. Everybody reads what it sends, so turn this on only
        if you trust your users. Off by default.
        """
        return self._get("user_browsers", False)

    @user_browsers.setter
    def user_browsers(self, v: bool) -> None:
        self._set("user_browsers", bool(v))

    @property
    def browser_driver(self) -> str:
        """Browser.

        `chrome`, `firefox`, or `auto` for the installed one, Chrome first. If one site refuses
        you, try the other. Default: `auto`.
        """
        return self._get("browser_driver", "auto")

    @browser_driver.setter
    def browser_driver(self, v: str) -> None:
        self._set("browser_driver", one_of("browser_driver", v, ("auto", "firefox", "chrome")))

    @property
    def browser_mode(self) -> str:
        """Browser Window.

        `auto` starts hidden and opens a window only if that fails, `headless` never opens one,
        `headed` always does. Default: `auto`.
        """
        return self._get("browser_mode", "auto")

    @browser_mode.setter
    def browser_mode(self, v: str) -> None:
        self._set("browser_mode", one_of("browser_mode", v, ("auto", "headed", "headless")))

    @property
    def browser_tick(self) -> bool:
        """Tick Challenge Box.

        Let the hidden browser press the "Verify you are human" box. Chrome only. On by default.
        """
        return self._get("browser_tick", True)

    @browser_tick.setter
    def browser_tick(self, v: bool) -> None:
        self._set("browser_tick", bool(v))

    @property
    def solver_url(self) -> str:
        """Solver Service.

        Address of an lncrawl-solver or FlareSolverr, such as `http://solver:8191`. It answers
        challenges where this server has no Chrome or no screen, as in the Docker image. It must
        reach sites from the same IP address as this server.
        """
        return (self._get("solver_url", "") or os.getenv("SOLVER_URL") or "").strip().rstrip("/")

    @solver_url.setter
    def solver_url(self, v: str) -> None:
        self._set("solver_url", web_address("solver_url", v))

    @property
    def solver_token(self) -> Annotated[str, Sensitive]:
        """Solver Token.

        Only if the service was started with one.
        """
        return self._get("solver_token", "") or os.getenv("SOLVER_API_TOKEN") or ""

    @solver_token.setter
    def solver_token(self, v: str) -> None:
        self._set("solver_token", (v or "").strip())

    @property
    def solve_timeout(self) -> float:
        """Solve Timeout.

        Seconds the browser may spend on one challenge. Default: `90`.
        """
        return self._get("solve_timeout", 90.0)

    @solve_timeout.setter
    def solve_timeout(self, v: float) -> None:
        self._set("solve_timeout", at_least("solve_timeout", v, 1.0))


# ------------------------------------------------------------------ #
#                           Proxy Section                            #
# ------------------------------------------------------------------ #
class ProxyConfig(Section):
    section = "crawler"

    @property
    def enable_proxy(self) -> bool:
        """Enable Proxy.

        Send requests through the addresses under **Proxies**. When off, they are kept but not
        used. On by default.
        """
        return self._get("enable_proxy", True)

    @enable_proxy.setter
    def enable_proxy(self, v: bool) -> None:
        self._set("enable_proxy", v)

    @property
    def allow_fallback_on_proxy_miss(self) -> bool:
        """Direct Connection.

        Also use this machine's own address, which goes **ahead of** Tor and datacenter proxies.
        Turn off to keep every request on the proxies. On by default.
        """
        return self._get("allow_fallback_on_proxy_miss", True)

    @allow_fallback_on_proxy_miss.setter
    def allow_fallback_on_proxy_miss(self, v: bool) -> None:
        self._set("allow_fallback_on_proxy_miss", v)

    @property
    def max_rotations(self) -> int:
        """Max Addresses.

        Addresses that one page may be tried from. More can spend the whole proxy pool on one
        page. Default: `2`.
        """
        return self._get("max_rotations", 2)

    @max_rotations.setter
    def max_rotations(self, v: int) -> None:
        self._set("max_rotations", at_least("max_rotations", v, 0))

    @property
    def proxies(self) -> Annotated[list[ProxyExit], Hidden]:
        """The addresses crawler requests may leave from.

        Edited on its own screen rather than in this list, because each entry is a
        record. Falls back to the legacy `proxy_urls` string, or `PROXY_URLS` in the
        environment, when nothing structured has been saved yet.
        """
        legacy = self._get("proxy_urls", "") or os.getenv("PROXY_URLS") or ""
        # An empty list is the default, so it means that nothing is saved here yet
        return proxy_tools.load(self._get("proxies", []) or None, legacy)

    @proxies.setter
    def proxies(self, v: Any) -> None:
        self._set("proxies", proxy_tools.dump(v))
        self._set("proxy_urls", "")


# ------------------------------------------------------------------ #
#                         Scheduler Section                          #
# ------------------------------------------------------------------ #
class SchedulerConfig(Section):
    section = "crawler"

    @property
    def runner_concurrency(self) -> int:
        """Runner Concurrency.

        Crawl jobs that run at the same time. Default: `5`.
        """
        return self._get("runner_concurrency", 5)

    @runner_concurrency.setter
    def runner_concurrency(self, v: int) -> None:
        self._set("runner_concurrency", at_least("runner_concurrency", v, 1))

    @property
    def runner_cooldown(self) -> int:
        """Runner Cooldown.

        Seconds between two looks for a new job. Default: `1`.
        """
        return self._get("runner_cooldown", 1)

    @runner_cooldown.setter
    def runner_cooldown(self, v: int) -> None:
        self._set("runner_cooldown", v)

    @property
    def runner_reset_interval(self) -> int:
        """Runner Timeout.

        Seconds after which a job that is still running counts as stuck and is stopped. Default:
        `14400`.
        """
        return self._get("runner_reset_interval", 4 * 3600)

    @runner_reset_interval.setter
    def runner_reset_interval(self, v: int) -> None:
        self._set("runner_reset_interval", v)

    @property
    def source_update_interval(self) -> int:
        """Source Update Interval.

        Seconds after which a running server looks for newer sources again. Default: `86400`.
        """
        return self._get("source_update_interval", 24 * 3600)

    @source_update_interval.setter
    def source_update_interval(self, v: int) -> None:
        self._set("source_update_interval", at_least("source_update_interval", v, 60))


# ------------------------------------------------------------------ #
#                         Translator Section                         #
# ------------------------------------------------------------------ #
class TranslatorConfig(Section):
    section = "translator"

    @cached_property
    def config_file(self) -> str:
        """Translator Config File.

        Path of the embedded translator's YAML config (providers, API keys, engines,
        routing). Managed through the translator dashboard; the file is created on
        first change. Default lives in the app data directory.
        """
        return str(profiles.current() / "translator.yml")

    @property
    def enabled(self) -> bool:
        """Enable Translation.

        When off, nobody can start a translation and the reader shows only the original. The
        translator dashboard stays available. On by default.
        """
        return self._get("enabled", True)

    @enabled.setter
    def enabled(self, v: bool) -> None:
        self._set("enabled", bool(v))

    @property
    def request_timeout(self) -> int:
        """Request Timeout.

        Seconds to wait for one translation. A chapter can take minutes on a slow engine. Default:
        `900`.
        """
        return int(self._get("request_timeout", 900))

    @request_timeout.setter
    def request_timeout(self, v: int) -> None:
        self._set("request_timeout", int(v))


# ------------------------------------------------------------------ #
#                          Calibre Section                           #
# ------------------------------------------------------------------ #
class CalibreConfig(Section):
    section = "calibre"

    @property
    def command(self) -> str:
        """Local Command.

        Name or full path of the local Calibre program that converts books. Default:
        `ebook-convert`.
        """
        return self._get("command", "ebook-convert")

    @command.setter
    def command(self, v: str) -> None:
        self._set("command", v)

    @property
    def api_enabled(self) -> bool:
        """Enable API.

        Convert books with an `ebook-convert-api` service first, so that Calibre need not be
        installed here. Off by default.
        """
        return self._get("api_enabled", False)

    @api_enabled.setter
    def api_enabled(self, v: bool) -> None:
        self._set("api_enabled", v)

    @property
    def api_url(self) -> str:
        """API URL.

        Address of that service, such as `http://calibre-api:8000` in Docker Compose. Default:
        `http://localhost:8182`.
        """
        return self._get("api_url", "http://localhost:8182").rstrip("/")

    @api_url.setter
    def api_url(self, v: str) -> None:
        self._set("api_url", v)

    @property
    def api_fallback_to_local(self) -> bool:
        """Local Fallback.

        Convert with the local Calibre when the service fails. On by default.
        """
        return self._get("api_fallback_to_local", True)

    @api_fallback_to_local.setter
    def api_fallback_to_local(self, v: bool) -> None:
        self._set("api_fallback_to_local", v)


# ------------------------------------------------------------------ #
#                            Mail Section                            #
# ------------------------------------------------------------------ #
class MailConfig(Section):
    section = "mail"

    @property
    def smtp_enabled(self) -> bool:
        """Enable SMTP.

        Send emails, such as password resets, invitations and job notifications. When off, they
        are skipped. Off by default.
        """
        return self._get("smtp_enabled", False)

    @smtp_enabled.setter
    def smtp_enabled(self, v: bool) -> None:
        self._set("smtp_enabled", v)

    @property
    def smtp_server(self) -> str:
        """SMTP Server.

        Name or IP address of the mail server. Default: `localhost`.
        """
        return self._get("smtp_server", "localhost")

    @smtp_server.setter
    def smtp_server(self, v: str) -> None:
        self._set("smtp_server", v)

    @property
    def smtp_port(self) -> int:
        """SMTP Port.

        Often `587` or `465`. Default: `1025`, for a local test server.
        """
        return self._get("smtp_port", 1025)

    @smtp_port.setter
    def smtp_port(self, v: int) -> None:
        self._set("smtp_port", v)

    @property
    def smtp_username(self) -> str:
        """SMTP Username.

        Blank if the server asks for none.
        """
        return self._get("smtp_username", "")

    @smtp_username.setter
    def smtp_username(self, v: str) -> None:
        self._set("smtp_username", v)

    @property
    def smtp_password(self) -> Annotated[str, Sensitive]:
        """SMTP Password.

        Blank if the server asks for none.
        """
        return self._get("smtp_password", "")

    @smtp_password.setter
    def smtp_password(self, v: str) -> None:
        self._set("smtp_password", v)

    @property
    def smtp_sender(self) -> str:
        """SMTP Sender.

        The From address, such as `no-reply@example.com`. Some providers accept only their own.
        """
        return self._get("smtp_sender", "")

    @smtp_sender.setter
    def smtp_sender(self, v: str) -> None:
        self._set("smtp_sender", v)

    @property
    def smtp_starttls(self) -> bool:
        """SMTP Use TLS.

        Encrypt the connection with STARTTLS. On by default.
        """
        return self._get("smtp_starttls", True)

    @smtp_starttls.setter
    def smtp_starttls(self, v: bool) -> None:
        self._set("smtp_starttls", v)

    @property
    def imap_enabled(self) -> bool:
        """Enable IMAP.

        Watch an inbox, and send an invitation to every sender without an account. Needs the
        username and password below. Off by default.
        """
        return self._get("imap_enabled", False)

    @imap_enabled.setter
    def imap_enabled(self, v: bool) -> None:
        self._set("imap_enabled", v)

    @property
    def imap_server(self) -> str:
        """IMAP Server.

        Name or IP address of the IMAP server. Default: `localhost`.
        """
        return self._get("imap_server", "localhost")

    @imap_server.setter
    def imap_server(self, v: str) -> None:
        self._set("imap_server", v)

    @property
    def imap_port(self) -> int:
        """IMAP Port.

        Default: `1143`, as ProtonMail Bridge uses.
        """
        return self._get("imap_port", 1143)

    @imap_port.setter
    def imap_port(self, v: int) -> None:
        self._set("imap_port", v)

    @property
    def imap_username(self) -> str:
        """IMAP Username.

        Often the same as for SMTP.
        """
        return self._get("imap_username", "")

    @imap_username.setter
    def imap_username(self, v: str) -> None:
        self._set("imap_username", v)

    @property
    def imap_password(self) -> Annotated[str, Sensitive]:
        """IMAP Password.

        Password of that login.
        """
        return self._get("imap_password", "")

    @imap_password.setter
    def imap_password(self, v: str) -> None:
        self._set("imap_password", v)

    @property
    def imap_folder(self) -> str:
        """IMAP Folder.

        Folder to watch. Default: `INBOX`.
        """
        return self._get("imap_folder", "INBOX")

    @imap_folder.setter
    def imap_folder(self, v: str) -> None:
        self._set("imap_folder", v)

    @property
    def imap_starttls(self) -> bool:
        """IMAP Use TLS.

        Encrypt the connection with STARTTLS. On by default.
        """
        return self._get("imap_starttls", True)

    @imap_starttls.setter
    def imap_starttls(self, v: bool) -> None:
        self._set("imap_starttls", v)


# ------------------------------------------------------------------ #
#                          Sponsor Section                           #
# ------------------------------------------------------------------ #
class SponsorConfig(Section):
    """What ties a tier to a sponsorship on GitHub.

    It is on once the three secrets are set. A user proves which GitHub account is theirs
    by signing in to the OAuth app, and the server reads who sponsors with the token.

    The OAuth app by itself lets users sign in to the server with GitHub. With the token
    too, a sponsor who has no account gets one by signing in.
    """

    section = "sponsor"

    @property
    def account(self) -> str:
        """Sponsored Account.

        The GitHub user or organization that users sponsor. Default: `lncrawl`.
        """
        return self._get("account", "lncrawl").strip().lstrip("@")

    @account.setter
    def account(self, v: str) -> None:
        self._set("account", (v or "").strip().lstrip("@"))

    # The callback address of the app is the Base URL of the server settings. To connect
    # an account it asks for no permission: the sign-in only tells which account it is. To
    # sign in to the server it asks to read the email address.
    @property
    def client_id(self) -> str:
        """Client ID.

        Of a GitHub OAuth app, which lets users connect their GitHub account and sign in
        with it. Create one at github.com/settings/developers, with the Base URL as its
        callback address.
        """
        return self._get("client_id", "").strip()

    @client_id.setter
    def client_id(self, v: str) -> None:
        self._set("client_id", (v or "").strip())

    @property
    def client_secret(self) -> Annotated[str, Sensitive]:
        """Client Secret.

        Of the same OAuth app.
        """
        return self._get("client_secret", "").strip()

    @client_secret.setter
    def client_secret(self, v: str) -> None:
        self._set("client_secret", (v or "").strip())

    # GitHub names `read:user` as what the fields of a sponsorship need. A token made for
    # pull requests has no such permission, so this is not the GitHub Token of the app.
    @property
    def token(self) -> Annotated[str, Sensitive]:
        """Owner Token.

        A classic token of an owner of the sponsored account, with `read:user` and `read:org`.
        The server reads the list of sponsors with it.
        """
        return self._get("token", "").strip()

    @token.setter
    def token(self, v: str) -> None:
        self._set("token", (v or "").strip())

    @property
    def bookworm_amount(self) -> int:
        """Bookworm Amount.

        Dollars a month that give the Bookworm tier. Default: `5`.
        """
        return int(self._get("bookworm_amount", 5))

    @bookworm_amount.setter
    def bookworm_amount(self, v: int) -> None:
        self._set("bookworm_amount", at_least("bookworm_amount", v, 1))

    @property
    def collector_amount(self) -> int:
        """Collector Amount.

        Dollars a month that give the Collector tier. Default: `10`.
        """
        return int(self._get("collector_amount", 10))

    @collector_amount.setter
    def collector_amount(self, v: int) -> None:
        self._set("collector_amount", at_least("collector_amount", v, 1))

    @property
    def scholar_amount(self) -> int:
        """Scholar Amount.

        Dollars a month that give the Scholar tier. Default: `20`.
        """
        return int(self._get("scholar_amount", 20))

    @scholar_amount.setter
    def scholar_amount(self, v: int) -> None:
        self._set("scholar_amount", at_least("scholar_amount", v, 1))

    @property
    def sage_amount(self) -> int:
        """Sage Amount.

        Dollars a month that give the Sage tier. Default: `100`.
        """
        return int(self._get("sage_amount", 100))

    @sage_amount.setter
    def sage_amount(self, v: int) -> None:
        self._set("sage_amount", at_least("sage_amount", v, 1))


# ------------------------------------------------------------------ #
#                          Database Section                          #
# ------------------------------------------------------------------ #
class DatabaseConfig(Section):
    section = "database"

    def __url(self) -> str:
        env_url = os.getenv("DATABASE_URL")
        sqlite_url = f"sqlite:///{(profiles.current() / 'sqlite.db').resolve().as_posix()}"
        return env_url or sqlite_url

    @property
    def url(self) -> Annotated[str, Sensitive]:
        """Database URL.

        Where the data is stored, such as `postgresql+psycopg://user:password@host:5432/lncrawl`,
        or `mysql://` and `mariadb://`. Default: `DATABASE_URL`, or an SQLite file in the data folder.
        """
        return self._get("url", self.__url)

    @url.setter
    def url(self, v: str) -> None:
        self._set("url", v)

    @property
    def pool_size(self) -> int:
        """Pool Size.

        Connections kept open. More can help under load. Default: `10`.
        """
        return self._get("pool_size", 10)

    @pool_size.setter
    def pool_size(self, v: int) -> None:
        self._set("pool_size", v)

    @property
    def pool_timeout(self) -> int:
        """Pool Timeout.

        Seconds to wait for a free connection. Default: `30`.
        """
        return self._get("pool_timeout", 30)

    @pool_timeout.setter
    def pool_timeout(self, v: int) -> None:
        self._set("pool_timeout", v)

    @property
    def pool_recycle(self) -> int:
        """Pool Recycle.

        Seconds after which a connection is replaced, before the database drops it. Default:
        `3600`.
        """
        return self._get("pool_recycle", 3600)

    @pool_recycle.setter
    def pool_recycle(self, v: int) -> None:
        self._set("pool_recycle", v)

    @property
    def connect_timeout(self) -> int:
        """Connect Timeout.

        Seconds to wait when connecting to the database. Default: `10`.
        """
        return self._get("connect_timeout", 10)

    @connect_timeout.setter
    def connect_timeout(self, v: int) -> None:
        self._set("connect_timeout", v)
