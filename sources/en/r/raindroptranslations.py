"""raindroptranslations.blogspot.com (RaindropTranslation) — English fan
translations of Chinese web novels, Blogger.

Route: static novel pages (``/p/<slug>.html``) discovered from the pages
feed (``/feeds/pages/default``). The posts-label feed only covers the
older novels, so it is not the catalog route. A page counts as a novel
when it carries the novel header (``.novel-header``) and a table of
contents (``.toc-container``) with at least one published chapter link:
announced pages whose TOC entries all have empty hrefs (no chapter
posted yet) and the utility pages (schedule, about, disclaimer, ...)
are not in the catalog, and an announced page joins it on its own once
its first chapter link is populated.

Metadata comes from the novel page header: title (``h1``), author
(``.novel-meta``, the CJK gloss in ``.original`` dropped), original title
(-> ``alternative_titles``), status badge, cover (``.novel-cover img``),
synopsis (``.story-synopsis``, tag chips removed) and tags
(``.tags .tag``). There are no volumes: the TOC is one flat list.

Chapters are the TOC anchors (``a[data-chapter][href]``) in
``data-chapter`` order; the trailing number of the post URL
(``-N.html``, matching the "Title - N" post titles) agrees with it,
except for a few extras at the end of one novel where the TOC display
order wins over the publication numbering. Anchors with an empty href
are unpublished placeholders and are skipped.
Chapter titles are the TOC entry text after the number span
("01 Beginning·Sleepless" -> "Beginning·Sleepless", "03 Chapter 3").

Chapter bodies come in two templates: newer posts wrap the story in
``.chapter-content`` inside ``.novel-wrap`` (chapter nav bars, a
``.chapter-title`` heading and a divider around it); older ones put the
story directly in the post body under an ``h3.chapter-title``, ending
with a ``p.chapter-nav`` line. Both are reduced to the story only. HTML
comments are stripped wholesale: the posts carry the translator's
leaked template comment block ("NOVEL CHAPTER TEMPLATE ...") and
section markers. Theme footnotes exist only as ``span[data-note]``
popups with no static text; their notes are appended at the chapter end.

The site has no usable search endpoint (its search box is client-side),
so search reads the catalog built from the pages feed (one pages feed
request). No paywall or MTL markers were found: the About page states
the translations are human-edited and manually created by the site
owner, and sampled chapters are free full text.
"""

from html import escape
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from bs4 import Comment
from scraper import PageSoup

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
    parse_status,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_MAX_PAGES = 10
_PAGE_SIZE = 150  # Blogger's cap per feed request
#: a chapter post permalink ("/2026/12/spring-outing-plans-3.html")
_POST_PATH_RE = re.compile(r"/\d{4}/\d{2}/[^/]+\.html$")
#: trailing "-N" of a post slug ("spring-outing-plans-3.html")
_HREF_NUMBER_RE = re.compile(r"-(\d+)\.html$")
#: early-access teaser bodies (none seen on this site; kept as a guard)
_LOCKED_RE = re.compile(r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE)
#: furniture of the older body template, around the story paragraphs
_OLD_BODY_JUNK = (
    "nav.chapter-nav",
    ".chapter-title",
    ".divider",
    "hr.chapter-separator",
    ".chapter-nav",
    ".post-actions",
    ".toc-dropdown",
    "script",
    "style",
    "noscript",
)


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def _alt_link(entry: Dict[str, Any]) -> Optional[str]:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


class RaindropTranslationsCrawler(SoupTemplate):
    base_url = ["https://raindroptranslations.blogspot.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content"

    _catalog_cache: Optional[List[Dict[str, Any]]] = None

    def initialize(self) -> None:
        self._catalog_cache = None

    # -- novel page parsing (shared by the catalog builder and live reads) -- #

    def _toc_chapters(self, soup: PageSoup) -> List[Dict[str, Any]]:
        """Published TOC entries as {n, t, u}, in data-chapter order.

        Anchors with an empty href are unpublished placeholders. The number
        comes from ``data-chapter``; the trailing number of the post URL is
        only a cross-check (both agree on the sampled pages).
        """
        toc = soup.select_one(".toc-container") or soup
        rows: List[Dict[str, Any]] = []
        unpublished = 0
        for idx, a in enumerate(toc.select("a[data-chapter]")):
            href = str(a.get("href") or "").strip()
            if not href:
                unpublished += 1
                continue
            url = urljoin(self.scraper.origin, href).split("#")[0]
            if not _POST_PATH_RE.search(urlparse(url).path):
                continue
            try:
                number = int(str(a.get("data-chapter")))
            except (TypeError, ValueError):
                m = _HREF_NUMBER_RE.search(url)
                number = int(m.group(1)) if m else idx + 1
            m = _HREF_NUMBER_RE.search(url)
            if m and int(m.group(1)) != number:
                logger.warning(
                    "TOC number %s disagrees with post URL %s; keeping TOC order",
                    number,
                    url,
                )
            span = a.select_one(".ch-num")
            if span:
                span.decompose()
            rows.append(
                {
                    "n": number,
                    "t": _clean(a.get_text(" ", strip=True)),
                    "u": url,
                    "_i": idx,
                }
            )
        if unpublished:
            logger.info("%d unpublished TOC entries skipped", unpublished)
        rows.sort(key=lambda r: (r["n"], r["_i"]))
        seen = set()
        chapters: List[Dict[str, Any]] = []
        for r in rows:
            if r["u"] not in seen:
                seen.add(r["u"])
                chapters.append({"n": r["n"], "t": r["t"], "u": r["u"]})
        return chapters

    def _page_record(self, soup: PageSoup, url: str) -> Optional[Dict[str, Any]]:
        """Novel fields of a static page, or None when it is not a novel page
        (no novel header / TOC). Chapters may be empty (announced page)."""
        header = soup.select_one(".novel-header")
        h1 = soup.select_one(".novel-header h1")
        if not header or not h1 or not soup.select_one(".toc-container"):
            return None
        author = alt_title = status = ""
        for p in soup.select(".novel-meta p"):
            label_el = p.select_one(".label")
            value_el = p.select_one(".value")
            if not label_el or not value_el:
                continue
            label = _clean(label_el.get_text(" ", strip=True)).lower()
            if label == "author":
                orig = value_el.select_one(".original")
                if orig:
                    orig.decompose()
                author = _clean(value_el.get_text(" ", strip=True))
            elif label == "original title":
                alt_title = _clean(value_el.get_text(" ", strip=True))
            elif label == "status":
                status = _clean(value_el.get_text(" ", strip=True))
        tags: List[str] = []
        for t in soup.select(".tags .tag"):
            text = _clean(t.get_text(" ", strip=True))
            if text and text not in tags:
                tags.append(text)
        synopsis = ""
        syn_el = soup.select_one(".story-synopsis")
        if syn_el:
            for t in syn_el.select(".tags"):
                t.decompose()
            lines = syn_el.get_text("\n", strip=True).split("\n")
            synopsis = "\n".join(x.strip() for x in lines if x.strip())
        img = soup.select_one(".novel-cover img, .cover-image img")
        return {
            "title": _clean(h1.get_text(" ", strip=True)),
            "url": url,
            "author": author,
            "alt_title": alt_title,
            "status": status,
            "tags": tags,
            "cover": image_url(self, img) if img else "",
            "synopsis": synopsis,
            "chapters": self._toc_chapters(soup),
        }

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        """Novel pages of the pages feed with at least one published chapter."""
        entries: List[Dict[str, Any]] = []
        total = 0
        start = 1
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(
                f"{self.scraper.origin}feeds/pages/default"
                f"?alt=json&max-results={_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            batch = feed.get("entry") or []
            if page == 1 and not batch:
                raise LNException("Pages feed returned no pages")
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            entries.extend(batch)
            start += len(batch)
            if not batch or (total and start > total):
                break
        else:
            raise LNException(f"Pages feed exceeds {_MAX_PAGES} pages")
        if total and len(entries) < total:
            raise LNException(f"Pages feed incomplete: {len(entries)} of {total} entries")

        novels: List[Dict[str, Any]] = []
        announced = 0
        for e in entries:
            link = _alt_link(e)
            if not link:
                continue
            soup = self.scraper.make_soup(e.get("content", {}).get("$t", "") or "")
            rec = self._page_record(soup, link)
            if rec is None:
                continue
            if not rec["chapters"]:
                announced += 1
                continue
            novels.append(
                {
                    "title": rec["title"],
                    "url": rec["url"],
                    "author": rec["author"],
                    "alt_title": rec["alt_title"],
                    "status": rec["status"],
                    "tags": rec["tags"],
                    "cover": rec["cover"],
                    "chapters_count": len(rec["chapters"]),
                }
            )
        if not novels:
            raise LNException("Pages feed held no novel with a published chapter")
        logger.info(
            "Catalog: %d novels (%d announced pages without chapters skipped)",
            len(novels),
            announced,
        )
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    @staticmethod
    def _record(rec: Dict[str, Any]) -> SearchResult:
        info = f"{rec.get('chapters_count') or 0} chapters"
        if rec.get("status"):
            info += f" · {rec['status']}"
        return SearchResult(
            title=rec["title"],
            url=rec["url"],
            info=info,
            cover=rec.get("cover") or None,
        )

    def search(self, query: str) -> List[SearchResult]:
        words = query.lower().split()
        results = []
        for rec in self._catalog():
            text = f"{rec['title']} {rec.get('alt_title') or ''}".lower()
            if all(w in text for w in words):
                results.append(self._record(rec))
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        url = self.absolute_url(novel.url)
        soup = self.scraper.get_soup(url)
        rec = self._page_record(soup, url)
        if rec is None or not rec["chapters"]:
            raise LNException(f"No novel page with published chapters at {novel.url}")
        novel.title = rec["title"]
        novel.author = rec["author"]
        novel.synopsis = rec["synopsis"]
        novel.cover_url = rec["cover"]
        novel.tags = rec["tags"]
        if rec["alt_title"] and rec["alt_title"] != rec["title"]:
            novel.alternative_titles = [rec["alt_title"]]
        novel.status = parse_status(rec["status"]) or NovelStatus.unknown.value
        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1)
        for c in rec["chapters"]:
            novel.add_chapter(title=c["t"], url=c["u"], volume=1)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one(self.body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        # Strip every HTML comment: the posts leak the translator's
        # chapter template comment block and section markers.
        if body.tag is not None:
            for comment in body.tag.find_all(string=lambda t: isinstance(t, Comment)):
                comment.extract()
        if _LOCKED_RE.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        content = body.select_one(".chapter-content")
        if not content:
            content = body
            for selector in _OLD_BODY_JUNK:
                for el in content.select(selector):
                    el.decompose()
        # Theme footnotes have no static text, only a data-note popup;
        # keep the note as an endnote instead of losing it.
        notes: List[str] = []
        for el in list(content.select("[data-note]")):
            note = _clean(str(el.get("data-note") or ""))
            el.decompose()
            if note:
                notes.append(note)
        text = self.cleaner.extract_contents(content)
        if not text.strip():
            raise LNException(f"No readable text (locked or image-only stub): {chapter.url}")
        for note in notes:
            text += f"<p>{escape(note)}</p>"
        chapter.body = text
