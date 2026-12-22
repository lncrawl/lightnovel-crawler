"""Ocean Tales (oceanstale.com) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

- Catalog and novel record: ``/wp-json/wp/v2/webnovel``. Title, synopsis,
  status, genres and translator come from the record; cover is embedded media.
- Chapter list: the novel feed ``/novels/<slug>/feed/?paged=N`` (50 items per
  page, newest first, reversed).
- Body: ``/wp-json/wp/v2/chapter?slug=<slug>`` (``content.rendered``).
"""

from html import unescape
import re
from typing import List, Tuple
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.DOTALL)


class OceanTalesCrawler(WPWebnovelTemplate):
    base_url = ["https://oceanstale.com/"]
    language = "en"
    empty_info = ""

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").split("/")[-1]
        recs = self.scraper.get_json(
            f"{self.api}webnovel?slug={quote_plus(slug)}&_embed=wp:featuredmedia"
        )
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {novel.url}")
        rec = recs[0]

        novel.title = unescape(rec.get("title", {}).get("rendered", "")).strip()
        novel.cover_url = self._embedded_cover(rec) or ""
        novel.synopsis = self._text_of(rec.get("content", {}).get("rendered", ""))
        novel.tags = self._names_of("novel_genre", rec.get("novel_genre"))
        novel.translators = self._names_of("novel_translator", rec.get("novel_translator"))
        novel.status = self._status_of(rec.get("novel_status"))

        for url, title in self._feed_items(slug, novel.url):
            novel.chapters.append(Chapter(id=len(novel.chapters) + 1, url=url, title=title))
        if not novel.chapters:
            raise LNException("No chapters in the novel feed")

    def _feed_items(self, slug: str, novel_url: str) -> List[Tuple[str, str]]:
        """(url, title) of every chapter, oldest first, from the paged novel feed."""
        items: List[Tuple[str, str]] = []
        seen = set()
        for page in range(1, 41):  # 50 chapters per feed page
            url = f"{novel_url.rstrip('/')}/feed/" + (f"?paged={page}" if page > 1 else "")
            try:
                xml = self.scraper.get(url).text
            except Exception:
                break  # a page past the end answers 404
            found = 0
            for block in _ITEM_RE.findall(xml):
                link = re.search(r"<link>\s*(.*?)\s*</link>", block, re.DOTALL)
                title = re.search(r"<title>\s*(.*?)\s*</title>", block, re.DOTALL)
                if not link or link.group(1) in seen:
                    continue
                seen.add(link.group(1))
                items.append(
                    (
                        link.group(1),
                        unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", title.group(1)) if title else ""),
                    )
                )
                found += 1
            if found == 0:
                break
        items.reverse()
        return items

    def download_chapter(self, chapter: Chapter) -> None:
        slug = chapter.url.rstrip("/").split("/")[-1]
        recs = self.scraper.get_json(f"{self.api}chapter?slug={quote_plus(slug)}&_fields=content")
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No chapter record for {chapter.url}")
        body = recs[0].get("content", {}).get("rendered", "")
        if not body.strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        chapter.body = str(body)
