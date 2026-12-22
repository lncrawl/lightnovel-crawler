"""Pigcow Translations (pigcow-translations.com) — human fan translations of
Japanese light/web novels (Shoushimin, Beruf series, Haruhi short stories).

Self-hosted WordPress. Novel TOC pages are WordPress pages: single-novel pages
carry a flat chapter list; hub pages (e.g. /petit-bourgeois/, /beruf-series/)
group several books/volumes under section headings. Chapter bodies are
WordPress posts. The WP REST API is locked, so pages and posts are read as HTML.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urlparse

from slugify import slugify

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


def squash_html_text(text: Any) -> str:
    return " ".join(unescape(str(text or "")).split())


_SITE = "pigcow-translations.com"
_CATALOG_KEY = "pigcow-translations-series"

# A dated WordPress post permalink.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Generic full-novel duplicate link (not a chapter-level full text).
_GENERIC_FULLTEXT_RE = re.compile(r"^full\s+text(?:\s+with\s+.*)?$", re.IGNORECASE)
# A part sub-link.
_PART_RE = re.compile(r"^part\s*\d+\s*$", re.IGNORECASE)

# Non-story/meta links.
_PDF_RE = re.compile(r"\bpdf\b|\bepub\b", re.IGNORECASE)
_META_TITLE_RE = re.compile(r"^(?:commentary|afterword)\b", re.IGNORECASE)

# Nav lines inside chapter bodies.
_NAV_RE = re.compile(r"\b(?:contents?|previous|next|table\s+of\s+contents|toc)\b", re.IGNORECASE)
# Promo/supporter blocks in chapter bodies.
_PROMO_RE = re.compile(
    r"patreon\s+supporters?|support\s+us\s+on\s+patreon|become\s+a\s+patron"
    r"|buy\s*me\s*a\s*coffee|ko-?fi|discord\.gg|join\s+(?:our|the)\s+discord"
    r"|this\s+post\s+is\s+made\s+possible\s+by\s+our\s+amazing\s+patrons?"
    r"|thank\s+you\s+very\s+much\s+for\s+all\s+your\s+support",
    re.IGNORECASE,
)
_TIER_RE = re.compile(
    r"^\s*(?:captains?|editors?|assistants?|supporters?|patrons?)\s*\(tier\s*\d+\)\s*:",
    re.IGNORECASE,
)

# Synopsis/label noise on novel pages.
_SYNOPSIS_LABEL_RE = re.compile(
    r"^(?:author|translator|illustrator|status|genre|tags?|chapters?|volumes?"
    r"|original\s+title|alternative\s+titles?|synopsis|title)\s*[:：]",
    re.IGNORECASE,
)
_COPYRIGHT_RE = re.compile(r"^\s*[©ⓒ].+\b20\d{2}\b", re.IGNORECASE)

# Discovery: pages that are not novels.
_SKIP_PAGE_SLUGS = {
    "about",
    "contact",
    "contact-us",
    "projects",
    "privacy-policy",
    "home",
    "blog",
    "dmca",
    "learn-japanese",
    "latest-updates",
}

# Sections that are not novels (scripts, interviews, misc site pages).
_NON_NOVEL_SECTION_RE = re.compile(
    r"\b(?:drama\s*cd|audio\s*cds?|blu[\s-]*ray\s*bonus|interviews?|miscellaneous)\b",
    re.IGNORECASE,
)
_NON_NOVEL_SECTION_EXACT = {
    "others",
    "interviews",
    "learn japanese",
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _page_slug(url: str) -> str:
    try:
        path = unquote(urlparse((url or "").strip()).path or "")
    except ValueError:
        path = url or ""
    return path.strip("/").rsplit("/", 1)[-1].lower()


def _is_post_url(url: str) -> bool:
    try:
        path = urlparse((url or "").strip()).path or ""
    except ValueError:
        return False
    return bool(_POST_PATH_RE.match(path))


def _is_same_site(url: str) -> bool:
    try:
        host = (urlparse((url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in {_SITE, "www." + _SITE}


def _is_pdf_link(text: str, href: str) -> bool:
    if _PDF_RE.search(text or ""):
        # Avoid false positives on normal text; "PDF/EPUB" is the common label.
        if re.fullmatch(
            r"[\s/]*(?:full\s+)?(?:pdf|epub)(?:\s*/\s*(?:pdf|epub))*[\s/]*",
            (text or "").strip(),
            re.IGNORECASE,
        ):
            return True
        if "pdf" in (href or "").lower() and (
            "epub" in (href or "").lower() or "pdf-epub" in (href or "").lower()
        ):
            return True
    slug = _page_slug(href)
    return bool(re.search(r"(?:^|-)pdf-epub(?:$|-)|(?:^|-)pdf(?:$)", slug))


def _is_meta_link(text: str, href: str) -> bool:
    t = (text or "").strip()
    if _META_TITLE_RE.match(t):
        return True
    slug = _page_slug(href)
    return bool(re.search(r"(?:^|-)commentary(?:$|-)|(?:^|-)afterword(?:$|-)", slug))


def _is_generic_fulltext(text: str) -> bool:
    return bool(_GENERIC_FULLTEXT_RE.match((text or "").strip()))


def _is_part_label(text: str) -> bool:
    return bool(_PART_RE.match((text or "").strip()))


def _is_nav_block(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 260:
        return False
    if not _NAV_RE.search(t):
        return False
    # Nav lines on this site are pipe-separated: "X | Contents | Y".
    if "|" in t and len(t) < 220:
        return True
    # Arrow/keyword nav.
    if re.search(r"(?:←|→|«|»)", t) and len(t) < 160:
        return True
    return bool(re.match(r"^(?:previous|next|prev)\b", t, re.IGNORECASE) and len(t) < 120)


def _is_promo_text(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if _PROMO_RE.search(t):
        return True
    if _TIER_RE.match(t):
        return True
    # Short "thank you for your support" style lines.
    return bool(len(t) < 220 and re.search(r"\bthank\s+you\b.*\bsupport\b", t, re.IGNORECASE))


class PigcowTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://pigcow-translations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _catalog: list[dict[str, Any]] | None

    def initialize(self) -> None:
        self._catalog = None

    # ------------------------------------------------------------------ #
    # URL helpers
    # ------------------------------------------------------------------ #

    def _hub_url(self, hub_slug: str) -> str:
        return f"https://{_SITE}/{hub_slug.strip('/')}/"

    def _novel_url_for(self, hub_slug: str, section_slug: str) -> str:
        return f"https://{_SITE}/novel/{hub_slug.strip('/')}/{section_slug.strip('/')}/"

    def _parse_novel_url(self, url: str) -> tuple[str, str | None, str | None]:
        """Return (kind, hub_slug, section_slug)."""
        try:
            path = unquote(urlparse((url or "").strip()).path or "")
        except ValueError:
            path = ""
        parts = [p for p in path.strip("/").split("/") if p]
        if len(parts) >= 3 and parts[0] in ("category", "novel"):
            return (parts[0], parts[1], parts[-1])
        if len(parts) == 2 and parts[0] in ("category", "novel"):
            return (parts[0], parts[1], None)
        if len(parts) == 1:
            return ("page", parts[0], None)
        return ("page", parts[-1] if parts else None, None)

    # ------------------------------------------------------------------ #
    # Discovery / catalog
    # ------------------------------------------------------------------ #

    def _discover_hub_pages(self) -> list[str]:
        candidates: list[str] = []
        seen: set[str] = set()

        def add(url: str) -> None:
            if not _is_same_site(url):
                return
            try:
                path = unquote(urlparse(url).path or "").strip("/")
            except ValueError:
                return
            if not path:
                return
            slug = path.split("/")[-1].lower()
            if slug in _SKIP_PAGE_SLUGS:
                return
            if _is_post_url(url):
                return
            head = path.split("/", 1)[0].lower()
            if head in {
                "category",
                "tag",
                "author",
                "feed",
                "wp-json",
                "wp-content",
                "wp-admin",
                "comments",
            }:
                return
            # only top-level pages
            if len([p for p in path.split("/") if p]) > 1:
                return
            norm = f"https://{_SITE}/{slug}/"
            if norm in seen:
                return
            seen.add(norm)
            candidates.append(norm)

        # Home page nav
        try:
            soup = self.scraper.get_soup(f"https://{_SITE}/")
        except Exception as e:  # noqa: BLE001 -- discovery is best-effort; projects page may still yield hubs
            logger.warning("Failed to fetch home page: %s", e)
            soup = None
        if soup is not None:
            for a in soup.select(
                "nav a[href], header a[href], .menu a[href], .site-header a[href]"
            ):
                href = a.get("href")
                add(href if isinstance(href, str) else "")

        # Projects page
        try:
            psoup = self.scraper.get_soup(f"https://{_SITE}/projects/")
        except Exception as e:  # noqa: BLE001 -- discovery is best-effort; home page nav may already have hubs
            logger.warning("Failed to fetch projects page: %s", e)
            psoup = None
        if psoup is not None:
            content = psoup.select_one(".entry-content, article, main") or psoup
            for a in content.select("a[href]"):
                href = a.get("href")
                add(href if isinstance(href, str) else "")

        return candidates

    def _is_resolvable_chapter(self, url: str) -> bool:
        try:
            soup = self.scraper.get_soup(url)
        except Exception as e:  # noqa: BLE001 -- probe is best-effort; unresolved novels are skipped
            logger.warning("Chapter probe failed for %s: %s", url, e)
            return False
        # WordPress 404 pages have a distinctive title/body.
        h1 = soup.select_one("h1")
        h1_text = squash_html_text(h1.get_text(" ", strip=True)).lower() if h1 else ""
        if "page doesn't seem to exist" in h1_text or "page not found" in h1_text:
            return False
        title = soup.select_one("title")
        title_text = squash_html_text(title.get_text(" ", strip=True)).lower() if title else ""
        if title_text.startswith("page not found"):
            return False
        content = soup.select_one(".entry-content, .post-content, article")
        if content is None:
            return False
        text = content.get_text(" ", strip=True)
        return len(text) > 80

    def _build_catalog(self) -> list[dict[str, Any]]:
        hubs = self._discover_hub_pages()
        if not hubs:
            raise LNException("No hub pages discovered on pigcow-translations.com")

        catalog: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        pages_with_content = 0

        for hub_url in hubs:
            try:
                soup = self.scraper.get_soup(hub_url)
            except Exception as e:  # noqa: BLE001 -- skip broken hub pages; other hubs may still build a full catalog
                logger.warning("Failed to fetch hub %s: %s", hub_url, e)
                continue
            sections = self._extract_sections(soup, hub_url)
            if sections:
                pages_with_content += 1
            hub_slug = _page_slug(hub_url)

            for sec in sections:
                sec_title = squash_html_text(sec.get("title") or "")
                sec_norm = sec_title.casefold().strip()
                if sec_norm in _NON_NOVEL_SECTION_EXACT or _NON_NOVEL_SECTION_RE.search(sec_title):
                    logger.info("Skipping non-novel section: %s (%s)", sec_title, hub_url)
                    continue

                chapters = self._clean_chapter_links(sec["links"])
                if len(chapters) < 2:
                    if chapters:
                        logger.info("Skipping 1-chapter entry: %s (%s)", sec_title, hub_url)
                    continue

                # Quick resolvability check: first chapter must not be a 404 page.
                if not self._is_resolvable_chapter(chapters[0]["url"]):
                    logger.warning("Skipping unresolvable novel: %s (%s)", sec["title"], hub_url)
                    continue

                if len(sections) == 1:
                    novel_url = hub_url
                else:
                    novel_url = self._novel_url_for(hub_slug, sec["slug"])

                if novel_url in seen_urls:
                    continue
                seen_urls.add(novel_url)

                catalog.append(
                    {
                        "title": sec["title"],
                        "url": novel_url,
                        "hub_url": hub_url,
                        "hub_slug": hub_slug,
                        "section_slug": sec["slug"],
                        "count": len(chapters),
                        "cover": sec.get("cover") or "",
                    }
                )

        if pages_with_content == 0:
            raise LNException("No novel pages could be parsed from pigcow-translations.com")
        if not catalog:
            raise LNException("No novels found on pigcow-translations.com")
        if len(catalog) < 3:
            raise LNException(
                f"Catalog implausibly small ({len(catalog)} novels) — refusing partial result"
            )

        catalog.sort(key=lambda x: (-int(x.get("count") or 0), str(x.get("title") or "").lower()))
        return catalog

    def _fetch_catalog(self, *, build: bool = False) -> list[dict[str, Any]]:
        if build or self._catalog is None:
            self._catalog = self._build_catalog()
        return self._catalog

    def _catalog_records(self) -> list[dict[str, Any]]:
        if self._catalog is not None:
            return self._catalog
        try:
            records = self._fetch_catalog(build=False)
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"Catalog not available: {e}") from e
        self._catalog = records
        return records

    # ------------------------------------------------------------------ #
    # Search / browse
    # ------------------------------------------------------------------ #

    def search(self, query: str) -> list[SearchResult]:
        """Search the catalog by title (no on-site search API)."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        records = self._catalog_records()
        out: list[SearchResult] = []
        for rec in records:
            title = str(rec.get("title") or "")
            if needle not in title.lower():
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=str(rec.get("url") or ""),
                    info=f"{rec.get('count', 0)} chapters",
                    cover=(str(rec.get("cover") or "") or None),
                )
            )
            if len(out) >= 50:
                break
        return out

    # ------------------------------------------------------------------ #
    # Page parsing
    # ------------------------------------------------------------------ #

    def _extract_sections(self, soup: Any, page_url: str) -> list[dict[str, Any]]:
        """Parse a TOC page into one or more novel sections."""
        content = (
            soup.select_one(".entry-content")
            or soup.select_one("article")
            or soup.select_one("main")
            or soup
        )
        page_title = ""
        h1 = soup.select_one("h1.entry-title, h1.page-title, h1")
        if h1:
            page_title = squash_html_text(h1.get_text(" ", strip=True))

        root = content.tag
        if root is None:
            return []
        heading_tags = []
        for h in root.find_all(["h2", "h3", "h4"]):
            txt = squash_html_text(h.get_text(" ", strip=True))
            if not txt:
                continue
            if re.match(
                r"^(?:table\s+of\s+contents|toc|contents?|chapters?)\s*:?$",
                txt,
                re.IGNORECASE,
            ):
                continue
            heading_tags.append(h)

        if not heading_tags:
            links = self._collect_links(content)
            cover = self._page_cover(soup, content)
            if not links:
                return []
            return [
                {
                    "title": page_title or _page_slug(page_url),
                    "slug": _page_slug(page_url),
                    "cover": cover,
                    "links": links,
                }
            ]

        heading_set = {id(h) for h in heading_tags}
        sections: list[dict[str, Any]] = []
        current_title: str | None = None
        current_links: list[dict[str, str]] = []
        current_cover: str | None = None

        def flush() -> None:
            nonlocal current_title, current_links, current_cover
            if current_title is None:
                current_links = []
                current_cover = None
                return
            if current_links:
                sections.append(
                    {
                        "title": current_title,
                        "slug": slugify(current_title) or _page_slug(page_url),
                        "cover": current_cover,
                        "links": list(current_links),
                    }
                )
            current_title = None
            current_links = []
            current_cover = None

        for el in root.descendants:
            name = getattr(el, "name", None)
            if name in ("h2", "h3", "h4") and id(el) in heading_set:
                flush()
                current_title = squash_html_text(el.get_text(" ", strip=True))
                current_links = []
                current_cover = None
                continue
            if current_title is None:
                continue
            if name == "img" and not current_cover:
                src = self._img_src(el)
                if src:
                    current_cover = self._normalize_cover(src)
            if name == "a":
                # Only collect links that appear inside list items (chapter lists).
                if not el.find_parent("li"):
                    continue
                href = (el.get("href") or "").strip()
                text = squash_html_text(el.get_text(" ", strip=True))
                if not href or not text:
                    continue
                abs_url = self._abs(href)
                if not abs_url or not _is_same_site(abs_url):
                    continue
                current_links.append({"title": text, "url": abs_url})

        flush()

        # Fallback: if headings existed but no sections produced chapters,
        # treat as single novel.
        if not sections:
            links = self._collect_links(content)
            cover = self._page_cover(soup, content)
            if links:
                return [
                    {
                        "title": page_title or _page_slug(page_url),
                        "slug": _page_slug(page_url),
                        "cover": cover,
                        "links": links,
                    }
                ]
        return sections

    def _collect_links(self, root: Any) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        # Prefer links inside list items (TOC structure).
        anchors = root.select("li a[href]")
        if not anchors:
            anchors = root.select("a[href]")
        for a in anchors:
            href = (a.get("href") or "").strip()
            text = squash_html_text(a.get_text(" ", strip=True))
            if not href or not text:
                continue
            abs_url = self._abs(href)
            if not abs_url or not _is_same_site(abs_url):
                continue
            out.append({"title": text, "url": abs_url})
        return out

    def _abs(self, url: str) -> str | None:
        try:
            abs_url = self.absolute_url(url, page_url=f"https://{_SITE}/")
        except (ValueError, TypeError, AttributeError):
            return None
        if not abs_url:
            return None
        # normalize trailing slash for consistency
        try:
            p = urlparse(abs_url)
        except ValueError:
            return None
        if (p.hostname or "").lower() not in {_SITE, "www." + _SITE}:
            return None
        return abs_url

    def _img_src(self, img: Any) -> str:
        for attr in (
            "data-orig-file",
            "data-large-file",
            "data-src",
            "data-lazy-src",
            "src",
        ):
            val = (img.get(attr) or "").strip()
            if val and not val.startswith("data:"):
                return val
        srcset = (img.get("srcset") or "").strip()
        if srcset:
            # take the last (largest) candidate
            parts = [p.strip() for p in srcset.split(",") if p.strip()]
            if parts:
                return parts[-1].split()[0]
        return ""

    def _normalize_cover(self, src: str) -> str | None:
        if not src:
            return None
        url = self._abs(src)
        if not url:
            return None
        low = url.lower()
        # Reject obvious non-covers.
        bad = (
            "gravatar",
            "pixel.wp.com",
            "wp-includes/images",
            "emoji",
            "smiley",
            "icon",
            "logo",
            "placeholder",
            "1x1",
            "data:image",
        )
        if any(b in low for b in bad):
            return None
        # Prefer the original upload, not a tiny resized variant, when it's
        # a wp-content upload. Keep as-is otherwise.
        return url

    def _page_cover(self, soup: Any, content: Any) -> str | None:
        # Try og:image first (good for single-novel pages).
        og = soup.select_one('meta[property="og:image"]')
        if og:
            val = (og.get("content") or "").strip()
            cover = self._normalize_cover(val)
            if cover:
                return cover
        # Fallback: first content image.
        for img in content.select("img"):
            cover = self._normalize_cover(self._img_src(img))
            if cover:
                return cover
        return None

    def _clean_chapter_links(self, links: list[dict[str, str]]) -> list[dict[str, str]]:
        """Filter and dedupe chapter links from a section."""
        # First pass: normalize, drop obvious non-chapters.
        candidates: list[dict[str, Any]] = []
        for item in links:
            title = squash_html_text(item.get("title") or "")
            url = (item.get("url") or "").strip()
            if not title or not url:
                continue
            if not _is_same_site(url):
                continue
            if not _is_post_url(url):
                continue

            slug = _page_slug(url)
            is_pdf = _is_pdf_link(title, url)
            is_meta = _is_meta_link(title, url)
            is_generic_fulltext = _is_generic_fulltext(title)
            is_chapter_fulltext = ("full-text" in slug) and not is_generic_fulltext
            is_part = _is_part_label(title)

            candidates.append(
                {
                    "title": title,
                    "url": url,
                    "slug": slug,
                    "is_pdf": is_pdf,
                    "is_meta": is_meta,
                    "is_generic_fulltext": is_generic_fulltext,
                    "is_chapter_fulltext": is_chapter_fulltext,
                    "is_part": is_part,
                }
            )

        has_real_chapters = any(
            (not c["is_pdf"] and not c["is_meta"] and not c["is_generic_fulltext"])
            for c in candidates
        )

        # Second pass: structural dedup.
        out: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        active_fulltext_group = False

        for c in candidates:
            url = c["url"]
            if url in seen_urls:
                continue

            if c["is_pdf"]:
                seen_urls.add(url)
                continue

            if c["is_meta"]:
                seen_urls.add(url)
                continue

            if c["is_generic_fulltext"]:
                # Whole-novel duplicate. Skip if there are real chapters.
                if has_real_chapters:
                    seen_urls.add(url)
                    continue
                # If it's the only thing, keep it (unlikely).
                seen_urls.add(url)
                out.append({"title": c["title"], "url": url})
                continue

            if c["is_chapter_fulltext"]:
                active_fulltext_group = True
                seen_urls.add(url)
                out.append({"title": c["title"], "url": url})
                continue

            if c["is_part"]:
                if active_fulltext_group:
                    # Sub-part of a chapter full-text we already kept.
                    seen_urls.add(url)
                    continue
                # Part without a preceding chapter full-text: keep it.
                seen_urls.add(url)
                out.append({"title": c["title"], "url": url})
                continue

            # Normal chapter link (not part, not fulltext, not meta).
            active_fulltext_group = False
            seen_urls.add(url)
            out.append({"title": c["title"], "url": url})

        return out

    # ------------------------------------------------------------------ #
    # Novel info
    # ------------------------------------------------------------------ #

    def _resolve_section(
        self, sections: list[dict[str, Any]], wanted_slug: str
    ) -> dict[str, Any] | None:
        wanted = slugify(wanted_slug) or wanted_slug.lower().strip()
        if not wanted:
            return None

        # Exact slug match.
        for sec in sections:
            sec_slug = slugify(sec.get("slug") or "") or slugify(sec.get("title") or "")
            if sec_slug == wanted:
                return sec

        # Match against title slug.
        for sec in sections:
            title_slug = slugify(sec.get("title") or "")
            if title_slug == wanted:
                return sec

        # Suffix/prefix match (tolerate minor differences).
        for sec in sections:
            title_slug = slugify(sec.get("title") or "")
            if title_slug.endswith(wanted) or wanted.endswith(title_slug):
                return sec

        # Token overlap fallback.
        wanted_tokens = set(wanted.replace("-", " ").split())
        best = None
        best_score = 0
        for sec in sections:
            title_slug = slugify(sec.get("title") or "")
            tokens = set(title_slug.replace("-", " ").split())
            if not tokens or not wanted_tokens:
                continue
            score = len(tokens & wanted_tokens)
            if tokens <= wanted_tokens or wanted_tokens <= tokens:
                score += 1
            if score > best_score:
                best_score = score
                best = sec
        if best is not None and best_score >= max(1, len(wanted_tokens) - 1):
            return best
        return None

    def _apply_section(
        self,
        novel: Novel,
        sec: dict[str, Any],
        hub_url: str,
        hub_slug: str,
        section_slug: str,
        soup: Any | None = None,
        *,
        canonical_url: str | None = None,
        is_single: bool = False,
    ) -> None:
        title = squash_html_text(sec.get("title") or "")
        if not title:
            title = hub_slug.replace("-", " ").title()

        novel.title = title
        if canonical_url:
            novel.url = canonical_url
        elif is_single:
            novel.url = hub_url
        else:
            novel.url = self._novel_url_for(hub_slug, section_slug)

        if soup is None:
            try:
                soup = self.scraper.get_soup(hub_url)
            except Exception:  # noqa: BLE001 -- metadata is best-effort; chapter list was already parsed
                soup = None

        cover = sec.get("cover")
        if cover:
            novel.cover_url = cover

        if soup is not None:
            self._apply_meta_from_soup(novel, soup, sec, is_single=is_single)
        elif cover:
            novel.cover_url = cover

        chapters = self._clean_chapter_links(sec.get("links") or [])
        if len(chapters) < 2:
            raise LNException(
                f"Expected at least 2 chapters for {novel.title}, found {len(chapters)}"
            )

        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1, title="Chapters")
        for ch in chapters:
            novel.add_chapter(url=ch["url"], title=ch["title"], volume=1)

        novel.status = NovelStatus.unknown.value

    def _apply_meta_from_soup(
        self, novel: Novel, soup: Any, sec: dict[str, Any], *, is_single: bool
    ) -> None:
        content = soup.select_one(".entry-content") or soup.select_one("article") or soup

        if not novel.cover_url:
            if is_single:
                cover = self._page_cover(soup, content)
                if cover:
                    novel.cover_url = cover
            else:
                cover = self._find_section_cover(soup, content, sec)
                if cover:
                    novel.cover_url = cover

        if is_single:
            synopsis = self._extract_synopsis(content)
            if synopsis:
                novel.synopsis = synopsis

        author = self._extract_author(content)
        if author:
            novel.author = author

    def _find_section_cover(self, soup: Any, content: Any, sec: dict[str, Any]) -> str | None:
        # Try to locate the cover image near the matching heading.
        wanted = _norm(sec.get("title") or "")
        root = content.tag if content else None
        if root is None:
            return None
        headings = root.find_all(["h2", "h3", "h4"])
        target = None
        for h in headings:
            txt = _norm(squash_html_text(h.get_text(" ", strip=True)))
            if not txt:
                continue
            if txt == wanted or wanted in txt or txt in wanted:
                target = h
                break
        if target is None:
            return None
        # Look forward from heading for the first image until next heading.
        for el in target.next_elements:
            name = getattr(el, "name", None)
            if name in ("h2", "h3", "h4") and el is not target:
                break
            if name == "img":
                cover = self._normalize_cover(self._img_src(el))
                if cover:
                    return cover
        # Also look a bit before the heading.
        prev = target.previous_element
        steps = 0
        while prev is not None and steps < 200:
            name = getattr(prev, "name", None)
            if name in ("h2", "h3", "h4") and prev is not target:
                break
            if name == "img":
                cover = self._normalize_cover(self._img_src(prev))
                if cover:
                    return cover
            prev = prev.previous_element
            steps += 1
        return None

    def _extract_synopsis(self, content: Any) -> str:
        paras: list[str] = []
        for el in content.find_all(["p", "div"], recursive=False):
            # Skip div blocks that contain chapter lists.
            if (el.find("ul") or el.find("ol")) and el.name == "div":
                continue
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _SYNOPSIS_LABEL_RE.match(text):
                continue
            if _COPYRIGHT_RE.match(text):
                continue
            # Skip nav-like lines
            if _is_nav_block(text):
                continue
            # Skip if it's just a link to a chapter
            links = el.find_all("a", href=True)
            if links and len(links) >= 1:
                link_text = squash_html_text(" ".join(a.get_text(" ", strip=True) for a in links))
                if len(link_text) >= len(text) * 0.8:
                    continue
            # Skip very short image captions / junk
            if len(text) < 20:
                continue
            paras.append(text)
            if len(" ".join(paras)) > 1200:
                break
        # Keep only first few paragraphs as synopsis
        if not paras:
            return ""
        # Take up to 3 paragraphs
        result = "\n\n".join(paras[:4])
        return result[:2000].strip()

    def _extract_author(self, content: Any) -> str:
        text = content.get_text(" ", strip=True)
        # "written by Honobu Yonezawa (米澤穂信)" / "written by Sō Sagara that appeared..."
        m = re.search(
            r"\bwritten\s+by\s+([A-Z][^\d,()]{1,70}?)(?=\s+that\s+appeared|\s+and\s+is\b|\s*,|\s*\(|\.)",
            text,
        )
        if m:
            name = squash_html_text(m.group(1))
            name = re.sub(r"\s+", " ", name).strip(" ,.")
            # sanity: 2-60 chars, looks like a name (no digits, not too many words)
            if 2 <= len(name) <= 60 and not re.search(r"\d", name) and len(name.split()) <= 6:
                return name
        return ""

    def _read_hub_section(self, novel: Novel, hub_slug: str, section_slug: str) -> None:
        hub_url = self._hub_url(hub_slug)
        soup = self.scraper.get_soup(hub_url)
        sections = self._extract_sections(soup, hub_url)
        if not sections:
            raise LNException(f"No chapters found on {hub_url}")

        sec = self._resolve_section(sections, section_slug)
        if sec is None:
            # Fallback: maybe the hub page is a single-novel page and the
            # section slug is actually the page slug.
            if len(sections) == 1:
                sec = sections[0]
            else:
                available = ", ".join(slugify(s.get("title") or "") for s in sections[:10])
                raise LNException(
                    f"No section '{section_slug}' on {hub_url} (available: {available})"
                )

        is_single = len(sections) == 1
        # For a hub section, keep the section's own slug for canonical URL.
        resolved_slug = slugify(sec.get("title") or "") or section_slug
        self._apply_section(
            novel,
            sec,
            hub_url,
            hub_slug,
            resolved_slug,
            soup,
            is_single=is_single,
        )

    def read_novel(self, novel: Novel) -> None:
        kind, hub_slug, section_slug = self._parse_novel_url(novel.url)

        # Support fragment as section selector (e.g. /petit-bourgeois/#volume-1-...)
        if not section_slug:
            try:
                frag = unquote(urlparse(novel.url).fragment or "").strip()
            except ValueError:
                frag = ""
            if frag:
                section_slug = frag
                if kind == "page" and hub_slug:
                    kind = "novel"

        if kind in ("category", "novel") and hub_slug and section_slug:
            self._read_hub_section(novel, hub_slug, section_slug)
            return

        # Hub-only /novel/<hub>/, /category/<hub>/, or /<page>/ (no section):
        # resolve like a hub page.
        if kind in ("category", "novel", "page") and hub_slug:
            page_url = self._hub_url(hub_slug)
            soup = self.scraper.get_soup(page_url)
            sections = self._extract_sections(soup, page_url)
            if not sections:
                raise LNException(f"No chapters found on {novel.url}")

            if len(sections) == 1:
                sec = sections[0]
                self._apply_section(
                    novel,
                    sec,
                    page_url,
                    hub_slug,
                    sec.get("slug") or hub_slug,
                    soup,
                    canonical_url=page_url,
                    is_single=True,
                )
                return

            # Multi-section hub with no specific section: try to match the
            # hub slug against a section (unlikely) then fail clearly.
            matched = self._resolve_section(sections, hub_slug)
            if matched is not None:
                resolved_slug = slugify(matched.get("title") or "") or hub_slug
                self._apply_section(novel, matched, page_url, hub_slug, resolved_slug, soup)
                return

            available = ", ".join(slugify(s.get("title") or "") for s in sections[:10])
            raise LNException(
                f"Multiple novels on {page_url}; specify a section. Available: {available}"
            )

        raise LNException(f"Unsupported novel URL: {novel.url}")

    # ------------------------------------------------------------------ #
    # Chapter body
    # ------------------------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        content = (
            soup.select_one(".entry-content")
            or soup.select_one(".post-content")
            or soup.select_one("article")
        )
        if content is None:
            raise LNException(f"No chapter body at {chapter.url}")

        self._clean_content(content)
        chapter.body = self.cleaner.extract_contents(content)

    def _clean_content(self, content: Any) -> None:
        # Remove obvious non-content elements.
        for sel in (
            "script",
            "style",
            "noscript",
            "iframe",
            "form",
            "ins",
            ".sharedaddy",
            ".share-buttons",
            ".wp-block-buttons",
            ".wp-block-post-navigation-link",
            ".post-navigation",
            ".nav-links",
            ".comments-area",
            "#comments",
            ".jp-relatedposts",
            ".wpcnt",
            ".adsbygoogle",
            '[class*="patreon"]',
            '[class*="donate"]',
        ):
            for el in content.select(sel):
                el.decompose()

        # Remove nav paragraphs (top/bottom chapter navigation).
        for el in list(content.find_all(["p", "div", "nav"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _is_nav_block(text):
                # Only remove if it's short/nav-like (avoid story paragraphs).
                links = el.find_all("a", href=True)
                if links or len(text) < 200:
                    el.decompose()
                    continue
            # "PDF/EPUB" standalone link
            if re.fullmatch(r"(?i:pdf\s*/?\s*epub|pdf|epub)\s*", text):
                el.decompose()
                continue

        # Remove "Table of Contents" heading and its following list (full-text pages).
        for h in list(content.find_all(["h2", "h3", "h4", "h5", "h6"])):
            text = squash_html_text(h.get_text(" ", strip=True))
            if re.match(
                r"^(?:table\s+of\s+contents|toc|contents?)\s*:?\s*$",
                text,
                re.IGNORECASE,
            ):
                # remove the heading and the next list if it's a TOC list
                nxt = h.tag.find_next_sibling() if h.tag is not None else None
                h.decompose()
                if nxt is not None and nxt.name in ("ul", "ol"):
                    # Only remove if it looks like a part list / TOC
                    items = [
                        squash_html_text(li.get_text(" ", strip=True)) for li in nxt.find_all("li")
                    ]
                    if items and all(
                        len(it) < 120
                        and (
                            _is_part_label(it)
                            or re.match(
                                r"^(?:chapter|prologue|epilogue|part)\b",
                                it,
                                re.IGNORECASE,
                            )
                            or len(items) <= 20
                        )
                        for it in items
                    ):
                        nxt.decompose()
                continue

        # Remove promo/supporter blocks.
        # Walk from bottom up to catch trailing supporter sections.
        children = list(content.find_all(["p", "div", "h2", "h3", "h4", "h5", "h6"]))
        # Remove trailing promo run.
        to_remove = []
        seen_promo = False
        for el in reversed(children):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                # keep empty elements for now; cleaner will handle
                if seen_promo:
                    to_remove.append(el)
                continue
            if _is_promo_text(text) or _TIER_RE.match(text):
                to_remove.append(el)
                seen_promo = True
                continue
            # A short "thanks" line near promo
            if seen_promo and len(text) < 120 and re.search(r"\bthank", text, re.IGNORECASE):
                to_remove.append(el)
                continue
            if seen_promo:
                break
        for el in to_remove:
            try:
                el.decompose()
            except AttributeError:
                continue

        # Also remove any remaining promo paragraphs anywhere (not just trailing).
        for el in list(content.find_all(["p", "div"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _TIER_RE.match(text):
                el.decompose()
                continue
            # "Patreon Supporters" heading-like paragraph
            if re.fullmatch(r"(?i:patreon\s+supporters?|supporters?)\s*:?\s*", text):
                el.decompose()
                continue

        # Remove empty span containers left behind.
        for el in list(content.find_all(["span"])):
            if el.find(["img", "figure", "iframe", "hr", "br", "video"]):
                continue
            if not squash_html_text(el.get_text(" ", strip=True)):
                el.decompose()
