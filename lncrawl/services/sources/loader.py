from copy import copy
import logging
from pathlib import Path
from threading import Event, Lock, Thread
import time
from typing import Any
from zlib import crc32

from ...context import ctx
from ...exceptions import AbortedException, ServerErrors
from ...server.models import CrawlerInfo, SourceItem, SourceRelease
from ...utils.event_lock import EventLock
from ...utils.url_tools import normalize_url
from ..crawling.crawler import Crawler
from .bases import prune_bases
from .fts_store import FTSStore
from .helper import create_crawler_info, create_disabled_item, create_source_item
from .local import load_disabled_here, load_local
from .spec_sync import install_specs, sync_specs
from .spec_tier import load_specs

logger = logging.getLogger(__name__)

# Seconds before the published declarative sources are checked again.
SPEC_SYNC_INTERVAL = 60


def _release_at(root: Path) -> Any:
    from sourcelib.release import Release

    return Release(root)


class SourceLoader:
    """Reads the sources that are on disk, and keeps them up to date."""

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
