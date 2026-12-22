"""yochinana13.wixsite.com/ushikags (UshiKags) — English fan translations of Korean
romance/fantasy web novels on a Wix site.

Catalog: the /ushikags/novel index lists novel pages (image links). Each novel page
holds the title, description and a "Chapters :" block whose links point at the novel's
blog-post chapters in reading order. The /manhwa index is a separate comic section and
is never read.

Chapters are Wix blog posts under /post/. A static novel page can lag behind the blog,
so the chapter list is the union of the page's links and the posts listed in that
novel's blog-category warmup (newest-first, merged back in by chapter number). The
category slug is derived from the majority prefix of the post slugs on the page.

Chapter body is the post's ``[data-hook='post-description']``. The leading novel-title
echo and the trailing translator/footer/nav/promo block are stripped. No locked or
MTL-labelled chapters were found.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, cast
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from lncrawl.core import (
    Chapter,
    Novel,
    SearchResult,
    SoupTemplate,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_SITE = "https://yochinana13.wixsite.com/ushikags"
_NOVEL_INDEX = f"{_SITE}/novel"
_MAIN_SELECTOR = "#PAGES_CONTAINER"
_RICH_TEXT = "[data-testid='richTextElement']"
_MIN_NOVELS = 3

# Non-novel single-segment pages under /ushikags/.
_UTILITY_SLUGS = {
    "novel",
    "manhwa",
    "lobby",
    "blog",
    "post",
    "about",
    "contact",
    "recent-updates",
}

# Footer / promo / nav lines stripped from the end of a chapter.
_TRAILER_RE = re.compile(
    r"^\s*-*\s*to\s+be\s+continued\s*-*\s*$"
    r"|^\s*(?:translated|proofread|edited|tl|pr|cleaned|typeset)\s*(?:by\b|:)"
    r"|^\s*not\s+100\s*%\s*correct\s*$"
    r"|^\s*credits?\s+to\s+the\s+(?:author|owner|artist)\s*$"
    r"|^\s*(?:<<\s*)?prev(?:ious)?\s*(?:[-–—|/]\s*next\s*>>?)?\s*$"
    r"|^\s*next\s*>>?\s*$"
    r"|^\s*<<\s*prev(?:ious)?\s*$"
    r"|^\s*(?:<<\s*prev(?:ious)?\s*[-–—|/]\s*)?next\s*>>?\s*$",
    re.IGNORECASE,
)
_PROMO_RE = re.compile(
    r"\bdiscord\b|\bdm\s+me\b|\binstagram\b|\big\s*@"
    r"|\bpaypal\b|\btrakteer\b|\bko-?fi\b|\bpatreon\b"
    r"|\braw\s+provider\b|\bbuy\s+(?:the\s+)?raws?\b"
    r"|\bmass\s+release\b"
    r"|\bapply\b[^\n]{0,60}\b(?:raw|provider|translator|ktl|mtl)\b"
    r"|\bjoin\s+(?:our|my)\s+(?:discord|server)\b"
    r"|\bsupport\s+us\s+on\b"
    r"|\brich\s+person\b"
    r"|\bfaster\s+update\b",
    re.IGNORECASE,
)
# Image URL hints that mark decorative/promo assets (not story illustrations).
_PROMO_IMG_RE = re.compile(
    r"ko-?fi|patreon|discord|paypal|donat|buymeacoffee|trakteer",
    re.IGNORECASE,
)
# Obvious non-cover images (tracking pixels / placeholders).
_PLACEHOLDER_IMG_RE = re.compile(
    r"^data:image/|1x1|pixel|spacer|placeholder|blank\.gif|blank\.png|blank\.svg",
    re.IGNORECASE,
)
# Chapter-number token in a post slug or title (trailing "-12" / "chapter 12").
_SLUG_NUM_RE = re.compile(r"-(\d+(?:\.\d+)?)\s*$")
_TITLE_NUM_RE = re.compile(
    r"\b(?:chapter|ch\.?|episode|ep\.?|part)\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)


def _clean_text(el: Tag | BeautifulSoup | str) -> str:
    text = el if isinstance(el, str) else el.get_text(" ")
    return " ".join(text.replace("\u200b", " ").replace("\xa0", " ").split())


def _norm_url(url: str) -> str:
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") or "/"
    return f"{parts.scheme}://{parts.netloc}{path}".lower()


def _slug_from_url(url: str) -> str:
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]


def _chapter_num_from_slug(slug: str) -> float | None:
    m = _SLUG_NUM_RE.search(slug.strip().lower().lstrip("_"))
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _chapter_num_from_title(title: str) -> float | None:
    m = _TITLE_NUM_RE.search(title or "")
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _category_slug_from_post_slugs(slugs: list[str]) -> str | None:
    """Majority post-slug prefix (before the trailing chapter number)."""
    counts: dict[str, int] = {}
    for raw in slugs:
        slug = raw.strip().lower().lstrip("_")
        m = re.match(r"^(.+?)-\d+(?:\.\d+)?$", slug)
        if m:
            key = m.group(1)
            counts[key] = counts.get(key, 0) + 1
    if not counts:
        return None
    # Prefer the most frequent; break ties by longest (more specific).
    return max(counts, key=lambda k: (counts[k], len(k)))


def _levenshtein_at_most(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, early-exiting above *limit*."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > limit:
        return limit + 1
    if la < lb:
        a, b = b, a
        la, lb = lb, la
    previous = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            value = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            current.append(value)
            row_min = min(row_min, value)
        if row_min > limit:
            return limit + 1
        previous = current
    return previous[lb]


def _canonicalize_post_url(url: str, category_slug: str | None) -> str:
    """Rewrite a near-miss chapter slug to ``{category_slug}-{num}``.

    Only slugs whose numeric prefix is a small typo of the derived category slug
    are rewritten; legitimate different slug conventions are left untouched.
    """
    if not category_slug:
        return url
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if "/" not in path:
        return url
    slug = path.rsplit("/", 1)[-1]
    raw = slug.strip().lower().lstrip("_")
    m = re.match(r"^(.+?)-(\d+(?:\.\d+)?)$", raw)
    if not m:
        return url
    prefix, num = m.group(1), m.group(2)
    if prefix == category_slug:
        return url
    if abs(len(prefix) - len(category_slug)) > 2:
        return url
    if _levenshtein_at_most(prefix, category_slug, 2) > 2:
        return url
    fixed_slug = f"{category_slug}-{num}"
    fixed_path = path[: -len(slug)] + fixed_slug
    return f"{parts.scheme}://{parts.netloc}{fixed_path}"


def _chapter_sort_key(title: str, url: str, fallback: int) -> tuple[int, float, int]:
    slug = _slug_from_url(url)
    num = _chapter_num_from_slug(slug)
    if num is None:
        num = _chapter_num_from_title(title)
    if num is None:
        return (1, float(fallback), fallback)
    return (0, num, fallback)


class Yochinana13Crawler(SoupTemplate):
    base_url = ["https://yochinana13.wixsite.com/ushikags/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._novel_title: str = ""

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    @staticmethod
    def _main(soup: BeautifulSoup) -> Tag | BeautifulSoup:
        return soup.select_one(_MAIN_SELECTOR) or soup.body or soup

    @classmethod
    def _rich_texts(cls, scope: Tag | BeautifulSoup) -> list[Tag]:
        return [el for el in scope.select(_RICH_TEXT) if _clean_text(el)]

    @staticmethod
    def _raise_if_challenge(soup: BeautifulSoup) -> None:
        text = soup.get_text()[:2048].lower()
        if "just a moment" in text or "attention required" in text:
            raise LNException("Page is a bot challenge")

    def _cover_url(self, img: Tag | None) -> str:
        url = image_url(self, cast(Any, img))
        if not url or _PLACEHOLDER_IMG_RE.search(url):
            return ""
        return url

    # -- warmup / blog data -------------------------------------------- #

    @staticmethod
    def _parse_warmup(soup: BeautifulSoup) -> dict[str, Any]:
        script = soup.select_one("script#wix-warmup-data")
        if script is None:
            return {}
        raw = script.get_text()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    @classmethod
    def _warmup_feed_page(cls, soup: BeautifulSoup) -> dict[str, Any]:
        data = cls._parse_warmup(soup)
        apps = data.get("appsWarmupData")
        if not isinstance(apps, dict):
            return {}
        for app_val in apps.values():
            if not isinstance(app_val, dict):
                continue
            for key, val in app_val.items():
                if not isinstance(key, str) or "feed-page" not in key:
                    continue
                if isinstance(val, str):
                    if not val.startswith("{"):
                        continue
                    try:
                        val = json.loads(val)
                    except ValueError:
                        continue
                if isinstance(val, dict):
                    feed = val.get("feedResponse")
                    if isinstance(feed, dict):
                        page = feed.get("postFeedPage")
                        if isinstance(page, dict):
                            return page
        return {}

    @classmethod
    def _warmup_posts(cls, soup: BeautifulSoup) -> list[dict[str, Any]]:
        page = cls._warmup_feed_page(soup)
        posts_container = page.get("posts")
        if not isinstance(posts_container, dict):
            return []
        posts = posts_container.get("posts")
        if not isinstance(posts, list):
            return []
        return [p for p in posts if isinstance(p, dict)]

    # -- catalog ------------------------------------------------------- #

    def _novel_page_entries(self, soup: BeautifulSoup) -> list[dict[str, Any]]:
        """Novel page links from the /novel index (image links, in page order)."""
        main = self._main(soup)
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for a in main.select("a[href]"):
            href = str(a.get("href") or "")
            url = self.absolute_url(href)
            if not url:
                continue
            parts = urlsplit(url)
            if parts.netloc.lower() != "yochinana13.wixsite.com":
                continue
            path = parts.path.rstrip("/")
            prefix = "/ushikags/"
            if not path.lower().startswith(prefix):
                continue
            slug = path[len(prefix) :]
            if not slug or "/" in slug:
                continue
            if slug.lower() in _UTILITY_SLUGS:
                continue
            norm = _norm_url(url)
            if norm in seen:
                continue
            seen.add(norm)
            img = a.find("img")
            out.append({"url": norm, "cover": self._cover_url(img)})
        return out

    def _chapter_links_from_page(self, main: Tag | BeautifulSoup) -> list[tuple[str, str]]:
        """(title, url) chapter links after the "Chapters :" block, in order."""
        links: list[tuple[str, str]] = []
        seen: set[str] = set()
        in_chapters = False
        for el in main.descendants:
            if not isinstance(el, Tag):
                continue
            if el.name == "div" and el.get("data-testid") == "richTextElement":
                text = _clean_text(el).lower()
                if text.startswith("chapters"):
                    in_chapters = True
                continue
            if not in_chapters or el.name != "a" or not el.get("href"):
                continue
            href = str(el["href"])
            url = self.absolute_url(href)
            if not url:
                continue
            parts = urlsplit(url)
            if parts.netloc.lower() != "yochinana13.wixsite.com":
                continue
            if "/post/" not in parts.path.lower():
                continue
            norm = _norm_url(url)
            if norm in seen:
                continue
            seen.add(norm)
            links.append((_clean_text(el), norm))
        return links

    def _page_record(self, soup: BeautifulSoup, url: str) -> dict[str, Any]:
        main = self._main(soup)
        rich_texts = self._rich_texts(main)
        title = ""
        for el in rich_texts:
            text = _clean_text(el)
            low = text.lower()
            if not text:
                continue
            if low in {"scroll down", "description", "chapters :", "chapters:"}:
                continue
            if low.startswith("chapters"):
                continue
            title = text
            break
        if not title and soup.title:
            # Fallback: page title is often "<SLUG> | ushikags" (not useful) so only
            # accept it when it doesn't look like a bare slug/code.
            raw = _clean_text(soup.title).split("|")[0].strip()
            if raw and len(raw) > 4 and not raw.isupper():
                title = raw
        img = main.select_one("img[src]")
        return {"title": title, "url": _norm_url(url), "cover": self._cover_url(img)}

    def _build_catalog(self) -> list[dict[str, Any]]:
        """Novel pages listed on /novel, validated to have >=2 chapter links."""
        soup = self._soup(_NOVEL_INDEX)
        self._raise_if_challenge(soup)
        entries = self._novel_page_entries(soup)
        if not entries:
            raise LNException(f"Novel index lists no novels at {_NOVEL_INDEX}")

        catalog: list[dict[str, Any]] = []
        for entry in entries:
            page_url = entry["url"]
            page_soup = self._soup(page_url)
            self._raise_if_challenge(page_soup)
            main = self._main(page_soup)
            links = self._chapter_links_from_page(main)
            if len(links) < 2:
                logger.info("Skipping %s: only %d chapter link(s)", page_url, len(links))
                continue
            record = self._page_record(page_soup, page_url)
            if not record["title"]:
                logger.info("Skipping %s: no title", page_url)
                continue
            if entry.get("cover") and not record.get("cover"):
                record["cover"] = entry["cover"]
            catalog.append(record)

        if len(catalog) < _MIN_NOVELS:
            raise LNException(
                f"Catalog holds only {len(catalog)} novels; refusing a partial catalog"
            )
        logger.info("Catalog: %d novels from %s", len(catalog), _NOVEL_INDEX)
        return catalog

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    @staticmethod
    def _record(rec: dict[str, Any]) -> SearchResult:
        return SearchResult(title=rec["title"], url=rec["url"], cover=rec.get("cover") or "")

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [
            self._record(r) for r in self._catalog() if all(t in r["title"].lower() for t in terms)
        ][:50]

    # -- novel --------------------------------------------------------- #

    def _category_posts(self, category_slug: str) -> list[tuple[str, str]]:
        """(title, url) chapter posts from a blog category warmup."""
        url = f"{_SITE}/blog/categories/{category_slug}"
        soup = self._soup(url)
        self._raise_if_challenge(soup)
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for post in self._warmup_posts(soup):
            post_url = post.get("url")
            if isinstance(post_url, dict):
                base = str(post_url.get("base") or "")
                path = str(post_url.get("path") or "")
                post_url = (base + path) if (base or path) else ""
            if not isinstance(post_url, str) or not post_url:
                continue
            abs_url = self.absolute_url(post_url)
            if not abs_url:
                continue
            norm = _norm_url(abs_url)
            if norm in seen:
                continue
            parts = urlsplit(norm)
            if parts.netloc.lower() != "yochinana13.wixsite.com":
                continue
            if "/post/" not in parts.path.lower():
                continue
            title = _clean_text(str(post.get("title") or ""))
            seen.add(norm)
            out.append((title, norm))
        return out

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        soup = self._soup(novel.url)
        self._raise_if_challenge(soup)
        main = self._main(soup)
        rich_texts = self._rich_texts(main)

        # Title: first meaningful rich-text block.
        title = ""
        for el in rich_texts:
            text = _clean_text(el)
            low = text.lower()
            if not text:
                continue
            if low in {"scroll down", "description"}:
                continue
            if low.startswith("chapters"):
                continue
            title = text
            break
        if not title and soup.title:
            raw = _clean_text(soup.title).split("|")[0].strip()
            if raw and len(raw) > 4 and not raw.isupper():
                title = raw
        novel.title = title
        novel.language = self.language
        self._novel_title = title

        img = main.select_one("img[src]")
        novel.cover_url = self._cover_url(img)

        # Synopsis: blocks between "Description" and "Chapters :".
        synopsis: list[str] = []
        in_desc = False
        for el in rich_texts[1:]:
            text = _clean_text(el)
            low = text.lower()
            if low == "description":
                in_desc = True
                continue
            if low.startswith("chapters"):
                break
            if not in_desc:
                continue
            if not text or low == "scroll down":
                continue
            paras = [_clean_text(p) for p in el.find_all("p")]
            paras = [t for t in paras if t]
            if paras:
                synopsis.extend(paras)
            else:
                synopsis.append(text)
        novel.synopsis = "\n\n".join(synopsis).strip()

        # Chapters: page links (reading order) + category warmup supplement.
        links = self._chapter_links_from_page(main)
        if not links:
            raise LNException(f"No chapters listed at {self.novel_url}")

        category_slug = _category_slug_from_post_slugs([_slug_from_url(u) for _, u in links])
        if category_slug:
            links = [(title, _canonicalize_post_url(url, category_slug)) for title, url in links]

        seen_urls = {_norm_url(url) for _, url in links}
        warmup_titles: dict[str, str] = {}
        extras: list[tuple[str, str]] = []
        if category_slug:
            try:
                cat_posts = self._category_posts(category_slug)
            except LNException:
                raise
            except Exception as e:
                raise LNException(
                    f"Failed to fetch blog category '{category_slug}' for {self.novel_url}: {e}"
                ) from e
            if not cat_posts:
                logger.warning(
                    "Blog category '%s' returned 0 posts for %s",
                    category_slug,
                    self.novel_url,
                )
            for post_title, post_url in cat_posts:
                post_url = _canonicalize_post_url(post_url, category_slug)
                norm = _norm_url(post_url)
                warmup_titles[norm] = post_title
                if norm not in seen_urls:
                    extras.append((post_title, norm))
                    seen_urls.add(norm)

        all_links = list(links) + extras
        # Deduplicate by URL, prefer warmup title when available (cleaner), then sort.
        deduped: list[tuple[str, str]] = []
        seen: set[str] = set()
        for link_title, link_url in all_links:
            norm = _norm_url(link_url)
            if norm in seen:
                continue
            seen.add(norm)
            title = warmup_titles.get(norm) or link_title
            deduped.append((title, norm))

        indexed = list(enumerate(deduped))
        indexed.sort(key=lambda item: _chapter_sort_key(item[1][0], item[1][1], item[0]))
        ordered = [pair for _, pair in indexed]

        if len(ordered) < 2:
            raise LNException(f"Only {len(ordered)} chapter(s) resolved for {self.novel_url}")

        for link_title, link_url in ordered:
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=link_url,
                    title=link_title,
                    volume=1,
                )
            )

    # -- chapter ------------------------------------------------------- #

    @staticmethod
    def _is_nav_text(text: str) -> bool:
        compact = " ".join(text.replace("\u00a0", " ").split()).strip().lower()
        if not compact:
            return False
        if compact in {"next", "prev", "previous", "<<prev", "next>>"}:
            return True
        # "<<PREV - NEXT>>", "NEXT>>", "<<PREV", "PREV - NEXT"
        return bool(
            re.fullmatch(
                r"(?:<<\s*)?(?:prev(?:ious)?\s*)?(?:[-–—|/]\s*)?(?:next)?(?:\s*>>)?",
                compact,
            )
            and ("prev" in compact or "next" in compact)
        )

    @classmethod
    def _is_trailer_text(cls, text: str) -> bool:
        stripped = " ".join(text.replace("\u00a0", " ").split()).strip()
        if not stripped:
            return True
        return bool(_TRAILER_RE.search(stripped)) or cls._is_nav_text(stripped)

    @staticmethod
    def _is_promo_text(text: str) -> bool:
        stripped = " ".join(text.replace("\u00a0", " ").split()).strip()
        if not stripped:
            return False
        return bool(_PROMO_RE.search(stripped))

    @staticmethod
    def _normalize_title(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

    def _clean_chapter_html(self, html: str, novel_title: str) -> str:
        soup = BeautifulSoup(html, "lxml")
        # extract_contents gives inner HTML; after parsing it may be wrapped in <html><body>.
        container = soup.body or soup
        blocks: list[Tag] = [
            el
            for el in container.find_all(
                [
                    "p",
                    "figure",
                    "h1",
                    "h2",
                    "h3",
                    "h4",
                    "h5",
                    "h6",
                    "blockquote",
                    "hr",
                    "ul",
                    "ol",
                    "pre",
                    "table",
                ],
                recursive=False,
            )
        ]
        if not blocks:
            # Fallback: work with direct children that are tags.
            blocks = [el for el in container.children if isinstance(el, Tag)]

        if not blocks:
            return ""

        # Remove leading title echo.
        novel_norm = self._normalize_title(novel_title)
        for i, el in enumerate(blocks):
            text = _clean_text(el)
            if not text:
                continue
            text_norm = self._normalize_title(text)
            is_echo = False
            if novel_norm:
                if (
                    text_norm == novel_norm
                    or (len(text_norm) <= len(novel_norm) + 20 and novel_norm.startswith(text_norm))
                    or (len(text_norm) <= len(novel_norm) + 20 and text_norm.startswith(novel_norm))
                ):
                    is_echo = True
                elif len(text_norm) <= 160:
                    # Short leading block that starts with the novel's opening words
                    # (handles minor title variants like "To Be Executed" vs "From Being Executed").
                    title_words = novel_norm.split()
                    text_words = text_norm.split()
                    if len(title_words) >= 4 and len(text_words) >= 4:
                        prefix_len = min(5, len(title_words))
                        if text_words[:prefix_len] == title_words[:prefix_len]:
                            is_echo = True
                    elif title_words and text_norm.startswith(novel_norm):
                        is_echo = True
            if is_echo:
                el.decompose()
            break

        # Refresh blocks after possible decomposition.
        blocks = [
            el
            for el in container.find_all(
                [
                    "p",
                    "figure",
                    "h1",
                    "h2",
                    "h3",
                    "h4",
                    "h5",
                    "h6",
                    "blockquote",
                    "hr",
                    "ul",
                    "ol",
                    "pre",
                    "table",
                ],
                recursive=False,
            )
            if isinstance(el, Tag)
        ]
        if not blocks:
            blocks = [el for el in container.children if isinstance(el, Tag)]

        # Strip trailing footer / nav / promo zone.
        to_remove: list[Tag] = []
        seen_trailer = False
        for idx in range(len(blocks) - 1, -1, -1):
            el = blocks[idx]
            text = _clean_text(el)
            if not text:
                # Empty block or media-only block: remove only once we're in trailer zone,
                # or if it's a bare empty paragraph at the very end.
                if seen_trailer or not to_remove:
                    has_img = el.find("img") is not None
                    if has_img and not seen_trailer:
                        # trailing image before any trailer marker: keep unless promo-marked
                        imgs = el.find_all("img")
                        if imgs and all(
                            _PROMO_IMG_RE.search(str(img.get("src") or "")) for img in imgs
                        ):
                            to_remove.append(el)
                            continue
                        break
                    to_remove.append(el)
                    continue
                break

            if self._is_nav_text(text) or self._is_trailer_text(text):
                to_remove.append(el)
                seen_trailer = True
                continue

            if self._is_promo_text(text):
                to_remove.append(el)
                seen_trailer = True
                continue

            # A short "credit" / "thanks" line near trailer zone.
            if (
                seen_trailer
                and len(text) <= 80
                and re.search(
                    r"\b(?:credit|translated|proofread|not\s+100|author|owner)\b",
                    text,
                    re.IGNORECASE,
                )
            ):
                to_remove.append(el)
                continue

            # Name continuation in trailer zone (e.g. "Proofread by" / "Mary J & Yochinana").
            if seen_trailer and len(text) <= 80:
                prev_text = ""
                for j in range(idx - 1, -1, -1):
                    prev_text = _clean_text(blocks[j])
                    if prev_text:
                        break
                if prev_text and re.match(
                    r"^\s*(?:translated|proofread|edited|tl|pr|cleaned|typeset)\s*(?:by\b|:)\s*$",
                    prev_text,
                    re.IGNORECASE,
                ):
                    to_remove.append(el)
                    continue

            # Once we hit real content, stop.
            if seen_trailer:
                has_img = el.find("img") is not None
                if has_img and not text.strip():
                    to_remove.append(el)
                    continue
            break

        # Also remove promo blocks anywhere in the body (rare, but seen in iwcmffbe-7
        # as a mid-end recruitment paragraph). Only remove if the text is clearly promo.
        for el in list(blocks):
            if not isinstance(el, Tag) or el.parent is None:
                continue
            text = _clean_text(el)
            if not text:
                continue
            if self._is_promo_text(text) and len(text) < 800:
                # Don't remove if it looks like story (very long, no promo markers dominant).
                promo_hits = len(_PROMO_RE.findall(text))
                if promo_hits >= 2 or (promo_hits >= 1 and len(text) < 400):
                    to_remove.append(el)

        seen_ids: set[int] = set()
        for el in to_remove:
            if id(el) in seen_ids or el.parent is None:
                continue
            seen_ids.add(id(el))
            el.decompose()

        # Remove empty trailing paragraphs left behind.
        for el in reversed(list(container.find_all("p"))):
            if _clean_text(el):
                break
            if el.find("img") is None and el.find("figure") is None:
                el.decompose()

        # Return inner HTML of the container (no <body> wrapper).
        return "".join(str(c) for c in container.contents).strip()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        body = soup.select_one("[data-hook='post'] [data-hook='post-description']")
        if body is None:
            descs = soup.select("[data-hook='post-description']")
            if descs:
                body = max(descs, key=lambda el: len(_clean_text(el)))
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")

        raw_html = self.cleaner.extract_contents(body)
        cleaned = self._clean_chapter_html(raw_html, getattr(self, "_novel_title", ""))
        text_words = len(BeautifulSoup(cleaned, "lxml").get_text(" ", strip=True).split())
        if text_words < 10:
            raise LNException(f"Locked or empty chapter: {chapter.url}")
        chapter.body = cleaned
