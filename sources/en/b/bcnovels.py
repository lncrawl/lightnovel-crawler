"""BC Novels (bcnovels.com) - WordPress, REST API.

Each novel is a WP category. A chapter post is only an announcement ("click
here to read chapter N"): its text is on the linked chapter page, so the body
comes from those pages (one post may link two chapters). Chapter pages are
WP pages with "Previous Chapter / Table of Contents / Next Chapter" nav,
removed here. A chapter page showing a password form raises LNException.
Non-novel categories (BC Novels, Blogging, Manga) are excluded.
"""

from collections import Counter
import logging
import re
from typing import Any, Dict, List
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_CHAPTER_NO = re.compile(
    r"(Chapter\s*\d+(?:\.\d+)*(?:\s*(?:&|and)\s*\d+(?:\.\d+)*)?)", re.IGNORECASE
)
_HEAD = re.compile(r"^Chapter\s*[\d.]+\b", re.IGNORECASE)
_NAV = re.compile(r"^(?:[<>|\s]|Previous Chapter|Next Chapter|Table of Contents?)+$", re.IGNORECASE)
# A chapter page carries the Previous/Next Chapter nav; an announcement or promo page does not.
_HAS_NAV = re.compile(r"Previous Chapter|Next Chapter", re.IGNORECASE)
# Project page fields: "Author : <name>" and "Genres : a, b, c" run together in the text.
_AUTHOR_RE = re.compile(
    r"\bAuthor\s*:\s*(.+?)(?=\s+(?:Genres|Translator|Table of Contents|Summary|Chapter)\b|$)"
)
_GENRES_RE = re.compile(
    r"\bGenres\s*:\s*(.+?)(?=\s+(?:Translator|Table of Contents|Summary|Chapter)\b|$)"
)


class BCNovelsCrawler(WpCategoryTemplate):
    base_url = ["https://bcnovels.com/"]
    language = "en"
    has_mtl = False
    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "bc-novels",
        "blogging",
        "manga",
    }

    category_search = True
    skip_locked_posts = True
    post_fields = "id,link,title"

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self.parse_novel_extras(self._category, soup, novel)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        # The project page /<slug>/ (same slug as the category) gives author, genres and cover.
        novel.status = NovelStatus.unknown.value
        try:
            page = self.scraper.get_soup(f"{self.home_url}{cat['slug']}/")
        except Exception as e:
            logger.info("No project page for %s: %s", cat["slug"], e)
            return
        body = page.select_one(".entry-content") or page
        text = " ".join(body.get_text(" ", strip=True).split())
        m = _AUTHOR_RE.search(text)
        if m:
            novel.author = m.group(1).strip()[:100]
        m = _GENRES_RE.search(text)
        if m:
            novel.tags = [g.strip() for g in m.group(1).split(",") if g.strip()]
        og = page.find("meta", property="og:image")
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "")

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        full = {ch.id: ch.title or "" for ch in novel.chapters}
        for ch in novel.chapters:
            m = _CHAPTER_NO.search(full[ch.id])
            if m:
                ch.title = m.group(1).strip()
        # several posts can share a number ("33.5 (Part One)" / "33.5 (Part Two)"):
        # keep the full post title for those so the list stays distinct
        counts = Counter(ch.title for ch in novel.chapters)
        for ch in novel.chapters:
            if counts[ch.title] > 1:
                ch.title = full[ch.id].strip()

    def _chapter_links(self, html: str, own: str) -> List[str]:
        # Every bcnovels.com link is a candidate: chapter slugs do not always contain "chapter".
        # download_chapter decides which candidates are chapter pages.
        soup = self.scraper.make_soup(html)
        out: List[Any] = []
        for a in soup.select("a[href]"):
            href = str(a["href"]).split("#")[0]
            p = urlparse(href)
            if (
                p.netloc.endswith("bcnovels.com")
                and href != own
                and href not in out
                and "/category/" not in p.path
                and "/tag/" not in p.path
            ):
                out.append(href)
        return out

    def download_chapter(self, chapter: Chapter) -> None:
        post_id = self.chapter_post_id(chapter)
        data = self._api(f"posts/{post_id}?_fields=content")
        html = str((data.get("content") or {}).get("rendered") or "")
        links = self._chapter_links(html, chapter.url)
        pages: List[Any] = []
        for href in links:
            try:
                soup = self.scraper.get_soup(href)
            except Exception as e:
                logger.warning("Unreachable linked page %s of %s: %s", href, chapter.url, e)
                continue
            if soup.select_one("form.post-password-form, input[name=post_password]"):
                raise LNException(f"Password-protected chapter: {href}")
            body = soup.select_one(".entry-content") or soup.select_one("article")
            if not body or not body.get_text(strip=True):
                logger.info("Empty linked page %s of %s", href, chapter.url)
                continue
            pages.append((href, soup, body))
        # Nav marks a chapter page. A page without nav is an announcement or notice, even when its
        # heading reads "Chapter N" (a licensing notice kept under a chapter title is one example).
        keep = [p for p in pages if _HAS_NAV.search(p[1].get_text(" ", strip=True))]
        for href, _, _ in pages:
            if not any(href == k[0] for k in keep):
                logger.info(
                    "Not a chapter page, skipped %s (linked from %s)",
                    href,
                    chapter.url,
                )
        if not keep:
            logger.warning(
                "Skipped %s: no chapter page among %d linked page(s)",
                chapter.url,
                len(links),
            )
            raise LNException(f"No chapter page for {chapter.url} (announcement only)")
        parts: List[Any] = []
        for _, _, body in keep:
            for el in list(body.find_all(["p", "div", "span", "a"])):
                text = el.get_text(" ", strip=True)
                if text and _NAV.match(text) and not el.find(["p", "div"]):
                    el.decompose()
            parts.append(str(body))
        body = self.scraper.make_soup("".join(parts)).body
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        # the page repeats the chapter heading; the downloader adds its own
        first = body.find(lambda t: t.name in ("p", "h1", "h2", "h3") and t.get_text(strip=True))
        if (
            first
            and len(first.get_text(strip=True)) < 200
            and _HEAD.match(first.get_text(" ", strip=True))
        ):
            first.decompose()
        chapter.body = self.cleaner.extract_contents(body)
