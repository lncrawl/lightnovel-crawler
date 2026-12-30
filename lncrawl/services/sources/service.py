import asyncio
from copy import copy
import logging
from pathlib import Path
from threading import Event, Lock, Thread
import time
import traceback
from urllib.parse import urlsplit
from zlib import crc32

from scraper import LAYERS, extract_host

from ...context import ctx
from ...core import Crawler
from ...core.tiers import LEGACY, SPEC, TIERS, describe, outranks
from ...exceptions import AbortedException, ServerError, ServerErrors
from ...server.models import (
    CrawlerInfo,
    SourceBase,
    SourceDiagnosis,
    SourceItem,
    SourceRelease,
)
from ...utils.event_lock import EventLock
from ...utils.fts_store import FTSStore
from ...utils.text_tools import normalize
from ...utils.url_tools import normalize_url
from .bases import get_base, prune_bases, remove_base, save_base
from .helper import (
    batch_import,
    create_crawler_info,
    create_disabled_item,
    create_source_item,
    remove_downloaded,
)
from .local import (
    load_disabled_here,
    load_local,
    remove_local,
    save_disabled_here,
    save_local,
)
from .matching import match_base
from .spec_sync import load_dates, load_disabled, load_release, sync_specs, unpack_specs
from .spec_tier import available, load_specs
from .tester import run_crawler_test

logger = logging.getLogger(__name__)

# Seconds before the published declarative sources are checked again.
SPEC_SYNC_INTERVAL = 60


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
        # Map of host without a source -> crawler that reads it anyway, or None if no base does
        self._matches: dict[str, type[Crawler] | None] = {}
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
        version, updated_at = load_release(root) or (None, None)
        return SourceRelease(
            version=version,
            updated_at=updated_at,
            is_checkout=root not in (None, ctx.config.crawler.synced_specs),
        )

    @property
    def etag(self) -> str:
        """Changes whenever the list of sources does, whichever tier the change came from."""
        items = list(self.sources.values())
        specs = max((i.version for i in items if i.tier == SPEC), default=0)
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
                if sync_remote:
                    remove_downloaded()
                self.reload()
                if not wait_for_sync and self._is_installed():
                    loaded.set()

                # check online sources update
                if sync_remote:
                    self.try_update()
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
        return root != ctx.config.crawler.synced_specs or load_release(root) is not None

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
            unpack_specs(archive, ctx.config.crawler.synced_specs)
        except Exception as e:
            logger.warning(f"Could not unpack the declarative sources: {e}")

    def _update_specs(self, ignore_cache: bool) -> bool:
        """Download the published specs. True if there is something new to load."""
        target = ctx.config.crawler.synced_specs
        if ctx.config.crawler.spec_sources not in (None, target) or (target / ".git").exists():
            # A checkout is in use, and it is the contributor's to update.
            return False
        if not available():
            return False
        if not ignore_cache and time.monotonic() - self._last_spec_sync < SPEC_SYNC_INTERVAL:
            return False
        try:
            with self._sync_lock:
                if self._signal.is_set():
                    return False
                self._last_spec_sync = time.monotonic()
                return sync_specs(target, self._signal)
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
                loaded._load_tiers()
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
                    self.log_tier_tally()
        except AbortedException:
            pass

    def _index(self, *items: SourceItem) -> None:
        """Let a search find *items*. All at once, because each call to the store has a cost."""
        self._store.insert_dict({normalize_url(item.url): item.domain for item in items})

    def _load_tiers(self) -> None:
        # the definitions, with the bases this server keeps instead of the published
        prune_bases()
        self.load_specs()

        self.load_user_crawlers(*ctx.config.crawler.user_sources.glob("**/*.py"))

        # what an administrator changed here comes before either
        for crawler in load_local():
            self.add_local(crawler)

        # after those, because a site that anything above reads is not turned off by this
        self.load_disabled()
        self.load_dates()

        # last, because an administrator turned these off whoever reads them
        self.turn_off_here()

    def load_user_crawlers(self, *files: Path) -> None:
        """Load the Python files in the user's folder, for the hosts left over.

        They are crawlers somebody added, or ones that a version before 4.15 downloaded and never
        deleted. Nothing tells the two apart, so neither may take a host from the definitions, be it
        served or turned off there.
        """
        if not files:
            return
        known = {*self.sources, *load_disabled(ctx.config.crawler.spec_sources)}
        for crawler in batch_import(*files):
            if self._signal.is_set():
                return
            crawler.base_url = [url for url in crawler.base_url if extract_host(url) not in known]
            if crawler.base_url:
                self.add_crawler(crawler)

    def load_specs(self):
        """Register the spec tier, if there is one.

        Silent when the definitions directory or the interpreter is absent.
        """
        for crawler in load_specs(ctx.config.crawler.spec_sources).values():
            if self._signal.is_set():
                return
            self.add_crawler(crawler)

    def load_disabled(self) -> None:
        """Remember why the sites that nothing here serves are turned off.

        A turned-off definition says nothing about a Python crawler for the same host, so it only
        refuses a site that would otherwise have no source at all.
        """
        for host, reason in load_disabled(ctx.config.crawler.spec_sources).items():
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
        for host, updated_at in load_dates(ctx.config.crawler.spec_sources).items():
            item = self.sources.get(host) or self.disabled.get(host)
            if item is not None and item.tier == SPEC and not item.is_local:
                item.updated_at = updated_at

    def log_tier_tally(self):
        """How many hosts each tier ended up serving.

        A spec tier that failed to load is otherwise indistinguishable from one that was never
        configured: both simply leave the legacy crawlers in place.
        """
        tally: dict[str, int] = dict.fromkeys(TIERS, 0)
        for item in self.sources.values():
            tally[item.tier] = tally.get(item.tier, 0) + 1
        logger.info(
            "Sources by tier: %s",
            ", ".join(f"{count} {tier}" for tier, count in tally.items()),
        )

    def add_crawler(self, crawler: type[Crawler]):
        cid = getattr(crawler, "__id__")  # crawler id
        tier = getattr(crawler, "tier", LEGACY)
        info = create_crawler_info(crawler)
        if tier == LEGACY:
            logger.info(f"Found a Python crawler: {crawler.__name__}")

        # skip this crawler if something already registered outranks it
        current = self.crawlers.get(cid)
        if current is not None and not outranks(
            tier, info.version, getattr(current, "tier", LEGACY), self.info[cid].version
        ):
            return
        self.info[cid] = info
        self.crawlers[cid] = crawler

        # load source items
        for url in crawler.base_url:
            if self._signal.is_set():
                return
            self.add_source(url, info, tier)

    def add_local(self, crawler: type[Crawler]) -> None:
        """Serve the hosts of *crawler* with it, whatever else claims them."""
        info = create_crawler_info(crawler)
        self.info[info.id] = info
        self.crawlers[info.id] = crawler
        for url in crawler.base_url:
            item = create_source_item(url, info, getattr(crawler, "tier", LEGACY))
            item.is_local = True
            self.sources[item.domain] = item
            self.disabled.pop(item.domain, None)

    def save_local(self, domain: str, content: str) -> SourceItem:
        """Serve *domain* on this server with *content* from now on."""
        self.ensure_load()
        # Not `get_domain`: a turned-off site may be given a source here that works.
        host = extract_host(f"https://{domain}/")
        # A reload that began before this would take over without it.
        with self._sync_lock:
            for crawler in save_local(host, content, self.known_source(host)):
                self.add_local(crawler)
                self._index(*(self.sources[extract_host(url)] for url in crawler.base_url))
            # A repair does not turn it on again
            self.turn_off_here()
        return self.get_source(host)

    def remove_local(self, domain: str) -> SourceItem | None:
        """Go back to the published source for *domain*. None if nothing is published."""
        self.ensure_load()
        host = extract_host(f"https://{domain}/")
        if not remove_local(host, self.known_source(host)):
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

    def add_source(self, url: str, info: CrawlerInfo, tier: str = LEGACY):
        item = create_source_item(url, info, tier)

        # Tier first, version only within a tier. Comparing versions alone would let a legacy
        # crawler re-downloaded by the sync outrank the spec meant to replace it, because its
        # version is a timestamp and the download refreshes it.
        existing = self.sources.get(item.domain)
        if existing is not None and not outranks(
            item.tier, item.version, existing.tier, existing.version
        ):
            return
        self.sources[item.domain] = item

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
            raise ServerErrors.no_crawler.with_extra(source)
        return source

    def find_source(self, domain: str) -> SourceItem | None:
        """The source of *domain*, or None for an unknown site that may be read without one."""
        try:
            return self.get_source(domain)
        except ServerError:
            if ctx.config.crawler.generic_fallback:
                return None
            raise

    def get_info(self, domain: str) -> CrawlerInfo:
        return self.info[self._served(domain).crawler_id]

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

    def find_crawler(self, url: str) -> type[Crawler]:
        self.ensure_load()
        return self.get_crawler(self.get_domain(url))

    def init_crawler(
        self,
        url: str,
        parser: str | None = None,
        timeout: float | None = None,
        probe: bool = False,
    ) -> Crawler:
        domain = self.get_domain(url)
        source = self.find_source(domain)
        if source is None:
            return self._init_unknown(url, domain, parser, timeout, probe)

        cid = source.crawler_id
        constructor = self.crawlers[cid]

        # create instance
        ctx.logger.debug(
            f"Creating crawler instance for {url}: {describe(source.tier, source.file_path)}"
        )
        open_session = ctx.scraper.probe if probe else ctx.scraper.open
        crawler = constructor(
            origin=source.url,
            parser=parser,
            scraper=open_session(
                source.url,
                parser=parser,
                rate_limit=constructor.request_rate_limit,
                timeout=timeout,
            ),
        )

        if not crawler.language:
            crawler.language = source.language

        crawler.initialize()
        return crawler

    def _match(self, url: str, domain: str) -> type[Crawler] | None:
        """The crawler of a base that reads *domain*. Looked for once, as it tries all of them."""
        matches = self._matches  # a reload meanwhile starts another, for the new definitions
        if domain not in matches:
            ctx.logger.warn(f"No crawler for {domain}, looking for a known site that works like it")
            try:
                matches[domain] = match_base(url)
            except Exception as e:
                # Not remembered: a site that did not answer says nothing about what it runs on.
                logger.info(f"Could not try the bases on {domain}: {e!r}")
                return None
        return matches[domain]

    def _init_unknown(
        self,
        url: str,
        domain: str,
        parser: str | None,
        timeout: float | None,
        probe: bool,
    ) -> Crawler:
        """Read a site nobody has written a crawler for.

        With a base that is known to read it, or else by guessing its structure. Neither is
        registered as a source, and must never be mistaken for one that has been verified
        against the site.
        """
        from ...core.generic import GenericCrawler

        origin = f"{urlsplit(url).scheme or 'https'}://{urlsplit(url).netloc}/"
        # A probe asks a single question, and trying the bases takes dozens.
        constructor = None if probe else self._match(url, domain)
        if constructor is None:
            ctx.logger.warn(f"No crawler for {domain}, guessing the page structure")
            constructor = GenericCrawler
        open_session = ctx.scraper.probe if probe else ctx.scraper.open
        crawler = constructor(
            origin=origin,
            parser=parser,
            scraper=open_session(
                origin,
                parser=parser,
                rate_limit=constructor.request_rate_limit,
                timeout=timeout,
            ),
        )
        crawler.initialize()
        return crawler

    async def test_source(self, url: str, content: str, base: str | None = None):
        # WARNING: This function executes arbitrary Python source code directly in the
        # running process. It is intended solely for trusted developer use. Never pass
        # unverified or user-supplied content — doing so is a critical security risk
        # (remote code execution). USE WITH EXTREME CAUTION.
        event = Event()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str] = asyncio.Queue()

        def emit(item: str = "") -> None:
            loop.call_soon_threadsafe(queue.put_nowait, item + "\n")

        def run():
            try:
                run_crawler_test(url, content, emit, base)
                emit("\nTEST PASSED!")
            except Exception as e:
                emit(f"<!> {repr(e)}\n{traceback.format_exc()}")
                emit("\nTEST FAILED!")
            finally:
                event.set()
                emit("END")

        Thread(target=run, daemon=True).start()

        while True:
            item = await queue.get()
            if event.is_set() and item == "END\n":
                break
            yield item
