from __future__ import annotations

from importlib import util
import logging
import threading
from typing import TYPE_CHECKING, Any

from scraper import BROWSER_MODES, pick_chromium, pick_firefox
from scraper.browser import has_display

from ... import profiles
from ...context import ctx
from ...utils.platforms import Platform
from ...utils.proxy_tools import ProxyExit, ProxyKind

if TYPE_CHECKING:
    from scraper import (
        BrowserSolver,
        ExitSpec,
        Remedy,
        ScraperConfig,
    )

logger = logging.getLogger(__name__)

# Seconds that a person gets to pass the check of a site
PERSON_TIMEOUT = 300.0

# Seconds to connect and to read. Tor is slow to do either.
PROXY_TEST_TIMEOUT = (15.0, 15.0)

# The most to read from an address that any user can choose
MAX_UNTRUSTED_BYTES = 4 * 1024 * 1024


class ScraperSetup:
    """What the settings make of a scraper: its exits, its browser and its configuration."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._solver: BrowserSolver | None = None
        self._solver_ready = False
        self._no_browser = ""

    def _exits(self) -> list[ExitSpec]:
        """Hand `proxy.proxies` to the scraper as its exit list."""
        from scraper import ExitKind, ExitSpec

        if not ctx.config.proxy.enable_proxy:
            return []

        exits = [self._exit(proxy) for proxy in ctx.config.proxy.proxies if proxy.enabled]

        if exits and ctx.config.proxy.allow_fallback_on_proxy_miss:
            exits.append(ExitSpec(url="", kind=ExitKind.DIRECT, label="direct"))
        return exits

    @staticmethod
    def _exit(proxy: ProxyExit) -> ExitSpec:
        from scraper import ExitKind, ExitSpec, TorPoolSpec

        if proxy.kind is ProxyKind.torpool:
            return TorPoolSpec(
                url=proxy.url,
                api_url=proxy.api_url,
                token=proxy.token,
                label=proxy.label,
            )
        return ExitSpec(
            url=proxy.url,
            kind=ExitKind(proxy.kind.value),
            label=proxy.label,
        )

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

        For `diagnosis.describe`, which has general words where this has none. *unavailable*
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
        warmup: bool = True,
        raise_for_status: bool = True,
        timeout: float | None = None,
        probe: bool = False,
        person: bool = False,
        untrusted: bool = False,
        user_id: str | None = None,
    ) -> ScraperConfig:
        from scraper import CdpSolver, PacingPolicy, ScraperConfig

        settings = self._crawl_settings()
        settings["raise_for_status"] = raise_for_status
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
        user_browser = ctx.user_browsers.tier(user_id)
        if user_browser:
            settings["tiers"] = [user_browser]
        settings["pacing"] = PacingPolicy(warmup=warmup)
        return ScraperConfig(**settings)

    def _proxy_test_config(self, proxy: ProxyExit) -> ScraperConfig:
        """Requests through *proxy* and nothing else, so that no other exit can answer.

        A tor-pool gets a second attempt from another instance, like in a crawl, as single
        relays fail now and then.
        """
        from scraper import PacingPolicy, ScraperConfig

        return ScraperConfig(
            remember=False,
            guard_topic=False,
            browser=None,
            pacing=PacingPolicy(interval=0.0, floor=0.0, warmup=False),
            exits=[self._exit(proxy)],
            max_attempts=2 if proxy.kind is ProxyKind.torpool else 1,
            max_rotations=1 if proxy.kind is ProxyKind.torpool else 0,
            timeout=PROXY_TEST_TIMEOUT,
        )

    def _plain_config(self) -> ScraperConfig:
        from scraper import PacingPolicy, ScraperConfig

        return ScraperConfig(
            remember=False,
            guard_topic=False,
            browser=None,
            pacing=PacingPolicy(interval=0.0, floor=0.0, warmup=False),
        )
