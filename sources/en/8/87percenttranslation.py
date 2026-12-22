"""87percenttranslation.wordpress.com (87 percent translation) — English translations.

Novels come from the WordPress.com categories (one category per series, empty and
non-novel categories dropped). A series page on the home menu is read first: its
``.entry-content`` links the chapters as dated posts. A category with no such page
(or whose page lists no chapters) is read through the WordPress.com posts API.
Pages under ``/dropped/`` are dropped series, so their status is cancelled.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any, cast
from urllib.parse import quote, urlsplit

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/87percenttranslation.wordpress.com/"
_CHAPTER_RE = re.compile(r"/20\d\d/\d\d/\d\d/")
_MAX_PAGES = 50
_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_NAME_RE = re.compile(r"^(?=.{2,60}$)[^\W\d_]+(?:[ .'\-]+[^\W\d_]+)*\.?$")
_NOT_AUTHOR_RE = re.compile(r"(unknown|anonymous)\b", re.IGNORECASE)
_NAV_RE = re.compile(
    r"^\s*((index|content|contents|previous|prev|next|table of contents|back to top|share this|[«»←→|])\s*)+$",
    re.IGNORECASE,
)
# Synopsis promo and the author's-page link that the site adds under the blurb.
_PROMO_RE = re.compile(
    r"(support (the|this) (series|translation)|ko-?fi|patreon|author['’]?s page|^\W*dropped\b)",
    re.IGNORECASE,
)

# A chapter heading such as "Chapter 15: Water light", "Side story 1: ...", "Story 0001", "1. Former hero・Returns".
_TITLE_LINE_RE = re.compile(r"^((chapter|side story|story)\s*\d+\s*(:|$)|\d+\.\s)", re.IGNORECASE)


def _is_title(text: str) -> bool:
    return len(text) <= 120 and bool(_TITLE_LINE_RE.match(text))


def _strip_title_line(body: PageSoup) -> None:
    """Drop the heading that opens the post: a leading bold line, or a plain first block that is only the title."""
    p = next((p for p in body.find_all("p") if p.get_text(" ", strip=True)), None)
    if p is None:
        return
    kids = [k for k in p.contents if not (isinstance(k, str) and not k.strip())]
    lead = kids[0] if kids else None
    if (
        lead is not None
        and not isinstance(lead, str)
        and getattr(lead, "name", None) in ("strong", "b")
    ):
        if not _is_title(lead.get_text(" ", strip=True)):
            return
        lead.decompose()
        # Leftover whitespace and the <br> that closed the heading line; a note after it stays.
        raw_contents = list(p.tag.contents) if p.tag is not None else []
        for k in raw_contents:
            if getattr(k, "name", None) == "br" or (isinstance(k, str) and not k.strip()):
                k.extract()
            else:
                break
        if not p.get_text(strip=True) and not p.find("img"):
            p.decompose()
    elif not p.find("br") and _is_title(p.get_text(" ", strip=True)):
        p.decompose()


def _href_on_site(href: str, home_url: str) -> bool:
    """True for relative links and links to the home URL's host. A missing href is not a target, so it passes."""
    if not href:
        return True
    parts = urlsplit(href.strip())
    if parts.scheme and parts.scheme not in ("http", "https"):
        return False
    if not parts.netloc:
        return True
    return parts.netloc.lower() == urlsplit(home_url).netloc.lower()


class EightySevenPercentCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://87percenttranslation.wordpress.com/"]
    language = "en"
    non_novel_re = re.compile(r"^(no-category|uncategorized|ramblings)$")

    # -- catalog ------------------------------------------------------- #

    # Search and the category-to-page map come from WordPressComCatalogMixin.
    # A category with no menu link is listed at its category page.
    category_fallback = True
    catalog_info = NovelStatus.unknown.value

    # -- novel --------------------------------------------------------- #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """Category route: the name of the category this novel's posts are filed under."""
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        return next(
            (t["name"] for t in (post.get("categories") or {}).values() if t.get("slug") == slug),
            None,
        )

    def _read_novel(self, novel: Novel) -> None:
        path = urlsplit(self.novel_url).path
        if "/category/" in path:
            return super()._read_novel(novel)
        # A page under /dropped/ is a dropped series.
        if "dropped" in path.split("/"):
            self.status = NovelStatus.cancelled
        cat = self._category_of(self.novel_url)
        if self._read_page():
            if cat:
                self._add_category_posts(cat)
            self._order_chapters()
            return
        # No chapter list on the page: read the category's posts instead.
        if cat is None:
            raise LNException(f"No chapters found for {self.novel_url}")
        self.novel_url = f"{self.home_url}category/{cat['slug']}/"
        self.chapters = []
        super()._read_novel(novel)

    def _category_of(self, url: str) -> Any:
        pages = self._menu_pages()
        return next((c for c in self._categories() if self._page_for(c, pages) == url), None)

    def _category_posts(self, slug: str) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        handle = None
        for _ in range(_MAX_PAGES):
            url = f"{_API}posts/?number=100&order=ASC&fields=ID,title,URL,date&category={quote(slug, safe='')}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch:
                break
        return posts

    def _add_category_posts(self, cat: dict[str, Any]) -> None:
        """Category posts the series page does not link. Only those titled with the series name:
        the category also files other novels' chapters, and a note post, under the wrong slug."""
        name = unescape(cat["name"]).strip().lower()
        have = {c.url for c in self.chapters}
        for post in self._category_posts(cat["slug"]):
            url = post.get("URL") or ""
            title = unescape(post.get("title") or "").strip()
            if url in have or not title.lower().startswith(name):
                continue
            have.add(url)
            self.chapters.append(Chapter(id=len(self.chapters) + 1, url=url, title=title, volume=1))

    def _order_chapters(self) -> None:
        """Oldest first by the date in each chapter URL, when every URL carries one."""
        if self.chapters and all(_CHAPTER_RE.search(c.url) for c in self.chapters):
            self.chapters.sort(
                key=lambda c: cast("re.Match[str]", _CHAPTER_RE.search(c.url)).group(0)
            )
        for i, c in enumerate(self.chapters, 1):
            c.id = i
        self.volumes = [Volume(id=1)]

    def _read_page(self) -> bool:
        """Read a series page. Return False when it lists no chapter links."""
        soup = self.get_soup(self.novel_url)
        content = soup.select_one("div.entry-content")
        if not content:
            raise LNException(f"No novel content at {self.novel_url}")

        # The <title> is "Summoning at random | 87 percent translation"; keep the series name.
        raw = soup.title.get_text(" ", strip=True) if soup.title else ""
        self.novel_title = re.split(r"\s+[|–]\s+", raw)[0].strip()
        if not self.novel_title:
            raise LNException(f"No title on {self.novel_url}")

        og = soup.select_one('meta[property="og:image"]')
        # The site serves a blank WordPress.com placeholder when a post has no image.
        if og and og.get("content") and "blank.jpg" not in og["content"]:
            self.novel_cover = self.absolute_url(og["content"])

        # Synopsis: paragraphs above the chapter list.
        blurb: list[Any] = []
        for p in content.find_all("p"):
            if p.find("a", href=_CHAPTER_RE) or re.match(
                r"^\s*Chapter\s+\d", p.get_text(" ", strip=True)
            ):
                break
            text = p.get_text(" ", strip=True)
            links = p.find_all("a")
            if len(links) == 1 and links[0].get_text(" ", strip=True) == text:
                continue  # a bare link, e.g. to another translation of the novel
            author = _AUTHOR_RE.match(text)
            if author:
                value = author.group(1).strip()
                # Only a plain name counts. A link is accepted only when it is the name itself.
                linked_name = len(links) == 1 and links[0].get_text(" ", strip=True) == value
                on_site = not links or _href_on_site(str(links[0].get("href") or ""), self.home_url)
                if (
                    (not links or linked_name)
                    and on_site
                    and _NAME_RE.match(value)
                    and not _NOT_AUTHOR_RE.match(value)
                ):
                    self.novel_author = value
                continue
            if text and not _NAV_RE.match(text) and not _PROMO_RE.search(text):
                blurb.append(text)
        self.novel_synopsis = "\n".join(blurb)

        seen = set()
        for a in content.select("a[href]"):
            href = str(a["href"]).split("?")[0].split("#")[0]
            text = a.get_text(" ", strip=True)
            if not _CHAPTER_RE.search(href) or href == self.novel_url or not text:
                continue
            if href in seen:
                continue
            seen.add(href)
            self.chapters.append(Chapter(id=len(self.chapters) + 1, url=href, title=text, volume=1))

        if self.chapters:
            self.volumes = [Volume(id=1)]
        return bool(self.chapters)

    # -- chapter ------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        if chapter.url in getattr(self, "_bodies", {}):
            return super()._download_chapter_body(chapter)
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one("div.entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, .wpcom-remote-login"
        ):
            bad.extract()
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) <= 60 and _NAV_RE.match(text):
                p.extract()
        _strip_title_line(body)

        return self.cleaner.extract_contents(body)
