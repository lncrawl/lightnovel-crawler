"""Japtem (japtem.com) - WordPress, one post category = one novel.

Built on ``WpCategoryTemplate`` (REST API ``/wp-json/wp/v2``): the catalog is
the non-empty categories, a novel's chapters are its posts (oldest first), and
the body is the post's ``content.rendered``.

Titles follow ``<ABBR>: Volume N Chapter M``. The prefix is dropped, the
chapter is titled ``Chapter M`` and ``Volume N`` becomes the chapter's volume.
Password-protected posts are skipped and counted by the template.

Off-site hosted chapters are not read. Staff and translator notes are kept.
Credit lines ("brought to you by X from Y") are removed and recorded as the
novel's translators; site sign-offs and links are removed from bodies. The
cover is the category page's ``og:image``. Image-only posts (manga or
webtoon pages, not text chapters) are not read. A novel whose ToC page carries a
takedown notice is not listed or searched, and its chapters are not read.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

# "MG: Volume 1 Chapter 2" -> volume 1, "Chapter 2"; any text after the chapter
# number is kept.
_VOL_TITLE_RE = re.compile(
    r"^(?:.{1,40}?:\s*)?volume\s*(?P<vol>\d+(?:\.\d+)?)\s*[,:\-–—]?\s*(?P<rest>chapter\s*\d+.*)$",
    re.IGNORECASE,
)
_CHAPTER_TITLE_RE = re.compile(
    r"^(?:.{1,40}?:\s*)?(?P<rest>chapter\s*\d+(?:\.\d+)?.*)$", re.IGNORECASE
)

# "Brought to you by X from Y", "This chapter is translated by X" ...
_CREDIT_RE = re.compile(
    r"^\s*(?:this chapter (?:was|is) )?(?P<role>brought to you by|translated by|edited by|"
    r"proof-?read by|made possible by)\s+(?P<name>.+)$"
    r"|^\s*(?P<role2>translators?|editors?)\s*:\s*(?P<name2>.+)$",
    re.IGNORECASE,
)
_EDITOR_ROLE_RE = re.compile(r"edit|proof", re.IGNORECASE)
# Chapter heading repeated as the first line of the body.
_HEAD_RE = re.compile(r"^(?:chapter|volume)\s*\d+(?:\.\d+)?\b.{0,150}$", re.IGNORECASE)
_LINK_RE = re.compile(r"https?://|www\.|\b(?:patreon|ko-?fi|discord|paypal)\b", re.IGNORECASE)
_SIGNOFF_RE = re.compile(
    r"^\s*(?:sincerely|yours truly|your host|until next time|bringing you the latest|"
    r"thanks for reading|read (?:at|on)\b|find (?:us|the original)\b|follow us\b|"
    r"support (?:us|the translators?)\b)",
    re.IGNORECASE,
)
_SITE_CREDIT_RE = re.compile(r"translat|group|team|staff|host|sincerely", re.IGNORECASE)
_SITE_VOICE_RE = re.compile(r"\b(?:our|we)\b", re.IGNORECASE)
# Previous/next links that the theme prints as text.
_NAV_RE = re.compile(r"^\s*(?:<<|«)?\s*(?:previous|prev|next)\b.*\b(?:chapter|>>|»)", re.IGNORECASE)
# Language tags in the category name: "[CN] X", "[X / KR] Y".
_LANG_TAG_RE = re.compile(r"^\s*\[(?:[A-Z]{1,3}(?:\s*/\s*[A-Z]{1,3})*)\]\s*")
_MAX_WATERMARK_LEN = 300
_MAX_HEAD_LEN = 160
_MAX_CREDIT_NAME = 80
# WordPress's default archive text: "Posts about X written by Y" is not a synopsis.
_POSTS_ABOUT_RE = re.compile(r"^\s*posts about\b", re.IGNORECASE)
# A post whose body is only a takedown notice, e.g. "... removed as requested by X".
_REMOVAL_RE = re.compile(r"\bremoved as requested by\b", re.IGNORECASE)
_MAX_REMOVAL_LEN = 300
# The novel's ToC page: "Written by: Name" (the name is the rest of that text node).
_WRITTEN_BY_RE = re.compile(r"^\s*written by:\s*(?P<name>.+?)\s*$", re.IGNORECASE)
_WRITTEN_BY_TEXT_RE = re.compile(r"^\s*written by:", re.IGNORECASE)
_MAX_AUTHOR_LEN = 80


def _norm_title(text: str) -> str:
    """Compare titles: no [language] tag, plain apostrophes, lower case."""
    text = re.sub(r"\[[^\]]*\]", " ", text or "")
    text = text.replace("’", "'").replace("‘", "'")
    return " ".join(text.lower().split())


class JapTemCrawler(WpCategoryTemplate):
    base_url = ["https://japtem.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._toc_cache: Optional[List[Tuple[Set[str], PageSoup]]] = None
        self.translators: List[str] = []
        self.editors: List[str] = []

    @property
    def _brand(self) -> str:
        host = urlparse(self.home_url).hostname or ""
        return host.split(".")[0].lower()

    # -- novel --------------------------------------------------------- #

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self.parse_novel_extras(self._category, soup, novel)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        # The template sets the synopsis from the category description before this
        # hook runs, so the "Posts about" guard must also clear it here.
        if _POSTS_ABOUT_RE.match(novel.synopsis or ""):
            novel.synopsis = ""
        page = self.scraper.get_soup(str(cat.get("link") or novel.url))
        og = page.find("meta", attrs={"property": "og:image"})
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(str(og["content"]))
        desc = str(cat.get("description") or "").strip()
        if desc and not _POSTS_ABOUT_RE.match(desc) and not novel.synopsis:
            novel.synopsis = desc
        toc = self._toc_soup(novel.title)
        if toc is not None:
            novel.author = self._toc_author(toc) or novel.author
            if not novel.synopsis:
                novel.synopsis = self._toc_blurb(toc, novel.title)

    def _toc_soup(self, title: str) -> Optional[PageSoup]:
        """The ToC page of a novel: the /projects/ entry whose heading is its title."""
        want = _norm_title(title)
        if not want:
            return None
        if self._toc_cache is None:
            index = self.scraper.get_soup(self.home_url + "projects/")
            urls: List[Any] = []
            for a in index.find_all("a", href=True):
                href = self.absolute_url(a["href"]).rstrip("/")
                if "/projects/" in href and href.endswith("-toc") and href not in urls:
                    urls.append(href)
            self._toc_cache = []
            for url in urls:
                page = self.scraper.get_soup(url)
                heads = {
                    _norm_title(h.get_text(" ", strip=True))
                    for h in page.find_all(["h1", "h2", "h3"])
                }
                self._toc_cache.append((heads, page))
        for heads, page in self._toc_cache:
            if want in heads:
                return page
        return None

    def _is_removed(self, title: str) -> bool:
        """True when the novel's ToC carries a takedown notice (rights holder's request)."""
        toc = self._toc_soup(title)
        if toc is None or toc.tag is None:
            return False
        return any(
            len(" ".join(str(t).split())) <= _MAX_REMOVAL_LEN
            for t in toc.tag.find_all(string=_REMOVAL_RE)
        )

    def _toc_blurb(self, soup: PageSoup, title: str) -> str:
        """The ToC page's og:description is the novel's blurb, led by its title line."""
        tag = soup.select_one('meta[property="og:description"]')
        lines = [
            x.strip()
            for x in (str((tag.get("content") if tag else "") or "")).splitlines()
            if x.strip()
        ]
        if lines and _norm_title(lines[0]) == _norm_title(title):
            lines = lines[1:]
        return " ".join(lines)

    @staticmethod
    def _toc_author(soup: PageSoup) -> str:
        if soup.tag is None:
            return ""
        for text in soup.tag.find_all(string=_WRITTEN_BY_TEXT_RE):
            m = _WRITTEN_BY_RE.match(str(text))
            if m and len(m.group("name")) <= _MAX_AUTHOR_LEN:
                return m.group("name").strip()
        return ""

    def _scan_posts(self, cat_id: int) -> Tuple[Set[int], int]:
        """Post ids whose body is only a removal notice, and the count of readable posts."""
        removed: Set[int] = set()
        readable = 0
        for page in range(1, 51):
            data = self._api(
                f"posts?categories={cat_id}&per_page=100&page={page}"
                "&_fields=id,content.protected,content.rendered"
            )
            if not isinstance(data, list) or not data:
                break
            for p in data:
                content = p.get("content") or {}
                if content.get("protected"):
                    continue
                text = " ".join(re.sub(r"<[^>]+>", " ", content.get("rendered") or "").split())
                if len(text) <= _MAX_REMOVAL_LEN and _REMOVAL_RE.search(text):
                    removed.add(p["id"])
                else:
                    readable += 1
            if len(data) < 100:
                break
        return removed, readable

    def search(self, query: str) -> List[SearchResult]:
        cats = self._categories(f"&search={quote_plus(query)}", 1)
        return [
            self._cat_result(c) for c in cats if not self._is_removed(str(c.get("name") or ""))
        ][:50]

    def read_novel(self, novel: Novel) -> None:
        # One crawler can read several novels: clear what the previous novel set.
        novel.synopsis = ""
        novel.status = novel.status or ""
        novel.author = ""
        super().read_novel(novel)
        if self._is_removed(novel.title):
            raise LNException("removed at the rights holder's request")
        novel.title = _LANG_TAG_RE.sub("", novel.title or "").strip()
        removed, _ = self._scan_posts(self._category["id"])
        if removed:
            novel.chapters = [c for c in novel.chapters if c.get("post_id") not in removed]
            for i, chapter in enumerate(novel.chapters, 1):
                chapter.id = i
        volumes: List[int] = []
        for chapter in novel.chapters:
            title = (chapter.title or "").strip()
            m = _VOL_TITLE_RE.match(title)
            if m:
                volume = _as_int(m.group("vol") or "")
                if volume is not None:
                    chapter.volume = volume
                chapter.title = (m.group("rest") or "").strip()
            else:
                m = _CHAPTER_TITLE_RE.match(title)
                if m:
                    chapter.title = (m.group("rest") or "").strip()
            if chapter.volume is not None and chapter.volume not in volumes:
                volumes.append(chapter.volume)
        novel.volumes = [Volume(id=v) for v in volumes] or [Volume(id=1)]

    # -- body ---------------------------------------------------------- #

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        self._clean_body(soup)
        text = self.cleaner.extract_contents(soup)
        # The extractor leaves empty paragraphs behind; drop them. Re-running
        # the extractor would recreate some, so the cleaned fragment is returned.
        fragment = self.scraper.make_soup(text).body or PageSoup()
        for p in fragment.find_all("p"):
            if not p.get_text(strip=True) and p.find("img") is None:
                p.decompose()
        chapter.body = "".join(str(node) for node in fragment.contents) if fragment else text

    def _clean_body(self, root: PageSoup) -> None:
        blocks = [
            el
            for el in root.find_all(
                ["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote"]
            )
            if el.find(["p", "div", "li", "blockquote"]) is None
        ]
        for el in blocks:
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if _HEAD_RE.match(text) and len(text) <= _MAX_HEAD_LEN:
                el.decompose()
            break

        brand = self._brand
        for el in blocks:
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                if el.find("img") is None:
                    el.decompose()
                continue
            if len(text) > _MAX_WATERMARK_LEN:
                continue
            if _NAV_RE.search(text) and len(text) <= 120:
                el.decompose()
                continue
            credit = _CREDIT_RE.match(text)
            if credit and len(text) <= 200:
                role = credit.group("role") or credit.group("role2") or ""
                self._record_credit(role, credit.group("name") or credit.group("name2") or "")
                el.decompose()
                continue
            if _LINK_RE.search(text) or _SIGNOFF_RE.search(text):
                el.decompose()
                continue
            if (
                brand
                and len(text) <= 200
                and brand in text.lower().replace(" ", "")
                and (_SITE_CREDIT_RE.search(text) or _SITE_VOICE_RE.search(text))
            ):
                el.decompose()

    def _record_credit(self, role: str, name: str) -> None:
        name = name.strip().rstrip(" .;,")
        # "Zen from Zen Translations": the group is what follows "from".
        if " from " in name.lower():
            name = re.split(r"\s+from\s+", name, flags=re.IGNORECASE)[-1].strip()
        if not name or len(name) > _MAX_CREDIT_NAME:
            return
        attr = "editors" if _EDITOR_ROLE_RE.search(role) else "translators"
        names: List[str] = getattr(self, attr)
        if name not in names:
            names.append(name)


def _as_int(value: str) -> Optional[int]:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None
