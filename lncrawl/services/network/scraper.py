from __future__ import annotations

import logging
import math
import threading
from time import monotonic
from typing import TYPE_CHECKING, Any

from scraper import extract_base

from ...context import ctx
from ...exceptions import ServerErrors
from ...utils import proxy_tools
from ...utils.proxy_tools import ProxyExit, ProxyKind
from .scraper_setup import ScraperSetup

if TYPE_CHECKING:
    from scraper import (
        BrowserSolver,
        Memory,
        OriginProfile,
        Scraper,
        ScraperConfig,
        SharedState,
        SolveResult,
    )

logger = logging.getLogger(__name__)

# Pictures per second to ask of a host that is not known to mind
IMAGE_RATE_LIMIT = 5.0

# Answers with the address and the country that it was asked from, to Tor as well
PROXY_TEST_URL = "https://www.cloudflare.com/cdn-cgi/trace"


class ScraperService(ScraperSetup):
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
        super().__init__()
        self._memory: Memory | None = None
        self._state: SharedState | None = None
        self._plain: Scraper | None = None
        self._image_hosts: set[str] = set()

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
            self._close(solver)

    # ------------------------------------------------------------------------- #
    # Sessions
    # ------------------------------------------------------------------------- #

    def open(
        self,
        origin: str | None = None,
        *,
        rate_limit: float = 0.0,
        warmup: bool = True,
        raise_for_status: bool = True,
        timeout: float | None = None,
        signal: threading.Event | None = None,
        user_id: str | None = None,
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

        *user_id* is whom the crawl is for. What the site refuses is then asked for by the
        browser of that user, if there is one.
        """
        scraper = self._session(
            origin,
            rate_limit,
            self._crawl_config(
                warmup=warmup,
                raise_for_status=raise_for_status,
                timeout=timeout,
                user_id=user_id,
            ),
        )
        if signal is not None:
            scraper.signal = signal
        return scraper

    def probe(
        self,
        origin: str | None = None,
        *,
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
            self._crawl_config(timeout=timeout, probe=True, untrusted=untrusted),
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
        merged = self._with_secrets(submitted)
        ctx.config.proxy.proxies = merged
        ctx.config.save()
        self.invalidate()
        return self.proxies()

    @staticmethod
    def _with_secrets(submitted: list[ProxyExit]) -> list[ProxyExit]:
        merged = proxy_tools.merge_secrets(submitted, ctx.config.proxy.proxies)
        for proxy in merged:
            try:
                proxy_tools.check_port(proxy.url)
                proxy_tools.check_port(proxy.api_url)
            except ValueError as e:
                raise ServerErrors.invalid_input.with_extra(e) from e
        return merged

    def test_proxy(self, submitted: ProxyExit) -> dict[str, Any]:
        """Send one request through *submitted*, which need not be saved or enabled.

        Apart from the shared state, so a failure rests no exit that a crawl is using.
        """
        from scraper import Scraper

        proxy = self._with_secrets([submitted])[0]
        if proxy.kind is ProxyKind.torpool:
            problem = self._pool_problem(proxy)
            if problem:
                return {"works": False, "message": problem}

        started = monotonic()
        try:
            with Scraper(config=self._proxy_test_config(proxy)) as scraper:
                text = scraper.get(PROXY_TEST_URL).text
        except Exception as e:
            reason = proxy_tools.mask_url(getattr(e, "detail", "") or str(e))
            logger.info(f"The test of proxy {proxy.name} failed: {reason}")
            return {"works": False, "message": reason[:1].upper() + reason[1:]}
        seconds = monotonic() - started

        answer = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        if not answer.get("ip"):
            return {"works": False, "message": "The proxy answered with a page of its own."}
        return {
            "works": True,
            "ip": answer["ip"],
            "country": answer.get("loc", ""),
            "seconds": round(seconds, 2),
        }

    @staticmethod
    def _pool_problem(proxy: ProxyExit) -> str:
        """What is wrong with the API of a tor-pool, which a crawl only notes in the log."""
        import requests

        try:
            answer = requests.get(
                proxy.api_url.rstrip("/") + "/api/sessions/lncrawl-test",
                headers={"Authorization": f"Bearer {proxy.token}"} if proxy.token else None,
                timeout=5,
                allow_redirects=False,
            )
        except (requests.RequestException, ValueError):
            return "The tor-pool API does not answer. Check its address."
        if answer.status_code in (401, 403):
            return "The tor-pool API refused the token."
        # A pool has no session of this name, and says so with a 404
        if answer.status_code not in (200, 404):
            return f"The tor-pool API answered with status {answer.status_code}."
        return ""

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
    def _close(item: Scraper | BrowserSolver) -> None:
        try:
            item.close()
        except Exception:
            logger.debug(f"Error closing {type(item).__name__}", exc_info=True)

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
            self._close(solver)
