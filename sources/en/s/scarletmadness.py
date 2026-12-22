"""Scarletmadness (scarletmadness.org) — human fan translations of light/web
novels, served as a static WordPress archive.

The home page lists each novel as a category section with links to chapter
articles (/articles/<slug>.html). There is no server-side search or API, so
the catalog is built by parsing the home page and cached on disk. Chapter
bodies are static HTML article pages (no login, no paywall).
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urljoin, urlparse

from bs4 import Comment
from bs4.element import NavigableString
from slugify import slugify

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MIN_CHAPTERS = 2  # exclude 0-resolvable novels and 1-chapter lone teasers

# Non-novel bucket categories on the home page (not novels).
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:news|translation|announcements?|monthly\s+shorts?)$",
    re.IGNORECASE,
)

# Meta/non-story posts that should not be listed as chapters.
_META_TITLE_RE = re.compile(
    r"\b(?:"
    r"announcement|status\s+post|project\s+status|stumbling\s+forward"
    r"|coming\s+up|volume\s+characters?|character\s+sheet|character\s+list"
    r")\b",
    re.IGNORECASE,
)
# Strong chapter marker (numbered chapter/episode/part).
_NUMBERED_CHAPTER_RE = re.compile(r"(?i)\b(?:chapter|ch\.?|episode|ep\.?|part)\s*\d")

# Leading promo marker sometimes prefixed to a chapter title.
_LEADING_PROMO_RE = re.compile(r"^\s*new\s+novel\s*!\s*", re.IGNORECASE)

# Chapter/part markers used for ordering and title detection.
_CHAPTER_NUM_RE = re.compile(r"(?i)\b(?:chapter|ch\.?|episode|ep\.?|part)\s*(\d+(?:[.\-]\d+)?)")
_VOLUME_NUM_RE = re.compile(r"(?i)\bvol(?:ume)?\.?\s*(\d+)")
_IDLE_NUM_RE = re.compile(r"(?i)\bidle\s*talk\s*(\d+(?:[.\-]\d+)?)")
_SIDE_NUM_RE = re.compile(
    r"(?i)\b(?:side\s*stor(?:y|ies)|sidestory|extra|special|bonus|companion|death|ss)"
    r"\s*(?:chapter\s*)?(\d+(?:[.\-]\d+)?)"
)

# Side-content subtype markers (used to distinguish chapters that share a
# number but differ by prefix, e.g. Extra Chapter 2 vs Death Chapter 2).
_SUBTYPE_RE = re.compile(
    r"(?i)\b("
    r"side\s*stor(?:y|ies)|sidestory"
    r"|extra\s*stor(?:y|ies)?|extra"
    r"|special|bonus|omake|gaiden"
    r"|companion|death|ss"
    r")\b"
)


def _parse_number(raw: str) -> float | None:
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        pass
    m = re.match(r"^(\d+)-(\d+)$", raw.strip())
    if m:
        return int(m.group(1)) + int(m.group(2)) / 100.0
    return None


def _subtype_token(title: str) -> str:
    """Normalize a side-content subtype marker for identity tokens."""
    m = _SUBTYPE_RE.search(title or "")
    if not m:
        return ""
    raw = re.sub(r"\s+", "", m.group(1).lower())
    if raw == "ss" or raw.startswith("sidestor"):
        return "sidestory"
    if raw in {"extrastory", "extrastories"}:
        return "extra"
    return raw


# Promo content in chapter bodies.
_PROMO_RE = re.compile(
    r"patreon\.com|mypatreon|\bpatreon\b|ko-?fi\.com|buymeacoffee\.com"
    r"|paypal\.me|gofundme\.com"
    r"|discord\.gg|discord\.com/invite|discord\s+channel"
    r"|join\s+(?:our|the|my)\s+discord"
    r"|become\s+(?:a\s+)?patron\b|support\s+me\s+on\s+ko-?fi\b"
    r"|check\s+out\s+my\s+other\b[^.!\n]{0,120}\b(?:project|novel|work|series|translation)s?\b"
    r"|read\s+(?:more\s+than\s+)?\d+\s+(?:advanced?\s+)?(?:translated\s+)?chapters?\b"
    r"|read\s+ahead\b"
    r"|early\s+access\s+to\s+(?:new\s+)?chapters?\b"
    r"|pledge\s+(?:in\s+)?on\s+patreon\b"
    r"|if\s+you(?:'re| are)\s+reading\s+this\s+(?:on|at|somewhere)"
    r"|read\s+(?:this|it)\s+(?:at|on)\s+\S+\.(?:com|net|org|site|me|io)"
    r"|supporting\s+me\s+helps\b"
    r"|like\s+the\s+quality\s+of\s+the\s+translations\b"
    r"|want\s+to\s+see\s+the\s+translator\s+release\s+more\b",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|toc|"
    r"table\s+of\s+contents?|home|index|back\s+to\s+portal)\s*$",
    re.IGNORECASE,
)


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


_SEPARATOR_RE = re.compile(r"^[\s~*\-_=.\u2014\u2013|]+$")


def _norm_url(url: str) -> str:
    url = (url or "").split("?")[0].split("#")[0].strip()
    if (
        url
        and not url.endswith("/")
        and not re.search(r"\.[a-z0-9]+$", url.rsplit("/", 1)[-1], re.IGNORECASE)
    ):
        url += "/"
    return url


def _path_slug(url: str) -> str:
    path = urlparse((url or "").strip()).path.rstrip("/")
    raw = path.rsplit("/", 1)[-1]
    return unquote(raw)


def _series_slug(name: str) -> str:
    return slugify(squash_html_text(name)) or "series"


def _is_chapter_like(title: str) -> bool:
    t = (title or "").lower()
    return bool(
        re.search(
            r"\b(?:chapter|ch\.?\s*\d|episode|ep\.?\s*\d|prologue|epilogue"
            r"|finale?|interlude|extra|side\s*story|sidestory|idle\s*talk"
            r"|volume|vol\.?\s*\d|part\s*\d|introduction)\b",
            t,
        )
    )


def _is_meta_post(title: str) -> bool:
    return bool(_META_TITLE_RE.search(title or ""))


class ScarletMadnessCrawler(SoupTemplate):
    can_search = True
    base_url = [
        "https://www.scarletmadness.org/",
        "https://scarletmadness.org/",
    ]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        self._home_soup: Any = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._resolved_category: dict[str, Any] | None = None
        self._series_name = ""
        self._resolved_alt_titles: list[str] = []

    # ------------------------------------------------------------------
    # Home / catalog parsing
    # ------------------------------------------------------------------

    def _home_url(self) -> str:
        return "https://www.scarletmadness.org/"

    def _get_home_soup(self) -> Any:
        if self._home_soup is None:
            self._home_soup = self.scraper.get_soup(self._home_url())
        return self._home_soup

    def _parse_categories(self, soup: Any) -> list[dict[str, Any]]:
        categories: list[dict[str, Any]] = []
        for section in soup.select("section.category"):
            h2 = section.find("h2")
            if not h2:
                continue
            raw_name = squash_html_text(h2.get_text(" ", strip=True))
            # Strip trailing "(N articles)".
            name = re.sub(r"\s*\(\d+\s+articles?\)\s*$", "", raw_name, flags=re.IGNORECASE).strip()
            if not name:
                continue
            links: list[dict[str, str]] = []
            seen: set[str] = set()
            for a in section.select("ul li a[href]"):
                href = (a.get("href") or "").strip()
                if not href:
                    continue
                url = self.absolute_url(urljoin(self._home_url(), href))
                if not url:
                    continue
                norm = _norm_url(url)
                if norm in seen:
                    continue
                seen.add(norm)
                title = squash_html_text(a.get_text(" ", strip=True))
                if not title:
                    continue
                links.append({"url": url, "title": title})
            categories.append({"name": name, "links": links})
        return categories

    def _is_catch_all(self, cat: dict[str, Any], others: list[dict[str, Any]]) -> bool:
        links = {str(x["url"]) for x in cat.get("links") or []}
        if len(links) < 20:
            return False
        union: set[str] = set()
        overlap_count = 0
        for other in others:
            if other is cat:
                continue
            other_links = {str(x["url"]) for x in other.get("links") or []}
            if links & other_links:
                overlap_count += 1
                union |= other_links
        if overlap_count < 3:
            return False
        covered = len(links & union)
        return covered >= max(1, int(len(links) * 0.8))

    def _is_novel_category(self, cat: dict[str, Any]) -> bool:
        name = str(cat.get("name") or "")
        if _NON_NOVEL_CAT_RE.match(name.strip()):
            return False
        links = cat.get("links") or []
        if len(links) < _MIN_CHAPTERS:
            return False
        chapter_like = sum(
            1
            for link in links
            if _is_chapter_like(str(link.get("title") or ""))
            and not _is_meta_post(str(link.get("title") or ""))
        )
        return chapter_like >= _MIN_CHAPTERS

    def _merge_categories(self, categories: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge duplicate categories that share >50% URL overlap."""
        merged: list[dict[str, Any]] = []
        used: set[int] = set()
        for i, cat in enumerate(categories):
            if i in used:
                continue
            group = [cat]
            links_i = {str(x["url"]) for x in cat.get("links") or []}
            for j in range(i + 1, len(categories)):
                if j in used:
                    continue
                other = categories[j]
                links_j = {str(x["url"]) for x in other.get("links") or []}
                if not links_i or not links_j:
                    continue
                overlap = len(links_i & links_j)
                threshold = min(len(links_i), len(links_j)) * 0.5
                if overlap >= threshold and overlap > 0:
                    group.append(other)
                    used.add(j)
                    links_i = links_i | links_j
            used.add(i)
            merged.append(self._merge_group(group))
        return merged

    def _merge_group(self, group: list[dict[str, Any]]) -> dict[str, Any]:
        # Primary = most links; tiebreaker: longer name.
        primary = max(
            group,
            key=lambda c: (len(c.get("links") or []), len(str(c.get("name") or ""))),
        )
        names: list[str] = []
        seen_names: set[str] = set()
        for cat in group:
            n = squash_html_text(str(cat.get("name") or ""))
            k = n.lower()
            if n and k not in seen_names:
                seen_names.add(k)
                names.append(n)
        primary_name = squash_html_text(str(primary.get("name") or ""))
        alt_titles = [n for n in names if n.lower() != primary_name.lower()]

        # Union links, keep first-seen order by walking primary first then others.
        ordered: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        ordered_cats = [primary] + [c for c in group if c is not primary]
        for cat in ordered_cats:
            for link in cat.get("links") or []:
                url = str(link.get("url") or "")
                norm = _norm_url(url)
                if not norm or norm in seen_urls:
                    continue
                seen_urls.add(norm)
                ordered.append(
                    {
                        "url": url,
                        "title": squash_html_text(str(link.get("title") or "")),
                    }
                )

        return {
            "name": primary_name,
            "alt_titles": alt_titles,
            "links": ordered,
        }

    def _recover_orphan_links(
        self,
        candidates: list[dict[str, Any]],
        catchalls: list[dict[str, Any]],
    ) -> None:
        """Recover story-like catch-all links that clearly belong to one series."""
        if not catchalls or not candidates:
            return
        accepted_urls = {
            _norm_url(self.absolute_url(str(link.get("url") or "")))
            for cat in candidates
            for link in (cat.get("links") or [])
        }
        for catchall in catchalls:
            for link in catchall.get("links") or []:
                url = _norm_url(self.absolute_url(str(link.get("url") or "")))
                if not url or url in accepted_urls:
                    continue
                if not self._is_story_link(link):
                    continue
                matches = [cat for cat in candidates if self._orphan_belongs_to_category(cat, link)]
                if len(matches) != 1:
                    continue
                matches[0].setdefault("links", []).append(
                    {
                        "url": str(link.get("url") or ""),
                        "title": squash_html_text(str(link.get("title") or "")),
                    }
                )
                accepted_urls.add(url)

    def _build_catalog(self) -> list[dict[str, Any]]:
        soup = self._get_home_soup()
        raw = self._parse_categories(soup)
        if not raw:
            raise LNException("No categories found on scarletmadness.org home page")

        # Drop catch-all buckets first (e.g. "translation").
        catchalls = [c for c in raw if self._is_catch_all(c, raw)]
        non_catchall = [c for c in raw if c not in catchalls]
        # Keep only novel-like categories.
        candidates = [c for c in non_catchall if self._is_novel_category(c)]
        if not candidates:
            raise LNException("No novel categories found on scarletmadness.org")

        self._recover_orphan_links(candidates, catchalls)

        merged = self._merge_categories(candidates)

        catalog: list[dict[str, Any]] = []
        used_slugs: set[str] = set()
        for cat in merged:
            links = cat.get("links") or []
            chapter_links = [link for link in links if self._is_story_link(link)]
            if len(chapter_links) < _MIN_CHAPTERS:
                continue
            slug = _series_slug(str(cat.get("name") or ""))
            base = slug
            n = 2
            while slug in used_slugs:
                slug = f"{base}-{n}"
                n += 1
            used_slugs.add(slug)
            catalog.append(
                {
                    "title": str(cat.get("name") or ""),
                    "alt_titles": list(cat.get("alt_titles") or []),
                    "url": self._series_url(slug),
                    "slug": slug,
                    "chapter_count": len(chapter_links),
                }
            )

        if not catalog:
            raise LNException("No usable novel series found on scarletmadness.org")
        if len(raw) >= 5 and len(catalog) < 3:
            raise LNException(
                f"Catalog implausibly small ({len(catalog)} series from {len(raw)} categories)"
            )
        catalog.sort(key=lambda x: (-int(x.get("chapter_count") or 0), str(x["title"]).lower()))
        return catalog

    def _series_url(self, slug: str) -> str:
        return f"{self._home_url().rstrip('/')}/series/{slug}/"

    def _is_story_link(self, link: dict[str, str]) -> bool:
        title = str(link.get("title") or "")
        if not title:
            return False
        if _is_meta_post(title):
            # Keep posts that are clearly numbered chapters even if they also
            # mention an announcement (e.g. "Chapter 26 and announcement").
            return bool(_NUMBERED_CHAPTER_RE.search(title))
        return True

    def _title_series_prefix(self, title: str) -> str:
        """Extract a series-name prefix from a chapter title."""
        text = squash_html_text(title)
        text = _LEADING_PROMO_RE.sub("", text).strip()
        m = re.search(
            r"(?i)\b(?:"
            r"vol(?:ume)?\.?\s*\d"
            r"|chapter|ch\.?\s*\d|episode|ep\.?\s*\d|part\s*\d"
            r"|prologue|epilogue|finale?\b|interlude|idle\s*talk"
            r"|side\s*stor(?:y|ies)|sidestory|extra\s*stor(?:y|ies)?|extra"
            r"|special|bonus|omake|gaiden|companion|death|ss"
            r"|introduction|sequel\b"
            r")",
            text,
        )
        if not m:
            return ""
        prefix = text[: m.start()].strip()
        return re.sub(r"[\s\u2013\u2014\-:|]+$", "", prefix).strip()

    def _dominant_slug_prefixes(self, cat: dict[str, Any]) -> list[str]:
        """Dominant URL-slug prefixes shared by most story links in a category."""
        slugs: list[str] = []
        for link in cat.get("links") or []:
            if not self._is_story_link(link):
                continue
            slug = re.sub(r"\.html?$", "", _path_slug(str(link.get("url") or "")).lower())
            slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
            if slug:
                slugs.append(slug)
        if len(slugs) < _MIN_CHAPTERS:
            return []
        from collections import Counter

        min_count = max(2, (len(slugs) + 1) // 2)
        prefixes: list[str] = []
        for n in (3, 2, 1):
            counts = Counter("-".join(s.split("-")[:n]) for s in slugs if len(s.split("-")) >= n)
            for prefix, count in counts.most_common():
                if count < min_count or len(prefix) < 3:
                    continue
                token = prefix + "-"
                if token not in prefixes:
                    prefixes.append(token)
        return prefixes

    def _dominant_title_prefixes(self, cat: dict[str, Any]) -> list[str]:
        """Dominant chapter-title series prefixes in a category."""
        from collections import Counter

        prefixes: list[str] = []
        for link in cat.get("links") or []:
            if not self._is_story_link(link):
                continue
            prefix = self._title_series_prefix(str(link.get("title") or ""))
            if prefix:
                prefixes.append(prefix.lower())
        if not prefixes:
            return []
        min_count = max(2, (len(prefixes) + 1) // 2)
        out: list[str] = []
        for prefix, count in Counter(prefixes).most_common():
            if count < min_count or len(prefix) < 2:
                continue
            if prefix not in out:
                out.append(prefix)
        return out

    def _orphan_belongs_to_category(self, cat: dict[str, Any], link: dict[str, str]) -> bool:
        """Whether an orphan chapter link clearly belongs to a category."""
        url = str(link.get("url") or "")
        slug = re.sub(r"\.html?$", "", _path_slug(url).lower())
        slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
        for prefix in self._dominant_slug_prefixes(cat):
            if slug.startswith(prefix):
                return True

        title_prefix = self._title_series_prefix(str(link.get("title") or "")).lower()
        if title_prefix:
            for prefix in self._dominant_title_prefixes(cat):
                if title_prefix == prefix or title_prefix.startswith(prefix + " "):
                    return True
        return False

    def _fetch_catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_records(self) -> list[dict[str, Any]]:
        try:
            return self._fetch_catalog()
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"Catalog not available: {e}") from e

    # ------------------------------------------------------------------
    # Search / browse
    # ------------------------------------------------------------------

    def search(self, query: str) -> Iterable[SearchResult]:
        """Search the cached series catalog by title (no on-site search API)."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        terms = [t for t in needle.split() if t]
        records = self._catalog_records()
        out: list[SearchResult] = []
        for rec in records:
            title = str(rec.get("title") or "")
            alts = rec.get("alt_titles") or []
            hay = " ".join([title, *[str(a) for a in alts]]).lower()
            if not all(t in hay for t in terms):
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=str(rec.get("url") or ""),
                    info=f"{rec.get('chapter_count', 0)} chapters",
                )
            )
        return out

    def _load_merged_categories(self) -> list[dict[str, Any]]:
        soup = self._get_home_soup()
        raw = self._parse_categories(soup)
        if not raw:
            raise LNException("No categories found on scarletmadness.org home page")
        catchalls = [c for c in raw if self._is_catch_all(c, raw)]
        non_catchall = [c for c in raw if c not in catchalls]
        candidates = [c for c in non_catchall if self._is_novel_category(c)]
        if not candidates:
            raise LNException("No novel categories found on scarletmadness.org")
        self._recover_orphan_links(candidates, catchalls)
        return self._merge_categories(candidates)

    def _match_category_by_slug(
        self, categories: list[dict[str, Any]], slug: str
    ) -> dict[str, Any] | None:
        want = slugify(slug)
        if not want:
            return None
        for cat in categories:
            name = str(cat.get("name") or "")
            if slugify(name) == want:
                return cat
            for alt in cat.get("alt_titles") or []:
                if slugify(str(alt)) == want:
                    return cat
        # Also allow matching by a slug that was disambiguated in catalog
        # (name-2 etc.) by trying the raw slug as-is against generated slugs.
        # Since catalog generation is deterministic, recompute.
        used: set[str] = set()
        for cat in categories:
            s = _series_slug(str(cat.get("name") or ""))
            base = s
            n = 2
            while s in used:
                s = f"{base}-{n}"
                n += 1
            used.add(s)
            if s == want:
                return cat
        return None

    def _match_category_by_chapter_url(
        self, categories: list[dict[str, Any]], chapter_url: str
    ) -> dict[str, Any] | None:
        target = _norm_url(self.absolute_url(chapter_url))
        if not target:
            return None
        # Match by normalized full URL.
        for cat in categories:
            for link in cat.get("links") or []:
                if _norm_url(self.absolute_url(str(link.get("url") or ""))) == target:
                    return cat
        # Fallback: match by filename slug only.
        want_slug = _path_slug(target)
        if not want_slug:
            return None
        matches: list[dict[str, Any]] = []
        for cat in categories:
            for link in cat.get("links") or []:
                if _path_slug(str(link.get("url") or "")) == want_slug:
                    matches.append(cat)
                    break
        if len(matches) == 1:
            return matches[0]
        return None

    def _resolve_category(self, url: str) -> dict[str, Any]:
        categories = self._load_merged_categories()
        url = (url or "").strip()
        parsed = urlparse(url)
        path = (parsed.path or "").rstrip("/")

        # Synthetic series URL: /series/<slug>/
        m = re.match(r"^/series/([^/]+)/?$", path)
        if m:
            slug = m.group(1)
            cat = self._match_category_by_slug(categories, slug)
            if cat:
                return cat
            raise LNException(f"No series matched slug {slug!r} on scarletmadness.org")

        # Chapter/article URL: /articles/<slug>.html
        if re.search(r"/articles/[^/]+\.html?$", path, re.IGNORECASE):
            cat = self._match_category_by_chapter_url(categories, url)
            if cat:
                return cat
            raise LNException(f"No series found for chapter URL: {url}")

        # Home page or unknown path.
        if path in ("", "/"):
            raise LNException("Novel URL is the site home page; pass a series or chapter URL")

        # Last resort: treat last path segment as slug.
        slug = _path_slug(url)
        if slug:
            cat = self._match_category_by_slug(categories, slug)
            if cat:
                return cat

        raise LNException(f"No series found for URL: {url}")

    # ------------------------------------------------------------------
    # Novel info
    # ------------------------------------------------------------------

    def get_novel_soup(self, novel: Novel) -> Any:
        self._resolved_category = self._resolve_category(novel.url)
        return self._get_home_soup()

    def _alt_titles_for(self, cat: dict[str, Any], name: str) -> list[str]:
        alts = [
            squash_html_text(str(a))
            for a in (cat.get("alt_titles") or [])
            if squash_html_text(str(a)) and squash_html_text(str(a)).lower() != name.lower()
        ]
        if not alts:
            return []
        seen: set[str] = set()
        out: list[str] = []
        for a in alts:
            k = a.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(a)
        return out

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        cat = self._resolved_category
        if cat is None:
            raise LNException(f"No series found for URL: {novel.url}")
        name = squash_html_text(str(cat.get("name") or ""))
        if not name:
            raise LNException(f"No series name for {novel.url}")
        novel.title = name
        novel.url = self._series_url(_series_slug(name))
        self._series_name = name

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        cat = self._resolved_category
        if cat is None:
            return
        name = self._series_name or squash_html_text(str(cat.get("name") or ""))
        alts = self._alt_titles_for(cat, name)
        self._resolved_alt_titles = alts
        if alts:
            novel.alternative_titles = alts

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        cat = self._resolved_category
        if cat is None:
            raise LNException(f"No series found for URL: {novel.url}")
        name = self._series_name or squash_html_text(str(cat.get("name") or ""))
        alts = self._resolved_alt_titles or self._alt_titles_for(cat, name)

        links = [link for link in (cat.get("links") or []) if self._is_story_link(link)]
        if len(links) < _MIN_CHAPTERS:
            raise LNException(f"Not enough chapters for {novel.url}")

        chapters = self._build_chapters(links, series_name=name, alt_titles=alts)
        if len(chapters) < _MIN_CHAPTERS:
            raise LNException(f"No resolvable chapters for {novel.url}")

        self._assign_volumes(novel, chapters, series_name=name)
        for chapter in chapters:
            novel.chapters.append(chapter)

    def _assign_volumes(self, novel: Novel, chapters: list[Chapter], *, series_name: str) -> None:
        """Group chapters into volumes when explicit volume numbers exist."""
        vol_nums: list[int] = []
        for ch in chapters:
            m = _VOLUME_NUM_RE.search(ch.title or "")
            vol_nums.append(int(m.group(1)) if m else 0)

        distinct = {v for v in vol_nums if v > 0}
        if len(distinct) < 2:
            novel.volumes = [Volume(id=1, title=series_name)]
            for ch in chapters:
                ch.volume = 1
            return

        # Map detected volume number -> Volume id in order of first appearance.
        vol_id_map: dict[int, int] = {}
        volumes: list[Volume] = []
        for vnum in vol_nums:
            key = vnum if vnum > 0 else -1
            if key not in vol_id_map:
                vid = len(volumes) + 1
                vol_id_map[key] = vid
                if vnum > 0:
                    title = f"Volume {vnum}"
                else:
                    title = series_name
                volumes.append(Volume(id=vid, title=title))

        novel.volumes = volumes
        for ch, vnum in zip(chapters, vol_nums):
            key = vnum if vnum > 0 else -1
            ch.volume = vol_id_map[key]

    def _build_chapters(
        self,
        links: list[dict[str, str]],
        *,
        series_name: str,
        alt_titles: list[str] | None = None,
    ) -> list[Chapter]:
        seen_urls: set[str] = set()
        items: list[dict[str, Any]] = []
        for link in links:
            url = self.absolute_url(str(link.get("url") or ""))
            norm = _norm_url(url)
            if not url or not norm or norm in seen_urls:
                continue
            seen_urls.add(norm)
            raw_title = squash_html_text(str(link.get("title") or ""))
            title = self._clean_chapter_title(raw_title, series_name, alt_titles)
            items.append({"url": url, "title": title, "raw_title": raw_title})

        # Deduplicate by normalized chapter identity (slug + chapter number token).
        items = self._dedupe_chapter_items(items)

        # Sort by inferred reading order, then keep stable fallback.
        indexed = list(enumerate(items))
        indexed.sort(key=lambda pair: (self._sort_key(pair[1]), pair[0]))
        sorted_items = [item for _, item in indexed]

        chapters: list[Chapter] = []
        for item in sorted_items:
            chapters.append(
                Chapter(
                    id=len(chapters) + 1,
                    url=str(item["url"]),
                    title=str(item.get("title") or ""),
                    volume=1,
                )
            )
        return chapters

    def _clean_chapter_title(
        self,
        title: str,
        series_name: str,
        alt_titles: list[str] | None = None,
    ) -> str:
        text = squash_html_text(title)
        text = _LEADING_PROMO_RE.sub("", text).strip()

        # Strip a trailing parenthesized alt name when the main part still
        # contains a chapter marker (e.g. "STOS Chapter 66 (Isekai ...)").
        m = re.match(r"^(?P<main>.+?)\s*\((?P<paren>[^)]{3,})\)\s*$", text)
        if m and not _CHAPTER_NUM_RE.search(m.group("paren")):
            main = m.group("main").strip()
            if main and _CHAPTER_NUM_RE.search(main):
                text = main

        if series_name:
            for prefix in [series_name, *(alt_titles or [])]:
                p = squash_html_text(prefix)
                if not p:
                    continue
                if text.lower().startswith(p.lower()):
                    rest = text[len(p) :].strip()
                    rest = re.sub(r"^[\s\u2013\u2014\-:|]+", "", rest).strip()
                    if rest:
                        text = rest
                        break

        text = re.sub(r"\s+", " ", text).strip()
        return text.strip(" -\u2013\u2014:|")

    def _chapter_identity(self, item: dict[str, Any]) -> tuple[str, str]:
        """Return (slug_identity, chapter_number_token) for dedupe."""
        url = str(item.get("url") or "")
        slug = _path_slug(url).lower()
        # Remove .html suffix for identity.
        slug = re.sub(r"\.html?$", "", slug)
        # Normalize common slug noise.
        slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")

        title = str(item.get("raw_title") or item.get("title") or "")
        # Volume-aware chapter token.
        vol = _VOLUME_NUM_RE.search(title)
        ch = _CHAPTER_NUM_RE.search(title)
        idle = _IDLE_NUM_RE.search(title)
        side = _SIDE_NUM_RE.search(title)
        part_m = re.search(r"(?i)\b(?:pt\.?|part)\s*(\d+)\b", title)
        kind = self._title_kind(title)

        parts: list[str] = []
        if re.search(r"(?i)\bsequel\b", title):
            parts.append("sequel")
        if vol:
            parts.append(f"v{vol.group(1)}")

        subtype = _subtype_token(title)
        has_number = bool(ch or (side and side.group(1)) or idle)
        strong_kind = kind in {"prologue", "epilogue", "final", "introduction"}
        if subtype and (has_number or strong_kind):
            parts.append(subtype)

        if ch:
            parts.append(f"c{ch.group(1)}")
        elif side and side.group(1):
            parts.append(f"c{side.group(1)}")
        if idle:
            parts.append(f"idle{idle.group(1)}")
        if strong_kind:
            parts.append(kind)
        if part_m and (ch or side):
            parts.append(f"p{part_m.group(1)}")
        token = ":".join(parts)
        return slug, token

    def _dedupe_chapter_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Dedupe by URL and by chapter identity token.

        When two different URLs share the same chapter number token, keep the
        first (canonical in listing order).
        """
        out: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        seen_tokens: set[str] = set()
        for item in items:
            url = _norm_url(str(item.get("url") or ""))
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)

            _slug, token = self._chapter_identity(item)
            # Only dedupe by token when token is meaningful (has a chapter number
            # or explicit kind). Ambiguous/empty tokens are not deduped.
            if token and token in seen_tokens:
                logger.warning("Skipped duplicate chapter token %r: %s", token, url)
                continue
            if token:
                seen_tokens.add(token)
            out.append(item)
        return out

    def _title_kind(self, title: str) -> str:
        t = (title or "").lower()
        if re.search(r"\bintroduction\b", t):
            return "introduction"
        if re.search(r"\bprologue\b", t):
            return "prologue"
        if re.search(r"\bepilogue\b", t):
            return "epilogue"
        if re.search(r"\bfinal(?:\s+chapter)?\b", t):
            return "final"
        if re.search(r"\bidle\s*talk\b", t):
            return "idle_talk"
        if re.search(r"\b(?:side\s*stor(?:y|ies)|extra|special|bonus)\b", t):
            return "side_story"
        if re.search(r"\binterlude\b", t):
            return "interlude"
        if _CHAPTER_NUM_RE.search(title or ""):
            return "chapter"
        return "other"

    def _sort_key(self, item: dict[str, Any]) -> tuple[Any, ...]:
        """Generic reading-order key for mixed static-archive chapter titles."""
        title = str(item.get("raw_title") or item.get("title") or "")
        t = title.lower()

        # Segment: sequel arcs after main story.
        segment = 1 if re.search(r"\bsequel\b", t) else 0

        vol_m = _VOLUME_NUM_RE.search(title)
        vol = int(vol_m.group(1)) if vol_m else 0

        kind = self._title_kind(title)
        ch_m = _CHAPTER_NUM_RE.search(title)
        ch_num = _parse_number(ch_m.group(1)) if ch_m else None
        if ch_num is None:
            # Fallback: decimal number like "27.5" not preceded by "Vol(ume)".
            for m2 in re.finditer(r"(?<![.\d])(\d+\.\d+)(?![.\d])", title):
                start = m2.start()
                before = title[max(0, start - 10) : start].lower()
                if re.search(r"vol(?:ume)?\.?\s*$", before):
                    continue
                ch_num = float(m2.group(1))
                break
        idle_m = _IDLE_NUM_RE.search(title)
        idle_num = _parse_number(idle_m.group(1)) if idle_m else None
        side_m = _SIDE_NUM_RE.search(title)
        side_num = _parse_number(side_m.group(1)) if side_m else None
        part_m = re.search(r"(?i)\b(?:pt\.?|part)\s*(\d+)\b", title)
        part_num = float(part_m.group(1)) if part_m else 0.0

        # Primary slot within a volume/segment.
        # Interleave idle talks/side stories after their matching chapter number
        # (e.g. Chapter 2 then Idle Talk 2).
        if kind == "introduction":
            slot = -2.0
            sub = 0.0
        elif kind == "prologue":
            slot = -1.0
            sub = 0.0
        elif kind == "chapter":
            slot = ch_num if ch_num is not None else 10_000.0
            sub = 0.0
        elif kind == "idle_talk":
            slot = (
                idle_num if idle_num is not None else (ch_num if ch_num is not None else 10_000.0)
            )
            sub = 1.0
        elif kind == "side_story":
            # Side stories: if they carry a chapter number, place near it; else after.
            if ch_num is not None:
                slot = ch_num
                sub = 2.0
            elif side_num is not None:
                slot = side_num
                sub = 2.0
            else:
                slot = 10_000.0
                sub = 2.0
        elif kind == "interlude":
            slot = ch_num if ch_num is not None else 10_000.0
            sub = 1.5
        elif kind == "epilogue":
            slot = 99_998.0
            sub = 0.0
        elif kind == "final":
            slot = 99_999.0
            sub = 0.0
        else:
            slot = ch_num if ch_num is not None else 10_000.0
            sub = 0.0

        # Unnumbered titles with no volume: keep them stable by using a big slot
        # but preserve their original relative order via the caller's index.
        return (segment, vol, slot, sub, part_num, title.lower())

    # ------------------------------------------------------------------
    # Chapter download
    # ------------------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        article = soup.select_one("div.article")
        if not article:
            # Fallback for unexpected layout.
            article = soup.select_one("article, .entry-content, .post-content")
        if not article:
            raise LNException(f"No chapter content found: {chapter.url}")

        # Remove title and any in-article nav.
        for tag in article.select("h1, .nav-links, nav"):
            tag.decompose()

        self._clean_body(article)

        # If the body is empty, fail loudly.
        text = " ".join(article.get_text(" ", strip=True).split())
        if len(text) < 20:
            raise LNException(f"Empty chapter body after cleaning: {chapter.url}")

        return article.inner_html.strip()

    def _clean_body(self, root: Any) -> None:
        # Remove junk tags.
        for tag in root.select(
            "script, style, noscript, iframe, form, svg, button, input, textarea, select"
        ):
            tag.decompose()

        # Remove HTML comments.
        for comment in list(root.tag.find_all(string=lambda t: isinstance(t, Comment))):
            comment.extract()

        # Remove promo/nav links and widgets.
        for a in list(root.find_all("a", href=True)):
            href = str(a.get("href") or "")
            text = " ".join(a.get_text(" ", strip=True).split())
            if self._is_promo_link(href) or self._is_promo_text(text):
                self._drop_link_element(a)
                continue
            if _NAV_TEXT_RE.match(text):
                host = urlparse(href).netloc.lower()
                if not host or host.endswith("scarletmadness.org"):
                    self._drop_link_element(a)

        # Remove promo-only text nodes (bare or inside short inline containers).
        for node in list(root.tag.find_all(string=True)):
            if not isinstance(node, NavigableString):
                continue
            parent = node.parent
            if parent is None:
                continue
            parent_name = getattr(parent, "name", "")
            if parent_name in {"script", "style"}:
                continue
            text = " ".join(str(node).split())
            if not text or len(text) > 800:
                continue
            if not self._is_promo_text(text):
                continue
            # Only drop when the node is effectively the whole block's content.
            parent_text = " ".join(parent.get_text(" ", strip=True).split())
            if parent_text and len(parent_text) <= 800 and self._is_promo_text(parent_text):
                parent.decompose()
            else:
                node.extract()

        # Remove images that are promo assets.
        for img in list(root.find_all("img")):
            src = str(img.get("src") or img.get("data-src") or "").lower()
            alt = str(img.get("alt") or "").lower()
            if any(
                k in src or k in alt
                for k in (
                    "patreon",
                    "ko-fi",
                    "kofi",
                    "buymeacoffee",
                    "paypal",
                    "discord",
                    "donat",
                    "subscribe",
                )
            ):
                img.decompose()

        # Remove promo/empty blocks.
        for el in list(root.find_all(["p", "div", "span", "section", "aside", "header", "footer"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                # Keep meaningful media containers.
                if el.find(["img", "video", "audio", "picture", "figure"]):
                    continue
                # Drop empty non-semantic blocks.
                if el.name in {
                    "p",
                    "div",
                    "span",
                    "section",
                    "aside",
                    "header",
                    "footer",
                }:
                    el.decompose()
                continue
            if _NAV_TEXT_RE.match(text):
                el.decompose()
                continue
            if self._is_promo_text(text) and len(text) <= 800:
                el.decompose()
                continue

        # Remove trailing decorative separators/empty paragraphs.
        self._trim_trailing_junk(root)

        # Remove leading decorative separators / empty blocks.
        for el in list(root.tag.contents):
            if isinstance(el, NavigableString):
                if not str(el).strip():
                    el.extract()
                    continue
                break
            name = getattr(el, "name", None)
            if name == "hr":
                el.decompose()
                continue
            if name in {"p", "div", "span"}:
                text = " ".join(el.get_text(" ", strip=True).split())
                if not text and not el.find(["img", "video", "audio", "picture"]):
                    el.decompose()
                    continue
                if text and _SEPARATOR_RE.match(text):
                    el.decompose()
                    continue
            break

    def _strip_tags_text(self, html: str) -> str:
        return re.sub(r"<[^>]+>", " ", html or "")

    def _is_promo_link(self, href: str) -> bool:
        h = (href or "").lower()
        return bool(
            re.search(
                r"patreon\.com|ko-fi\.com|buymeacoffee\.com|paypal\.me|gofundme\.com"
                r"|discord\.gg|discord\.com/invite",
                h,
            )
        )

    def _is_promo_text(self, text: str) -> bool:
        if not text:
            return False
        return bool(_PROMO_RE.search(text))

    def _drop_link_element(self, a: Any) -> None:
        parent = a.parent
        a.decompose()
        if not parent:
            return
        if parent.name in {
            "p",
            "div",
            "span",
            "li",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        }:
            text = " ".join(parent.get_text(" ", strip=True).split())
            if not text and not parent.find(["img", "video", "audio", "picture", "iframe"]):
                parent.decompose()

    def _trim_trailing_junk(self, root: Any) -> None:
        changed = True
        while changed:
            changed = False
            children = [
                c
                for c in root.tag.contents
                if not (isinstance(c, NavigableString) and not str(c).strip())
            ]
            if not children:
                break
            last = children[-1]
            if isinstance(last, NavigableString):
                if not str(last).strip():
                    last.extract()
                    changed = True
                break
            name = getattr(last, "name", None)
            if name == "hr":
                last.decompose()
                changed = True
                continue
            if name in {"p", "div", "span", "section"}:
                text = " ".join(last.get_text(" ", strip=True).split())
                if not text and not last.find(["img", "video", "audio", "picture", "iframe"]):
                    last.decompose()
                    changed = True
                    continue
                if text and _SEPARATOR_RE.match(text):
                    last.decompose()
                    changed = True
                    continue
                if text and self._is_promo_text(text) and len(text) <= 800:
                    last.decompose()
                    changed = True
                    continue
            break
