from collections.abc import Generator
import hashlib
import importlib.util
import inspect
import logging
from pathlib import Path
import types

from scraper import extract_host, validate_url

from ...context import ctx
from ...core import Crawler
from ...core.tiers import LEGACY, SPEC
from ...server.models import CrawlerIndex, CrawlerInfo, SourceItem
from ...utils.log_sink import replace_logger
from ...utils.time_utils import current_timestamp

logger = logging.getLogger(__name__)


def load_source(file: Path) -> CrawlerIndex:
    json_str = file.read_text(encoding="utf-8")
    return CrawlerIndex.model_validate_json(json_str)


def save_source(file: Path, content: CrawlerIndex):
    file.parent.mkdir(parents=True, exist_ok=True)
    json_str = content.model_dump_json(indent=2)
    file.write_text(json_str, encoding="utf-8")


def remove_downloaded(keep: CrawlerIndex | None = None) -> None:
    """Delete the downloaded crawlers, except the ones that *keep* lists.

    A copy left behind goes on serving its hosts ahead of whatever replaced it. Only what the last
    saved index lists was downloaded, so a file somebody added themselves is never touched.
    """
    saved = ctx.config.crawler.user_index_file
    if not saved.is_file():
        return
    root = ctx.config.crawler.user_sources.resolve()
    listed = {info.file_path for info in keep.crawlers.values()} if keep else set()
    for info in load_source(saved).crawlers.values():
        file = (root.parent / info.file_path).resolve()
        if info.file_path in listed or not file.is_relative_to(root) or not file.is_file():
            continue
        file.unlink()
        logger.info(f"Removed a downloaded source: {info.file_path}")


def load_offline_source(check_user=True) -> CrawlerIndex:
    # get local index
    local_file = ctx.config.crawler.local_index_file
    local_index = load_source(local_file)

    if not check_user:
        return local_index

    # get user index. use local index if not available
    user_file = ctx.config.crawler.user_index_file
    if not user_file.is_file():
        return local_index
    user_index = load_source(user_file)

    # check latest index. use local index if it is latest
    if user_index.v < local_index.v:
        # This build carries every crawler in its index, and newer than what was downloaded.
        remove_downloaded()
        # Saved, so that the next sync knows what the files here are measured against.
        save_source(user_file, local_index)
        return local_index
    return user_index


def has_method(crawler: type[Crawler], method: str):
    """Checks if crawler has a callable method"""
    return hasattr(crawler, method) and callable(getattr(crawler, method))


def batch_import(*files: Path):
    for file in files:
        yield from import_crawlers(file)


def import_crawlers(file: Path, strict: bool = False) -> Generator[type[Crawler], None, None]:
    # validate the file
    if not file.is_file():
        return
    if file.name.startswith("_") or not file.name[0].isalnum():
        return
    file = file.absolute()

    # import modules from the file
    try:
        mod_name = hashlib.md5(file.name.encode()).hexdigest()
        spec = importlib.util.spec_from_file_location(mod_name, file)
        if not (spec and spec.loader):
            raise ImportError("Unexpected spec")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.__name__ = mod_name
        module.__file__ = str(file)
    except Exception as e:
        if strict:
            raise
        logger.warning(f"\\[{file}] Failed to load: {repr(e)}")
        return

    # extract all valid crawlers
    try:
        yield from extract_crawlers(module)
    except Exception as e:
        if strict:
            raise
        logger.warning(f"\\[{file}] Failed to extract crawlers: {repr(e)}")
        return


def extract_crawlers(module: types.ModuleType) -> Generator[type[Crawler], None, None]:
    assert module.__file__
    mod_name = module.__name__
    file = Path(module.__file__)
    log_sink = replace_logger(module)

    for key in dir(module):
        crawler = getattr(module, key)
        if (
            crawler is Crawler
            or type(crawler) is not type(Crawler)
            or not issubclass(crawler, Crawler)
            or crawler.__dict__.get("is_template")
            or getattr(crawler, "__module__", "") != mod_name
        ):
            continue

        if inspect.isabstract(crawler):
            logger.info(f"\\[{file}] Incomplete or abstract crawler: {crawler}")
            continue

        base_url = getattr(crawler, "base_url", [])
        urls = [base_url] if isinstance(base_url, str) else base_url
        urls = [str(url).lower().strip("/") + "/" for url in urls]
        urls = list(dict.fromkeys(url for url in urls if validate_url(url)))
        urls.sort(key=lambda url: not url.startswith("https://"))
        if not urls:
            logger.info(f"\\[{file}] No base url: {crawler}")
            continue
        crawler.base_url = urls

        if file.is_file():
            file_time = int(file.stat().st_mtime)
        else:
            file_time = current_timestamp() // 1000

        id = hashlib.md5(str(crawler).encode()).hexdigest()
        setattr(crawler, "__id__", id)
        setattr(crawler, "__logs__", log_sink)
        setattr(crawler, "__file__", str(file))
        setattr(crawler, "__module_obj__", module)
        setattr(crawler, "version", file_time)

        yield crawler


def create_crawler_info(crawler: type[Crawler]):
    file = Path(getattr(crawler, "__file__"))

    local_root = ctx.config.crawler.local_sources.parent
    user_root = ctx.config.crawler.user_sources.parent
    if getattr(crawler, "tier", LEGACY) == SPEC:
        # Relative to the definitions repository, wherever its copy happens to be.
        file_path = f"specs/{file.name}"
    elif file.is_relative_to(ctx.config.crawler.local_edits):
        file_path = file.relative_to(ctx.config.crawler.local_edits).as_posix()
    elif file.is_relative_to(local_root):
        file_path = file.relative_to(local_root).as_posix()
    elif file.is_relative_to(user_root):
        file_path = file.relative_to(user_root).as_posix()
    else:
        file_path = file.as_posix()

    language = file_path.split("/")[1]
    language = getattr(crawler, "language", "") or language
    return CrawlerInfo(
        file_path=file_path,
        id=getattr(crawler, "__id__"),
        md5=getattr(crawler, "__module__"),
        version=int(getattr(crawler, "version")),
        base_urls=getattr(crawler, "base_url"),
        language=language,
        has_mtl=crawler.has_mtl,
        has_manga=crawler.has_manga,
        can_login=crawler.can_login,
        can_search=crawler.can_search,
        request_rate_limit=crawler.request_rate_limit,
    )


def create_source_item(url: str, info: CrawlerInfo, tier: str = LEGACY):
    return SourceItem(
        url=url,
        domain=extract_host(url),
        tier=tier,
        crawler_id=info.id,
        file_path=info.file_path,
        md5=info.md5,
        version=info.version,
        language=info.language,
        has_manga=info.has_manga,
        has_mtl=info.has_mtl,
        can_search=info.can_search,
        can_login=info.can_login,
        request_rate_limit=info.request_rate_limit,
        total_commits=info.total_commits,
        contributors=info.contributors,
    )


def create_disabled_item(host: str, reason: str) -> SourceItem:
    """A site nothing here reads, listed so that a user can see why."""
    return SourceItem(
        url=f"https://{host}/",
        domain=host,
        tier=SPEC,
        crawler_id="",
        file_path=f"disabled/{host}.yaml",
        is_disabled=True,
        disable_reason=reason,
        md5="",
        version=0,
        language="",
        total_commits=0,
    )
