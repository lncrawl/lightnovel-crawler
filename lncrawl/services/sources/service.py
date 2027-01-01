import asyncio
from copy import copy
import logging
from pathlib import Path
from threading import Event, Lock, Thread
import time
import traceback
from typing import Any
from urllib.parse import urlsplit
from zlib import crc32

from scraper import LAYERS, extract_host

from ...context import ctx
from ...exceptions import AbortedException, ServerError, ServerErrors
from ...server.models import (
    CrawlerInfo,
    SourceBase,
    SourceDiagnosis,
    SourceItem,
    SourceRelease,
)
from ...utils.event_lock import EventLock
from ...utils.text_tools import normalize
from ...utils.url_tools import normalize_url
from ..crawling.crawler import Crawler
from .bases import get_base, prune_bases, remove_base, save_base
from .fts_store import FTSStore
from .helper import create_crawler_info, create_disabled_item, create_source_item
from .local import (
    load_disabled_here,
    load_local,
    remove_local,
    save_disabled_here,
    save_local,
)
from .matching import PageMissed, match_base
from .spec_sync import install_specs, sync_specs
from .spec_tier import load_specs
from .tester import run_crawler_test

logger = logging.getLogger(__name__)

# Seconds before the published declarative sources are checked again.
SPEC_SYNC_INTERVAL = 60

# Seconds before the bases are tried again on a site that did not give out every page.
MATCH_RETRY_INTERVAL = 600


def _release_at(root: Path) -> Any:
    from sourcelib.release import Release

    return Release(root)


class Sources:
    def __init__(self) -> None:
        self._signal: Event
        self._loaded = Event()  # set while no load() is on its way
        self._loaded.set()
        self._store: FTSStore
        self._sync_lock: EventLock
        self._ready = False  # True once the sources were read
        self.crawlers: dict[str, type[Crawler]] = {}  # Map of cid -> crawler
        self.info: dict[str, CrawlerInfo] = {}  # Map of cid -> crawler info
        self.sources: dict[str, SourceItem] = {}  # Map of host -> source item
        self.disabled: dict[str, SourceItem] = {}  # Same, for the hosts nothing here serves
        # Map of host without a source -> crawler that reads it anyway, or None if no base does,
        # and until when to believe that
        self._matches: dict[str, tuple[type[Crawler] | None, float]] = {}
        self._last_spec_sync = float("-inf")
        self._refresh_lock = Lock()
        self._last_refresh = float("-inf")

    @property
    def version(self) -> int:
        """When a source last changed, in UNIX seconds."""
        if not self._ready:
            raise ServerErrors.source_not_loaded
        items = [*self.sources.values(), *self.disabled.values()]
        return max((item.updated_at or item.version for item in items), default=0)

    @property
    def release(self) -> SourceRelease:
        """Which release of the definitions is in use, and since when."""
        self.ensure_load()
        root = ctx.config.crawler.spec_sources
        release = _release_at(root) if root else None
        return SourceRelease(
            version=release and release.tag,
            updated_at=release and release.installed_at,
            is_checkout=root not in (None, ctx.config.crawler.synced_specs),
        )

    @property
    def etag(self) -> str:
        """Changes whenever the list of sources does, wherever the change came from."""
        items = list(self.sources.values())
        specs = max((i.version for i in items), default=0)
        local = sum(i.version for i in items if i.is_local)
        disabled = crc32(
            "".join(f"{i.domain}{i.disable_reason}" for i in self.disabled.values()).encode()
        )
        return f"{self.version}-{len(items)}-{specs}-{local}-{disabled:x}"

    def is_rejected(self, url: str) -> str | None:
        item = self.disabled.get(extract_host(url))
        return item.disable_reason if item else None

    def close(self):
        if hasattr(self, "_signal"):
            self._signal.set()
        if hasattr(self, "_store"):
            self._store.close()
        self._ready = False
        self.sources.clear()
        self.disabled.clear()
        if hasattr(self, "_sync_lock"):
            self._sync_lock.abort()

    def ensure_load(self):
        # Not a `join`: requests wait here side by side, and on Python 3.11 two of them joining the
        # same thread can fail.
        self._loaded.wait()

    def load(self, sync_remote=True, wait_for_sync=True):
        """Read the sources in the background. `ensure_load` waits until they can be used.

        Without *wait_for_sync*, those on this machine are used while newer ones are looked for. That
        is for a server. A command can end before the download does, and would never get any.
        """
        self._signal = Event()
        self._store = FTSStore()
        self._sync_lock = EventLock()

        loaded = Event()

        def loader():
            try:
                # load offline sources first
                self._unpack_specs()
                self.reload()
                if not wait_for_sync and self._is_installed():
                    loaded.set()

                # check online sources update
                if sync_remote:
                    self.try_update()
            except Exception:
                logger.exception("Could not load the sources")
            finally:
                loaded.set()

        self._loaded = loaded
        Thread(target=loader, daemon=True).start()

    def _is_installed(self) -> bool:
        """Whether this machine has a whole release to work with, or a checkout."""
        root = ctx.config.crawler.spec_sources
        if root is None:
            return False
        # The tag is written last, so a first download that was cut short has none.
        return root != ctx.config.crawler.synced_specs or _release_at(root).tag is not None

    def try_update(self) -> None:
        """Update if possible. The sources already loaded are good enough when it is not."""
        try:
            self.update()
        except Exception as e:
            logger.warning(f"Could not check for newer sources, using the current ones: {e}")

    def update(self, ignore_cache=False) -> None:
        if self._update_specs(ignore_cache) and self._ready:
            self.reload()
            logger.info("Source synced.")

    def refresh(self) -> None:
        """Download what is new and read every source again.

        Whoever asks while this runs gets the result of that run instead of another one.
        """
        asked = time.monotonic()
        with self._refresh_lock:
            if self._last_refresh > asked:
                return
            self.ensure_load()
            try:
                self._update_specs(ignore_cache=True)
            finally:
                # Also without a download, for the files somebody changed on this server.
                self.reload()
            self._last_refresh = time.monotonic()

    def _unpack_specs(self) -> None:
        """Use the specs this build carries until the first download. A source checkout has none."""
        archive = ctx.config.crawler.bundled_specs
        if ctx.config.crawler.spec_sources is not None or not archive.is_file():
            return
        try:
            install_specs(archive, ctx.config.crawler.synced_specs)
        except Exception as e:
            logger.warning(f"Could not unpack the declarative sources: {e}")

    def _update_specs(self, ignore_cache: bool) -> bool:
        """Download the published specs. True if there is something new to load."""
        target = ctx.config.crawler.synced_specs
        if ctx.config.crawler.spec_sources not in (None, target) or (target / ".git").exists():
            # A checkout is in use, and it is the contributor's to update.
            return False
        if not ignore_cache and time.monotonic() - self._last_spec_sync < SPEC_SYNC_INTERVAL:
            return False
        self._last_spec_sync = time.monotonic()
        try:
            return sync_specs(target, self._signal, self._sync_lock)
        except AbortedException:
            return False

    def reload(self) -> None:
        """Read every source on this machine again."""
        try:
            with self._sync_lock:
                if self._signal.is_set():
                    return

                # Loaded aside and taken over at the end, because it takes seconds and running
                # jobs look up their source meanwhile.
                loaded = copy(self)
                loaded._store = FTSStore()
                loaded.info, loaded.crawlers, loaded.sources, loaded.disabled = {}, {}, {}, {}
                loaded._matches = {}  # a base may read now what it did not before
                loaded._load_all()
                loaded._index(*loaded.sources.values(), *loaded.disabled.values())
                if not self._signal.is_set():
                    self.__dict__.update(
                        (name, getattr(loaded, name))
                        for name in (
                            "_store",
                            "info",
                            "crawlers",
                            "sources",
                            "disabled",
                            "_matches",
                        )
                    )
                    self._ready = True
                    # Definitions that failed to load are otherwise indistinguishable from none
                    logger.info(f"Sources loaded: {len(self.sources)}")
        except AbortedException:
            pass

    def _index(self, *items: SourceItem) -> None:
        """Let a search find *items*. All at once, because each call to the store has a cost."""
        self._store.insert_dict({normalize_url(item.url): item.domain for item in items})

    def _load_all(self) -> None:
        # the definitions, with the bases this server keeps instead of the published
        prune_bases()
        self.load_specs()

        # what an administrator changed here comes before those
        for crawler in load_local():
            self.add_crawler(crawler, is_local=True)

        # after both, because a site that anything above reads is not turned off by this
        self.load_disabled()
        self.load_dates()

        # last, because an administrator turned these off whoever reads them
        self.turn_off_here()

    def load_specs(self):
        """Register the published definitions.

        Silent when there is no definitions directory.
        """
        for crawler in load_specs(ctx.config.crawler.spec_sources).values():
            if self._signal.is_set():
                return
            self.add_crawler(crawler)

    def load_disabled(self) -> None:
        """Remember why the sites that nothing here serves are turned off.

        One that is turned off for everybody can still be repaired on this server, so this only
        refuses a site that would otherwise have no source at all.
        """
        root = ctx.config.crawler.spec_sources
        for host, reason in (_release_at(root).disabled() if root else {}).items():
            if self._signal.is_set():
                return
            if host not in self.sources:
                self.disabled[host] = create_disabled_item(host, reason)

    def turn_off_here(self) -> None:
        """Refuse the hosts that an administrator turned off on this server."""
        for host, reason in load_disabled_here().items():
            item = self.sources.get(host)
            if item is not None:
                self._turn_off(item, reason)

    def _turn_off(self, item: SourceItem, reason: str) -> SourceItem:
        off = item.model_copy(
            update={"is_disabled": True, "disabled_here": True, "disable_reason": reason}
        )
        # In this order, so that nobody finds the host in neither and takes it for an unknown site
        self.disabled[item.domain] = off
        self.sources.pop(item.domain, None)
        return off

    def load_dates(self) -> None:
        """Say when each definition last changed. Its file only tells when it was downloaded."""
        root = ctx.config.crawler.spec_sources
        for host, updated_at in (_release_at(root).dates() if root else {}).items():
            item = self.sources.get(host) or self.disabled.get(host)
            if item is not None and not item.is_local:
                item.updated_at = updated_at

    def add_crawler(self, crawler: type[Crawler], is_local: bool = False) -> None:
        """Serve the hosts of *crawler* with it, whatever else claims them."""
        info = create_crawler_info(crawler)
        self.info[info.id] = info
        self.crawlers[info.id] = crawler
        for url in crawler.base_url:
            item = create_source_item(url, info)
            item.is_local = is_local
            self.sources[item.domain] = item
            self.disabled.pop(item.domain, None)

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
        open_session = ctx.scraper.probe if probe else ctx.scraper.open
        crawler = constructor(
            open_session(
                source.url,
                rate_limit=constructor.request_rate_limit,
                timeout=timeout,
            )
        )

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
