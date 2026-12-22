"""tranzgeek.wordpress.com: WordPress.com blog of Meraki Translations (human English translations).

Route: WordPress.com public API (wordpress_com). Each novel is a category, named
"<English title> | <Chinese title>" for C-novels; browse lists the categories
with at least _MIN_POSTS posts, minus _NON_NOVEL (site news, reviews, short
stories, teasers, Chinese lessons). The novel title is the English part.
Author, synopsis and cover come from the novel's page, linked from the site's
index pages (home, novels, complete).
"""

from __future__ import annotations

from html import unescape
from itertools import islice
import logging
import re
from typing import Any, Optional, cast
from urllib.parse import unquote

from bs4 import Tag
from slugify import slugify

from lncrawl.core import PageSoup
from lncrawl.core.models import Novel, NovelStatus
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)
_SITE = "tranzgeek.wordpress.com"
_MIN_POSTS = 3
# Site index pages that link the novels' own pages (relative to the home URL).
_INDEX_PAGES = ("", "novels/", "complete/")
# Categories that are not novels: site news, reviews, short stories, teasers, lessons, forum.
_NON_NOVEL = re.compile(
    r"^(announcements?|entertainment updates|feature|learn chinese|reviews?|short stories"
    r"|special event!?|teaser|recommendation corner|uncategorized)$",
    re.IGNORECASE,
)
# Suffix of a novel name: the Chinese title after the English one.
_CHINESE_TITLE = re.compile(r"\s*\|.*$")
# Posts filed under a novel that are not chapters: the series overview and the translation call.
_NOT_CHAPTER = re.compile(r"\b(Overview|Translation Project|Teaser)\b", re.IGNORECASE)
# A body ends at the copyright line, the proofreader credit or the nav line, at any depth.
_END = re.compile(
    r"^(©|Editor/?\s*Proofreader|\[\s*Previous Chapter|Previous\s*Chapter)",
    re.IGNORECASE,
)
# Appeals inside a body: the Discord call, the translator call.
_DROP = re.compile(
    r"^(Calling for translators|Join us on Discord|Don.t forget to join us)",
    re.IGNORECASE,
)
# Novel page: the "Author:" line, the credits and synopsis paragraphs after it, the chapter list.
_AUTHOR_LABEL = re.compile(r"\bAuthor:")
_AUTHOR = re.compile(r"\bAuthor:\s*(.+?)\s*(?:\||$)")
_CREDIT = re.compile(r"^(Translated|Translator|Edited|Editor|Proofread)\b", re.IGNORECASE)
_SYNOPSIS_LABEL = re.compile(r"^Synopsis:\s*", re.IGNORECASE)
_SYNOPSIS_MAX = 12  # paragraphs read after the Author line when no stop line is found
# The synopsis ends at the chapter list, the raws line, the TOC preface or the site boilerplate.
_PAGE_END = re.compile(
    r"^(Chapters?\b|Table of Contents|Volume \d|Part \d|Raws\b|Additional Comments|Disclaimer"
    r"|Trigger Warning|Thanks to)",
    re.IGNORECASE,
)
# Status bracket in a page title, e.g. "[ON HIATUS] Title".
_STATUS_TAG = re.compile(r"\[([^\]]+)\]")
_STATUS = {"ON HIATUS": NovelStatus.hiatus, "DROPPED": NovelStatus.cancelled}


class TranzgeekCrawler(WordPressComBlogTemplate):
    base_url = ["https://tranzgeek.wordpress.com/"]
    language = "en"

    def _categories(self) -> Any:
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories?number=100"
        return self.get_json(url).get("categories") or []

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not _NON_NOVEL.search(c["name"].strip()):
                return cast(Optional[str], c["name"])
        return None

    def _read_novel(self, novel: Novel) -> None:
        self.novel_url = self._category_url()
        super()._read_novel(novel)
        self.novel_title = _CHINESE_TITLE.sub("", self.novel_title).strip()
        self.chapters = [c for c in self.chapters if not _NOT_CHAPTER.search(c.title)]
        for i, ch in enumerate(self.chapters, 1):
            ch.id = i
        for url, html in list(self._bodies.items()):
            self._bodies[url] = self._cut(html)
        self._read_info()

    def _category_url(self) -> str:
        """The category URL of the novel. A slug may be the English title, not the WordPress term slug."""
        want = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
        for c in self._categories():
            name = _CHINESE_TITLE.sub("", unescape(c["name"])).strip()
            if want in (slugify(unquote(c["slug"])), slugify(name)):
                return f"{self.home_url}category/{c['slug']}/"
        return self.novel_url

    def _cut(self, html: str) -> str:
        root = self.make_soup(html).body
        if not root:
            return html
        self._cut_tail(root)
        for el in list(root.find_all(recursive=False)):
            if _DROP.match(el.get_text(" ", strip=True)):
                el.decompose()
        return str(root)

    def _cut_tail(self, node: Any) -> bool:
        """Remove the first end line under ``node``, and everything after it, at any depth."""
        kids = node.find_all(recursive=False)
        for i, el in enumerate(kids):
            if el.find_all(recursive=False) and self._cut_tail(el):
                pass  # the wrapper keeps its body part; its end line is gone
            elif _END.match(el.get_text(" ", strip=True)):
                el.decompose()
            else:
                continue
            for later in kids[i + 1 :]:
                later.decompose()
            return True
        return False

    def _index_links(self) -> Any:
        """(text, href) of the links on the site's index pages, fetched once."""
        if getattr(self, "_links", None) is None:
            self._links = []
            for path in _INDEX_PAGES:
                try:
                    soup = self.get_soup(self.home_url + path)
                except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                    logger.debug("No index page %s: %s", path, e)
                    continue
                for a in soup.select("a[href]"):
                    href = str(a["href"]).split("?")[0].split("#")[0]
                    if href.startswith(self.home_url) and "/category/" not in href:
                        self._links.append((a.get_text(" ", strip=True), href.rstrip("/") + "/"))
        return self._links

    def _read_info(self) -> None:
        """Author, synopsis, cover and status from the novel's own page, found by its English title."""
        title = re.sub(r"\s*\(.*?\)", "", self.novel_title).strip()
        want = slugify(title)
        if not want:
            return
        page_re = re.compile(rf"(^|-){re.escape(want)}(-|$)")
        for text, url in self._index_links():
            label = slugify(_STATUS_TAG.sub(" ", text))
            if not (
                page_re.search(label)
                or page_re.search(slugify(unquote(url.rstrip("/").split("/")[-1])))
            ):
                continue
            try:
                soup = self.get_soup(url)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.debug("No novel page %s: %s", url, e)
                continue
            author_line = cast(Tag, soup.tag).find(string=_AUTHOR_LABEL)
            author_p = author_line.find_parent("p") if author_line is not None else None
            if author_p is None:
                continue
            self._apply_page(soup, author_p, text)
            return

    def _apply_page(self, soup: PageSoup, author_p: Any, link_text: Any) -> None:
        m = _AUTHOR.search(author_p.get_text(" ", strip=True))
        if m:
            self.novel_author = m.group(1)
        paras: list[Any] = []
        for p in islice(author_p.find_all_next("p"), _SYNOPSIS_MAX):
            t = p.get_text(" ", strip=True).replace("\xa0", " ").strip()
            if _PAGE_END.match(t):
                break
            t = _SYNOPSIS_LABEL.sub("", t)
            if t and not _CREDIT.match(t):
                paras.append(t)
        self.novel_synopsis = "\n".join(paras)
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")
        for tag in _STATUS_TAG.findall(link_text):
            if tag.upper() in _STATUS:
                self.status = _STATUS[tag.upper()]
