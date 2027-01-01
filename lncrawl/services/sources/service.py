import asyncio
import logging
from threading import Event, Thread
import time
import traceback
from urllib.parse import urlsplit

from scraper import LAYERS, extract_host

from ...context import ctx
from ...exceptions import AbortedException, ServerError, ServerErrors
from ...server.models import SourceBase, SourceDiagnosis, SourceItem
from ...utils.text_tools import normalize
from ..crawling.crawler import Crawler
from .bases import get_base, remove_base, save_base
from .loader import SourceLoader
from .local import (
    load_disabled_here,
    remove_local,
    save_disabled_here,
    save_local,
)
from .matching import PageMissed, match_base
from .tester import run_crawler_test

logger = logging.getLogger(__name__)

# Seconds before the bases are tried again on a site that did not give out every page.
MATCH_RETRY_INTERVAL = 600


class Sources(SourceLoader):
    def is_rejected(self, url: str) -> str | None:
        item = self.disabled.get(extract_host(url))
        return item.disable_reason if item else None

    def save_local(self, domain: str, content: str) -> SourceItem:
        """Serve *domain* on this server with *content* from now on."""
        self.ensure_load()
        # Not `get_domain`: a turned-off site may be given a source here that works.
        host = extract_host(f"https://{domain}/")
        # A reload that began before this would take over without it.
        with self._sync_lock:
            crawler = save_local(host, content)
            self.add_crawler(crawler, is_local=True)
            self._index(*(self.sources[extract_host(url)] for url in crawler.base_url))
            # A repair does not turn it on again
            self.turn_off_here()
        return self.get_source(host)

    def remove_local(self, domain: str) -> SourceItem | None:
        """Go back to the published source for *domain*. None if nothing is published."""
        self.ensure_load()
        host = extract_host(f"https://{domain}/")
        if not remove_local(host):
            raise ServerErrors.not_found.with_extra(f"{host} has no local source")
        self.reload()
        return self.known_source(host)

    def disable(self, domain: str, reason: str) -> SourceItem:
        """Refuse *domain* on this server until `enable`, and tell users the *reason*."""
        self.ensure_load()
        host = extract_host(f"https://{domain}/")
        # A reload that began before this would take over without it.
        with self._sync_lock:
            item = self.known_source(host)
            if item is None:
                raise ServerErrors.no_crawler.with_extra(
                    self.disabled[host].disable_reason if host in self.disabled else domain
                )
            save_disabled_here({**load_disabled_here(), host: reason})
            return self._turn_off(item, reason)

    def enable(self, domain: str) -> SourceItem:
        """Read *domain* again, after `disable`."""
        self.ensure_load()
        host = extract_host(f"https://{domain}/")
        with self._sync_lock:
            hosts = load_disabled_here()
            if hosts.pop(host, None) is not None:
                save_disabled_here(hosts)
            item = self.disabled.get(host)
            if item is not None and item.disabled_here:
                self.sources[host] = item.model_copy(
                    update={"is_disabled": False, "disabled_here": False, "disable_reason": None}
                )
                self.disabled.pop(host, None)
        return self.get_source(host)

    def known_source(self, domain: str) -> SourceItem | None:
        """The source that reads *domain*, also while an administrator has it turned off.

        None for a site that nothing reads, such as one that is turned off for everybody.
        """
        host = extract_host(f"https://{domain}/")
        item = self.sources.get(host) or self.disabled.get(host)
        return item if item is not None and (item.disabled_here or not item.is_disabled) else None

    def save_base(self, name: str, content: str) -> SourceBase:
        """Read every site that extends the base called *name* with *content* from now on."""
        self.ensure_load()
        save_base(name, content)
        self.reload()
        return get_base(name)

    def remove_base(self, name: str) -> SourceBase | None:
        """Go back to the published base called *name*. None if nothing is published."""
        self.ensure_load()
        if not remove_base(name):
            raise ServerErrors.not_found.with_extra(f"{name} has no local copy")
        self.reload()
        try:
            return get_base(name)
        except ServerError:
            return None

    def list(
        self,
        query: str | None = None,
        *,
        include_rejected: bool = False,
        can_search: bool | None = None,
        can_login: bool | None = None,
        has_mtl: bool | None = None,
        has_manga: bool | None = None,
    ) -> list[SourceItem]:
        self.ensure_load()
        domains = self._store.search(normalize(query)) if query else None
        if domains is not None and len(domains) == 0:
            return []
        return [
            item
            for item in [
                *self.sources.values(),
                *(self.disabled.values() if include_rejected else ()),
            ]
            if all(
                [
                    domains is None or item.domain in domains,
                    has_mtl is None or item.has_mtl is has_mtl,
                    has_manga is None or item.has_manga is has_manga,
                    can_login is None or item.can_login is can_login,
                    can_search is None or item.can_search is can_search,
                ]
            )
        ]

    def get_domain(self, url: str) -> str:
        host = extract_host(url)
        if not host:
            raise ServerErrors.invalid_url
        self.ensure_load()
        if host in self.disabled:
            raise ServerErrors.host_rejected.with_extra(self.disabled[host].disable_reason)
        return host

    def get_source(self, domain: str) -> SourceItem:
        self.ensure_load()
        if domain.startswith("www."):
            domain = domain[4:]
        source = self.sources.get(domain) or self.disabled.get(domain)
        if not source:
            raise ServerErrors.no_crawler.with_extra(domain)
        return source

    def find_source(self, domain: str) -> SourceItem | None:
        """The source of *domain*, or None for an unknown site that may be read without one."""
        try:
            return self.get_source(domain)
        except ServerError:
            if ctx.config.crawler.generic_fallback:
                return None
            raise

    def diagnose(self, domain: str) -> SourceDiagnosis:
        """Why *domain* is or is not working.

        Reports a turned-off site rather than refusing it, unlike every crawl path, because its
        diagnosis is the one most worth reading.
        """
        source = self.get_source(domain)
        domain, url = source.domain, source.url
        health = ctx.health.reasons(domain)
        result = SourceDiagnosis(
            domain=domain,
            url=url,
            rejected=source.disable_reason,
            is_disabled=source.is_disabled,
            disable_reason=source.disable_reason,
            health=health,
            samples={reason: ctx.health.samples(domain, reason) for reason in health},
            explain=ctx.scraper.explain(url),
        )

        profile = ctx.scraper.knows(url)
        if profile is None:
            return result

        result.known = True
        result.tier = profile.tier
        result.interval = profile.interval
        result.successes = profile.successes
        result.failures = profile.failures
        result.consecutive_failures = profile.consecutive_failures
        result.has_clearance = profile.clearance_for(url) is not None

        layer = profile.binding
        if layer is not None:
            facts = LAYERS[layer]
            result.binding_layer = int(layer)
            result.binding_layer_name = str(layer)
            result.reads = facts.trait.value
            result.stance = facts.stance.value
            result.summary = facts.summary
        return result

    def get_crawler(self, domain: str) -> type[Crawler]:
        return self.crawlers[self._served(domain).crawler_id]

    def _served(self, domain: str) -> SourceItem:
        source = self.get_source(domain)
        if source.is_disabled:
            raise ServerErrors.no_crawler.with_extra(source.disable_reason)
        return source

    def init_crawler(
        self,
        url: str,
        timeout: float | None = None,
        probe: bool = False,
        signal: Event | None = None,
        user_id: str | None = None,
    ) -> Crawler:
        """The crawler for *url*. *signal* stops the search for a base that reads an unknown site."""
        domain = self.get_domain(url)
        source = self.find_source(domain)
        if source is None:
            return self._init_unknown(url, domain, timeout, probe, signal)

        cid = source.crawler_id
        constructor = self.crawlers[cid]

        # create instance
        ctx.logger.debug(f"Creating crawler instance for {url}: {source.file_path}")
        if probe:
            session = ctx.scraper.probe(
                source.url,
                rate_limit=constructor.request_rate_limit,
                timeout=timeout,
            )
        else:
            session = ctx.scraper.open(
                source.url,
                rate_limit=constructor.request_rate_limit,
                timeout=timeout,
                user_id=user_id,
            )
        crawler = constructor(session)

        if not crawler.language:
            crawler.language = source.language

        return crawler

    def _match(self, url: str, domain: str, signal: Event | None) -> type[Crawler] | None:
        """The crawler of a base that reads *domain*. Looked for once, as it tries all of them."""
        matches = self._matches  # a reload meanwhile starts another, for the new definitions
        crawler, until = matches.get(domain, (None, 0.0))
        if time.monotonic() < until:
            return crawler

        ctx.logger.warn(f"No crawler for {domain}, looking for a known site that works like it")
        try:
            matches[domain] = match_base(url, signal), float("inf")
        except AbortedException:
            raise
        except PageMissed as e:
            # For a while, or each chapter of the novel would try all of them again
            logger.info(f"Could not try every base on {domain}: {e}")
            matches[domain] = None, time.monotonic() + MATCH_RETRY_INTERVAL
        except Exception as e:
            # Not remembered: a site that did not answer says nothing about what it runs on.
            logger.info(f"Could not try the bases on {domain}: {e!r}")
            return None
        return matches[domain][0]

    def _init_unknown(
        self,
        url: str,
        domain: str,
        timeout: float | None,
        probe: bool,
        signal: Event | None,
    ) -> Crawler:
        """Read a site nobody has written a crawler for.

        With a base that is known to read it, or else by guessing its structure. Neither is
        registered as a source, and must never be mistaken for one that has been verified
        against the site.
        """
        origin = f"{urlsplit(url).scheme or 'https'}://{urlsplit(url).netloc}/"
        # A probe asks a single question, and trying the bases takes dozens.
        constructor = None if probe else self._match(url, domain, signal)
        if constructor is None:
            ctx.logger.warn(f"No crawler for {domain}, guessing the page structure")
            constructor = Crawler
        open_session = ctx.scraper.probe if probe else ctx.scraper.open
        return constructor(
            open_session(
                origin,
                rate_limit=constructor.request_rate_limit,
                timeout=timeout,
            )
        )

    async def test_source(self, url: str, content: str, base: str | None = None):
        # A definition runs no code of its own, but it decides which addresses this server asks
        # and which of the published hooks run. So the route takes a changed one from an
        # administrator only.
        event = Event()
        stop = Event()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str] = asyncio.Queue()

        def emit(item: str = "") -> None:
            loop.call_soon_threadsafe(queue.put_nowait, item + "\n")

        def run():
            try:
                run_crawler_test(url, content, emit, base, stop)
                emit("\nTEST PASSED!")
            except Exception as e:
                emit(f"<!> {repr(e)}\n{traceback.format_exc()}")
                emit("\nTEST FAILED!")
            finally:
                event.set()
                emit("END")

        Thread(target=run, daemon=True).start()

        try:
            while True:
                item = await queue.get()
                if event.is_set() and item == "END\n":
                    break
                yield item
        finally:
            stop.set()  # also when whoever asked has left
