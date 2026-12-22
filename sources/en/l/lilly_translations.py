"""lilly-translations.com - fan translations, self-hosted WordPress.

One WordPress category = one novel, posts = chapters (WpCategoryTemplate).

Catalog: the novel list is the site's own header menu. A menu link to a
top-level page (``/<slug>/``) is a novel only when that page carries the
novel metadata block (``.wp-block-media-text__content`` with an Author label).
Chapter links and the release-schedule page do not carry it and are left out.

The novel's category is the top-level category whose slug equals the page slug,
or whose name equals the page title. When the page and the category use
different slugs, the name decides.

Quirks handled here:
- Category posts carry their parent category ids too, so querying a top-level
  category returns the whole novel. Arc categories are never catalog entries.
- Chapter bodies end with a plain "Prev / Table of Contents / Next" line, which
  is dropped. Translator notes are kept.
"""

from collections import Counter
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_NON_NOVEL_PAGES = ("category", "tag", "author", "page", "feed", "search")

_NAV_LINE = re.compile(
    r"^\s*(?:(?:Prev(?:ious)?|Next|Table of Contents)\s*(?:/\s*)?)+$", re.IGNORECASE
)


def _toc_sections(soup: PageSoup) -> List[Tuple[str, Any]]:
    """(name, [chapter urls]) per table-of-contents section with links, in order.

    A name used by several sections gets its arc position appended.
    """
    sections: List[Any] = []
    for el in soup.select(".sh-link, .sh-content"):
        if "sh-link" in str(el.get("class") or "").split():
            name = re.sub(r"\s*\(?\s*Show\s*\)?\s*$", "", el.get_text(" ", strip=True)).strip()
            sections.append((name, []))
        elif sections:
            for a in el.select("a[href]"):
                sections[-1][1].append(str(a["href"]).split("#")[0])
    kept = [(n, u) for n, u in sections if n and u]
    counts = Counter(n for n, _ in kept)
    return [(f"{n} ({i})" if counts[n] > 1 else n, u) for i, (n, u) in enumerate(kept, start=1)]


class LillyTranslationsCrawler(WpCategoryTemplate):
    base_url = ["https://lilly-translations.com/"]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    _META_BLOCK = ".wp-block-media-text__content"

    def initialize(self) -> None:
        super().initialize()
        self._menu: Optional[List[Dict[str, Any]]] = None
        self._cats: Optional[List[Dict[str, Any]]] = None
        self._fields: Dict[str, Any] = {}
        self._page_title = ""
        self._toc: List[Tuple[str, Any]] = []

    # -- site structure ------------------------------------------------ #

    def _slug_of(self, href: str) -> Optional[str]:
        """Return the slug of a single-segment page link on this site."""
        href = (href or "").split("#")[0].split("?")[0]
        if not href.startswith(self.home_url):
            return None
        path = href[len(self.home_url) :].strip("/")
        if not path or "/" in path or path.startswith("wp-") or path in _NON_NOVEL_PAGES:
            return None
        return path

    def _all_categories(self) -> List[Dict[str, Any]]:
        if self._cats is None:
            self._cats = []
            for page in range(1, 6):
                data = self._api(
                    f"categories?per_page=100&page={page}&_fields=id,name,slug,count,parent"
                )
                if not isinstance(data, list) or not data:
                    break
                self._cats += data
                if len(data) < 100:
                    break
        return self._cats

    def _category_for(self, slug: str, title: str) -> Optional[Dict[str, Any]]:
        """Top-level, non-empty category of a novel page (slug first, then name)."""
        cats = self._all_categories()
        counts = {c["id"]: c.get("count", 0) for c in cats}

        def top(c: Dict[str, Any]) -> bool:
            return bool(c.get("parent", 0) == 0 or counts.get(c.get("parent"), 0) == 0)

        live = [c for c in cats if c.get("count", 0) > 0 and top(c)]
        for c in live:
            if c.get("slug") == slug:
                return c

        def norm(s: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", unescape(s).lower())

        for c in live:
            if norm(c.get("name", "")) == norm(title):
                return c
        return None

    # -- novel page ---------------------------------------------------- #

    def _fetch_novel_page(self, url: str) -> Optional[Dict[str, Any]]:
        soup = self.scraper.get_soup(url)
        block = soup.select_one(self._META_BLOCK)
        if not block or "Author" not in block.get_text():
            return None
        fields: Dict[str, Any] = {}
        key = None
        for el in block.find_all("p"):
            strong = el.find("strong")
            if strong:
                key = strong.get_text(" ", strip=True).rstrip(":").lower()
                parts = el.get_text("\n", strip=True).split("\n")[1:]
                fields.setdefault(key, []).extend(x for x in parts if x)
            elif key:
                text = el.get_text(" ", strip=True)
                if text:
                    fields.setdefault(key, []).append(text)
        title_tag = soup.select_one("title")
        title = unescape(title_tag.string or "").rsplit(" – ", 1)[0].strip() if title_tag else ""
        return {
            "title": title,
            "fields": fields,
            "url": url,
            "toc": _toc_sections(soup),
        }

    def _novel_menu(self) -> List[Dict[str, Any]]:
        if self._menu is not None:
            return self._menu
        home = self.scraper.get_soup(self.home_url)
        header = home.select_one("header") or home.body
        if not header:
            raise LNException(f"No novel menu at {self.home_url}")
        seen = set()
        out: List[Dict[str, Any]] = []
        for a in header.select("a[href]"):
            slug = self._slug_of(str(a["href"]))
            if not slug or slug in seen:
                continue
            seen.add(slug)
            page = self._fetch_novel_page(f"{self.home_url}{slug}/")
            if page:
                page["slug"] = slug
                out.append(page)
        self._menu = out
        return out

    def _results(self, entries: List[Dict[str, Any]]) -> List[SearchResult]:
        out: List[SearchResult] = []
        for e in entries:
            cat = self._category_for(e["slug"], e["title"])
            if not cat:
                continue
            out.append(
                SearchResult(
                    title=e["title"],
                    url=e["url"],
                    info=f"{cat.get('count', 0)} chapters",
                )
            )
        return out

    # -- template hooks ------------------------------------------------ #

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        entries = [e for e in self._novel_menu() if q in e["title"].lower()]
        return self._results(entries)[:50]

    def novel_category(self, novel: Novel) -> Dict[str, Any]:
        slug = str(novel.url).rstrip("/").split("/")[-1]
        page = self._fetch_novel_page(f"{self.home_url}{slug}/")
        if not page:
            raise LNException(f"No novel page at {novel.url}")
        cat = self._category_for(slug, page["title"])
        if not cat:
            raise LNException(f"No category for {novel.url}")
        self._fields = page["fields"]
        self._page_title = page["title"]
        self._toc = page["toc"]
        return cat

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        novel.title = self._page_title or novel.title
        f = self._fields
        if f.get("author"):
            novel.author = ", ".join(f["author"])
        if f.get("original title"):
            novel.alternative_titles = list(f["original title"])
        if f.get("description"):
            novel.synopsis = "\n".join(f["description"])

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        sections = self._toc
        if not sections:
            return
        where: Dict[str, Any] = {}
        for idx, (_, urls) in enumerate(sections):
            for u in urls:
                where.setdefault(u.rstrip("/"), idx)
        novel.volumes = [Volume(id=i + 1, title=name) for i, (name, _) in enumerate(sections)]
        current = 0
        for ch in novel.chapters:
            current = where.get(ch.url.rstrip("/"), current)
            ch.volume = current + 1

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        for p in soup.select("p"):
            if _NAV_LINE.match(p.get_text(" ", strip=True)):
                p.decompose()
        super().parse_chapter_body(soup, chapter)
