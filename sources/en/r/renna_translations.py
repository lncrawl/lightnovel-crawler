"""renna-translations.tumblr.com (Renna's Translations) — a dormant (last
posts ~2017) fan-translation blog of Japanese light-novel adaptations and
Vocaloid-related short stories, read as static Tumblr pages/posts.

Catalog: the ``/novels`` page lists novel masterposts (one per work). Each
masterpost links to chapter posts (``/post/<id>/...``) on the same blog;
multi-work masterposts use section headings that become volumes. Chapter
bodies are the Tumblr post text (``.text``).

Filtered out generically (no per-novel lists): links to other hosts
(external translators / video / stores), parenthesised secondary links
(paired song/lyrics references on the mixed Azalea page), illustration-only
posts (annotated ``(illust…)`` or with no real story text), and posts
tagged ``lyrics``. No login, no paywall, no MTL — human JPN→ENG
translations (credited on the blog).
"""

from html import unescape
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from bs4 import Tag
from scraper import PageSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MIN_CATALOG = 5
_MIN_CHAPTER_TEXT = 120
_ILLUST_ANNOT_RE = re.compile(r"\(ill(?:ust(?:ration)?s?|ist)\.?\)", re.IGNORECASE)
# Nav-only lines inside a chapter body.
_NAV_RE = re.compile(
    r"^(?:[←→\s]*(?:next|previous|prev)\s+page[←→\s]*"
    r"|[←→\s]*(?:next|previous|prev)\s+chapter[←→\s]*"
    r"|[←→\s]*next\s*page\s*[→»]*"
    r"|[←«\s]*previous\s*page\s*[←«]*)$",
    re.IGNORECASE,
)


def _squash(text: Any) -> str:
    return " ".join(unescape(str(text or "")).split())


def _norm(text: str) -> str:
    text = _squash(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _post_id(url: str) -> str:
    m = re.search(r"/post/(\d+)", urlparse(url or "").path)
    return m.group(1) if m else ""


def _is_post_url(url: str, host: str) -> bool:
    parsed = urlparse(url or "")
    return parsed.hostname == host and bool(re.search(r"/post/\d+", parsed.path))


def _text_len(soup: Any) -> int:
    return len(soup.get_text(" ", strip=True).split())


class RennaTranslationsCrawler(SoupTemplate):
    base_url = ["https://renna-translations.tumblr.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _post_cache: Dict[str, Dict[str, Any]]
    _catalog_cache: Optional[List[Dict[str, Any]]]

    def initialize(self) -> None:
        self._post_cache = {}
        self._catalog_cache = None

    # -- page helpers ---------------------------------------------------- #

    def _host(self) -> str:
        return urlparse(self.scraper.origin).hostname or "renna-translations.tumblr.com"

    def _content(self, soup: PageSoup) -> Optional[PageSoup]:
        text = soup.select_one(".text")
        if text:
            div = text.find("div")
            return div if div else text
        post = soup.select_one(".post")
        return post if post else None

    def _page_title(self, soup: PageSoup) -> str:
        text = soup.select_one(".text")
        if text:
            h3 = text.find(["h3", "h2", "h1"])
            if h3:
                title = _squash(h3.get_text(" ", strip=True))
                if title:
                    return title
        title_tag = soup.find("title")
        if title_tag:
            raw = _squash(title_tag.get_text(" ", strip=True))
            # "Renna's Translations - <Title>"
            raw = re.sub(r"^Renna['’]s Translations\s*[-–—:]\s*", "", raw)
            return raw.strip()
        return ""

    # -- catalog --------------------------------------------------------- #

    def _fetch_catalog(self) -> List[Dict[str, Any]]:
        """Enumerate novel masterposts from /novels (the site's own list)."""
        url = self.absolute_url("/novels")
        soup = self.scraper.get_soup(url)
        content = self._content(soup)
        if content is None:
            raise LNException(f"No content found on {url}")

        entries: List[Dict[str, Any]] = []
        seen = set()
        for a in content.select("a[href]"):
            href = str(a.get("href") or "").strip()
            if not href:
                continue
            full = self.absolute_url(href)
            parsed = urlparse(full)
            if parsed.hostname != self._host():
                continue
            path = parsed.path.rstrip("/") or "/"
            # Novel masterposts are single-segment static pages, not posts.
            if path in ("/", "/novels"):
                continue
            if "/post/" in path:
                continue
            if path.count("/") != 1:
                continue
            slug = path.lstrip("/")
            if not slug or slug in {
                "index",
                "novels",
                "comics",
                "drama",
                "lyrics",
                "interview",
                "other",
                "masterpost",
                "random",
                "mobile",
                "ask",
                "about",
                "archive",
                "rss",
                "submit",
            }:
                continue
            title = _squash(a.get_text(" ", strip=True))
            if not title or len(title) < 2:
                continue
            key = path.lower()
            if key in seen:
                continue
            seen.add(key)
            entries.append({"url": full, "title": title})

        if not entries:
            raise LNException(f"No novel entries found on {url}")
        if len(entries) < _MIN_CATALOG:
            raise LNException(
                f"Only {len(entries)} novel entries found on {url}; catalog may be incomplete"
            )
        return entries

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._fetch_catalog()
        return self._catalog_cache

    # -- listing --------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        """Search the novel list (no site search)."""
        query = (query or "").strip()
        if not query:
            return []
        if len(query) < 2:
            raise LNException(f"Query too short: {query!r}")
        q = _norm(query)
        results: List[SearchResult] = []
        for rec in self._catalog():
            title = str(rec.get("title") or "")
            if not title:
                continue
            if q in _norm(title):
                results.append(
                    SearchResult(
                        title=title,
                        url=self.absolute_url(str(rec.get("url") or "")),
                    )
                )
        return results

    # -- novel ----------------------------------------------------------- #

    def _is_illustration_link(self, a: Tag) -> bool:
        text = _squash(a.get_text(" ", strip=True))
        tail = ""
        sib = a.next_sibling
        if sib is not None:
            tail = str(sib)
        parent = a.parent
        parent_text = _squash(parent.get_text(" ", strip=True)) if isinstance(parent, Tag) else ""
        ctx = f"{text} {tail} {parent_text}"
        return bool(_ILLUST_ANNOT_RE.search(ctx))

    def _is_secondary_link(self, a: Tag) -> bool:
        # Parenthesised links on masterposts are secondary references
        # (paired lyrics / external credits), not chapter entries.
        text = _squash(a.get_text(" ", strip=True))
        return text.startswith("(")

    def _fetch_post(self, post_id: str) -> Dict[str, Any]:
        cached = self._post_cache.get(post_id)
        if cached is not None:
            return cached
        url = f"{self.scraper.origin.rstrip('/')}/api/read/json?id={post_id}"
        resp = self.scraper.get(url, timeout=30)
        raw = resp.text or ""
        prefix = "var tumblr_api_read = "
        post: Dict[str, Any] = {}
        if raw.startswith(prefix):
            try:
                data = json.loads(raw[len(prefix) :].rstrip().rstrip(";"))
            except ValueError:
                logger.debug("Invalid Tumblr API JSON for %s", post_id)
                data = {}
            posts = data.get("posts") or []
            if posts and isinstance(posts[0], dict):
                post = posts[0]
        else:
            logger.debug("Unexpected Tumblr API response for %s", post_id)
        self._post_cache[post_id] = post
        return post

    def _is_story_post(self, post_id: str) -> bool:
        post = self._fetch_post(post_id)
        tags = {str(t).strip().lower() for t in (post.get("tags") or []) if str(t).strip()}
        if "lyrics" not in tags:
            return True
        # A lyrics-tagged post is usually a song translation, but keep it when
        # the body is substantial story/prose content (e.g. a song+short-story
        # combo) rather than a short lyrics-only page.
        body_html = str(post.get("regular-body") or "")
        if not body_html:
            return False
        body_text = _squash(self.scraper.make_soup(body_html).get_text(" ", strip=True))
        return len(body_text.split()) >= _MIN_CHAPTER_TEXT

    def _extract_chapters(self, soup: PageSoup) -> List[Tuple[str, str, str]]:
        """Return (url, title, volume_name) chapter tuples in page order."""
        content = self._content(soup)
        if content is None or content.tag is None:
            return []

        host = self._host()
        chapters: List[Tuple[str, str, str]] = []
        seen = set()
        current_volume = ""

        for el in content.tag.descendants:
            if not isinstance(el, Tag):
                continue
            name = (el.name or "").lower()

            # Track section headings (block elements with no same-host post links).
            if name in {"h1", "h2", "h3", "h4", "h5", "h6", "p"}:
                post_links_here = [
                    a
                    for a in el.find_all("a", href=True)
                    if _is_post_url(self.absolute_url(str(a.get("href") or "")), host)
                ]
                if not post_links_here:
                    text = _squash(el.get_text(" ", strip=True))
                    if text and len(text) <= 150 and not re.fullmatch(r"[-–—\s＊*]+", text):
                        is_heading = name in {"h1", "h2", "h4", "h5", "h6"} or bool(
                            el.find(["strong", "b"])
                        )
                        if name == "h3":
                            parent = el.parent
                            classes = parent.get("class") if isinstance(parent, Tag) else None
                            # The page title is the h3 inside .text — not a volume.
                            if isinstance(classes, list) and "text" in classes:
                                is_heading = False
                            else:
                                is_heading = True
                        if is_heading:
                            current_volume = text
                continue

            if name != "a":
                continue

            href = str(el.get("href") or "").strip()
            if not href:
                continue
            full = self.absolute_url(href)
            if not _is_post_url(full, host):
                continue
            if self._is_secondary_link(el) or self._is_illustration_link(el):
                continue
            pid = _post_id(full)
            if not pid or pid in seen:
                continue
            title = _squash(el.get_text(" ", strip=True))
            if not title:
                continue
            seen.add(pid)
            chapters.append((full, title, current_volume))

        return chapters

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        content = self._content(soup)
        if content is None:
            raise LNException(f"No content found on {novel.url}")

        novel.title = self._page_title(soup) or _squash(
            self.absolute_url(novel.url).rstrip("/").rsplit("/", 1)[-1]
        )
        novel.translators = ["Renna"]
        novel.language = "en"

        # Synopsis: first meaningful paragraph without post links.
        synopsis = ""
        for p in content.find_all(["p", "div"], recursive=True):
            if p.select_one("a[href*='/post/']"):
                continue
            text = _squash(p.get_text(" ", strip=True))
            if len(text) < 40:
                continue
            if re.fullmatch(r"[-–—\s＊*]+", text):
                continue
            # Skip a short dash/emdash-wrapped subtitle, not the blurb.
            if len(text) < 120 and re.match(r"^[-–—]\s*", text) and re.search(r"\s*[-–—]$", text):
                continue
            # Skip the title-like heading repeated as strong-only short line.
            if text == novel.title:
                continue
            synopsis = text
            break
        novel.synopsis = synopsis

        raw_chapters = self._extract_chapters(soup)
        if not raw_chapters:
            raise LNException(f"No chapters found on {novel.url}")

        # Filter to real story posts (drop lyrics / illustration-only).
        # Use a cheap bulk probe per post: one API call, cached.
        chapters: List[Tuple[str, str, str]] = []
        for url, title, volume_name in raw_chapters:
            pid = _post_id(url)
            if not pid:
                continue
            if not self._is_story_post(pid):
                logger.debug("Skipping non-story post %s (%s)", pid, title)
                continue
            # Skip illustration-only posts by body text.
            post = self._post_cache.get(pid) or {}
            body_html = str(post.get("regular-body") or "")
            if body_html:
                body_text = _squash(self.scraper.make_soup(body_html).get_text(" ", strip=True))
                if len(body_text.split()) < _MIN_CHAPTER_TEXT and re.search(
                    r"\billustrat", body_text, re.IGNORECASE
                ):
                    logger.debug("Skipping illustration-only post %s (%s)", pid, title)
                    continue
            chapters.append((url, title, volume_name))

        if not chapters:
            raise LNException(f"No story chapters found on {novel.url}")

        # Build volumes preserving order.
        volume_ids: Dict[str, int] = {}
        novel.volumes = []
        novel.chapters = []
        for _url, _title, volume_name in chapters:
            key = volume_name or novel.title or "Chapters"
            if key not in volume_ids:
                vid = len(volume_ids) + 1
                volume_ids[key] = vid
                novel.add_volume(id=vid, title=key)

        for url, title, volume_name in chapters:
            key = volume_name or novel.title or "Chapters"
            novel.add_chapter(
                volume=volume_ids[key],
                url=self.absolute_url(url),
                title=title,
            )

    # -- chapter --------------------------------------------------------- #

    def _clean_body(self, body: PageSoup) -> None:
        for bad in body.select(
            "script, style, noscript, iframe, form, .notes, .post-notes, .share"
        ):
            bad.decompose()
        # Drop nav-only paragraphs/links.
        for el in list(body.find_all(["p", "div", "a", "span"])):
            text = _squash(el.get_text(" ", strip=True))
            if not text:
                continue
            if _NAV_RE.match(text):
                el.decompose()
                continue
            # A paragraph that is only a single link to a masterpost/index.
            if el.name in {"p", "div"}:
                links = el.find_all("a", recursive=False)
                if len(links) == 1 and _squash(el.get_text(" ", strip=True)) == _squash(
                    links[0].get_text(" ", strip=True)
                ):
                    href = str(links[0].get("href") or "").lower()
                    label = _squash(links[0].get_text(" ", strip=True)).lower()
                    if any(
                        w in label
                        for w in (
                            "masterpost",
                            "master post",
                            "table of contents",
                            "index",
                        )
                    ) or href.rstrip("/").endswith(("masterpost", "novels", "index")):
                        el.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.absolute_url(chapter.url)
        soup = self.scraper.get_soup(url)
        text_el = soup.select_one(".post .text") or soup.select_one(".text")
        if text_el is None:
            raise LNException(f"No post content found: {url}")

        # The body is the div inside .text; fall back to .text itself.
        body = text_el.find("div") or text_el

        # Drop the title heading.
        for h in body.find_all(["h1", "h2", "h3"], recursive=False):
            h.decompose()

        self._clean_body(body)

        # If the first block is a "Translation of..." / credit note, keep it
        # (translator note) — do not strip.

        result = self.cleaner.extract_contents(body)
        if not str(result or "").strip():
            raise LNException(f"Empty chapter body: {url}")
        chapter.body = str(result)
