"""zkytl.wordpress.com - English translations of Japanese web novels.

WordPress.com blog. Each novel is a post category and its chapters are the posts
in that category (``WpCategoryTemplate``). The REST calls go to the public
WordPress.com API for the site.

Categories are named by short codes. A novel's title comes from the home-page
menu: a link whose text equals the category name points to a site page, and that
page's title is the novel title. A category with no such link keeps its own name
as the title. The page's text may give the author (``Author:``) and an alternative
title (``Alternative Title:``); both are read when labelled.

Chapter body: the post's ``content.rendered``, without the navigation line
(``Prev | ToC | Next``) and without the support links that some posts end with.
Protected or "Private:" posts are skipped and counted by the template.

Duplicate categories: a category is merged into the novel another category resolves to
when its slug is that novel's page slug or its name is that page's title. Browse lists
the novel once; its chapters are the posts of all merged categories, deduplicated by URL.

Synopsis: the blurb on the novel page (paragraphs after the credits). A trailing "(WN)"
is removed from titles and sets the edition to "Web Novel". A chapter title starting with
the novel's own category name or menu code loses that prefix.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_AUTHOR_RE = re.compile(
    r"\bAuthors?\s*:\s*(.+?)\s+(?=(?:Raws?|Sources?|Alternative Titles?|Synopsis|Support)\b|$)",
    re.IGNORECASE,
)
_ALT_RE = re.compile(
    r"\bAlternative Titles?\s*:\s*(.+?)\s+(?=(?:Author|Raws?|Sources?|Synopsis|Support)\b|$)",
    re.IGNORECASE,
)
_NAV_RE = re.compile(
    r"(?:prev(?:ious)?|toc|next)(?:\s*[|·•]?\s*(?:prev(?:ious)?|toc|next))*",
    re.IGNORECASE,
)
_SUPPORT_HREF_RE = re.compile(r"patreon\.com", re.IGNORECASE)
_CREDIT_RE = re.compile(
    r"^(?:Authors?|Raws?|Sources?|Translators?|Alternative Titles?)\s*:", re.IGNORECASE
)
_SYNOPSIS_RE = re.compile(r"^Synopsis\s*:\s*(.*)$", re.IGNORECASE)
_CHAPTERS_RE = re.compile(r"^(?:Chapters?|Table of Contents|Contents)\s*:?$", re.IGNORECASE)
_PROMO_RE = re.compile(r"^(?:Support the author|Want more\?)", re.IGNORECASE)
_ARC_RE = re.compile(r"^~.*~$")
_WN_RE = re.compile(r"\s*\(WN\)\s*$", re.IGNORECASE)
_MAX_PAGES = 50


def _norm(text: str) -> str:
    """Case- and whitespace-insensitive form of a name or a link text."""
    return " ".join(unescape(text).split()).upper()


def _page_title(page: Dict[str, Any]) -> str:
    return " ".join(unescape((page.get("title") or {}).get("rendered", "")).split())


def _split_edition(title: str) -> Tuple[str, str]:
    """The title without a trailing "(WN)" tag, and the edition that tag names ("" if none)."""
    if _WN_RE.search(title):
        return _WN_RE.sub("", title).strip(), "Web Novel"
    return title, ""


def _strip_prefix(title: str, prefixes: List[str]) -> str:
    """Drop the novel's own code or name from the start of a title: "LIV Chapter 1" -> "Chapter 1"."""
    for prefix in sorted(prefixes, key=len, reverse=True):
        m = re.match(re.escape(prefix) + r"(?!\w)[\s:\-–—|]*(?=\S)", title, re.IGNORECASE)
        if m:
            return title[m.end() :]
    return title


def _page_synopsis(soup: PageSoup) -> str:
    """The novel blurb: the paragraphs after the credits, up to the chapter list or the next rule."""
    lines: List[str] = []
    for el in (soup.body or soup).find_all(recursive=False):
        if el.name in ("ul", "ol", "table"):
            break
        if el.name == "hr":
            if lines:
                break
            continue
        if el.name != "p":
            continue
        text = " ".join(el.get_text(" ", strip=True).split())
        if not text:
            continue
        if _CHAPTERS_RE.match(text) or _ARC_RE.match(text):
            break
        m = _SYNOPSIS_RE.match(text)
        if m:
            text = (m.group(1) or "").strip()
        if not text or _CREDIT_RE.match(text) or _PROMO_RE.match(text):
            continue
        lines.append(text)
    return "\n".join(lines)


class ZkytlCrawler(WpCategoryTemplate):
    base_url = ["https://zkytl.wordpress.com/"]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._page_cache: Optional[Dict[str, Dict[str, Any]]] = None
        self._menu_cache: Optional[Dict[str, List[str]]] = None

    @property
    def api(self) -> str:
        return "https://public-api.wordpress.com/wp/v2/sites/zkytl.wordpress.com/"

    def _pages(self) -> Dict[str, Dict[str, Any]]:
        """The site's pages by slug (read once per instance)."""
        if self._page_cache is None:
            pages: Dict[str, Dict[str, Any]] = {}
            for page in range(1, 11):
                data = self._api(
                    f"pages?per_page=100&page={page}&_fields=slug,title,content.rendered"
                )
                if not isinstance(data, list) or not data:
                    break
                pages.update({p["slug"]: p for p in data if isinstance(p, dict) and p.get("slug")})
                if len(data) < 100:
                    break
            self._page_cache = pages
        return self._page_cache

    def _menu_links(self) -> Dict[str, List[str]]:
        """Home-page link text -> last path segments of the site pages it links to, in page order."""
        if self._menu_cache is None:
            links: Dict[str, List[str]] = {}
            base = self.home_url.rstrip("/") + "/"
            for a in self.scraper.get_soup(self.home_url).select("a[href]"):
                url = urljoin(base, str(a["href"])).split("?")[0].split("#")[0].rstrip("/")
                text = _norm(a.get_text(" ", strip=True))
                if text and url.startswith(base):
                    links.setdefault(text, []).append(url.rsplit("/", 1)[-1])
            self._menu_cache = links
        return self._menu_cache

    def _novel_page(self, cat: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The page the home menu links under the category name, if that page exists."""
        pages = self._pages()
        for slug in self._menu_links().get(_norm(cat.get("name", "")), []):
            if slug in pages:
                return pages[slug]
        return None

    def _merge_root(
        self, cat: Dict[str, Any], cats: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """The other category whose novel page cat names, or None when cat is a novel of its own."""
        slug = cat.get("slug", "")
        name = _norm(cat.get("name", ""))
        for other in cats:
            if other.get("slug") == slug:
                continue
            page = self._novel_page(other)
            if not page:
                continue
            if page.get("slug") == slug or (name and name == _norm(_page_title(page))):
                return other
        return None

    def _categories(self, query: str, pages: int) -> List[Dict[str, Any]]:
        cats = super()._categories(query, pages)
        return [c for c in cats if self._merge_root(c, cats) is None]

    def _novel_group(self, cat: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """The novel a category belongs to (its root category) and all categories merged into it."""
        cats = super()._categories("", 10)
        root = self._merge_root(cat, cats) or cat
        members = [root]
        for c in cats:
            if c.get("slug") == root.get("slug"):
                continue
            if (self._merge_root(c, cats) or {}).get("slug") == root.get("slug"):
                members.append(c)
        return root, members

    def _title_prefixes(self, root: Dict[str, Any], members: List[Dict[str, Any]]) -> List[str]:
        """Names that may lead a chapter title: the member categories' names and the menu texts that link the novel page."""
        names = {unescape(m.get("name", "")).strip() for m in members}
        page = self._novel_page(root)
        if page:
            names |= {
                text for text, slugs in self._menu_links().items() if page.get("slug") in slugs
            }
        return sorted(n for n in names if n)

    def _fetch_posts(self, cat_id: int) -> List[Dict[str, Any]]:
        posts: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self._api(
                f"posts?categories={cat_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,date,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break
        return posts

    def _cat_result(self, c: Dict[str, Any]) -> SearchResult:
        res = super()._cat_result(c)
        page = self._novel_page(c)
        if page and _page_title(page):
            res.title = _page_title(page)
        res.title, _ = _split_edition(res.title)
        return res

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page = self._novel_page(cat)
        if not page:
            logger.info("No menu page for category %s: its name is the title", cat.get("slug"))
            return
        title, edition = _split_edition(_page_title(page))
        if title:
            novel.title = title
        if edition:
            novel.edition = edition
        content = self.scraper.make_soup((page.get("content") or {}).get("rendered", ""))
        text = " ".join(content.get_text(" ", strip=True).split())
        m = _AUTHOR_RE.search(text)
        if m:
            author = (m.group(1) or "").strip()
            if author and len(author) < 120:
                novel.author = author
        m = _ALT_RE.search(text)
        if m:
            alt = (m.group(1) or "").strip()
            if alt:
                novel.alternative_titles = [alt]
        synopsis = _page_synopsis(content)
        if synopsis:
            novel.synopsis = synopsis

    def read_novel(self, novel: Novel) -> None:
        cat = self.novel_category(novel)
        self._category = cat
        root, members = self._novel_group(cat)
        novel_title, edition = _split_edition(unescape(str(root["name"])).strip())
        novel.title = novel_title
        if edition:
            novel.edition = edition
        if root.get("description"):
            novel.synopsis = str(root["description"]).strip()
        posts: List[Dict[str, Any]] = []
        for member in members:
            posts += self._fetch_posts(member["id"])
        posts.sort(key=lambda p: p.get("date") or "")
        prefixes = self._title_prefixes(root, members)
        locked = 0
        seen: Set[str] = set()
        for p in posts:
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if (p.get("content") or {}).get("protected") or (
                self.locked_title_re and self.locked_title_re.search(title)
            ):
                locked += 1
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=_strip_prefix(title, prefixes),
                    url=p["link"],
                    volume=1,
                    post_id=p["id"],
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        novel.volumes = [Volume(id=1)]
        self.parse_novel_extras(root, PageSoup(), novel)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        for p in soup.select("p"):
            text = " ".join(p.get_text(" ", strip=True).split())
            is_nav = bool(p.find("a")) and _NAV_RE.fullmatch(text) is not None
            is_support = len(text) < 400 and bool(p.find("a", href=_SUPPORT_HREF_RE))
            if is_nav or is_support:
                p.decompose()
        super().parse_chapter_body(soup, chapter)
