"""InkHub Novels (inkhubnovels.xyz). Madara theme with the coin/premium chapter plugin.

Paywall is per novel. In the sampled catalog (24 novels) 12 are fully free and the
rest have a free prefix of chapters followed by coin-locked ones. Locked chapter
pages show "This chapter is locked!" with no body.

- catalog: ``/manga/`` and ``/manga/page/N/``, minus the entries listed under a
  manga/manhwa/comic genre (the site's type categories); search: ``/?s=<q>&post_type=wp-manga``;
- novel page: metadata, ``chapter count`` ("555 Chapters"), genres (``/manga-genre/``),
  tags (``/manga-tag/``), cover in ``data-src`` (``src`` is a placeholder SVG);
- chapter list: Madara TOC via POST ``<novel>/ajax/chapters/`` (fallback:
  ``admin-ajax.php`` action ``manga_get_chapters`` with the ``data-id`` of
  ``#manga-chapters-holder``), so one request per novel. Rows marked premium/locked
  (``premium``/``coin`` class or a lock icon) are skipped and counted. Chapter URLs
  are used as listed: some carry a title suffix and bare ``chapter-N/`` pages can
  have no body.
- body: ``.reading-content .text-left`` without the promo and support boxes.
"""

from html import unescape
import logging
import re
from typing import Any, Iterable, List, Optional, Set
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress import WordpressTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_LOCKED = "This chapter is locked"
_PROMO_RE = re.compile(
    r"Sect Missions|Sponsor Mass Release|Login to Donate|Tip the translator|"
    r"Support the Translator|bonus chapters?\b.*Inks|\d+\s*/\s*\d+\s*Inks|"
    r"^\[?(?:content\s+)?tags\s*:",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hold": NovelStatus.hiatus.value,
}
_UPLOADER = {"ink hub", "inkhub", "translator"}
_NOVEL_RE = re.compile(r"^https?://inkhubnovels\.xyz/manga/([a-z0-9-]+)/?$")
# Genre slugs that mark a comic, not a novel (site type categories).
_NON_NOVEL_GENRE_RE = re.compile(r"^(manga|manhwa|manhua|comics?|webtoons?)$", re.IGNORECASE)
_SYN_LABEL_RE = re.compile(
    r"^(official\s+)?(synopsis|summary|description)(\s*&\s*teaser)?\s*:?$",
    re.IGNORECASE,
)


class InkHubCrawler(WordpressTemplate):
    base_url = ["https://inkhubnovels.xyz/"]
    language = "en"
    request_rate_limit = 1
    _excluded: Optional[Set[str]] = None

    def initialize(self) -> None:
        super().initialize()
        self._excluded = None

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _readable(soup: PageSoup) -> bool:
        return soup.select_one(".reading-content") is not None and _LOCKED not in soup.get_text(" ")

    @staticmethod
    def _first_url(soup: PageSoup, slug: str) -> str:
        """The novel page's 'Read First' link (the first chapter's real URL)."""
        prefix = f"https://inkhubnovels.xyz/manga/{slug}/"
        for a in soup.select(".free-chap a[href]"):
            href = (str(a.get("href") or "")).split("?")[0]
            if href.startswith(prefix) and href != prefix:
                return href
        return ""

    def _toc_soup(self, soup: PageSoup, novel_url: str) -> PageSoup:
        """The full Madara chapter list, one request: ajax/chapters, else admin-ajax."""
        clean_url = novel_url.split("?")[0].strip("/")
        try:
            toc = self.scraper.make_soup(self.scraper.submit_form(f"{clean_url}/ajax/chapters/"))
            if toc.select("li.wp-manga-chapter"):
                return toc
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.debug("ajax/chapters failed: %s", e)
        holder = soup.select_one("#manga-chapters-holder[data-id]")
        if holder:
            try:
                return self.scraper.make_soup(
                    self.scraper.submit_form(
                        f"{self.scraper.origin}wp-admin/admin-ajax.php",
                        data={
                            "action": "manga_get_chapters",
                            "manga": holder["data-id"],
                        },
                    )
                )
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.debug("manga_get_chapters failed: %s", e)
        return soup

    @staticmethod
    def _locked_row(row: PageSoup) -> bool:
        cls = str(row.get("class") or "").lower()
        if re.search(r"premium|coin|vip|locked", cls):
            return True
        return row.select_one(".fa-lock, .fas.fa-lock, i[class*=lock]") is not None

    def _chapter_urls(self, soup: PageSoup, novel_url: str) -> List[str]:
        """Free chapter URLs in reading order from the Madara TOC."""
        toc = self._toc_soup(soup, novel_url)
        rows = toc.select("li.wp-manga-chapter")
        free: List[str] = []
        locked = 0
        for row in rows:
            a = row.select_one("a[href]")
            if not a:
                continue
            href = str(a["href"]).split("?")[0]
            if self._locked_row(row) or not href.startswith("http") or href == "#":
                locked += 1
                continue
            free.append(href)
        # the TOC lists newest first
        free.reverse()
        free = list(dict.fromkeys(free))
        if locked:
            logger.info("%s: skipped %d locked/premium row(s)", novel_url, locked)
        return free

    # -- listings ------------------------------------------------------ #

    def _items(self, soup: PageSoup) -> List[SearchResult]:
        out: List[SearchResult] = []
        seen: Set[str] = set()
        for item in soup.select(".page-item-detail"):
            a = item.select_one(".item-thumb a[href]") or item.select_one("h3 a[href]")
            if not a:
                continue
            m = _NOVEL_RE.match(str(a["href"]).rstrip("/") + "/")
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            out.append(
                SearchResult(
                    title=unescape(str(a.get("title") or a.get_text(" ", strip=True))).strip(),
                    url=self.absolute_url(str(a["href"])),
                    info="",
                    cover=image_url(self, item.select_one("img")),
                )
            )
        return out

    def _non_novel_urls(self) -> Set[str]:
        """Novel URLs (without trailing slash) listed under a manga/manhwa/comic genre archive."""
        if self._excluded is None:
            excluded: Set[str] = set()
            home = self.scraper.origin.rstrip("/") + "/"
            genres = {
                str(a["href"]).rstrip("/")
                for a in self.scraper.get_soup(f"{home}manga/").select('a[href*="/manga-genre/"]')
                if _NON_NOVEL_GENRE_RE.match(str(a["href"]).rstrip("/").rsplit("/", 1)[-1])
            }
            for genre in sorted(genres):
                for page in range(1, 41):
                    url = genre + ("/" if page == 1 else f"/page/{page}/")
                    soup = self.scraper.get_soup(url)
                    items = self._items(soup)
                    excluded.update(i.url.rstrip("/") for i in items)
                    if not items or not soup.select_one("a.next, link[rel=next]"):
                        break
            # a comic genre tag is not proof: keep entries whose readable chapter is text
            for url in sorted(excluded):
                if self._is_text_novel(url):
                    logger.info("Kept text novel listed under a comic genre: %s", url)
                    excluded.discard(url)
            self._excluded = excluded
        return self._excluded

    def _is_text_novel(self, url: str) -> bool:
        """True when the first readable chapter is prose (paragraphs, no page images)."""
        soup = self.scraper.get_soup(url + "/")
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        first = self._first_url(soup, slug)
        if not first:
            return False
        chapter_soup = self.scraper.get_soup(first)
        if not self._readable(chapter_soup):
            return False
        body = chapter_soup.select_one(".reading-content")
        if not body:
            return False
        return len(body.select("p")) >= 5 and not body.select("img")

    def search(self, query: str) -> List[SearchResult]:
        home = self.scraper.origin.rstrip("/") + "/"
        soup = self.scraper.get_soup(f"{home}?s={quote_plus(query)}&post_type=wp-manga")
        excluded = self._non_novel_urls()
        out: List[SearchResult] = []
        seen: Set[str] = set()
        for h in soup.select(".post-title a[href]"):
            url = str(h["href"])
            m = _NOVEL_RE.match(url.rstrip("/") + "/")
            if not m or m.group(1) in seen or self.absolute_url(url).rstrip("/") in excluded:
                continue
            seen.add(m.group(1))
            out.append(
                SearchResult(
                    title=h.get_text(" ", strip=True),
                    url=self.absolute_url(url),
                    info="",
                )
            )
        return out[:50]

    # -- novel --------------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one(".manga-title")
        if title:
            novel.title = title.get_text(" ", strip=True)
        else:
            og = soup.select_one('meta[property="og:title"]')
            novel.title = (
                (str(og.get("content") or "") if og else "")
                .replace(" - Ink Hub Novels", "")
                .strip()
            )

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        # the summary image is a 300px thumbnail; og:image is the full cover
        og_img = soup.select_one('meta[property="og:image"]')
        cover = str(og_img.get("content") or "").strip() if og_img else ""
        if cover:
            novel.cover_url = self.absolute_url(cover, novel.url)
        else:
            novel.cover_url = image_url(self, soup.select_one(".summary_image img"), novel.url)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        # the info row reads "Author: Translator: <name>" when only a translator is credited
        for box in soup.select(".manga-author, .author-content"):
            text = re.sub(r"\s+", " ", box.get_text(" ", strip=True)).strip()
            text = re.sub(r"^(?:authors?\s*:\s*)+", "", text, flags=re.IGNORECASE)
            tm = re.search(r"translators?\s*:\s*(.+)$", text, re.IGNORECASE)
            if tm:
                novel.translators = [x.strip() for x in tm.group(1).split(",") if x.strip()]
                text = text[: tm.start()].strip(" ,")
            if text and text.lower() not in _UPLOADER:
                novel.author = text

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        genres = [a.get_text(" ", strip=True) for a in soup.select('a[href*="/manga-genre/"]')]
        tags = [a.get_text(" ", strip=True) for a in soup.select('a[href*="/manga-tag/"]')]
        novel.tags = list(dict.fromkeys(t for t in genres + tags if t))

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        excerpt = soup.select_one(".manga-excerpt")
        if not excerpt:
            return
        for junk in excerpt.select(
            "script, style, .ink-quest-board, .isl-support-box, .idb-box, .code-block"
        ):
            junk.decompose()
        paras = [
            re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip() for p in excerpt.find_all("p")
        ]
        body_paras: List[str] = []
        for p in paras:
            # a bare separator line starts another title's promo block: stop here
            if re.fullmatch(r"[=\-_*~#\s]{3,}", p):
                break
            body_paras.append(p)
        paras = [
            p
            for p in body_paras
            if re.search(r"\w", p) and not _PROMO_RE.search(p) and not _SYN_LABEL_RE.match(p)
        ]
        novel.synopsis = "\n".join(dict.fromkeys(paras))

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        m = re.search(
            r"Chapters\s+(Completed|OnGoing|Ongoing|On Hold|Hiatus|Dropped)\b",
            text,
            re.IGNORECASE,
        )
        if m:
            novel.status = _STATUS.get(m.group(1).lower(), NovelStatus.unknown.value)

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Any] = None,
    ) -> Iterable[PageSoup]:
        text = re.sub(r"\s+", " ", tag.get_text(" ", strip=True))
        total_m = re.search(r"(\d+)\s+Chapters", text)
        total = int(total_m.group(1)) if total_m else 0
        if total < 1:
            logger.warning("No chapter count on %s", novel.url)
            return []
        urls = self._chapter_urls(tag, novel.url)
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        logger.info("%s: %d of %d chapters free", slug, len(urls), total)
        if total > len(urls):
            logger.info("Skipped %d locked chapter(s) of %s", total - len(urls), novel.url)
        anchors: List[PageSoup] = []
        for url in urls:
            anchor = tag.new_tag("a", href=url)
            anchors.append(anchor)
        return anchors

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.title = f"Chapter {chapter.id}"

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if _LOCKED in soup.get_text(" "):
            raise LNException(f"Locked chapter: {chapter.url}")
        body = soup.select_one(".reading-content .text-left")
        if not body:
            raise LNException(f"No body for {chapter.url}")
        for junk in body.select(
            "script, style, iframe, form, input, button, .ink-quest-board, "
            ".isl-support-box, .idb-box, .code-block, .chapter-warning"
        ):
            junk.decompose()
        # the translator's "Cultural Lore & Footnotes Index" is a notes block after the
        # story text; drop it and everything after it
        marker_re = re.compile(r"Cultural Lore\s*(&|&amp;)\s*Footnotes", re.IGNORECASE)
        marker = body.tag.find(string=marker_re) if body.tag else None
        if marker is not None:
            block_tag = marker.find_parent("p") or marker.parent
            if block_tag is not None:
                for sib in list(block_tag.find_next_siblings()):
                    sib.decompose()
                block_tag.decompose()
        chapter.body = self.cleaner.extract_contents(body)
