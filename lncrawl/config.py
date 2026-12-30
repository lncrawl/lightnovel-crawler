from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from functools import cached_property
import json
import logging
import os
from pathlib import Path
import time
from typing import Annotated, Any, TypeVar, cast

import dotenv
import typer

from .utils import proxy_tools
from .utils.proxy_tools import ProxyExit

T = TypeVar("T")

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).parent.absolute()
APP_DIR = Path(
    os.getenv("LNCRAWL_DATA_PATH")
    or typer.get_app_dir(
        "LNCrawl",
        force_posix=True,
        roaming=True,
    )
).absolute()
DEFAULT_CONFIG_FILE = APP_DIR / "config.json"

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"


class Sensitive:
    """Use with `typing.Annotated` on config property return types.

    Properties marked this way are listed in the admin API with `sensitive=True`.
    """


class Hidden:
    """Use with `typing.Annotated` on config property return types.

    Properties marked this way are left out of the admin settings list. For a value the
    generic widgets cannot edit — anything structured — which would otherwise be offered
    as a JSON text area and needs a screen of its own instead.
    """


# ------------------------------------------------------------------ #
#                            Utilitites                              #
# ------------------------------------------------------------------ #
def _serialize(obj: object) -> Any:
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    if isinstance(obj, (list, tuple, set)):
        return [_serialize(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    return str(obj)  # fallback for unknown types


_BOOLEANS = {"true": True, "yes": True, "1": True, "false": False, "no": False, "0": False}


def _deserialize(val: Any, typ: type[T]) -> T:
    if val is None:
        return cast(T, None)
    if typ is bool and isinstance(val, str):
        # From the command line. Any text at all would count as true.
        if val.strip().lower() not in _BOOLEANS:
            raise ValueError(f"{val!r} is neither true nor false")
        return cast(T, _BOOLEANS[val.strip().lower()])
    if typ in (str, int, float, bool):
        return typ(val)  # type: ignore
    if typ == Decimal:
        return cast(T, Decimal(val))
    if typ == datetime:
        return cast(T, datetime.fromisoformat(val))
    if typ in (list, tuple, set):
        seq = json.loads(val) if isinstance(val, str) else val
        return cast(T, typ(seq))  # type: ignore
    if typ is dict:
        return cast(T, json.loads(val) if isinstance(val, str) else val)
    return cast(T, val)


def _traverse(obj: object) -> None:
    for name in dir(obj):
        if name.startswith("_"):
            continue
        attr = getattr(type(obj), name, None)
        if isinstance(attr, property) and attr.fset:
            value = getattr(obj, name)
            setattr(obj, name, value)
        elif isinstance(attr, cached_property):
            value = getattr(obj, name)
            if isinstance(value, _Section):
                _traverse(value)


def _merge(target: dict, source: dict) -> None:
    """Merge source into target, overriding existing values."""
    for key, value in source.items():
        if isinstance(target.get(key), dict) and isinstance(value, dict):
            _merge(target[key], value)
        else:
            target[key] = value


_N = TypeVar("_N", int, float)


def _at_least(name: str, value: _N, minimum: _N) -> _N:
    """Reject a number below *minimum* at the setter.

    The admin UI renders a plain number field from the return annotation, so nothing
    upstream stops a zero or a negative arriving. These values reach the scraper's own
    validation, which raises while a crawler is being constructed — after the setting
    is already saved, and for every source at once.
    """
    if value is None or value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _one_of(name: str, value: str, allowed: tuple[str, ...]) -> str:
    """Reject a string outside *allowed* at the setter.

    Same reason as `_at_least`: the admin UI renders a free text field from a `str`
    annotation, so a typo is only caught wherever the value is finally read.
    """
    chosen = (value or "").strip().lower()
    if chosen not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
    return chosen


def _update(target: dict, source: dict) -> dict:
    """Update target with source, returning deprecated values."""
    deprecated = {}
    for key, value in source.items():
        if key in target:
            if isinstance(target[key], dict) and isinstance(value, dict):
                inner = _update(target[key], value)
                if inner:
                    deprecated[key] = inner
            elif type(value) is type(target[key]):
                target[key] = value
            else:
                deprecated[key] = value
        else:
            deprecated[key] = value
    return deprecated


# ------------------------------------------------------------------ #
#                             Root Config                            #
# ------------------------------------------------------------------ #
class Config:
    def __init__(self) -> None:
        dotenv.load_dotenv()
        self.config_file: Path | None = None
        self._data: dict[str, Any] = {}
        _traverse(self)
        self._defaults = self._data.copy()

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

    @cached_property
    def lsp(self):
        """LSP Server Settings."""
        return PythonLanguageServerConfig(self)

    # -------------------------------------------------------------- #

    def load(self, file: Path | None = None) -> None:
        """
        Loads configurations from given file, env var or default config.

        - Loads from param `file` if provided
        - Loads from `LNCRAWL_CONFIG` env var if available
        - Loads from default config file otherwise
        """
        env_file = os.getenv("LNCRAWL_CONFIG")
        if not file and env_file:
            file = Path(env_file)

        file = file or DEFAULT_CONFIG_FILE
        if file == self.config_file:
            return

        if file.is_file():
            try:
                source = json.loads(file.read_text(encoding="utf-8"))
                assert isinstance(source, dict)

                self.config_file = None
                self._data = self._defaults.copy()
                old_deprecated = source.pop("__deprecated__", {})
                new_deprecated = _update(self._data, source)
                _merge(new_deprecated, old_deprecated)

                if new_deprecated:
                    self._data["__deprecated__"] = new_deprecated
            except Exception:
                logger.error(f"Failed to load config file: {file}", exc_info=True)
                return

        self.config_file = file
        logger.info(f"Config file: {file}")

        self.save()

    def save(self) -> None:
        if not self.config_file:
            return
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        tid = time.thread_time_ns() % 1000
        tmp = self.config_file.with_suffix(f".json.tmp{tid}")
        content = json.dumps(self._data, indent=2, ensure_ascii=False)
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, self.config_file)

    # -------------------------------------------------------------- #

    def get(self, section: str, key: str, default: T | Callable[[], T] | None = None) -> Any:
        sub: dict = self._data.setdefault(section, {})
        if key not in sub:
            if callable(default):
                sub[key] = default()
            elif default is not None:
                sub[key] = default
            else:
                raise ValueError(f"{section}.{key} is not set")
        return _deserialize(sub[key], type(sub[key]))

    def set(self, section: str, key: str, value: Any) -> None:
        sub: dict = self._data.setdefault(section, {})
        if sub.get(key) is not None:
            value = _deserialize(value, type(sub[key]))
        sub[key] = _serialize(value)
        self.save()


# ------------------------------------------------------------------ #
#                            Section Base                            #
# ------------------------------------------------------------------ #
class _Section:
    section: str

    def __init__(self, parent: Config) -> None:
        self.root = parent
        if not self.section:
            raise ValueError(f"section is not defined for {self}")

    def _get(self, key: str, default: T | Callable[[], Any]) -> T:
        return self.root.get(self.section, key, default)

    def _set(self, key: str, value: Any) -> None:
        self.root.set(self.section, key, value)


# ------------------------------------------------------------------ #
#                             App Section                            #
# ------------------------------------------------------------------ #
class AppConfig(_Section):
    section = "app"
    name = "Lightnovel Crawler"

    @cached_property
    def version(self) -> str:
        return (ROOT_DIR / "VERSION").read_text(encoding="utf8").strip()

    @cached_property
    def app_dir(self) -> Path:
        return APP_DIR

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
#                         Translator Section                         #
# ------------------------------------------------------------------ #
class TranslatorConfig(_Section):
    section = "translator"

    @cached_property
    def config_file(self) -> str:
        """Translator Config File.

        Path of the embedded translator's YAML config (providers, API keys, engines,
        routing). Managed through the translator dashboard; the file is created on
        first change. Default lives in the app data directory.
        """
        return str(APP_DIR / "translator.yml")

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
class CalibreConfig(_Section):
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
#                          Database Section                          #
# ------------------------------------------------------------------ #
class DatabaseConfig(_Section):
    section = "database"

    def __url(self) -> str:
        env_url = os.getenv("DATABASE_URL")
        sqlite_url = f"sqlite:///{(APP_DIR / 'sqlite.db').resolve().as_posix()}"
        return env_url or sqlite_url

    @property
    def url(self) -> Annotated[str, Sensitive]:
        """Database URL.

        Where the data is stored, such as `postgresql+psycopg://user:password@host:5432/lncrawl`.
        Default: `DATABASE_URL`, or an SQLite file in the data folder.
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


# ------------------------------------------------------------------ #
#                           Crawler Section                          #
# ------------------------------------------------------------------ #
class CrawlerConfig(_Section):
    section = "crawler"

    @cached_property
    def user_sources(self) -> Path:
        return APP_DIR / "sources"

    @cached_property
    def user_index_file(self) -> Path:
        """What a version before 4.15 downloaded. Only read to delete it."""
        return self.user_sources / "_index.json"

    @cached_property
    def synced_specs(self) -> Path:
        """Where the published declarative specs are downloaded to."""
        return APP_DIR / "sources-v2"

    @cached_property
    def bundled_specs(self) -> Path:
        """The published declarative specs as they were when this build was made."""
        return ROOT_DIR / "specs.zip"

    @cached_property
    def local_edits(self) -> Path:
        """Where the sources added or edited on this server are kept. No sync touches it."""
        return APP_DIR / "sources-local"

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
        self._set("archive_max_age", _at_least("archive_max_age", v, 0.0))

    @property
    def max_sessions_per_exit(self) -> int:
        """Requests Per Site.

        Requests to one site at a time from one address. More is faster, but gets blocked sooner.
        Default: `2`.
        """
        return self._get("max_sessions_per_exit", 2)

    @max_sessions_per_exit.setter
    def max_sessions_per_exit(self, v: int) -> None:
        self._set("max_sessions_per_exit", _at_least("max_sessions_per_exit", v, 1))

    @property
    def max_attempts(self) -> int:
        """Max Attempts.

        Tries for one page before giving up. Default: `5`.
        """
        return self._get("max_attempts", 5)

    @max_attempts.setter
    def max_attempts(self, v: int) -> None:
        self._set("max_attempts", _at_least("max_attempts", v, 1))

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
class BrowserConfig(_Section):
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
    def browser_driver(self) -> str:
        """Browser.

        `chrome`, `firefox`, or `auto` for the installed one, Chrome first. If one site refuses
        you, try the other. Default: `auto`.
        """
        return self._get("browser_driver", "auto")

    @browser_driver.setter
    def browser_driver(self, v: str) -> None:
        self._set("browser_driver", _one_of("browser_driver", v, ("auto", "firefox", "chrome")))

    @property
    def browser_mode(self) -> str:
        """Browser Window.

        `auto` starts hidden and opens a window only if that fails, `headless` never opens one,
        `headed` always does. Default: `auto`.
        """
        return self._get("browser_mode", "auto")

    @browser_mode.setter
    def browser_mode(self, v: str) -> None:
        self._set("browser_mode", _one_of("browser_mode", v, ("auto", "headed", "headless")))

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

        Address of an lncrawl-solver or FlareSolverr that answers challenges in place of the
        browser here, such as `http://solver:8191`. It must reach sites from the same IP address
        as this server. Blank uses the browser here.
        """
        return (self._get("solver_url", "") or os.getenv("SOLVER_URL") or "").strip().rstrip("/")

    @solver_url.setter
    def solver_url(self, v: str) -> None:
        from urllib.parse import urlsplit

        address = (v or "").strip()
        parts = urlsplit(address)
        if address and (parts.scheme not in ("http", "https") or not parts.hostname):
            raise ValueError("solver_url must start with http:// or https://, or be blank")
        self._set("solver_url", address)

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
        self._set("solve_timeout", _at_least("solve_timeout", v, 1.0))


# ------------------------------------------------------------------ #
#                           Proxy Section                            #
# ------------------------------------------------------------------ #
class ProxyConfig(_Section):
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
        self._set("max_rotations", _at_least("max_rotations", v, 0))

    @property
    def proxies(self) -> Annotated[list[ProxyExit], Hidden]:
        """The addresses crawler requests may leave from.

        Edited on its own screen rather than in this list, because each entry is a
        record. Falls back to the legacy `proxy_urls` string, or `PROXY_URLS` in the
        environment, when nothing structured has been saved yet.
        """
        legacy = self._get("proxy_urls", "") or os.getenv("PROXY_URLS") or ""
        # An empty stored list reads as "nothing saved here yet", so the legacy string
        # still imports: every property is round-tripped through its setter at startup,
        # which would otherwise write `[]` before the import ever ran.
        return proxy_tools.load(self._get("proxies", []) or None, legacy)

    @proxies.setter
    def proxies(self, v: Any) -> None:
        self._set("proxies", proxy_tools.dump(v))
        self._set("proxy_urls", "")


# ------------------------------------------------------------------ #
#                         Scheduler Section                          #
# ------------------------------------------------------------------ #
class SchedulerConfig(_Section):
    section = "crawler"

    @property
    def runner_concurrency(self) -> int:
        """Runner Concurrency.

        Crawl jobs that run at the same time. Default: `5`.
        """
        return self._get("runner_concurrency", 5)

    @runner_concurrency.setter
    def runner_concurrency(self, v: int) -> None:
        self._set("runner_concurrency", _at_least("runner_concurrency", v, 1))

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
    def disk_size_limit(self) -> int:
        """Disk Size Limit.

        Most space for downloaded novels, in bytes. `0` means no limit. Default: `0`.
        """
        mb = self._get("disk_size_limit_mb", 0)
        return mb * 1024 * 1024

    @disk_size_limit.setter
    def disk_size_limit(self, bytes_val: int) -> None:
        mb = None if bytes_val is None else bytes_val // (1024 * 1024)
        self._set("disk_size_limit_mb", mb)

    @property
    def scrubber_cooldown(self) -> int:
        """Scrubber Cooldown.

        Seconds between two cleanups. Default: `1800`.
        """
        return self._get("cleaner_cooldown", 30 * 60)

    @scrubber_cooldown.setter
    def scrubber_cooldown(self, v: int) -> None:
        self._set("cleaner_cooldown", v)


# ------------------------------------------------------------------ #
#                           Server Section                           #
# ------------------------------------------------------------------ #
class ServerConfig(_Section):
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
    def token_expiry(self) -> int:
        """Token Expiry.

        Minutes a sign-in stays valid. Default: `10080`, one week.
        """
        return self._get("token_expiry_minutes", lambda: 7 * 24 * 60)

    @token_expiry.setter
    def token_expiry(self, v: int) -> None:
        self._set("token_expiry_minutes", v)

    @property
    def session_max_lifetime(self) -> int:
        """Session Lifetime.

        Minutes after which a user has to sign in again, however active. `0` means never. Default:
        `43200`, 30 days.
        """
        return self._get("session_max_lifetime_minutes", lambda: 30 * 24 * 60)

    @session_max_lifetime.setter
    def session_max_lifetime(self, v: int) -> None:
        self._set("session_max_lifetime_minutes", v)

    @property
    def enable_browse_route(self) -> bool:
        """Enable Browse.

        An experiment. **Not safe to use.**
        """
        return self._get("enable_browse_route", False)

    @enable_browse_route.setter
    def enable_browse_route(self, v: bool) -> None:
        self._set("enable_browse_route", v)


# ------------------------------------------------------------------ #
#                            Mail Section                            #
# ------------------------------------------------------------------ #
class MailConfig(_Section):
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
class SponsorConfig(_Section):
    """What ties a tier to a sponsorship on GitHub.

    It is on once the three secrets are set. A user proves which GitHub account is theirs
    by signing in to the OAuth app, and the server reads who sponsors with the token.

    The OAuth app by itself lets users sign in to the server with GitHub.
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
        self._set("bookworm_amount", _at_least("bookworm_amount", v, 1))

    @property
    def collector_amount(self) -> int:
        """Collector Amount.

        Dollars a month that give the Collector tier. Default: `10`.
        """
        return int(self._get("collector_amount", 10))

    @collector_amount.setter
    def collector_amount(self, v: int) -> None:
        self._set("collector_amount", _at_least("collector_amount", v, 1))

    @property
    def scholar_amount(self) -> int:
        """Scholar Amount.

        Dollars a month that give the Scholar tier. Default: `20`.
        """
        return int(self._get("scholar_amount", 20))

    @scholar_amount.setter
    def scholar_amount(self, v: int) -> None:
        self._set("scholar_amount", _at_least("scholar_amount", v, 1))

    @property
    def sage_amount(self) -> int:
        """Sage Amount.

        Dollars a month that give the Sage tier. Default: `100`.
        """
        return int(self._get("sage_amount", 100))

    @sage_amount.setter
    def sage_amount(self, v: int) -> None:
        self._set("sage_amount", _at_least("sage_amount", v, 1))


# ------------------------------------------------------------------ #
#                   PythonLanguageServer Section                             #
# ------------------------------------------------------------------ #


class PythonLanguageServerConfig(_Section):
    section = "lsp"

    @property
    def enabled(self) -> bool:
        """Enable LSP.

        Code help for Python crawlers in the source editor. Needs the `lsp` extra. Off by default.
        """
        return self._get("enabled", False)

    @enabled.setter
    def enabled(self, v: bool) -> None:
        self._set("enabled", v)

    @property
    def host(self) -> str:
        """Host.

        Address to listen on in `tcp` mode. `0.0.0.0` lets other machines in. Default:
        `127.0.0.1`.
        """
        return self._get("host", "127.0.0.1")

    @host.setter
    def host(self, v: str) -> None:
        self._set("host", v)

    @property
    def port(self) -> int:
        """Port.

        `0` picks a free one. Default: `0`.
        """
        return self._get("port", 0)

    @port.setter
    def port(self, v: int) -> None:
        self._set("port", v)

    @property
    def max_sessions(self) -> int:
        """Max Sessions.

        Editors served at once. Each starts a process. Default: `3`.
        """
        return self._get("max_sessions", 3)

    @max_sessions.setter
    def max_sessions(self, v: int) -> None:
        self._set("max_sessions", v)

    @property
    def idle_timeout(self) -> int:
        """Idle Timeout.

        Seconds until an unused session is closed. Default: `1800`.
        """
        return self._get("idle_timeout", 1800)

    @idle_timeout.setter
    def idle_timeout(self, v: int) -> None:
        self._set("idle_timeout", v)
