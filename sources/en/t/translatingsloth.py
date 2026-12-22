from __future__ import annotations

import logging
import re
from typing import Any, Optional
import unicodedata
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOME = "https://translatingsloth.blogspot.com/"
_MAX_FEED_PAGES = 20
_MAX_PAGE_PAGES = 5

_COUNT_RE = re.compile(
    r"^\d+\s+Chapters?\b|^Chapters?\s*:?\s*\d+|^Chapter\s*\d+\s*/\s*\d+",
    re.IGNORECASE,
)
_SEP_RE = re.compile(r"^[-─=―*]{5,}$")
_CHAPTER_RE = re.compile(r"\bchapter\s*\d", re.IGNORECASE)
_CH_NUM_RE = re.compile(r"Chapter\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_SKIP_TITLE_RE = re.compile(
    r"^\s*(announcement|notice|index|table of contents|summary|review|news|"
    r"progress report|intro(?:duction)?|about|faq)\b",
    re.IGNORECASE,
)
_STATUS_RE = re.compile(
    r"\((Complete|Completed|Ongoing|Hiatus|Dropped|Cancelled|Canceled|Discontinued)\)",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
    "cancelled": NovelStatus.cancelled,
    "canceled": NovelStatus.cancelled,
    "discontinued": NovelStatus.cancelled,
}


def _words(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace("’", "").replace("'", "").replace("‘", "")
    return set(re.findall(r"[a-z0-9]+", text))


def _english_title_from_page(page_title: str) -> str:
    head = re.split(r"[\u4e00-\u9fff\u3000-\u303f《》]+", page_title)[0]
    head = head.strip().strip("\"'“”‘’() ")
    head = re.sub(
        r"\s*\((?:Complete|Completed|Ongoing|Hiatus|Dropped|Cancelled|Canceled|Discontinued)\)\s*$",
        "",
        head,
        flags=re.IGNORECASE,
    )
    return head.strip().strip("\"'“”‘’ ")


def _parse_page_title(raw: str) -> tuple[str, list[str], NovelStatus]:
    status = NovelStatus.unknown
    m = _STATUS_RE.search(raw)
    if m:
        status = _STATUS.get(m.group(1).lower(), NovelStatus.unknown)
        raw = (raw[: m.start()] + raw[m.end() :]).strip()
    zh = ""
    m2 = re.search(r"《([^》]+)》", raw)
    if m2:
        zh = m2.group(1).strip()
    en = re.split(r"《", raw)[0].strip().strip("\"'“”‘’() ")
    if not en:
        en = raw.strip().strip("\"'“”‘’() ")
    alts = [zh] if zh else []
    return en, alts, status


def _alt_link(entry: dict[str, Any]) -> str:
    for link in entry.get("link") or []:
        if link.get("rel") == "alternate":
            return str(link.get("href") or "")
    return ""


def _canon_post_url(url: str) -> str:
    p = urlparse(url)
    return f"https://translatingsloth.blogspot.com{p.path}"


def _canon_page_url(url: str) -> str:
    p = urlparse(url)
    return f"https://translatingsloth.blogspot.com{p.path}"


def _clean_chapter_title(raw: str) -> str:
    title = re.sub(r"^.*》\s*", "", raw).strip()
    return title or raw.strip()


def _chapter_num(title: str) -> float:
    m = _CH_NUM_RE.search(title)
    if not m:
        return 10**9
    try:
        return float(m.group(1))
    except ValueError:
        return 10**9


def _novel_matches_post(novel_words: set[str], post_title: str) -> bool:
    if not novel_words:
        return False
    return novel_words.issubset(_words(post_title))


class TranslatingSlothCrawler(CrawlerTemplate):
    base_url = [
        "https://translatingsloth.blogspot.com/",
        "https://translatingsloth.blogspot.co.uk/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._posts_cache: Optional[list[dict[str, Any]]] = None
        self._pages_cache: Optional[list[dict[str, Any]]] = None
        self._catalog_cache: Optional[list[dict[str, Any]]] = None

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- feeds --------------------------------------------------------- #

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return list(self._posts_cache)

        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        start = 1
        for _ in range(_MAX_FEED_PAGES):
            url = f"{_HOME}feeds/posts/default?alt=json&max-results=150&start-index={start}"
            data = self.scraper.get_json(url)
            feed = (data or {}).get("feed", {}) or {}
            entries = feed.get("entry") or []
            if not entries:
                break
            new = 0
            for e in entries:
                link = _alt_link(e)
                if not link:
                    continue
                canon = _canon_post_url(link)
                if canon in seen:
                    continue
                seen.add(canon)
                posts.append(
                    {
                        "title": ((e.get("title") or {}).get("$t") or ""),
                        "url": canon,
                        "published": ((e.get("published") or {}).get("$t") or ""),
                    }
                )
                new += 1
            start += len(entries)
            if not new:
                break

        if not posts:
            raise LNException("No posts found in blog feed")
        self._posts_cache = list(posts)
        return posts

    def _fetch_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return list(self._pages_cache)
        pages: list[dict[str, Any]] = []
        seen: set[str] = set()
        start = 1
        for _ in range(_MAX_PAGE_PAGES):
            url = f"{_HOME}feeds/pages/default?alt=json&max-results=50&start-index={start}"
            data = self.scraper.get_json(url)
            feed = (data or {}).get("feed", {}) or {}
            entries = feed.get("entry") or []
            if not entries:
                break
            new = 0
            for e in entries:
                link = _alt_link(e)
                if not link or "/p/" not in link:
                    continue
                canon = _canon_page_url(link)
                if canon in seen:
                    continue
                seen.add(canon)
                pages.append(
                    {
                        "title": ((e.get("title") or {}).get("$t") or ""),
                        "url": canon,
                    }
                )
                new += 1
            start += len(entries)
            if not new:
                break

        if not pages:
            raise LNException("No novel pages found in pages feed")
        self._pages_cache = list(pages)
        return pages

    def _chapters_for(
        self, novel_words: set[str], posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        matched: list[dict[str, Any]] = []
        for p in posts:
            title = str(p.get("title") or "")
            if not _novel_matches_post(novel_words, title):
                continue
            clean = _clean_chapter_title(title)
            if _SKIP_TITLE_RE.search(clean):
                continue
            if not _CHAPTER_RE.search(title):
                continue
            matched.append(p)

        seen: set[str] = set()
        uniq: list[dict[str, Any]] = []
        for p in matched:
            url = str(p.get("url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            uniq.append(p)

        uniq.sort(
            key=lambda p: (
                _chapter_num(str(p.get("title") or "")),
                str(p.get("published") or ""),
            )
        )
        return uniq

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        pages = self._fetch_pages()
        posts = self._fetch_all_posts()
        records: list[dict[str, Any]] = []
        for page in pages:
            raw_title = str(page.get("title") or "")
            en_title = _english_title_from_page(raw_title)
            novel_words = _words(en_title)
            if not novel_words:
                logger.warning("Skipping page with no English title: %s", raw_title)
                continue
            ch_posts = self._chapters_for(novel_words, posts)
            if len(ch_posts) < 2:
                logger.info("Skipping %s: only %d chapters", en_title, len(ch_posts))
                continue
            en, alts, status = _parse_page_title(raw_title)
            records.append(
                {
                    "title": en or en_title,
                    "url": str(page["url"]),
                    "alts": alts,
                    "status": status.value if status != NovelStatus.unknown else "",
                    "chapters": len(ch_posts),
                }
            )
        if not records:
            raise LNException("No novels found in catalog")
        return records

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _record(self, rec: dict[str, Any]) -> SearchResult:
        info_parts: list[str] = []
        chapters = rec.get("chapters")
        if chapters:
            info_parts.append(f"{chapters} chapters")
        status = str(rec.get("status") or "").strip()
        if status:
            info_parts.append(status)
        return SearchResult(
            title=str(rec.get("title") or ""),
            url=str(rec.get("url") or ""),
            info=" | ".join(info_parts),
        )

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: list[SearchResult] = []
        for rec in self._catalog():
            hay = " ".join(
                [str(rec.get("title") or "")] + [str(a) for a in (rec.get("alts") or [])]
            ).lower()
            if all(t in hay for t in terms):
                results.append(self._record(rec))
            if len(results) >= 20:
                break
        return results

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        soup = self._soup(novel.url)
        page_title_el = soup.select_one("h3.post-title, h1.post-title, .post-title")
        raw_title = page_title_el.get_text(strip=True) if page_title_el else ""
        if not raw_title:
            raw_title = soup.title.get_text(strip=True) if soup.title else ""

        en_title, alts, status = _parse_page_title(raw_title)
        if not en_title:
            raise LNException(f"Could not determine novel title: {novel.url}")

        novel.title = en_title
        novel.language = self.language
        if status != NovelStatus.unknown:
            novel.status = status.value
        if alts:
            novel.alternative_titles = list(alts)

        body = soup.select_one(".post-body.entry-content, .post-body, .entry-content")
        if body is None:
            body = soup

        self._parse_metadata(body, novel)

        novel_words = _words(en_title)
        posts = self._fetch_all_posts()
        ch_posts = self._chapters_for(novel_words, posts)
        if not ch_posts:
            raise LNException(f"No chapters found for {novel.url}")

        for p in ch_posts:
            title = _clean_chapter_title(str(p.get("title") or ""))
            url = str(p.get("url") or "")
            if not url:
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title,
                    url=url,
                )
            )

        if not novel.chapters:
            raise LNException(f"No resolvable chapters for {novel.url}")

    def _parse_metadata(self, body: Any, novel: Novel) -> None:
        lines = [line.strip() for line in body.get_text("\n").split("\n") if line.strip()]

        author = self._extract_author(lines)
        if author:
            novel.author = author

        for line in lines:
            m = _STATUS_RE.search(line)
            if m:
                parsed = _STATUS.get(m.group(1).lower(), NovelStatus.unknown)
                if parsed != NovelStatus.unknown:
                    novel.status = parsed.value
                    break

        synopsis = self._extract_synopsis(lines)
        if synopsis:
            novel.synopsis = synopsis

        cover = self._extract_cover(body)
        if cover:
            novel.cover_url = cover

    def _extract_author(self, lines: list[str]) -> str:
        for line in lines:
            m = re.match(r"^by\s+(.+)$", line, re.IGNORECASE)
            if m:
                name = m.group(1).strip()
                if name and len(name) < 120:
                    return name
        for i, line in enumerate(lines):
            m = re.match(r"^Author\s*[:：]\s*(.*)$", line, re.IGNORECASE)
            if m:
                val = m.group(1).strip()
                if val:
                    return val
                if i + 1 < len(lines):
                    return lines[i + 1].strip()
        for i, line in enumerate(lines):
            m = re.match(r"^作者\s*[:：]\s*(.*)$", line)
            if m:
                val = m.group(1).strip()
                if val:
                    return val
                if i + 1 < len(lines):
                    candidate = lines[i + 1].strip()
                    if (
                        candidate
                        and not candidate.startswith("《")
                        and not candidate.startswith('"')
                    ):
                        return candidate
        return ""

    def _extract_synopsis(self, lines: list[str]) -> str:
        cut = len(lines)
        for i, line in enumerate(lines):
            if _COUNT_RE.match(line) or _SEP_RE.match(line):
                cut = i
                break
        header = lines[:cut]

        start: Optional[int] = None
        for i, line in enumerate(header):
            if re.match(r"^Synopsis\s*[:：]?\s*$", line, re.IGNORECASE):
                start = i + 1
                break
            m = re.match(r"^Synopsis\s*[:：]\s+(.+)$", line, re.IGNORECASE)
            if m:
                header = list(header)
                header[i] = m.group(1).strip()
                start = i
                break
        if start is None:
            start = self._guess_synopsis_start(header)

        parts: list[str] = []
        prev_footnote_num = False
        for line in header[start:]:
            if _COUNT_RE.match(line) or _SEP_RE.match(line):
                break
            if re.match(r"^\d{1,3}$", line):
                prev_footnote_num = True
                continue
            if line.strip() == "↩":
                prev_footnote_num = False
                continue
            if re.match(r"^https?://\S+$", line):
                prev_footnote_num = False
                continue
            if re.match(r"^\[\d+\]", line):
                prev_footnote_num = False
                continue
            if prev_footnote_num and len(line) < 60:
                # Keep punctuation-only continuations (e.g. "." after a footnote ref).
                if re.match(r"^[\W_]+$", line, re.UNICODE) and parts:
                    parts[-1] = parts[-1].rstrip() + line.strip()
                prev_footnote_num = False
                continue
            prev_footnote_num = False
            if re.match(r"^T/N\s*:", line, re.IGNORECASE):
                continue
            if re.match(r"^(?:Author|作者)\s*[:：]", line, re.IGNORECASE):
                continue
            if re.match(r"^by\s+", line, re.IGNORECASE):
                continue
            if line.startswith("***") and line.endswith("***"):
                continue
            # Join continuation fragments left by removed footnote markers.
            if parts and re.match(r"^[,;:.)\]]", line):
                sep = "" if line[:1] in ",;:.)]" else " "
                parts[-1] = parts[-1].rstrip() + sep + line.lstrip()
                continue
            parts.append(line)

        cleaned: list[str] = []
        for line in parts:
            if not cleaned:
                if line.startswith(("《", '"', "“")):
                    continue
                if re.match(r"^[\u4e00-\u9fff\s《》：，。！？、()（）]+$", line):
                    continue
            cleaned.append(line)
        return "\n".join(cleaned).strip()

    def _guess_synopsis_start(self, header: list[str]) -> int:
        for i, line in enumerate(header):
            if re.match(r"^(?:Author|作者)\s*[:：]", line, re.IGNORECASE):
                continue
            if re.match(r"^by\s+", line, re.IGNORECASE):
                continue
            if line.startswith(("《", '"', "“")):
                continue
            if line.startswith("***") and line.endswith("***"):
                continue
            if re.match(r"^[\u4e00-\u9fff\s《》：，。！？、()（）]+$", line):
                continue
            return i
        return len(header)

    def _extract_cover(self, body: Any) -> Optional[str]:
        for img in body.select("img[src], img[data-src], img[data-original]"):
            src = img.get("src") or img.get("data-src") or img.get("data-original") or ""
            src = str(src).strip()
            if not src or src.startswith("data:"):
                continue
            abs_url = self.absolute_url(src)
            if not abs_url:
                continue
            low = abs_url.lower()
            bad_tokens = (
                "pixel",
                "paypal",
                "ko-fi",
                "kofi",
                "donate",
                "gravatar",
                "firework",
                "1x1",
                "spacer",
                "blank.gif",
                "transparent",
                "tracking",
            )
            if any(tok in low for tok in bad_tokens):
                continue
            try:
                w = int(str(img.get("width") or "0"))
                h = int(str(img.get("height") or "0"))
            except ValueError:
                w, h = 0, 0
            if 0 < w < 50 or 0 < h < 50:
                continue
            if not self._is_live_image(abs_url):
                continue
            return abs_url
        return None

    def _is_live_image(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        if host.endswith(("blogger.googleusercontent.com", "bp.blogspot.com")):
            return True
        try:
            resp = self.scraper.head(url, timeout=10, allow_redirects=True)
            ct = str(resp.headers.get("content-type") or "").lower()
            if resp.status_code >= 400:
                return False
            return not (ct and not ct.startswith("image/"))
        except Exception:
            logger.debug("Cover check failed for %s", url)
            return False

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        body = soup.select_one("div.post-body.entry-content, div.post-body")
        if not body:
            raise LNException(f"No chapter body found: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
