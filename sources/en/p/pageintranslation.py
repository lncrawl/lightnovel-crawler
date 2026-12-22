"""Page in Translation (pageintranslation.com) — English translations of Chinese web novels.

A WordPress (Astra) site where each novel is a page at the site root
(``/<novel-slug>/``) with labelled metadata lines (Author / Alternative
Titles / Genres / Tags), a "Description :" synopsis and a cover figure;
chapters are posts of the ``chapters`` type under ``/chapters/``.

Newer novel pages build their chapter list in an inline script
(``totalChapters`` / ``firstCookie`` / ``firstCake`` / ``slug`` constants):
chapters from ``firstCookie`` on are Patreon-tier locked, so only the free
range is listed and a locked body raises ``LNException`` if reached.
Older novel pages carry a static chapter list instead. Chapter bodies are
``.entry-content`` minus ad code-blocks, the prev/TOC/next nav and the
translator footer trailing those chapters (comment plea + Discord line).
"""

from html import unescape
import logging
import re
from typing import List, Tuple
from urllib.parse import quote_plus, urlparse

from scraper import PageSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate, parse_status
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_FIELD_RE = re.compile(
    r"^(Author|Alternative Titles?|Genres?|Tags|Status)\s*:\s*(.*)$", re.IGNORECASE
)
_SCRIPT_TOTAL_RE = re.compile(r"totalChapters\s*=\s*(\d+)")
_SCRIPT_COOKIE_RE = re.compile(r"firstCookie\s*=\s*(\d+)")
_SCRIPT_SLUG_RE = re.compile(r"const\s+slug\s*=\s*\"([^\"]+)\"")
_CHAPTER_HREF_RE = re.compile(r"/chapters/[^/]*-chapter-(\d+)/?$")
_NON_NOVEL_RE = re.compile(r"glossary", re.IGNORECASE)
_LOCKED_BODY_RE = re.compile(
    r"reached the end of the free chapters|must be a member of .{0,60}'s Patreon"
    r"|Unlock with Patreon|Give Treats & Unlock Chapters",
    re.IGNORECASE,
)
# Translator footer appended to chapters: a plea paragraph (three <br>
# lines in the raw HTML, one cleaned paragraph) plus a Discord div.
# Anchored whole-paragraph matches only, so story text cannot match.
_FOOTER_RE = re.compile(
    r"^🌸 Hey! Translating this story takes a LOT of time ⏰💦"
    r" If you liked it, leave a comment 📝💖 — it really makes my day!"
    r" Your support keeps the story alive and helps me deliver"
    r" the next chapter faster! 🚀📖$"
    r"|^Join our Discord to Discuss Chapters!$",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return " ".join(str(text).split())


class PageInTranslationCrawler(SoupTemplate):
    base_url = ["https://pageintranslation.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".code-block"])

    # -- listings ------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        url = (
            f"{self.scraper.origin}wp-json/wp/v2/search"
            f"?search={quote_plus(query)}&per_page=50&type=post&subtype=page"
        )
        data = self.scraper.get_json(url)
        results: List[SearchResult] = []
        if not isinstance(data, list):
            return results
        for item in data:
            if not isinstance(item, dict):
                continue
            item_url = str(item.get("url") or "")
            segments = [s for s in urlparse(item_url).path.split("/") if s]
            if len(segments) != 1:
                continue  # novel pages are root-level; this drops the home page
            if _NON_NOVEL_RE.search(segments[0]):
                continue  # glossary pages are not novels
            title = _clean(unescape(str(item.get("title") or "")))
            if title and not _NON_NOVEL_RE.search(title):
                results.append(SearchResult(title=title, url=item_url))
        return results

    # -- novel ---------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.volumes = []
        novel.chapters = []
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        content = soup.select_one(".entry-content") or soup
        article = soup.select_one("article") or soup
        title_el = article.select_one("h1") or soup.find("h1")
        if not title_el:
            raise LNException(f"Not a PageInTranslation novel page: {novel.url}")
        novel.title = _clean(title_el.get_text(" ", strip=True))
        novel.alternative_titles = []
        novel.genres = []
        novel.tags = []
        self._parse_fields(content, novel)
        self._parse_synopsis(content, novel)
        img = content.find("img")
        if img:
            novel.cover_url = image_url(self, img)
        self._parse_chapters(content, soup, novel)

    def _apply_field(self, novel: Novel, label: str, value: str) -> None:
        label = label.lower()
        value = value.strip()
        if not value:
            return
        if label == "author":
            novel.author = value
        elif label.startswith("alternative"):
            novel.alternative_titles.extend(t.strip() for t in value.split("/") if t.strip())
        elif label.startswith("genre"):
            novel.genres = [g.strip() for g in value.split(",") if g.strip()]
        elif label == "tags":
            novel.tags = [t.lstrip("#") for t in value.split() if t.lstrip("#")]
        elif label == "status":
            status = parse_status(value)
            if status is not None:
                novel.status = status

    def _parse_fields(self, content: PageSoup, novel: Novel) -> None:
        seen_original_title = False
        for el in content.find_all(recursive=False):
            if el.name == "h2":
                text = _clean(el.get_text(" ", strip=True))
                m = _FIELD_RE.match(text)
                if m:
                    self._apply_field(novel, m.group(1), m.group(2))
                elif (
                    text
                    and not re.match(r"^(description|chapter list)", text, re.IGNORECASE)
                    and not seen_original_title
                ):
                    # first bare h2 is the original-language title
                    novel.alternative_titles.insert(0, text)
                    seen_original_title = True
                continue
            if el.name in ("h3", "p"):
                m = _FIELD_RE.match(_clean(el.get_text(" ", strip=True)))
                if m:
                    self._apply_field(novel, m.group(1), m.group(2))

    def _parse_synopsis(self, content: PageSoup, novel: Novel) -> None:
        paragraphs: List[str] = []
        in_synopsis = False
        for el in content.find_all(recursive=False):
            text = _clean(el.get_text(" ", strip=True))
            if not in_synopsis:
                if el.name == "h2" and re.match(r"^description\b", text, re.IGNORECASE):
                    in_synopsis = True
                    rest = re.sub(r"^description\s*:?\s*", "", text, flags=re.IGNORECASE)
                    if rest:
                        paragraphs.append(rest)
                continue
            if el.name == "h2" or "Release Schedule" in text:
                break
            if el.select_one('a[href*="discord.gg"]'):
                break
            if el.name in ("p", "blockquote") and text:
                paragraphs.append(text)
        if paragraphs:
            novel.synopsis = "\n\n".join(paragraphs)

    def _parse_chapters(self, content: PageSoup, soup: PageSoup, novel: Novel) -> None:
        script_text = ""
        for script in soup.find_all("script"):
            text = script.get_text()
            if "totalChapters" in text:
                script_text = text
                break
        total_m = _SCRIPT_TOTAL_RE.search(script_text)
        if total_m:
            total = int(total_m.group(1))
            cookie_m = _SCRIPT_COOKIE_RE.search(script_text)
            first_locked = int(cookie_m.group(1)) if cookie_m else total + 1
            slug_m = _SCRIPT_SLUG_RE.search(script_text)
            slug = slug_m.group(1) if slug_m else urlparse(novel.url).path.strip("/")
            locked = max(0, total - first_locked + 1)
            if locked:
                logger.info("Skipped %d Patreon-tier chapters of %s", locked, novel.url)
            for i in range(1, min(total, first_locked - 1) + 1):
                novel.add_chapter(
                    title=f"Chapter {i}",
                    url=f"{self.scraper.origin}chapters/{slug}-chapter-{i}/",
                )
            return
        # older pages: static chapter links in the content
        rows: List[Tuple[int, str, str]] = []
        seen = set()
        for a in content.find_all("a", href=True):
            href = str(a["href"])
            m = _CHAPTER_HREF_RE.search(urlparse(href).path)
            if not m:
                continue
            url = self.absolute_url(href)
            if not url.endswith("/"):
                url += "/"  # absolute_url drops the trailing slash
            if url in seen:
                continue
            seen.add(url)
            rows.append((int(m.group(1)), url, _clean(a.get_text(" ", strip=True))))
        rows.sort(key=lambda r: r[0])
        for _, url, title in rows:
            novel.add_chapter(title=title, url=url)
        if not novel.chapters:
            logger.warning("No free chapters: %s", novel.url)

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter (not downloadable): {chapter.url}")
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in list(body.find_all(recursive=False)):
            text = _clean(el.get_text(" ", strip=True))
            if (
                el.name == "div" and "Previous" in text and "Table of Contents" in text
            ) or _FOOTER_RE.match(text):
                el.decompose()
        if _LOCKED_BODY_RE.search(_clean(body.get_text(" ", strip=True))[:3000]):
            raise LNException(f"Patreon-tier chapter, skipped: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
