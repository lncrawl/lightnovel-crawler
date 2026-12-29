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
    def db(self):
        """Database Settings."""
        return DatabaseConfig(self)

    @cached_property
    def crawler(self):
        """Crawler Settings."""
        return CrawlerConfig(self)

    @cached_property
    def server(self):
        """Server Settings."""
        return ServerConfig(self)

    @cached_property
    def mail(self):
        """Mail Settings."""
        return MailConfig(self)

    @cached_property
    def lsp(self):
        """LSP Server Settings."""
        return PythonLanguageServerConfig(self)

    @cached_property
    def translator(self):
        """Translator Settings."""
        return TranslatorConfig(self)

    @cached_property
    def calibre(self):
        """Calibre Conversion Settings."""
        return CalibreConfig(self)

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
        """Github Token.

        Github token for creating automatic pull requests for sources.
        You can get one from here: https://github.com/settings/personal-access-tokens
        """
        return self._get("github_token", "")

    @github_token.setter
    def github_token(self, v: str) -> None:
        self._set("github_token", v)

    @property
    def admin_email(self) -> str:
        """Admin Email.

        Sign-in email for the built-in administrator account (for example in the web interface).
        The default is `"admin"`.
        """
        return self._get("admin_email", DEFAULT_ADMIN_USERNAME)

    @admin_email.setter
    def admin_email(self, v: str) -> None:
        self._set("admin_email", v)

    @property
    def admin_password(self) -> Annotated[str, Sensitive]:
        """Admin Password.

        Password for the built-in administrator. Defaults to `"admin"`; choose a strong password
        on any shared or public setup. The desktop app signs you in by itself and does not take
        the default.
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

        Master switch for the whole translation feature. When off, translation jobs cannot be
        started and the reader serves original content only; the translator admin dashboard stays
        available so engines can still be configured. Enabled by default.
        """
        return self._get("enabled", True)

    @enabled.setter
    def enabled(self, v: bool) -> None:
        self._set("enabled", bool(v))

    @property
    def request_timeout(self) -> int:
        """Translator Request Timeout (seconds).

        Maximum time to wait for a single translate request. Chapter translation can take
        minutes on slow/local engines, so keep this high. Default is 900 (15 minutes).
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
        """Ebook Convert Command.

        Name (or full path) of Calibre's `ebook-convert` executable used for local
        conversion of EPUB into other formats. Default is `ebook-convert`.
        """
        return self._get("command", "ebook-convert")

    @command.setter
    def command(self, v: str) -> None:
        self._set("command", v)

    @property
    def api_enabled(self) -> bool:
        """Enable Calibre API Service.

        When true, conversions are first attempted through a remote `ebook-convert-api`
        service (see `api_url`) instead of requiring Calibre to be installed locally.
        Off by default.
        """
        return self._get("api_enabled", False)

    @api_enabled.setter
    def api_enabled(self, v: bool) -> None:
        self._set("api_enabled", v)

    @property
    def api_url(self) -> str:
        """Calibre API URL.

        Base URL of the `ebook-convert-api` service (no trailing slash). When running the
        full docker compose stack use `http://calibre-api:8000`; for a host-mapped service
        the default is `http://localhost:8182`.
        """
        return self._get("api_url", "http://localhost:8182").rstrip("/")

    @api_url.setter
    def api_url(self, v: str) -> None:
        self._set("api_url", v)

    @property
    def api_fallback_to_local(self) -> bool:
        """Fallback to Local on API Failure.

        When the API service is enabled but a conversion through it fails, fall back to
        running the local `ebook-convert` command. Disable to fail the conversion outright
        instead of retrying locally. Enabled by default.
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

        Where the app stores its data. If you omit this, it looks for a standard database
        environment variable first, then uses a small file-based database in your app data folder.

        Examples:
        - `sqlite:////full/path/to/sqlite.db`
        - `postgresql+psycopg://pguser:pgpass@postgres:5432/lncrawl`
        - `mysql+pymysql://user:password@mysql:3306/lncrawl`
        """
        return self._get("url", self.__url)

    @url.setter
    def url(self, v: str) -> None:
        self._set("url", v)

    @property
    def pool_size(self) -> int:
        """Connection Pool Size.

        How many database connections the app keeps ready at once. Higher can help under load.
        Default is `10`.
        """
        return self._get("pool_size", 10)

    @pool_size.setter
    def pool_size(self, v: int) -> None:
        self._set("pool_size", v)

    @property
    def pool_timeout(self) -> int:
        """Pool Connection Timeout.

        How many seconds to wait for a free database connection before giving up.
        Default is `30`.
        """
        return self._get("pool_timeout", 30)

    @pool_timeout.setter
    def pool_timeout(self, v: int) -> None:
        self._set("pool_timeout", v)

    @property
    def pool_recycle(self) -> int:
        """Pool Recycle Interval.

        After this many seconds, an old connection is replaced with a fresh one so dropped or idle
        links do not cause errors. Default is one hour (`3600`).
        """
        return self._get("pool_recycle", 3600)

    @pool_recycle.setter
    def pool_recycle(self, v: int) -> None:
        self._set("pool_recycle", v)

    @property
    def connect_timeout(self) -> int:
        """Database Connect Timeout.

        How long to wait when first connecting to the database, in seconds. Default is `10`.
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
    def can_use_browser(self) -> bool:
        """Browser Crawling.

        Allow crawlers to drive a real browser for sites that need JavaScript. Turn off if you want
        to avoid browser automation entirely. On by default.
        """
        return self._get("can_use_browser", True)

    @can_use_browser.setter
    def can_use_browser(self, v: bool) -> None:
        self._set("can_use_browser", v)

    @property
    def generic_fallback(self) -> bool:
        """Guess Unsupported Sites.

        When a link belongs to a site with no crawler, try to read it anyway. Off by default.

        First it looks for a known site that works the same way, such as the original of a mirror,
        and reads the new one like that. This takes up to a minute for the first novel of a site.
        If there is none, it guesses the page structure.

        A guess is not a source. It reads the chapter text reliably, but the chapter *list* is
        inferred, and a site that hides part of its list behind a button or spreads it over
        several pages will produce a book that is quietly missing chapters. Results say how
        much confidence to place in them and what could not be accounted for — read that
        before trusting the download.
        """
        return self._get("generic_fallback", False)

    @generic_fallback.setter
    def generic_fallback(self, v: bool) -> None:
        self._set("generic_fallback", v)

    @property
    def fetch_search_results(self) -> bool:
        """Fetch Novels Found By Search.

        After a search by title, also fetch the details and the chapter list of every novel it
        found. Off by default.

        Each of them is added to the Novels page for everyone, and one search can find hundreds.
        With this off, a search only lists what it found, and a novel is added once somebody
        chooses to fetch it.
        """
        return self._get("fetch_search_results", False)

    @fetch_search_results.setter
    def fetch_search_results(self, v: bool) -> None:
        self._set("fetch_search_results", v)

    @property
    def browser_mode(self) -> str:
        """Challenge Solver Window.

        Whether the browser shows a window while it answers a challenge: `auto`, `headless`,
        or `headed`. Default is `auto`.

        `auto` starts hidden and opens a window only if that fails, so a challenge nothing can
        answer on its own arrives in front of you instead of failing quietly — and it waits
        longer once it is visible, because somebody is there to finish it. Some sites
        only let you through once you have clicked a box in it. `auto` also stays hidden wherever
        no window could be seen, such as a server or a container, so it is safe to leave set.

        `headless` never opens a window, and a challenge that needs one simply fails. `headed`
        opens one every time, including for the challenges that would have cleared hidden.
        """
        return self._get("browser_mode", "auto")

    @browser_mode.setter
    def browser_mode(self, v: str) -> None:
        self._set("browser_mode", _one_of("browser_mode", v, ("auto", "headed", "headless")))

    @property
    def browser_tick(self) -> bool:
        """Tick The Box Of A Challenge.

        Let the hidden browser press the "Verify you are human" box when a challenge shows it and
        waits. Some sites show that box to every visitor from a server, a VPN or a proxy, and
        without this only a person at a window can pass them. On by default.

        Only Chrome does it. Nothing is worked out in place of the site's check: the browser
        runs it as it does for anyone, and the box is pressed. Turn it off if you want a person
        to answer every such box.
        """
        return self._get("browser_tick", True)

    @browser_tick.setter
    def browser_tick(self, v: bool) -> None:
        self._set("browser_tick", bool(v))

    @property
    def app_name(self) -> str:
        """Crawler Name.

        The name the crawler gives at a site that challenges every browser and lets in a program
        that says what it is. It is used only after such a challenge, in a plain request that
        sends nothing a browser sends. Default is `lncrawl`. Leave it blank to never ask that way.

        It may not look like a browser (`Mozilla`, `Chrome/126`) or name a crawler that sites
        check by address, such as Googlebot. Words like `bot` or `crawler` are allowed, but some
        sites challenge a name for holding one.
        """
        return self._get("app_name", "lncrawl")

    @app_name.setter
    def app_name(self, name: str) -> None:
        from scraper.config import checked_name

        # Here, so that the settings page says what is wrong with it. The scraper would only
        # say so when the next crawler is built, for every source at once.
        self._set("app_name", checked_name((name or "").strip()))

    @property
    def browser_driver(self) -> str:
        """Challenge Solver Browser.

        Which browser answers a challenge: `firefox`, `chrome`, or `auto` to use whichever one
        is installed, preferring Chrome. Default is `auto`.

        Whichever browser solves also decides what every later request has to look like, because
        a clearance is only valid for the fingerprint it was earned under. The two clear about
        equally well but disagree on which sites, so if one particular site refuses you, naming
        the other browser here is worth trying.
        """
        return self._get("browser_driver", "auto")

    @browser_driver.setter
    def browser_driver(self, v: str) -> None:
        self._set("browser_driver", _one_of("browser_driver", v, ("auto", "firefox", "chrome")))

    @property
    def solver_url(self) -> str:
        """Challenge Solver Service.

        The address of a service that answers challenges in place of a browser installed here,
        such as `http://solver:8191`. Blank by default, which uses the browser of this machine.

        The service is lncrawl-solver, or anything else that speaks FlareSolverr's interface. It
        opens the page in a Chrome of its own, through the same proxy as the request, and hands
        back what the site gave it. Use it where no Chrome is installed beside lncrawl, as in the
        Docker image.

        It has to leave by the same address as lncrawl does, so run it on the same machine or
        behind the same router. A site lets in only the address that passed its challenge. While
        this is set, the browser settings above are the service's to decide, and no window opens
        on this machine.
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
        """Challenge Solver Service Token.

        The token the solver service asks for, if it was started with one. Blank by default.
        """
        return self._get("solver_token", "") or os.getenv("SOLVER_API_TOKEN") or ""

    @solver_token.setter
    def solver_token(self, v: str) -> None:
        self._set("solver_token", (v or "").strip())

    @property
    def impersonate(self) -> str:
        """Browser Fingerprint.

        Which browser every request should present itself as, for example `chrome` or `firefox`.
        Leave blank to let the scraper choose. Enabling browser crawling pins this to whichever
        browser solves challenges, because a challenge solved in one is only valid for requests
        that still look like it. Set this if you would rather keep a different fingerprint
        everywhere.
        """
        return self._get("impersonate", "")

    @impersonate.setter
    def impersonate(self, name: str) -> None:
        self._set("impersonate", name)

    @property
    def max_sessions_per_exit(self) -> int:
        """Concurrent Requests Per Site.

        How many requests may be in flight to one site from one address at a time. Raising this
        makes a crawl faster and also makes it look less like a person, which is what the sites
        that block us are measuring. Default is `2`.
        """
        return self._get("max_sessions_per_exit", 2)

    @max_sessions_per_exit.setter
    def max_sessions_per_exit(self, v: int) -> None:
        self._set("max_sessions_per_exit", _at_least("max_sessions_per_exit", v, 1))

    @property
    def max_attempts(self) -> int:
        """Attempts Per Request.

        How many times one page is tried before the crawl gives up on it, counted across every
        method available. Default is `5`.
        """
        return self._get("max_attempts", 5)

    @max_attempts.setter
    def max_attempts(self, v: int) -> None:
        self._set("max_attempts", _at_least("max_attempts", v, 1))

    @property
    def max_rotations(self) -> int:
        """Addresses Per Request.

        How many different proxy addresses one page may be retried from. Kept small on purpose:
        when a site is refusing a page for a reason other than the address, changing address
        repeatedly just spends the whole proxy pool on one page. Default is `2`.
        """
        return self._get("max_rotations", 2)

    @max_rotations.setter
    def max_rotations(self, v: int) -> None:
        self._set("max_rotations", _at_least("max_rotations", v, 0))

    @property
    def solve_timeout(self) -> float:
        """Challenge Solve Timeout.

        How long, in seconds, the browser may spend clearing a single site's challenge before it
        is treated as a failure. Default is `90`.
        """
        return self._get("solve_timeout", 90.0)

    @solve_timeout.setter
    def solve_timeout(self, v: float) -> None:
        self._set("solve_timeout", _at_least("solve_timeout", v, 1.0))

    @property
    def use_archive(self) -> bool:
        """Read From The Web Archive.

        Allow pages to be served from the Wayback Machine when the site itself will not give them
        up. This is what can rescue a novel from a site that has gone down for good, and it trades
        freshness for reach: with this on, the *first* visit to every site goes to a snapshot
        rather than to the site. Off by default.
        """
        return self._get("use_archive", False)

    @use_archive.setter
    def use_archive(self, v: bool) -> None:
        self._set("use_archive", v)

    @property
    def archive_max_age(self) -> float:
        """Web Archive Maximum Age.

        How old, in seconds, an archived snapshot may be and still be used. `0` accepts a snapshot
        of any age, which is the right answer for a site that no longer exists. Only has an effect
        when reading from the web archive is on. Default is `0`.
        """
        return self._get("archive_max_age", 0.0)

    @archive_max_age.setter
    def archive_max_age(self, v: float) -> None:
        self._set("archive_max_age", _at_least("archive_max_age", v, 0.0))

    @property
    def allow_private_addresses(self) -> bool:
        """Allow Crawling This Machine And Its Network.

        Normally the crawler refuses any address that is not on the public internet, such as
        `localhost` or another machine on the same network, also when a page redirects to one.
        On a shared server this stops a user from reading the server's own services through the
        crawler. Turn it on only when you are the only user and need to crawl a site on your own
        network, or when your VPN or DNS answers every name with a private address. Off by
        default.

        An HTTP or SOCKS proxy looks up the names of sites itself, so the crawler cannot see
        when a name leads to the network of the proxy. If you run such a proxy for a shared
        server, set the proxy to refuse private addresses. Tor already does.
        """
        return self._get("allow_private_addresses", False)

    @allow_private_addresses.setter
    def allow_private_addresses(self, v: bool) -> None:
        self._set("allow_private_addresses", v)

    @property
    def ignore_images(self) -> bool:
        """Ignore Images When Crawling.

        Skip pictures and other images while downloading chapters to save space and time. Off by
        default.
        """
        return self._get("ignore_images", False)

    @ignore_images.setter
    def ignore_images(self, v: bool) -> None:
        self._set("ignore_images", v)

    @property
    def auto_artifacts(self) -> bool:
        """Auto Create Artifacts.

        Build an e-book automatically when a full novel download, a fetch-latest job or a full
        translation finishes. This applies to every user of the server. Turn it off to only
        build e-books when somebody asks for them. On by default.
        """
        return self._get("auto_artifacts", True)

    @auto_artifacts.setter
    def auto_artifacts(self, v: bool) -> None:
        self._set("auto_artifacts", v)

    @property
    def runner_concurrency(self) -> int:
        """Runner Concurrency.

        How many crawl jobs may run at the same time. Default is `5`.
        """
        return self._get("runner_concurrency", 5)

    @runner_concurrency.setter
    def runner_concurrency(self, v: int) -> None:
        self._set("runner_concurrency", _at_least("runner_concurrency", v, 1))

    @property
    def runner_cooldown(self) -> int:
        """Runner Cooldown.

        Short pause in seconds between scheduler checks so the system is not constantly busy.
        Default is `1`.
        """
        return self._get("runner_cooldown", 1)

    @runner_cooldown.setter
    def runner_cooldown(self, v: int) -> None:
        self._set("runner_cooldown", v)

    @property
    def disk_size_limit(self) -> int:
        """Disk Size Limit.

        Cap on how much disk space downloaded novels may use, measured in bytes. Zero means no limit.
        Default is `0`.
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

        Minimum time in seconds between background cleanup passes. Default is half an hour
        (`1800` seconds).
        """
        return self._get("cleaner_cooldown", 30 * 60)

    @scrubber_cooldown.setter
    def scrubber_cooldown(self, v: int) -> None:
        self._set("cleaner_cooldown", v)

    @property
    def runner_reset_interval(self) -> int:
        """Runner Reset Interval.

        How often the scheduler checks for stuck jobs, in seconds. Jobs whose claim has been held
        longer than this interval are cancelled so they can be retried. Default is four hours
        (`14400`).
        """
        return self._get("runner_reset_interval", 4 * 3600)

    @runner_reset_interval.setter
    def runner_reset_interval(self, v: int) -> None:
        self._set("runner_reset_interval", v)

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

    @property
    def enable_proxy(self) -> bool:
        """Enable Proxy.

        When enabled, crawler requests leave through the addresses on the Proxies
        screen. Disable to send everything direct without having to remove them.
        Enabled by default.
        """
        return self._get("enable_proxy", True)

    @enable_proxy.setter
    def enable_proxy(self, v: bool) -> None:
        self._set("enable_proxy", v)

    @property
    def allow_fallback_on_proxy_miss(self) -> bool:
        """Use a Direct Connection Alongside the Proxies.

        Adds this machine's own address to the list of ways out, so a crawl still
        works when a proxy will not carry it. It is not kept back for emergencies,
        despite the name it used to have: the scraper leaves by the best kind of
        address it has, and a direct connection outranks Tor and datacenter proxies.
        With only those configured, requests leave from this machine until something
        refuses one, and the proxy is what the retry moves to. Residential, ISP and
        mobile exits outrank a direct connection and are used ahead of it.

        Turn this off to keep every request on the proxies.
        """
        return self._get("allow_fallback_on_proxy_miss", True)

    @allow_fallback_on_proxy_miss.setter
    def allow_fallback_on_proxy_miss(self, v: bool) -> None:
        self._set("allow_fallback_on_proxy_miss", v)


# ------------------------------------------------------------------ #
#                           Server Section                           #
# ------------------------------------------------------------------ #
class ServerConfig(_Section):
    section = "server"

    @property
    def base_url(self) -> str:
        """Server Base URL.

        The address users and other services should use to reach the app (no trailing slash).
        Important for correct links and sign-in redirects. Local default is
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
        """JWT Token Expiry.

        How long a sign-in stays valid, in minutes. Default is one week (`10080` minutes).
        """
        return self._get("token_expiry_minutes", lambda: 7 * 24 * 60)

    @token_expiry.setter
    def token_expiry(self, v: int) -> None:
        self._set("token_expiry_minutes", v)

    @property
    def session_max_lifetime(self) -> int:
        """Maximum Session Lifetime.

        Absolute cap on how long a single sign-in can be kept alive by refreshing,
        in minutes, regardless of activity. Once passed the client must sign in again.
        Set to `0` to disable the cap. Default is 30 days (`43200` minutes).
        """
        return self._get("session_max_lifetime_minutes", lambda: 30 * 24 * 60)

    @session_max_lifetime.setter
    def session_max_lifetime(self, v: int) -> None:
        self._set("session_max_lifetime_minutes", v)

    @property
    def enable_browse_route(self) -> bool:
        """Enable Browse.

        This is just a proof-of-concept implementation. Not safe to use.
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
        """Enable SMTP Sending.

        Set to true to allow the server to send outbound emails (OTP, password reset,
        invitations, job notifications). When false all outbound mail is silently skipped —
        useful for local development or when only the IMAP inbox listener is needed.
        """
        return self._get("smtp_enabled", False)

    @smtp_enabled.setter
    def smtp_enabled(self, v: bool) -> None:
        self._set("smtp_enabled", v)

    @property
    def smtp_server(self) -> str:
        """SMTP Server.

        Host name or IP of the machine that sends your email. `localhost` is common when testing
        with a local mail catcher.
        """
        return self._get("smtp_server", "localhost")

    @smtp_server.setter
    def smtp_server(self, v: str) -> None:
        self._set("smtp_server", v)

    @property
    def smtp_port(self) -> int:
        """SMTP Port.

        Network port for mail submission. `1025` matches many simple local test setups; production
        often uses `587` or `465`.
        """
        return self._get("smtp_port", 1025)

    @smtp_port.setter
    def smtp_port(self, v: int) -> None:
        self._set("smtp_port", v)

    @property
    def smtp_username(self) -> str:
        """SMTP Username.

        Login name for your mail provider, if it requires authentication. Leave empty when the
        server does not ask for a user.
        """
        return self._get("smtp_username", "")

    @smtp_username.setter
    def smtp_username(self, v: str) -> None:
        self._set("smtp_username", v)

    @property
    def smtp_password(self) -> Annotated[str, Sensitive]:
        """SMTP Password.

        Password that goes with the mail login, when your provider needs one. Leave empty if not
        required.
        """
        return self._get("smtp_password", "")

    @smtp_password.setter
    def smtp_password(self, v: str) -> None:
        self._set("smtp_password", v)

    @property
    def smtp_sender(self) -> str:
        """SMTP Sender Address.

        The From address recipients see, for example `no-reply@example.com`. Some providers
        require this to match an allowed sender.
        """
        return self._get("smtp_sender", "")

    @smtp_sender.setter
    def smtp_sender(self, v: str) -> None:
        self._set("smtp_sender", v)

    @property
    def smtp_starttls(self) -> bool:
        """SMTP Use TLS.

        Set to true to upgrade a plain connection to TLS via the STARTTLS command after
        the initial server greeting.
        """
        return self._get("smtp_starttls", True)

    @smtp_starttls.setter
    def smtp_starttls(self, v: bool) -> None:
        self._set("smtp_starttls", v)

    @property
    def imap_enabled(self) -> bool:
        """Enable IMAP Inbox Listener.

        When true the server listens for incoming emails via IMAP IDLE and automatically
        sends an invitation to any sender who is not yet a registered user. Requires
        `imap_username` and `imap_password` to be set.

        If both `smtp_enabled` and `imap_enabled` are true, SMTP handles outbound mail
        and IMAP handles inbound mail — the recommended full-service setup.
        """
        return self._get("imap_enabled", False)

    @imap_enabled.setter
    def imap_enabled(self, v: bool) -> None:
        self._set("imap_enabled", v)

    @property
    def imap_server(self) -> str:
        """IMAP Server.

        Host name or IP of the IMAP server. `localhost` is the default for a local
        ProtonMail Bridge or similar proxy.
        """
        return self._get("imap_server", "localhost")

    @imap_server.setter
    def imap_server(self, v: str) -> None:
        self._set("imap_server", v)

    @property
    def imap_port(self) -> int:
        """IMAP Port.

        Network port for the IMAP server. `1143` is the default port used by the local
        ProtonMail Bridge.
        """
        return self._get("imap_port", 1143)

    @imap_port.setter
    def imap_port(self, v: int) -> None:
        self._set("imap_port", v)

    @property
    def imap_username(self) -> str:
        """IMAP Username.

        Login name for the IMAP server. When using ProtonMail Bridge this is usually
        the same credential used for SMTP.
        """
        return self._get("imap_username", "")

    @imap_username.setter
    def imap_username(self, v: str) -> None:
        self._set("imap_username", v)

    @property
    def imap_password(self) -> Annotated[str, Sensitive]:
        """IMAP Password.

        Password for the IMAP login. Treated as sensitive and redacted in the admin API.
        """
        return self._get("imap_password", "")

    @imap_password.setter
    def imap_password(self, v: str) -> None:
        self._set("imap_password", v)

    @property
    def imap_folder(self) -> str:
        """IMAP Folder.

        Mailbox folder to monitor for new messages.
        """
        return self._get("imap_folder", "INBOX")

    @imap_folder.setter
    def imap_folder(self, v: str) -> None:
        self._set("imap_folder", v)

    @property
    def imap_starttls(self) -> bool:
        """IMAP Use TLS.

        Set to true to upgrade a plain connection to TLS via the STARTTLS command after
        the initial server greeting.
        """
        return self._get("imap_starttls", True)

    @imap_starttls.setter
    def imap_starttls(self, v: bool) -> None:
        self._set("imap_starttls", v)


# ------------------------------------------------------------------ #
#                   PythonLanguageServer Section                             #
# ------------------------------------------------------------------ #


class PythonLanguageServerConfig(_Section):
    section = "lsp"

    @property
    def enabled(self) -> bool:
        """LSP Server Enabled.

        Start a python-lsp-server process alongside the web server so editors
        can connect for code intelligence on crawler sources. Requires the
        `lsp` optional dependency to be installed. Off by default.
        """
        return self._get("enabled", False)

    @enabled.setter
    def enabled(self, v: bool) -> None:
        self._set("enabled", v)

    @property
    def host(self) -> str:
        """LSP Server Host.

        Address the language server binds to. Use `127.0.0.1` (default) to
        allow only local connections, or `0.0.0.0` to accept remote clients.
        Only applies to `tcp` mode; WebSocket mode always binds all interfaces.
        """
        return self._get("host", "127.0.0.1")

    @host.setter
    def host(self, v: str) -> None:
        self._set("host", v)

    @property
    def port(self) -> int:
        """LSP Server Port.

        Network port for the language server. Setting it to 0 will choose
        a random free port. Default is `0`.
        """
        return self._get("port", 0)

    @port.setter
    def port(self, v: int) -> None:
        self._set("port", v)

    @property
    def max_sessions(self) -> int:
        """LSP Max Simultaneous Sessions.

        Maximum number of pylsp processes that may run at the same time.
        Each WebSocket connection spawns one process, so this is effectively
        the concurrent-user cap for the language server. Default is `3`.
        """
        return self._get("max_sessions", 3)

    @max_sessions.setter
    def max_sessions(self, v: int) -> None:
        self._set("max_sessions", v)

    @property
    def idle_timeout(self) -> int:
        """LSP Idle Timeout (seconds).

        Seconds of inactivity after which an LSP session is automatically
        closed. Activity is defined as any message in either direction.
        Default is `1800` (30 minutes).
        """
        return self._get("idle_timeout", 1800)

    @idle_timeout.setter
    def idle_timeout(self, v: int) -> None:
        self._set("idle_timeout", v)
