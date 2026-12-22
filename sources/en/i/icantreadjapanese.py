"""icantreadjapanese.wordpress.com: WordPress.com blog of human English translations.

Route: WordPress.com public API (wordpress_com). Each novel is a category; browse
lists the categories with at least _MIN_POSTS posts, minus _NON_NOVEL
(Uncategorized, TOC). Post bodies come from the API content field. Author,
synopsis and cover come from the novel's info page: the home-menu link, or
<home><slug>/, when that page has a "Synopsis:" label.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional, cast
from urllib.parse import unquote, urlparse

from bs4 import Tag
from slugify import slugify

from lncrawl.core import PageSoup
from lncrawl.core.models import Novel, Volume
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)
_SITE = "icantreadjapanese.wordpress.com"
_MIN_POSTS = 3
# Categories that are not novels.
_NON_NOVEL = re.compile(r"^(uncategorized|toc)$", re.IGNORECASE)
# Chapter titles read "<novel> V2: <chapter>"; the number is the volume.
_VOL = re.compile(r"\bV(\d+)\s*:\s*")
# A body ends at the site's note block and its closing line, at any depth.
_END = re.compile(r"^(TL notes?\b|Support the author\b)", re.IGNORECASE)
# A nav block: 'ToC Chapter 2 Part 1', 'Chapter 1 ToC Chapter 2 Part 1'. Short blocks only.
_TOC = re.compile(r"\bToC\b", re.IGNORECASE)
# Previous/next nav lines just before that block: 'Chapter 2 Part 2', or a bare page number.
_NAV = re.compile(r"^(Chapter \d+( Part \d+)?|\d+)$", re.IGNORECASE)
_R18 = re.compile(r"\*?\*?\bR18\b\*?\*?", re.IGNORECASE)
# Info page: the synopsis runs from its label to the author line or the support line.
_SYNOPSIS = re.compile(r"Synopsis:")
_INFO_END = re.compile(r"\bAuthor:|Support the author", re.IGNORECASE)
_AUTHOR_LABEL = re.compile(r"\bAuthor:")
_AUTHOR = re.compile(r"\bAuthor:\s*(.+?)\s*(?:\||$)")


def _same_name(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    return bool(wa) and (
        wa == wb or "".join(sorted(wa)) == "".join(sorted(wb)) or _letters(a) == _letters(b)
    )


def _words(text: str) -> frozenset[Any]:
    return frozenset(re.findall(r"[a-z0-9]+", _R18.sub(" ", text.lower())))


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _R18.sub(" ", text.lower()))


class ICanReadJapaneseCrawler(WordPressComBlogTemplate):
    base_url = ["https://icantreadjapanese.wordpress.com/"]
    language = "en"

    def _categories(self) -> Any:
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories?number=100"
        return self.get_json(url).get("categories") or []

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        volumes = set()
        for ch in self.chapters:
            m = _VOL.search(ch.title)
            if m:
                ch.volume = int(m.group(1))
                ch.title = ch.title[m.end() :].strip() or ch.title
            if ch.volume is not None:
                volumes.add(ch.volume)
        self.volumes = [Volume(id=i) for i in sorted(volumes)]
        # Image-only posts (illustrations) have no text: they are dropped, not kept as empty chapters.
        for url, html in list(self._bodies.items()):
            cut = self._cut(html)
            if self.make_soup(cut).get_text(strip=True):
                self._bodies[url] = cut
            else:
                self._bodies.pop(url)
                self.chapters = [c for c in self.chapters if c.url != url]
        for i, ch in enumerate(self.chapters, 1):
            ch.id = i
        self._read_info()

    def _cut(self, html: str) -> str:
        """Body up to the site's nav and note block, which ends the chapter."""
        root = self.make_soup(html).body
        if not root:
            return html
        self._cut_tail(root)
        return str(root)

    def _cut_tail(self, node: Any) -> bool:
        """Remove the first nav or note block under ``node``, and everything after it.

        The block may sit inside wrapper divs, so the search recurses into any child
        that holds one. Returns True when a block was removed.
        """
        kids = node.find_all(recursive=False)
        for i, el in enumerate(kids):
            if el.find_all(recursive=False) and self._cut_tail(el):
                pass  # the wrapper keeps its body part; its block is gone
            elif self._is_end(el):
                el.decompose()
            else:
                continue
            for later in kids[i + 1 :]:
                later.decompose()
            # The previous/next nav lines right before the block go too; body text is kept.
            for prev in reversed(kids[:i]):
                if not _NAV.match(prev.get_text(" ", strip=True)):
                    break
                prev.decompose()
            return True
        return False

    @staticmethod
    def _is_end(el: Any) -> bool:
        text = el.get_text(" ", strip=True)
        return bool(_END.match(text)) or (len(text) <= 300 and bool(_TOC.search(text)))

    def _menu(self) -> Any:
        """(link text, url) of the home-menu links to series pages."""
        if getattr(self, "_menu_links", None) is None:
            self._menu_links = []
            base = self.home_url.rstrip("/")
            for a in self.get_soup(self.home_url).select("a[href]"):
                href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                if not href.startswith(base + "/") or "/category/" in href or "/tag/" in href:
                    continue
                self._menu_links.append((a.get_text(" ", strip=True), href + "/"))
        return self._menu_links

    def _info_page(self) -> PageSoup | None:
        """The novel's info page (a page with a Synopsis label), or None.

        Menu labels match the novel name by word set or by letters alone ("LittleBird"
        vs "Little Bird"), ignoring the **R18** markers. The category slug is the fallback.
        """
        name = self.novel_title
        urls = [url for text, url in self._menu() if _same_name(text, name)]
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        urls.append(f"{self.home_url}{slugify(slug)}/")
        for url in dict.fromkeys(urls):
            try:
                soup = self.get_soup(url)
            except Exception as e:  # a dead link: the novel just has no info  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.debug("No info page at %s: %s", url, e)
                continue
            if cast(Tag, soup.tag).find(string=_SYNOPSIS):
                return soup
        return None

    def _read_info(self) -> None:
        page = self._info_page()
        if page is None:
            return
        synopsis_at = cast(Tag, page.tag).find(string=_SYNOPSIS)
        if synopsis_at is None:
            return
        label = synopsis_at.find_parent("p")
        if label is None:
            return
        paras: list[Any] = []
        head = label.get_text(" ", strip=True).split("Synopsis:", 1)[1].strip()
        if head:
            paras.append(head)
        for p in label.find_next_siblings("p"):
            text = p.get_text(" ", strip=True)
            if _INFO_END.search(text):
                break
            if text:
                paras.append(text)
        self.novel_synopsis = "\n".join(paras)
        # The info page's "Author: X | Illustrator: Y" line. No illustrator field exists on the model.
        author_line = cast(Tag, page.tag).find(string=_AUTHOR_LABEL)
        author_parent = author_line.find_parent("p") if author_line is not None else None
        if author_parent is not None:
            m = _AUTHOR.search(author_parent.get_text(" ", strip=True))
            if m:
                self.novel_author = m.group(1)
        og = page.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not _NON_NOVEL.search(c["name"]):
                return cast(Optional[str], c["name"])
        return None
