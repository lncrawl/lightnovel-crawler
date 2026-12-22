"""Hidamarisou Translations (hidamarisoutranslations.com) - self-hosted WordPress.

One post category is one novel; posts are chapters. The catalog, chapter list
and bodies all come from the public REST API through ``WpCategoryTemplate``.
Uncategorized is excluded by the template. Protected or "Protected:" posts
are skipped and counted in the log. The site shows no cover or author on the
category page (its only byline is the translation group), so those fields are
left empty.

Status comes from the site menu: the status-headed groups ("Weekly ongoing
...", "Completed ...", "Dropped ...") list each novel's page, and a novel takes
the group of the menu page whose content links to most of its chapters. The
Patreon call and the "<<Previous Chapter Index Next Chapter>>" line that the
site appends to chapter bodies are removed.
"""

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

_MAX_PAGES = 50
_MENU_STATUS = (
    (re.compile(r"dropped|cancel", re.IGNORECASE), NovelStatus.cancelled),
    (re.compile(r"complet", re.IGNORECASE), NovelStatus.completed),
    (re.compile(r"ongoing|weekly|sporadic", re.IGNORECASE), NovelStatus.ongoing),
)
_PATREON_LINE = re.compile(r"^Join my patreon\b", re.IGNORECASE)
_NAV_LINE = re.compile(r"<<\s*Previous Chapter\b", re.IGNORECASE)


def _norm(url: str) -> str:
    return unquote(url).rstrip("/")


def _is_boilerplate(text: str) -> bool:
    return len(text) <= 200 and bool(_PATREON_LINE.search(text) or _NAV_LINE.search(text))


class HidamariSouTranslationsCrawler(WpCategoryTemplate):
    base_url = ["https://hidamarisoutranslations.com/"]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._menu: Optional[Tuple[List[Any], Dict[str, Any]]] = None
        self._novel_soup: PageSoup = PageSoup()

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        # The status comes from comparing the chapter list with the menu pages.
        self._novel_soup = soup

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        self.parse_novel_extras(self._category, self._novel_soup, novel)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for el in list(soup.children):
            if not el:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if _is_boilerplate(text):
                el.decompose()
        super().parse_chapter_body(soup, chapter)

    def _load_menu(self) -> Tuple[List[Any], Dict[str, Any]]:
        soup = self.scraper.get_soup(self.home_url)
        groups: List[Any] = []  # (status, [page keys]) for each status-headed menu group
        for li in soup.select("li.menu-item-has-children"):
            head = li.find("a", recursive=False)
            if not head or head.get("href"):
                continue
            status = next(
                (s for rx, s in _MENU_STATUS if rx.search(head.get_text(" ", strip=True))),
                None,
            )
            if status is None:
                continue
            keys = [_norm(str(a["href"])) for a in li.select("ul.sub-menu a[href]")]
            groups.append((status, keys))
        page_links: Dict[str, Any] = {}
        for page in range(1, _MAX_PAGES + 1):
            data = self._api(f"pages?per_page=100&page={page}&_fields=link,content.rendered")
            if not isinstance(data, list) or not data:
                break
            for p in data:
                body = (p.get("content") or {}).get("rendered", "")
                hrefs = self.scraper.make_soup(body).select("a[href]")
                page_links[_norm(p.get("link", ""))] = {_norm(str(a["href"])) for a in hrefs}
            if len(data) < 100:
                break
        return groups, page_links

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        if self._menu is None:
            self._menu = self._load_menu()
        groups, page_links = self._menu
        chapter_urls = {_norm(c.url) for c in novel.chapters}
        best, best_hits = None, 0
        for status, keys in groups:
            for key in keys:
                hits = len(chapter_urls & page_links.get(key, set()))
                if hits > best_hits:
                    best, best_hits = status, hits
        if best is not None:
            novel.status = best.value
