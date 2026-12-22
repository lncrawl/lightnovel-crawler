"""Aerial Rain Translation (aerialrain.com) — English translations of Chinese web novels.

A WordPress (Astra) site where each novel is a page at the site root
(``/<novel-slug>/``) and its chapters are posts under it
(``/<novel-slug>/<chapter-slug>/``). The novel page carries the metadata in a
packed field block (Original Title / Author / Genre, ``<br>``-separated), the
synopsis after a "Synopsis :" label, the cover as the first content image and
the table of contents in a ``.frame-links-wrapper`` list (newest first). The
TOC lists only the free public chapters; advanced chapters live on the
site's separate advanced TOC / Patreon and are not part of it. Search uses
the WordPress REST search endpoint restricted to pages; the novel categories
are walked over the REST API to know which pages are novels.

Chapter bodies are ``.entry-content`` minus the site's trailing
TOC-navigation / Ko-fi / sponsored-chapters boilerplate (the footnote list
that follows it is content and stays).
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    parse_status,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_MAX_BROWSE_PAGES = 5
_NON_NOVEL_CATEGORIES = {"announcement", "uncategorized"}
_FIELD_RE = re.compile(
    r"^(Original Title|Author|Authors|Genre|Genres|Similar Novels)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_JUNK_TEXT_RE = re.compile(
    r"^<\s*TOC\b|Wants more chapters\?|Click this page for the status of sponsored",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return " ".join(str(text).split())


class AerialRainCrawler(CrawlerTemplate):
    base_url = ["https://aerialrain.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".ko-fi-button"])

    # -- listings ------------------------------------------------------- #

    def _categories_page(self, page: int) -> List[Dict[str, Any]]:
        url = (
            f"{self._home}wp-json/wp/v2/categories"
            f"?per_page=100&page={page}&_fields=name,slug,link,count"
        )
        data = self.scraper.get_json(url)
        return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []

    @staticmethod
    def _is_novel_category(cat: Dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "")
        return bool(slug) and slug not in _NON_NOVEL_CATEGORIES and int(cat.get("count") or 0) > 0

    def _novel_categories(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        categories: List[Dict[str, Any]] = []
        for page in range(1, _MAX_BROWSE_PAGES + 1):
            batch = self._categories_page(page)
            categories.extend(c for c in batch if self._is_novel_category(c))
            if len(batch) < 100 or (limit is not None and len(categories) >= limit):
                break
        return categories

    def search(self, query: str) -> List[SearchResult]:
        url = (
            f"{self._home}wp-json/wp/v2/search"
            f"?search={quote_plus(query)}&per_page=50&type=post&subtype=page"
        )
        data = self.scraper.get_json(url)
        results: List[SearchResult] = []
        if not isinstance(data, list):
            return results
        # pages alone include utility pages (advanced TOC, glossary, …);
        # a novel page's slug is also a post category holding chapters
        novel_slugs = {str(c.get("slug") or "") for c in self._novel_categories()}
        for item in data:
            if not isinstance(item, dict):
                continue
            item_url = str(item.get("url") or "")
            segments = [s for s in urlparse(item_url).path.split("/") if s]
            if len(segments) != 1 or (novel_slugs and segments[0] not in novel_slugs):
                continue
            title = _clean(unescape(str(item.get("title") or "")))
            if title:
                results.append(SearchResult(title=title, url=item_url))
        return results

    # -- novel ---------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        content = soup.select_one(".entry-content") or soup
        article = soup.select_one("article") or soup
        title_el = article.select_one("h1") or soup.find("h1")
        if not title_el:
            raise LNException(f"Not an Aerial Rain novel page: {novel.url}")
        novel.title = _clean(title_el.get_text(" ", strip=True))

        self._parse_fields(content, novel)
        self._parse_synopsis(content, novel)
        self._parse_cover(content, novel)
        self._parse_status(soup, novel)
        self._parse_toc(content, soup, novel)

    def _parse_status(self, soup: PageSoup, novel: Novel) -> None:
        # Every page nav groups the novels under Ongoing / Completed /
        # Hiatus section items (desktop and mobile menus). Climb from the
        # novel's nav link to the section <li>'s direct link text; the flat
        # page-list menu has no section item and yields nothing. When the
        # duplicate menus disagree, leave the status unknown.
        novel_slug = urlparse(novel.url).path.strip("/").split("/")[0]
        if not novel_slug:
            return
        statuses: Set[str] = set()
        for a in soup.find_all("a", href=True):
            if urlparse(str(a["href"])).path.strip("/") != novel_slug:
                continue
            for ancestor in a.parents():
                if ancestor.name != "li":
                    continue
                direct = ancestor.find("a", recursive=False)
                if not direct:
                    continue
                text = _clean(direct.get_text(" ", strip=True))
                text = re.sub(r"\s*▼\s*$", "", text)
                text = re.sub(r"\s*novels\s*$", "", text, flags=re.IGNORECASE)
                status = parse_status(text)
                if status is not None:
                    statuses.add(status)
                    break
        novel.status = statuses.pop() if len(statuses) == 1 else NovelStatus.unknown.value

    def _parse_fields(self, content: PageSoup, novel: Novel) -> None:
        genres: List[str] = []
        for p in content.find_all("p"):
            if "Original Title:" not in p.get_text():
                continue
            for br in p.find_all("br"):
                br.replace_with("\n")
            for line in p.get_text("\n", strip=False).splitlines():
                m = _FIELD_RE.match(line.strip())
                if not m:
                    continue
                label, value = m.group(1).lower(), m.group(2).strip()
                if not value:
                    continue
                if label == "original title":
                    novel.alternative_titles.append(value)
                elif label in ("author", "authors"):
                    novel.author = value
                elif label in ("genre", "genres"):
                    genres = [g.strip() for g in value.split(",") if g.strip()]
                # "Similar Novels" links are navigation, not metadata
            break
        if genres:
            novel.genres = genres
            novel.tags = list(genres)
        for a in content.find_all("a", href=True):
            if "novelupdates.com/series/" in str(a["href"]):
                novel.novelupdates_url = str(a["href"])
                break

    def _parse_synopsis(self, content: PageSoup, novel: Novel) -> None:
        paragraphs: List[str] = []
        in_synopsis = False
        for el in content.find_all(recursive=False):
            text = _clean(el.get_text(" ", strip=True))
            if not in_synopsis:
                if el.name == "p" and re.match(r"^Synopsis\s*:?$", text, re.IGNORECASE):
                    in_synopsis = True
                continue
            if "arconix-toggle-wrap" in (el.get("class") or "") or el.name in (
                "h2",
                "h3",
                "hr",
            ):
                break
            if el.name in ("p", "blockquote") and text:
                paragraphs.append(text)
        if paragraphs:
            novel.synopsis = "\n\n".join(paragraphs)

    def _parse_cover(self, content: PageSoup, novel: Novel) -> None:
        for img in content.find_all("img"):
            url = image_url(self, img)
            if url and "patreon" not in url.lower() and "patron" not in url.lower():
                novel.cover_url = url
                return

    def _parse_toc(self, content: PageSoup, soup: PageSoup, novel: Novel) -> None:
        novel_slug = urlparse(novel.url).path.strip("/").split("/")[0]
        prefix = f"/{novel_slug}/"
        wrapper = content.select_one(".frame-links-wrapper")
        scope: PageSoup = wrapper or content
        rows: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        for a in scope.find_all("a", href=True):
            href = str(a["href"])
            path = urlparse(href).path
            if not path.startswith(prefix) or path.rstrip("/") == prefix.rstrip("/"):
                continue
            if path.count("/") < 2 or href.split("#")[0] in seen:
                continue
            seen.add(href.split("#")[0])
            url = self.absolute_url(href)
            if not url.endswith("/"):
                url += "/"  # absolute_url drops the trailing slash
            # the link text is the chapter title; a sibling span holds dates
            rows.append((url, _clean(a.get_text(" ", strip=True))))
        rows.reverse()  # newest first on the page
        for url, title in rows:
            novel.add_chapter(id=len(novel.chapters) + 1, title=title, url=url)
        if not novel.chapters:
            logger.warning("No chapters in TOC: %s", novel.url)

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter (not downloadable): {chapter.url}")
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in list(body.find_all(recursive=False)):
            el_class: str = el.get("class") or ""
            is_kofi = "ko-fi-button" in el_class
            text = _clean(el.get_text(" ", strip=True))
            if is_kofi or _JUNK_TEXT_RE.search(text) or el.has_attr("data-inserter"):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
