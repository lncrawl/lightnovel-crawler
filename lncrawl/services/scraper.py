from __future__ import annotations

from importlib import util
import logging
import math
import threading
from typing import TYPE_CHECKING, Any

from scraper import BROWSER_MODES, extract_base, pick_chromium, pick_firefox
from scraper.browser import has_display

from .. import profiles
from ..context import ctx
from ..exceptions import ServerErrors
from ..utils import proxy_tools
from ..utils.platforms import Platform
from ..utils.proxy_tools import ProxyExit, ProxyKind

if TYPE_CHECKING:
    from scraper import (
        BrowserSolver,
        ExitSpec,
        Memory,
        OriginProfile,
        Remedy,
        Scraper,
        ScraperConfig,
        SharedState,
        SolveResult,
    )

logger = logging.getLogger(__name__)

# Seconds that a person gets to pass the check of a site
PERSON_TIMEOUT = 300.0

# Pictures per second to ask of a host that is not known to mind
IMAGE_RATE_LIMIT = 5.0

# The most to read from an address that any user can choose
MAX_UNTRUSTED_BYTES = 4 * 1024 * 1024


class ScraperService:
    """The only place a `Scraper` is constructed.

    Everything keyed by origin — the pacing clock, the held address, the identity built
    on it, the referrer chain and what has been learned — lives in one process-wide
    `SharedState`, because those describe the *site* rather than any one crawler. Two
    crawlers with separate state do not look like one visitor going faster; they look
    like two who contradict each other, and each flush of a second `Memory` over the
    same file erases what the first learned.

    Three traffic shapes, and they genuinely differ. Crawl traffic is paced, remembered
    and routed through the configured exits, and it is worth being patient with because
    the session goes on to fetch a book. A probe — the search fan-out — asks one question
    of many sites at once and throws every session away, so patience there buys nothing
    and costs the caller its deadline. Non-crawl traffic — our own Calibre and translator
    APIs, the GitHub source index, favicons — neither waits nor remembers.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._memory: Memory | None = None
        self._state: SharedState | None = None
        self._plain: Scraper | None = None
        self._solver: BrowserSolver | None = None
        self._solver_ready = False
        self._no_browser = ""
        self._image_hosts: set[str] = set()

    # ------------------------------------------------------------------------- #
    # Configuration
    # ------------------------------------------------------------------------- #

    def _exits(self) -> list[ExitSpec]:
        """Hand `proxy.proxies` to the scraper as its exit list."""
        from scraper import ExitKind, ExitSpec, TorPoolSpec

        if not ctx.config.proxy.enable_proxy:
            return []

        exits: list[ExitSpec] = []
        for proxy in ctx.config.proxy.proxies:
            if not proxy.enabled:
                continue
            if proxy.kind is ProxyKind.torpool:
                exits.append(
                    TorPoolSpec(
                        url=proxy.url,
                        api_url=proxy.api_url,
                        token=proxy.token,
                        label=proxy.label,
                    )
                )
            else:
                exits.append(
                    ExitSpec(
                        url=proxy.url,
                        kind=ExitKind(proxy.kind.value),
                        label=proxy.label,
                    )
                )

        if exits and ctx.config.proxy.allow_fallback_on_proxy_miss:
            exits.append(ExitSpec(url="", kind=ExitKind.DIRECT, label="direct"))
        return exits

    @property
    def solver(self) -> BrowserSolver | None:
        """The one browser this process will drive, or None.

        One instance because solving serialises on the solver's own lock: two headed
        browsers sharing a profile directory corrupt it, and that profile is what carries
        the accumulated history a solve depends on.

        Gated on a browser actually being installed as well as on the setting. The
        setting defaults to on and an image need not ship a browser, and a solver that
        cannot launch spends the whole solve timeout per challenged origin before
        reporting the timeout as though the site had blocked us.
        """
        with self._lock:
            # A resolved `None` means "no browser here", which is not the same as "not
            # asked yet" — so the answer is cached with a flag rather than by its value.
            if not self._solver_ready:
                self._solver = self._build_solver()
                self._solver_ready = True
            return self._solver

    @property
    def no_browser(self) -> str:
        """Why there is no browser to answer a challenge with, and what to do about it.

        Empty when there is one. Worded for the reader of a failed job, who cannot see the
        log and could only guess between a setting and a missing program.
        """
        with self._lock:
            return "" if self.solver else self._no_browser

    def advice(self, remedy: Remedy, unavailable: bool) -> str:
        """How to get to a browser, or a person to the check, with what is set up here.

        For `core.diagnosis.describe`, which has general words where this has none. *unavailable*
        is whether the browser that is set up could not be used.
        """
        from scraper import FlareSolverrSolver, Remedy

        if remedy is Remedy.BROWSER and self.no_browser:
            return self.no_browser
        solver = self.solver
        service = isinstance(solver, FlareSolverrSolver)
        if remedy is Remedy.BROWSER and unavailable:
            if service:
                return (
                    "Check that the solver service runs, and that Solver Service in the browser"
                    " settings has its address."
                )
            return (
                "Check that the browser starts on the computer where lncrawl runs, or choose"
                " another one under Browser in the browser settings."
            )
        if remedy is not Remedy.PERSON or solver is None:
            return ""
        if service:
            if solver.interactive:
                return (
                    "A person may get past the check in the window of the solver service. Try again,"
                    " and pass it there."
                )
            return (
                "A person may get past the check in a window of the solver service. An"
                " lncrawl-solver has one when it is started with SOLVER_WINDOW=1."
            )
        if solver.interactive:
            return (
                "A person may get past the check in the window that opens for it on the computer"
                " where lncrawl runs. Try again, and pass it there."
            )
        return ""

    def _build_solver(self) -> BrowserSolver | None:
        self._no_browser = ""
        if not ctx.config.browser.can_use_browser:
            logger.info("Browser crawling is disabled in the configuration")
            self._no_browser = "Browser Crawling is off. Turn it on in the browser settings."
            return None

        # Normalised: an unrecognised value here would silently mean "firefox"
        wanted = (ctx.config.browser.browser_driver or "").strip().lower()
        if wanted not in ("auto", "firefox", "chrome"):
            logger.warning("Unknown browser_driver %r; using auto", wanted)
            wanted = "auto"

        # Chrome on a desktop comes before a service. Measured on ten sites with a check: hidden
        # Chrome on Windows passed all of them, and the one in the solver's container passed one.
        # It also opens its window in front of whoever started the crawl.
        chromium = pick_chromium() if wanted in ("auto", "chrome") else None
        address = ctx.config.browser.solver_url
        if address and not (chromium and has_display()):
            from scraper import FlareSolverrSolver

            try:
                return FlareSolverrSolver(address, token=ctx.config.browser.solver_token)
            except ValueError:
                # Written straight into config.json or the environment, past the setter
                logger.warning("The solver service address in the settings is not a web address")
                self._no_browser = (
                    "Solver Service is not a web address."
                    " Correct it in the browser settings, or clear it to use a browser installed here."
                )
                return None

        # The image has no browser, and one installed in a container is gone with its next update
        if Platform.docker and not (pick_chromium() or pick_firefox()):
            logger.info("No solver service is set; challenges will not be solved")
            self._no_browser = (
                "The Docker image has no browser. Start a solver service beside it, and enter its"
                " address as Solver Service in the browser settings."
            )
            return None

        # Normalised for the same reason: the scraper rejects an unknown mode outright,
        # and a value written straight into config.json never passed the setter
        mode = (ctx.config.browser.browser_mode or "").strip().lower()
        if mode not in BROWSER_MODES:
            logger.warning("Unknown browser_mode %r; using auto", mode)
            mode = "auto"

        # Chrome first. It takes a pipe, where Firefox is driven over a WebSocket and offers
        # nothing else, so Firefox alone needs a package that may be missing.
        if wanted in ("auto", "chrome"):
            if chromium:
                from scraper import CdpSolver

                return CdpSolver(
                    executable=chromium,
                    mode=mode,
                    args=["--test-type"],
                    # Only the hidden browser. A window that opens for a person is left to them.
                    tick=ctx.config.browser.browser_tick,
                )
            if wanted == "chrome":
                logger.info("No Chrome executable found; challenges will not be solved")
                self._no_browser = (
                    "Browser is set to chrome, and Chrome is not installed."
                    " Install it and restart lncrawl, or choose auto in the browser settings."
                )
                return None

        firefox = pick_firefox()
        if firefox and util.find_spec("websockets"):
            from scraper import BidiSolver

            return BidiSolver(executable=firefox, mode=mode)

        if firefox:
            logger.info("The websockets package is missing; challenges will not be solved")
            if wanted == "firefox":
                self._no_browser = (
                    "Browser is set to firefox, and the Python package websockets"
                    " that Firefox needs is missing. Install it and restart lncrawl, or choose auto"
                    " in the browser settings."
                )
            else:
                self._no_browser = (
                    "Firefox is installed, but the Python package websockets that it needs is missing,"
                    " and Chrome is not installed. Install websockets or Chrome and restart lncrawl."
                )
            return None

        logger.info("No browser executable found; challenges will not be solved")
        if wanted == "firefox":
            self._no_browser = (
                "Browser is set to firefox, and Firefox is not installed."
                " Install it and restart lncrawl, or choose auto in the browser settings."
            )
        else:
            self._no_browser = (
                "No browser is installed where lncrawl runs."
                " Install Chrome or Firefox there and restart lncrawl."
            )
        return None

    def _crawl_settings(self) -> dict[str, Any]:
        """The settings that describe crawl traffic, shared state included."""
        crawler = ctx.config.crawler
        settings: dict[str, Any] = {
            "exits": self._exits(),
            "data_dir": profiles.current() / "scraper",
            "browser": self.solver,
            # lncrawl crawls a curated list of novel sites, not an open frontier, so
            # AI-labyrinth decoys are not its threat model and a false positive costs a
            # job for no corresponding gain.
            "guard_topic": False,
            "max_sessions_per_exit": crawler.max_sessions_per_exit,
            "max_attempts": crawler.max_attempts,
            "max_rotations": ctx.config.proxy.max_rotations,
            "solve_timeout": ctx.config.browser.solve_timeout,
            "archive": crawler.use_archive,
            "archive_max_age": crawler.archive_max_age,
            # The addresses come from whoever is using the app: a novel URL, or a link on a
            # page. On a server that is other people, and without this one of them could
            # read this machine's own services through it.
            # Only crawl traffic. Our own Calibre and translator APIs are meant to be on
            # this network, and they go through the plain config.
            "public_only": not crawler.allow_private_addresses,
        }
        if crawler.impersonate:
            settings["impersonate"] = crawler.impersonate
        name = self._app_name()
        if name:
            settings["app_name"] = name
        return settings

    @staticmethod
    def _app_name() -> str:
        """The name to give at a site that challenges every browser, or none.

        A value written straight into config.json never passed the setter, and the scraper
        refuses a bad one while a crawler is being built, for every source at once.
        """
        from scraper.config import checked_name

        try:
            return checked_name(ctx.config.crawler.app_name, warn=False)
        except ValueError as error:
            logger.warning(f"The crawler name in the settings is not used: {error}")
            return ""

    def _crawl_config(
        self,
        *,
        parser: str | None = None,
        warmup: bool = True,
        raise_for_status: bool = True,
        timeout: float | None = None,
        probe: bool = False,
        person: bool = False,
        untrusted: bool = False,
    ) -> ScraperConfig:
        from scraper import CdpSolver, PacingPolicy, ScraperConfig

        settings = self._crawl_settings()
        settings["raise_for_status"] = raise_for_status
        if parser:
            settings["parser"] = parser
        if timeout:
            settings["timeout"] = (timeout, timeout)
        if probe:
            settings["browser"] = None
            settings["archive"] = False
            settings["max_attempts"] = 1
            settings["max_rotations"] = 0
            warmup = False
        if person:
            # At once, where a crawl tries hidden first. Somebody is waiting for the window.
            settings["browser"] = CdpSolver(mode="headed")
            settings["interactive_solve_timeout"] = PERSON_TIMEOUT
            settings["archive"] = False
            settings["max_attempts"] = 3
            settings["max_rotations"] = 0
            warmup = False
        if untrusted:
            settings["public_only"] = True
            settings["max_response_bytes"] = MAX_UNTRUSTED_BYTES
        settings["pacing"] = PacingPolicy(warmup=warmup)
        return ScraperConfig(**settings)

    def _plain_config(self) -> ScraperConfig:
        from scraper import PacingPolicy, ScraperConfig

        return ScraperConfig(
            remember=False,
            guard_topic=False,
            browser=None,
            pacing=PacingPolicy(interval=0.0, floor=0.0, warmup=False),
        )

    # ------------------------------------------------------------------------- #
    # Shared state
    # ------------------------------------------------------------------------- #

    @property
    def memory(self) -> Memory:
        """The one store of what has been learned, for the life of the process.

        Never rebuilt, even when the configuration changes: each store holds every
        origin it knows and a flush writes all of them, so a second store over the same
        file does not merge with the first — the later write is the whole file.
        """
        with self._lock:
            if self._memory is None:
                from scraper import Memory

                self._memory = Memory(self._crawl_config().memory_path)
            return self._memory

    @property
    def state(self) -> SharedState:
        with self._lock:
            if self._state is None:
                from scraper import SharedState

                self._state = SharedState.create(self._crawl_config(), memory=self.memory)
            return self._state

    def invalidate(self) -> None:
        """Rebuild the shared state on next use, after the configuration changed.

        The exits and the pacing policy are read once when the state is built, so an
        operator changing the proxy list needs the pool rebuilt. Crawlers already
        holding a scraper keep the old state until they close, which is why the memory
        outlives this and is handed to the replacement.
        """
        with self._lock:
            state, self._state = self._state, None
            plain, self._plain = self._plain, None
            solver, self._solver = self._solver, None
            self._solver_ready = False
        if state is not None:
            state.exits.release_all()
        if plain is not None:
            self._close(plain)
        if solver is not None:
            self._close_solver(solver)

    # ------------------------------------------------------------------------- #
    # Sessions
    # ------------------------------------------------------------------------- #

    def open(
        self,
        origin: str | None = None,
        *,
        parser: str | None = None,
        rate_limit: float = 0.0,
        warmup: bool = True,
        raise_for_status: bool = True,
        timeout: float | None = None,
        signal: threading.Event | None = None,
    ) -> Scraper:
        """A scraper for crawl traffic against *origin*, sharing the process state.

        *rate_limit* is the source's declared requests per second, and nothing makes
        this origin faster. Only a slower pace that was learned about the site goes
        before it, until enough requests went well.

        *timeout* bounds a single request, connect and read alike. Worth choosing rather
        than inheriting wherever a caller has a deadline of its own: the default read
        budget is minutes, an abort signal cannot interrupt a blocking socket read, and
        the pool's threads are joined at interpreter exit — so one stalled host holds a
        command open long after its results are on screen.

        *signal* stops every request of this session, which then raises `Aborted`.
        """
        scraper = self._session(
            origin,
            rate_limit,
            self._crawl_config(
                parser=parser,
                warmup=warmup,
                raise_for_status=raise_for_status,
                timeout=timeout,
            ),
        )
        if signal is not None:
            scraper.signal = signal
        return scraper

    def probe(
        self,
        origin: str | None = None,
        *,
        parser: str | None = None,
        rate_limit: float = 0.0,
        timeout: float | None = None,
        untrusted: bool = False,
    ) -> Scraper:
        """A scraper for one throwaway question against *origin*.

        Everything the crawl config spends to see a request through is worth nothing
        here, because the answer is a list of titles and the session is discarded the
        moment it arrives. So: one attempt rather than five, no rotation, and no
        challenge solving at all — a clearance earned in the browser is thrown away with
        the session holding it, and solving serialises on one lock, so a fan-out across
        many sites queues behind whichever of them is challenged. No warm-up either: it
        doubles the requests to build a session nothing reuses.

        The web archive is off here even where it is on for crawling. It exists to rescue
        a page that a site will not give up, and no snapshot answers a query string the
        archive has never been asked for — so every lookup is a slow index query that
        cannot succeed.

        Shares the process state regardless, so a probe still paces itself against what
        a crawl has already learned about the same site.

        *untrusted* is for an address that any user can choose. This network is refused
        then, whatever the settings allow for crawling, and so is a large answer.
        """
        return self._session(
            origin,
            rate_limit,
            self._crawl_config(parser=parser, timeout=timeout, probe=True, untrusted=untrusted),
        )

    @property
    def can_ask_person(self) -> bool:
        """Whether a window can be opened here for a person to pass the check of a site.

        It is Chrome's, so not where Firefox answers for the crawls: what one browser earned is
        refused when it comes from the other. Nor where the settings say never to open one.
        """
        from scraper import CdpSolver

        return isinstance(self.solver, CdpSolver) and self.solver.interactive

    def keep_clearance(self, url: str, clearance: SolveResult) -> None:
        """Let every crawl of *url*'s site use what a Chrome window of this machine earned."""
        if self.solver is None or self.solver.impersonation != "chrome":
            return
        with self._session(url, 0, self._crawl_config()) as scraper:
            if scraper.keep_clearance(url, clearance):
                logger.info(f"The check of {scraper.memory.key(url)} was passed in the window")

    def ask_person(self, url: str, signal: threading.Event | None = None) -> None:
        """Open a window at *url*, and wait for somebody to pass the check of its site.

        What it earns is shared with every crawl of the site, until the site ends it. Raises what
        a request raises when nobody passed it, and `Aborted` when *signal* was set.
        """
        # It was refused just now, or nobody would be asked. Kept, it would be tried again
        # before a window opens.
        self.memory.profile(url).remember_clearance(None)
        with self._session(
            url, 0, self._crawl_config(raise_for_status=False, person=True)
        ) as scraper:
            scraper.fetch("GET", url, signal=signal)

    def _session(
        self,
        origin: str | None,
        rate_limit: float,
        config: ScraperConfig,
    ) -> Scraper:
        from scraper import Scraper

        state = self.state
        scraper = Scraper(
            origin=origin or "",
            parser=config.parser,
            config=config,
            state=state,
        )
        if origin and rate_limit > 0:
            state.pacer.learn(state.memory.key(origin), 1.0 / rate_limit)
        return scraper

    def plain(self) -> Scraper:
        """The shared scraper for non-crawl traffic.

        One for the process rather than one per thread: with a per-request abort signal
        there is no per-scraper state left for a thread to own.
        """
        with self._lock:
            if self._plain is None:
                from scraper import Scraper

                self._plain = Scraper(config=self._plain_config())
            return self._plain

    def set_rate_limit(self, url: str, requests_per_second: float) -> None:
        """Pace *url*'s origin at this rate, for this run and every later one.

        Written to the memory rather than to the clock because a fetch re-seeds the
        clock from what is remembered about the origin, so a value set only on the
        pacer is overwritten by the first request.
        """
        if requests_per_second <= 0:
            return
        interval = 1.0 / requests_per_second
        state = self.state
        state.memory.profile(url).interval = interval
        state.memory.touch()
        state.pacer.learn(state.memory.key(url), interval)

    def pace_images(self, url: str) -> None:
        """Let the host serving *url* be asked for pictures at `IMAGE_RATE_LIMIT`.

        A source declares the rate of its own origin only. Pictures mostly come from
        another host, which would get the pause meant for reading pages, and a comic has
        hundreds of them to a chapter.

        Once per host and process, and never where something was learned: a host that
        pushed back keeps the wider gap that earned it.
        """
        state = self.state
        key = state.memory.key(url)
        with self._lock:
            if key in self._image_hosts:
                return
            self._image_hosts.add(key)

        # A success is remembered with the interval in force, so the default means unknown
        default = state.pacer.policy.interval
        known = state.memory.profile(url).interval
        if known > 0 and not math.isclose(known, default):
            return
        if math.isclose(state.pacer.interval_for(key), default):
            self.set_rate_limit(url, IMAGE_RATE_LIMIT)

    def unchanged(self, url: str, signal: Any | None = None) -> bool:
        """True when *url* answers 304 to the validators last seen for it.

        False whenever nothing is known, so a caller that skips work on the strength of
        this never skips it for an endpoint that was never recorded.
        """
        scraper = self.open(
            extract_base(url),
            warmup=False,
            raise_for_status=False,
        )
        try:
            return scraper.unchanged(url, signal=signal)
        except Exception:
            logger.debug(f"Could not revalidate {url}", exc_info=True)
            return False
        finally:
            self._close(scraper)

    def explain(self, url: str) -> str:
        """The scraper's own account of *url*'s origin, without recording one.

        `Scraper.explain` reads the origin through `Memory.profile`, which mints a
        profile on a miss — so asking about an origin is enough to store one. That
        turns a status page into a writer, and with the store bounded it can evict a
        profile a crawl is relying on, so an origin nothing was known about is left
        that way.
        """
        known = self.knows(url) is not None
        scraper = self.open(extract_base(url))
        try:
            return scraper.explain(url)
        finally:
            if not known:
                self.memory.forget(url)
            self._close(scraper)

    def proxies(self) -> list[dict[str, Any]]:
        """Every configured proxy, with what it is doing right now.

        The address half of `explain()`, and the only view of it there is: which exits
        the pool has retired and when they come back is otherwise visible only in debug
        logs, so an operator whose scrape has slowed has nothing to look at.

        Status is joined onto the configuration rather than served beside it, because a
        proxy and its health are one thing to whoever is looking. A disabled entry is
        listed and simply has no status — it is not in the pool.

        `clears_reputation` is derived rather than stored: it is the one thing the kind
        is *for*, and the reason declaring it correctly matters.
        """
        from scraper import ExitKind, Layer

        configured = ctx.config.proxy.proxies
        live = {item.name: item for item in self.state.exits.status()}

        out: list[dict[str, Any]] = []
        for proxy in configured:
            row = proxy_tools.public(proxy)
            kind = ExitKind.TOR if proxy.kind is ProxyKind.torpool else ExitKind(proxy.kind.value)
            row["clears_reputation"] = Layer.IP_REPUTATION in kind.reach
            status = live.get(proxy.name)
            row["retired"] = bool(status and status.retired)
            row["returns_in"] = status.returns_in if status else 0.0
            row["origins"] = status.origins if status else 0
            out.append(row)
        return out

    def set_proxies(self, submitted: list[ProxyExit]) -> list[dict[str, Any]]:
        """Replace the configured proxies, keeping any secret that was not re-sent.

        Rebuilds the shared state, because the exit list is read once when the pool is
        built — an operator who just added an address expects the next request to use it.
        """
        merged = proxy_tools.merge_secrets(submitted, ctx.config.proxy.proxies)
        for proxy in merged:
            try:
                proxy_tools.check_port(proxy.url)
                proxy_tools.check_port(proxy.api_url)
            except ValueError as e:
                raise ServerErrors.invalid_input.with_extra(e) from e
        ctx.config.proxy.proxies = merged
        ctx.config.save()
        self.invalidate()
        return self.proxies()

    def knows(self, url: str) -> OriginProfile | None:
        """What has been learned about *url*'s origin, or None if nothing has.

        Deliberately not `Memory.profile`, which mints a profile on a miss and marks
        the store dirty: a read-only status view must not be able to write one origin
        per domain an operator happens to look at.
        """
        memory = self.memory
        key = memory.key(url)
        for profile in memory.profiles():
            if profile.origin == key:
                return profile
        return None

    # ------------------------------------------------------------------------- #
    # Teardown
    # ------------------------------------------------------------------------- #

    @staticmethod
    def _close(scraper: Scraper) -> None:
        try:
            scraper.close()
        except Exception:
            logger.debug("Error closing scraper", exc_info=True)

    @staticmethod
    def _close_solver(solver: BrowserSolver) -> None:
        try:
            solver.close()
        except Exception:
            logger.debug("Error closing browser solver", exc_info=True)

    def close(self) -> None:
        with self._lock:
            plain, self._plain = self._plain, None
            state, self._state = self._state, None
            memory, self._memory = self._memory, None
            solver, self._solver = self._solver, None
            self._solver_ready = False
        if plain is not None:
            self._close(plain)
        if state is not None:
            state.exits.release_all()
        if memory is not None:
            memory.close()
        if solver is not None:
            self._close_solver(solver)
