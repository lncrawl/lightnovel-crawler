import asyncio
from copy import copy
import logging
from pathlib import Path
from threading import Event, Thread
import time
import traceback
from urllib.parse import urlsplit
from zlib import crc32

from scraper import LAYERS, extract_host

from ...context import ctx
from ...core import Crawler
from ...core.tiers import LEGACY, SPEC, TIERS, describe, outranks
from ...exceptions import AbortedException, ServerError, ServerErrors
from ...server.models import CrawlerIndex, CrawlerInfo, SourceDiagnosis, SourceItem
from ...utils.event_lock import EventLock
from ...utils.fts_store import FTSStore
from ...utils.text_tools import normalize
from ...utils.url_tools import normalize_url
from .helper import (
    batch_import,
    create_crawler_info,
    create_disabled_item,
    create_source_item,
    load_offline_source,
    remove_downloaded,
    save_source,
)
from .local import load_local, remove_local, save_local
from .spec_sync import load_disabled, sync_specs, unpack_specs
from .spec_tier import available, load_specs
from .tester import run_crawler_test

logger = logging.getLogger(__name__)

# Failed downloads after which a sync leaves the rest for the next one.
MAX_FAILED_DOWNLOADS = 5

# Seconds before the published declarative sources are checked again.
SPEC_SYNC_INTERVAL = 60


class Sources:
    def __init__(self) -> None:
        self._signal: Event
        self._loader: Thread
        self._store: FTSStore
        self._index: CrawlerIndex
        self._sync_lock: EventLock
        self.crawlers: dict[str, type[Crawler]] = {}  # Map of cid -> crawler
        self.info: dict[str, CrawlerInfo] = {}  # Map of cid -> crawler info
        self.sources: dict[str, SourceItem] = {}  # Map of host -> source item
        self.disabled: dict[str, SourceItem] = {}  # Same, for the hosts nothing here serves
        self._last_spec_sync = float("-inf")

    @property
    def version(self) -> int:
        if not hasattr(self, "_index"):
            raise ServerErrors.source_not_loaded
        return self._index.v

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
        if hasattr(self, "_index"):
            del self._index
        self.sources.clear()
        self.disabled.clear()
        self._sync_lock.abort()

    def ensure_load(self):
        try:
            if hasattr(self, "_loader") and isinstance(self._loader, Thread):
                self._loader.join()
        except AbortedException:
            pass
        finally:
            if hasattr(self, "_loader"):
                delattr(self, "_loader")

    def load(self, sync_remote=True):
        self._signal = Event()
        self._store = FTSStore()
        self._sync_lock = EventLock()

        def loader():
            # load offline sources first
            self._unpack_specs()
            self.load_index(load_offline_source(sync_remote))

            # check online sources update
            if sync_remote:
                self.try_update()

        self._loader = Thread(target=loader, daemon=True)
        self._loader.start()

    def try_update(self) -> None:
        """Update if possible. The sources already loaded are good enough when it is not."""
        try:
            self.update()
        except Exception as e:
            logger.warning(f"Could not check for newer sources, using the current ones: {e}")

    def update(self, ignore_cache=False) -> None:
        # Specs first, so that a new Python index and new specs cost one reload between them.
        newer = None
        specs_changed = self._update_specs(ignore_cache)
        try:
            newer = self._update_crawlers(ignore_cache)
        finally:
            if newer is not None:
                self.load_index(newer)
                logger.info("Source synced.")
            elif specs_changed and hasattr(self, "_index"):
                self.load_index(self._index)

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
        """Download the published specs. True if there is something new to load.

        Never raises: the Python crawlers do not depend on it, and the copy already here still
        works.
        """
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
        except Exception as e:
            logger.warning(f"Could not update the declarative sources: {e}")
            return False

    def _update_crawlers(self, ignore_cache: bool) -> CrawlerIndex | None:
        """Download the newer Python crawlers. Returns the index to load, if there is one."""
        try:
            with self._sync_lock:
                if self._signal.is_set():
                    return None

                logger.info(f"Sync online sources (current={self.version})")
                online_index = ctx.github.fetch_online_source(ignore_cache)
                if not hasattr(self, "_index"):
                    return None
                if online_index.v <= self._index.v:
                    logger.info("Sources are up to date")
                    return None

                # download latest source files
                failed = 0
                crawlers = dict(online_index.crawlers)
                for id, source in online_index.crawlers.items():
                    if self._signal.is_set():
                        return None
                    current = self._index.crawlers.get(id)
                    if current and current.version >= source.version:
                        continue
                    try:
                        # A refused server stays refused, and asking again prolongs it.
                        if failed < MAX_FAILED_DOWNLOADS:
                            ctx.github.download_online_source(source.file_path)
                            logger.debug(f"Downloaded source: {source.file_path}")
                            continue
                    except Exception as e:
                        logger.warning(f"Failed to download source: {source.file_path}: {e}")
                    failed += 1
                    if current:
                        crawlers[id] = current
                    else:
                        del crawlers[id]

                # The index must describe the files that are here. Claiming the online version
                # after a failure would stop the missing ones from ever being fetched.
                if failed:
                    logger.warning(f"{failed} sources were not updated. Will retry on next sync.")
                    online_index = online_index.model_copy(
                        update={"v": self._index.v, "crawlers": crawlers}
                    )

                remove_downloaded(keep=online_index)
                save_source(ctx.config.crawler.user_index_file, online_index)
                return online_index
        except AbortedException:
            return None

    def load_index(self, index: CrawlerIndex) -> None:
        try:
            with self._sync_lock:
                if self._signal.is_set():
                    return

                # Loaded aside and taken over at the end, because it takes seconds and running
                # jobs look up their source meanwhile.
                loaded = copy(self)
                loaded._index = index
                loaded._store = FTSStore()
                loaded.info, loaded.crawlers, loaded.sources, loaded.disabled = {}, {}, {}, {}
                loaded._load_tiers()
                if not self._signal.is_set():
                    self.__dict__.update(
                        (name, getattr(loaded, name))
                        for name in ("_index", "_store", "info", "crawlers", "sources", "disabled")
                    )
                    self.log_tier_tally()
        except AbortedException:
            pass

    def _load_tiers(self) -> None:
        # import legacy crawlers (TODO: to be discontinued)
        root = ctx.config.crawler.user_sources
        listed = {info.file_path for info in self._index.crawlers.values()}
        published: list[Path] = []
        unlisted: list[Path] = []
        for file in root.glob("**/*.py"):
            known = file.relative_to(root.parent).as_posix() in listed
            (published if known else unlisted).append(file)
        self.load_crawlers(*ctx.config.crawler.local_sources.glob("**/*.py"), *published)

        # load the new specs tier
        self.load_specs()

        self.load_unlisted(*unlisted)

        # what an administrator changed here comes before either
        for crawler in load_local():
            self.add_local(crawler)

        # last, because a site that anything above reads is not turned off here
        self.load_disabled()

    def load_crawlers(self, *files: Path):
        for crawler in batch_import(*files):
            if self._signal.is_set():
                return
            self.add_crawler(crawler)

    def load_unlisted(self, *files: Path) -> None:
        """Load the files in the download folder that no index lists, for the hosts left over.

        They are crawlers somebody added, or ones that a version before 4.15 downloaded and never
        deleted. Nothing tells the two apart, so neither may take a host from the definitions, be it
        served or turned off there.
        """
        known = {*self.sources, *load_disabled(ctx.config.crawler.spec_sources)}
        for crawler in batch_import(*files):
            if self._signal.is_set():
                return
            crawler.base_url = [url for url in crawler.base_url if extract_host(url) not in known]
            if crawler.base_url:
                self.add_crawler(crawler)

    def load_specs(self):
        """Register the spec tier, if there is one.

        A spec serves its host when no Python crawler claims it. Replacing one is opt-in, because
        the spec would win whether or not it still works. Silent when the definitions directory or
        the interpreter is absent.
        """
        replace = ctx.config.crawler.use_spec_sources
        for host, crawler in load_specs(ctx.config.crawler.spec_sources).items():
            if self._signal.is_set():
                return
            if replace or host not in self.sources:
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
                self._store.insert(normalize_url(self.disabled[host].url), host)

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
        # add to index if not available
        name = crawler.__name__
        cid = getattr(crawler, "__id__")  # crawler id
        tier = getattr(crawler, "tier", LEGACY)
        if tier == SPEC:
            # Never from the index: it lists the Python tier only, and a cached entry would keep
            # describing the spec as it was before a sync.
            info = create_crawler_info(crawler)
        elif cid in self._index.crawlers:
            info = self._index.crawlers[cid]
        else:
            logger.info(f"Found non-indexed crawler: {name}")
            info = create_crawler_info(crawler)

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
            self._store.insert(normalize_url(url), item.domain)

    def save_local(self, domain: str, content: str) -> SourceItem:
        """Serve *domain* on this server with *content* from now on."""
        self.ensure_load()
        # Not `get_domain`: a turned-off site may be given a source here that works.
        host = extract_host(f"https://{domain}/")
        for crawler in save_local(host, content, self.sources.get(host)):
            self.add_local(crawler)
        return self.get_source(host)

    def remove_local(self, domain: str) -> SourceItem | None:
        """Go back to the published source for *domain*. None if nothing is published."""
        self.ensure_load()
        host = extract_host(f"https://{domain}/")
        if not remove_local(host, self.sources.get(host)):
            raise ServerErrors.not_found.with_extra(f"{host} has no local source")
        self.load_index(self._index)
        return self.sources.get(host)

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

        # add keys for searching
        self._store.insert(normalize_url(url), item.domain)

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
        try:
            source = self.get_source(domain)
        except ServerError:
            if not ctx.config.crawler.generic_fallback:
                raise
            return self._init_generic(url, domain, parser, timeout, probe)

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

    def _init_generic(
        self,
        url: str,
        domain: str,
        parser: str | None,
        timeout: float | None,
        probe: bool,
    ) -> Crawler:
        """Read a site nobody has written a crawler for, by guessing its structure.

        Deliberately not registered as a source: it has no `base_url`, answers for any
        host, and must never be mistaken for one that has been verified against the site.
        """
        from ...core.generic import GenericCrawler

        origin = f"{urlsplit(url).scheme or 'https'}://{urlsplit(url).netloc}/"
        ctx.logger.warn(f"No crawler for {domain}, guessing the page structure")
        open_session = ctx.scraper.probe if probe else ctx.scraper.open
        crawler = GenericCrawler(
            origin=origin,
            parser=parser,
            scraper=open_session(
                origin,
                parser=parser,
                rate_limit=GenericCrawler.request_rate_limit,
                timeout=timeout,
            ),
        )
        crawler.initialize()
        return crawler

    async def test_source(self, url: str, content: str):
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
                run_crawler_test(url, content, emit)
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
