from pathlib import Path

from scraper import extract_host

from ...server.models import CrawlerInfo, SourceItem
from ..crawling.crawler import Crawler


def create_crawler_info(crawler: type[Crawler]) -> CrawlerInfo:
    file = Path(getattr(crawler, "__file__"))
    return CrawlerInfo(
        # Relative to the definitions repository, wherever its copy happens to be.
        file_path=f"specs/{file.name}",
        id=getattr(crawler, "__id__"),
        version=int(getattr(crawler, "version")),
        base_urls=getattr(crawler, "base_url"),
        language=crawler.language,
        has_mtl=crawler.has_mtl,
        has_manga=crawler.has_manga,
        can_login=crawler.can_login,
        can_search=crawler.can_search,
        request_rate_limit=crawler.request_rate_limit,
    )


def create_source_item(url: str, info: CrawlerInfo) -> SourceItem:
    return SourceItem(
        url=url,
        domain=extract_host(url),
        crawler_id=info.id,
        file_path=info.file_path,
        version=info.version,
        updated_at=info.version,
        language=info.language,
        has_manga=info.has_manga,
        has_mtl=info.has_mtl,
        can_search=info.can_search,
        can_login=info.can_login,
        request_rate_limit=info.request_rate_limit,
    )


def create_disabled_item(host: str, reason: str) -> SourceItem:
    """A site nothing here reads, listed so that a user can see why."""
    return SourceItem(
        url=f"https://{host}/",
        domain=host,
        crawler_id="",
        file_path=f"disabled/{host}.yaml",
        is_disabled=True,
        disable_reason=reason,
        version=0,
        language="",
    )
