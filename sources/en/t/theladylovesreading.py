"""The Lady Loves Reading (theladylovesreading.com) - WordPress (Astra), REST API.

Novels are the ``series`` taxonomy (``/series/<slug>/``), not categories
(categories are genres). Each post belongs to one series; chapter titles
carry the series name as a prefix ("Series / ... / Chapter 106"), so the
prefix is stripped. Bodies are free; the site adds a Patreon footer
("early access") and a table-of-contents link, which are removed.
"""

from html import escape, unescape
import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_MAX_PAGES = 50
_CHAPTER_RE = re.compile(r"(Chapter\s+\d+[^/]*)$", re.IGNORECASE)
_HEAD_RE = re.compile(
    r"This entry is part\s+\d+\s+of\s+\d+\s+in the series.*?Table of Content\s*",
    re.IGNORECASE | re.DOTALL,
)
_FOOT_RE = re.compile(r"(?:Patreon\s*)?Enjoyed the chapter\?.*$", re.IGNORECASE | re.DOTALL)


class TheLadyLovesReadingCrawler(WpCategoryTemplate):
    base_url = ["https://theladylovesreading.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def _categories(self, query: str, pages: int) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            data = self._api(
                f"series?per_page=100&page={page}&hide_empty=true"
                f"&_fields=id,name,slug,link,count,description{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    def novel_category(self, novel: Novel) -> Dict[str, Any]:
        slug = str(novel.url).rstrip("/").split("/")[-1]
        data = self._api(
            f"series?slug={quote_plus(slug)}&_fields=id,name,slug,link,count,description"
        )
        if not isinstance(data, list) or not data:
            raise LNException(f"No series for {novel.url}")
        return data[0]

    def search(self, query: str) -> List[SearchResult]:
        return [self._cat_result(c) for c in self._categories(f"&search={quote_plus(query)}", 1)][
            :50
        ]

    def read_novel(self, novel: Novel) -> None:
        ser = self.novel_category(novel)
        self._category = ser
        novel.title = unescape(str(ser.get("name") or "")).strip()
        posts: List[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self._api(
                f"posts?series={ser['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break
        seen = set()
        locked = 0
        for p in posts:
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if (p.get("content") or {}).get("protected"):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            m = _CHAPTER_RE.search(title)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=m.group(1).strip() if m else title,
                    url=p["link"],
                    volume=1,
                    post_id=p["id"],
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        novel.volumes = [Volume(id=1)]
        if ser.get("description"):
            novel.synopsis = unescape(re.sub(r"<[^>]+>", " ", str(ser["description"]))).strip()

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        # The header ("This entry is part N of M ... Table of Content") and the
        # Patreon footer ("Enjoyed the chapter? ...") share paragraphs with the
        # text, so they are cut from the plain text, not by element.
        text = soup.get_text("\n")
        text = _HEAD_RE.sub("", text, count=1)
        text = _FOOT_RE.sub("", text)
        paras = [line.strip() for line in text.split("\n") if line.strip()]
        html = "".join(f"<p>{escape(p)}</p>" for p in paras)
        body = self.scraper.make_soup(html).body
        chapter.body = self.cleaner.extract_contents(body or self.scraper.make_soup(html))
