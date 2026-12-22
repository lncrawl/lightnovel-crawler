"""novelbike.com (NovelBike) — Madara translation-group site."""

import logging
import re
from typing import Iterable, Tuple

from lncrawl.core import Chapter, Novel, PageSoup, Volume
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_TYPE_LABEL = re.compile(
    r"^((web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?|cn|kr|jp|en)$",
    re.IGNORECASE,
)


class NovelBikeCrawler(MadaraTLTemplate):
    base_url = ["https://novelbike.com/"]
    language = "en"

    @staticmethod
    def list_is_newest_first(entries: Iterable[Tuple[str, PageSoup]]) -> bool:
        return False

    def parse_madara_chapters(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_madara_chapters(soup, novel)
        keep = [c for c in novel.chapters if not c.url.rstrip("/").endswith("/n-a")]
        if len(keep) < len(novel.chapters):
            logger.info(
                "Dropped %d chapter(s) with a broken /n-a/ URL",
                len(novel.chapters) - len(keep),
            )
        used = [v for v in novel.volumes if any(c.volume == v.id for c in keep)]
        remap = {v.id: i for i, v in enumerate(used, 1)}
        novel.volumes = [Volume(id=remap[v.id], title=v.title) for v in used]
        novel.chapters = [
            Chapter(
                id=i,
                title=ch.title,
                url=ch.url,
                volume=remap[ch.volume] if ch.volume is not None else None,
            )
            for i, ch in enumerate(keep, 1)
        ]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        seen = set()
        tags = []
        for t in novel.tags:
            key = t.casefold()
            if _TYPE_LABEL.match(t) or key in seen:
                continue
            seen.add(key)
            tags.append(t)
        novel.tags = tags
