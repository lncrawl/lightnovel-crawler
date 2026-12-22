"""TeaNovel (teanovel.com, formerly silknovel.com) — English fan translations
of Chinese (and some Korean) web novels.

Next.js site. Novel metadata is read from the server-rendered RSC payload;
the chapter list comes from the public JSON endpoint
/api/novel/chapter-list?slug=... and chapter bodies are the rendered prose
block on each chapter page. No on-site search, so the catalog is built from
the sitemap and cached on disk.
"""

from __future__ import annotations

from html import unescape
import json
import logging
import re
from typing import Any, Iterable
from urllib.parse import urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


def squash_html_text(text: str | None) -> str:
    """Decode HTML entities, then collapse every whitespace run to one space."""
    return " ".join(unescape(text or "").split())


_SITE = "www.teanovel.com"
_CATALOG_KEY = "teanovel"
_MIN_CATALOG = 10
_MIN_CHAPTERS = 2

_DECORATED_TITLE_RE = re.compile(r"^[★☆◆■●▶▷✦✧]\s*[—–\-:]\s*")
_PROMO_RE = re.compile(
    r"original\s+translations?\s*:.*no\s+unauthorized\s+reposting"
    r"|patreon\.com|ko-?fi\.com|buymeacoffee\.com"
    r"|discord\.gg|discord\.com/invite"
    r"|join\s+(?:our|my|the)\s+discord"
    r"|become\s+(?:a\s+)?patron"
    r"|read\s+(?:more\s+than\s+\d+|advance[d]?)\s+(?:translated\s+)?chapters?"
    r"|check\s+out\s+my\s+other\s+(?:project|novel|work|series|translation)s?"
    r"|if\s+you(?:'re| are)\s+reading\s+this\s+(?:on|at|somewhere)"
    r"|read\s+(?:this|it)\s+(?:at|on)\s+\S+\.(?:com|net|org|site|me|io)"
    r"|support\s+(?:me|us)\s+on\s+(?:patreon|ko-?fi)",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|"
    r"table\s+of\s+contents?|toc|index|home)\s*$",
    re.IGNORECASE,
)
_GENERIC_TAGS = {"original", "novel", "web novel", "light novel"}


def _is_title_repeat(text: str, chapter_title: str) -> bool:
    t = squash_html_text(text)
    if not t or len(t) > 200:
        return False
    if _DECORATED_TITLE_RE.match(t):
        return True
    norm_t = re.sub(r"[\s\W]+", "", t).lower()
    norm_title = re.sub(r"[\s\W]+", "", chapter_title or "").lower()
    return bool(norm_title and norm_t == norm_title)


def _status_from_completed_at(value: Any) -> NovelStatus:
    # completed_at is a non-empty date string (e.g. "$D2022-11-17T17:10:29.000Z")
    # when the site marks the novel completed; null/None/empty otherwise.
    if value is None:
        return NovelStatus.unknown
    if isinstance(value, str) and not value.strip():
        return NovelStatus.unknown
    return NovelStatus.completed


def _chapter_count_from_meta(meta: dict[str, Any]) -> int:
    chapters = meta.get("chapters")
    if isinstance(chapters, list) and chapters:
        last = chapters[0]
        if isinstance(last, dict):
            order = last.get("order")
            if isinstance(order, int) and order > 0:
                return order
            if isinstance(order, str) and order.isdigit():
                return int(order)
    return 0


class TeaNovelCrawler(CrawlerTemplate):
    base_url = [
        "https://www.teanovel.com/",
        "https://teanovel.com/",
        "https://www.silknovel.com/",
        "https://silknovel.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None

    # -- helpers ------------------------------------------------------- #

    def _novel_slug(self, url: str | None = None) -> str:
        raw = url or self.novel_url
        try:
            path = urlparse(raw).path
        except ValueError as e:
            raise LNException(f"Invalid novel URL: {raw}") from e
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "novel":
            return parts[1]
        raise LNException(f"Could not extract novel slug from {raw}")

    def _rsc_url(self, url: str) -> str:
        resp = self.scraper.get(url, headers={"RSC": "1"}, timeout=30)
        text = str(resp.text)
        if resp.headers.get("cf-mitigated") or "Just a moment" in text[:2048]:
            raise LNException(f"Bot challenge fetching {url}")
        return text

    def _extract_novel_object(self, rsc_text: str, slug: str) -> dict[str, Any]:
        marker = f'"slug":"{slug}"'
        search_from = 0
        fallback: dict[str, Any] | None = None
        while True:
            pos = rsc_text.find(marker, search_from)
            if pos == -1:
                break
            # find the opening brace of this object
            start = pos
            brace_depth = 0
            for i in range(pos, -1, -1):
                ch = rsc_text[i]
                if ch == "}":
                    brace_depth += 1
                elif ch == "{":
                    if brace_depth == 0:
                        start = i
                        break
                    brace_depth -= 1
            # parse the object
            brace_depth = 0
            end = start
            for i in range(start, min(start + 80000, len(rsc_text))):
                ch = rsc_text[i]
                if ch == "{":
                    brace_depth += 1
                elif ch == "}":
                    brace_depth -= 1
                    if brace_depth == 0:
                        end = i + 1
                        break
            try:
                obj = json.loads(rsc_text[start:end])
            except (json.JSONDecodeError, ValueError):
                search_from = pos + 1
                continue
            if isinstance(obj, dict) and obj.get("slug") == slug and "name" in obj:
                if "source_name" in obj or "description" in obj:
                    return obj
                if fallback is None:
                    fallback = obj
            search_from = pos + 1
        if fallback is not None:
            return fallback
        raise LNException(f"Could not extract novel metadata for {slug}")

    def _fetch_novel_meta(self, slug: str) -> dict[str, Any]:
        url = f"{self.base_url[0]}novel/{slug}"
        rsc_text = self._rsc_url(url)
        return self._extract_novel_object(rsc_text, slug)

    def _fetch_sitemap_slugs(self) -> list[str]:
        resp = self.scraper.get(f"{self.base_url[0]}sitemap.xml", timeout=30)
        text = str(resp.text or "")
        if resp.headers.get("cf-mitigated") or "Just a moment" in text[:2048]:
            raise LNException("Bot challenge fetching TeaNovel sitemap")
        slugs: list[str] = []
        seen: set[str] = set()
        for m in re.finditer(
            r"<loc>https?://(?:www\.)?(?:teanovel|silknovel)\.com/novel/([^<]+)</loc>",
            text,
        ):
            slug = m.group(1).strip().strip("/")
            if not slug or "/" in slug:
                continue
            if slug in seen:
                continue
            seen.add(slug)
            slugs.append(slug)
        return slugs

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        slugs = self._fetch_sitemap_slugs()
        if not slugs:
            raise LNException("TeaNovel sitemap returned no novel slugs")

        out: list[dict[str, Any]] = []
        for slug in slugs:
            meta = self._fetch_novel_meta(slug)

            name = squash_html_text(str(meta.get("name") or ""))
            if not name:
                logger.debug("TeaNovel: skipping %s (no title)", slug)
                continue

            chapter_count = _chapter_count_from_meta(meta)
            if chapter_count < _MIN_CHAPTERS:
                logger.debug("TeaNovel: skipping %s (%d chapters)", slug, chapter_count)
                continue

            image = str(meta.get("image") or "").strip()
            cover = self.absolute_url(image) if image else None
            completed_at = meta.get("completed_at")
            tags = []
            for t in meta.get("tags") or []:
                if not isinstance(t, dict):
                    continue
                val = squash_html_text(str(t.get("value") or ""))
                if val and val.lower() not in _GENERIC_TAGS:
                    tags.append(val)

            source_name = squash_html_text(str(meta.get("source_name") or ""))
            alt_titles: list[str] = []
            if source_name and source_name.lower() != name.lower():
                alt_titles.append(source_name)

            out.append(
                {
                    "title": name,
                    "url": f"{self.base_url[0]}novel/{slug}",
                    "slug": slug,
                    "author": squash_html_text(str(meta.get("author") or "")),
                    "cover": cover,
                    "description": str(meta.get("description") or "").strip(),
                    "tags": tags,
                    "alt_titles": alt_titles,
                    "completed_at": completed_at,
                    "chapter_count": chapter_count,
                }
            )

        if len(out) < _MIN_CATALOG:
            raise LNException(f"TeaNovel catalog too small or unavailable ({len(out)} novels)")
        return out

    def _catalog(self, *, build: bool = False) -> list[dict[str, Any]]:
        del build
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_records(self) -> list[dict[str, Any]]:
        try:
            return self._catalog()
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"TeaNovel catalog not available: {e}") from e

    # -- search / browse ----------------------------------------------- #

    @staticmethod
    def _matches(query: str, rec: dict[str, Any]) -> bool:
        q = query.lower()
        haystacks = [str(rec.get("title") or "")]
        haystacks.extend(rec.get("alt_titles") or [])
        haystacks.append(str(rec.get("author") or ""))
        return any(q in h.lower() for h in haystacks if h)

    def search(self, query: str) -> Iterable[SearchResult]:
        """Search the catalog by title/alt title/author (no on-site search)."""
        needle = (query or "").strip()
        if not needle:
            return []
        records = self._catalog_records()
        out: list[SearchResult] = []
        for rec in records:
            if not self._matches(needle, rec):
                continue
            chapter_count = int(rec.get("chapter_count") or 0)
            info = f"{chapter_count} chapters" if chapter_count else ""
            status = _status_from_completed_at(rec.get("completed_at"))
            if status == NovelStatus.completed:
                info = f"{info} · Completed" if info else "Completed"
            out.append(
                SearchResult(
                    title=str(rec.get("title") or ""),
                    url=str(rec.get("url") or ""),
                    info=info,
                    cover=str(rec["cover"]) if rec.get("cover") else None,
                )
            )
        return out

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        novel.url = f"{self.base_url[0]}novel/{slug}"

        meta = self._fetch_novel_meta(slug)

        name = squash_html_text(str(meta.get("name") or ""))
        if not name:
            raise LNException(f"No novel title found for {slug}")
        novel.title = name

        author = squash_html_text(str(meta.get("author") or ""))
        if author:
            novel.author = author

        image = str(meta.get("image") or "").strip()
        if image:
            novel.cover_url = self.absolute_url(image)

        description = str(meta.get("description") or "").strip()
        # Strip common site boilerplate suffixes if they leaked in.
        description = re.sub(
            r"\s*(?:Read more on TeaNovel\.?|Read more\.?)\s*$",
            "",
            description,
            flags=re.IGNORECASE,
        ).strip()
        if description:
            novel.synopsis = description

        source_name = squash_html_text(str(meta.get("source_name") or ""))
        if source_name and source_name.lower() != name.lower():
            novel.alternative_titles = [source_name]

        tags: list[str] = []
        for t in meta.get("tags") or []:
            if not isinstance(t, dict):
                continue
            val = squash_html_text(str(t.get("value") or ""))
            if not val:
                continue
            if val.lower() in _GENERIC_TAGS:
                continue
            tags.append(val)
        if tags:
            novel.tags = tags

        novel.status = _status_from_completed_at(meta.get("completed_at")).value

        # Chapters
        data = self.scraper.get_json(
            f"{self.base_url[0]}api/novel/chapter-list",
            params={"slug": slug},
        )
        if not isinstance(data, dict) or not data.get("success"):
            raise LNException(f"Failed to fetch chapter list for {slug}")

        chapters_raw = data.get("data") or []
        if not isinstance(chapters_raw, list):
            raise LNException(f"Invalid chapter list for {slug}")

        vol_id = 1
        novel.volumes.append(Volume(id=vol_id, title="Chapters"))

        seen: set[str] = set()
        for item in chapters_raw:
            if not isinstance(item, dict):
                continue
            order = item.get("order")
            if not isinstance(order, int):
                if isinstance(order, str) and order.strip().lstrip("-").isdigit():
                    order = int(order.strip())
                else:
                    continue
            if order < 1:
                continue
            url = f"{self.base_url[0]}novel/{slug}/{order}"
            if url in seen:
                continue
            seen.add(url)
            title = squash_html_text(str(item.get("title") or ""))
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title,
                    url=url,
                    volume=vol_id,
                )
            )

        if not novel.chapters:
            raise LNException(f"No chapters found for {slug}")

    # -- chapter body -------------------------------------------------- #

    def _is_promo(self, text: str) -> bool:
        t = (text or "").strip()
        if not t:
            return False
        return bool(_PROMO_RE.search(t))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)

        container = soup.select_one("div.google-anno-skip.prose")
        if not container:
            container = soup.select_one("div.prose")
        if not container:
            page_text = soup.get_text(" ", strip=True)
            if re.search(
                r"\b(?:locked|subscribe\s+to\s+get\s+access|sign\s+in\s+to\s+read)\b",
                page_text,
                re.IGNORECASE,
            ):
                raise LNException(chapter.url)
            chapter.body = ""
            return

        # Remove obvious non-content elements.
        for el in container.select("script, style, noscript, iframe, form, nav, button, ins, svg"):
            el.decompose()

        # Strip leading title repetition (e.g. "☆ — Pickpocket!").
        first = container.find(["p", "h1", "h2", "h3", "h4", "h5", "h6"])
        if first:
            text = first.get_text(" ", strip=True)
            if _is_title_repeat(text, str(chapter.get("title") or "")):
                first.decompose()

        # Remove promo/nav paragraphs.
        for el in list(
            container.find_all(["p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6"])
        ):
            text = el.get_text(" ", strip=True)
            if not text:
                continue
            if _NAV_TEXT_RE.match(text):
                el.decompose()
                continue
            if self._is_promo(text):
                # If the element is a short standalone promo line, remove it.
                # For mixed blocks, strip only when the whole block is promo-like.
                if len(text) <= 300:
                    el.decompose()
                continue

        # Also strip any "Original Translations..." notice that may appear
        # as a raw text node or outside-expected element.
        if container.tag is not None:
            for node in list(container.tag.find_all(string=True)):
                raw = str(node).strip()
                if raw and self._is_promo(raw) and len(raw) <= 300:
                    parent = node.parent
                    if parent is not None and getattr(parent, "name", None) in {
                        "p",
                        "div",
                        "span",
                        "small",
                    }:
                        # only remove if the parent is basically just this text
                        parent_text = parent.get_text(" ", strip=True)
                        if parent_text == raw:
                            parent.decompose()
                        else:
                            node.extract()

        self.cleaner.clean_contents(container)
        chapter.body = self.cleaner.extract_contents(container)
