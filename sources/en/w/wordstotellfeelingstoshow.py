from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, unquote_plus, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_SITE = "www.wordstotellfeelingstoshow.com"
_HOME = f"https://{_SITE}/"
_CATALOG_KEY = "wordstotellfeelingstoshow_catalog"
_HOSTS = {
    "www.wordstotellfeelingstoshow.com",
    "wordstotellfeelingstoshow.com",
    "wordstotellfeelingstoshow.blogspot.com",
}

_CHAPTER_RE = re.compile(r"\b(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_STORY_EXTRA_RE = re.compile(
    r"\b(?:epilogue|afterword|prologue|interlude|extra|side\s+stor(?:y|ies)"
    r"|finale|bonus)\b",
    re.IGNORECASE,
)
_DISCLAIMER_RE = re.compile(r"\bdisclaimer\b", re.IGNORECASE)
_META_TITLE_RE = re.compile(r"^(?:announcement|notice|site\s+update|schedule)\b", re.IGNORECASE)
_NON_NOVEL_LABELS = {"ramble", "ofeatured"}

# Landing-page metadata markers.
_DESC_START_RE = re.compile(
    r"^(?:[\[【]?\s*)?(?:description|synopsis|summary|sypnosis)\s*(?:[\]】]?\s*)?:?\s*$",
    re.IGNORECASE,
)
_DESC_INLINE_RE = re.compile(
    r"^(?:[\[【]?\s*)?(?:description|synopsis|summary|sypnosis)\s*(?:[\]】]?\s*)?:\s*(.+)$",
    re.IGNORECASE,
)
_TOC_STOP_RE = re.compile(r"^(?:table\s+of\s+contents|toc|chapters?\s+so\s+far\b)", re.IGNORECASE)
_PROMO_STOP_RE = re.compile(
    r"^(?:hi\s+there!?|if\s+you\s+enjoy\s+it|please\s+(?:support|bookmark|consider)"
    r"|support\s+the\s+author|read\s+on\s+|buy\s+me\s+a\s+coffee)\b",
    re.IGNORECASE,
)
_META_STOP_RE = re.compile(
    r"^(?:\[?\s*)?(?:tags?|content\s+tags?|search\s+keywords?|main\s+(?:cp|pov|couple|characters?)"
    r"|supporting\s+characters?|one[- ]sentence\s+summary|one[- ]line\s+synopsis"
    r"|theme|reading\s+notes?|content\s+warnings?|warnings?|translator'?s?\s+notes?"
    r"|t/n|tn|disclaimer|author'?s?\s+notes?|notes?)\s*:",
    re.IGNORECASE,
)
_MINI_THEATER_RE = re.compile(
    r"^(?:[\[【]?\s*)?(?:mini\s+theater|small\s+theater|reading\s+notes?)\s*(?:[\]】]?\s*)?$",
    re.IGNORECASE,
)
_ALT_TITLE_RE = re.compile(r"^(?:alt(?:ernative)?\s+titles?)\s*:\s*(.+)$", re.IGNORECASE)
_STATUS_RE = re.compile(
    r"^(?:status|novel\s+status|translation\s+status)\s*:\s*(.+)$", re.IGNORECASE
)
_AUTHOR_RE = re.compile(r"^(?:author)\s*:\s*(.+)$", re.IGNORECASE)
_TRANSLATOR_RE = re.compile(r"^(?:translator)\s*:\s*(.+)$", re.IGNORECASE)
_TAGS_LINE_RE = re.compile(r"^(?:tags?)\s*:\s*(.+)$", re.IGNORECASE)

_BAD_COVER_RE = re.compile(
    r"(?:nocover|no[-_]?cover|default[-_]?cover|placeholder|gravatar"
    r"|ko[-_]?fi|kofi|paypal|donat|patreon|buymeacoffee|discord"
    r"|firework|pixel|spacer|transparent|logo\b|icon\b|favicon"
    r"|wp-content/uploads/.*/\d+x\d+\.(?:png|jpe?g|gif)$)",
    re.IGNORECASE,
)

_PROMO_BODY_RE = re.compile(
    r"patreon\.com|ko-fi\.com|buymeacoffee\.com|discord\.gg|discord\.com/invite"
    r"|join\s+(?:our|my|the)\s+discord"
    r"|become\s+(?:a\s+)?patron\b|support\s+me\s+on\s+patreon"
    r"|read\s+(?:this\s+)?(?:at|on)\s+\S+\.(?:com|net|org|site|me|io)\b"
    r"|check\s+out\s+my\s+other\b[^.!\n]{0,120}\b(?:project|novel|work|series|translation)s?\b"
    r"|read\s+more\s+than\s+\d+\s+(?:translated\s+)?chapters?\b",
    re.IGNORECASE,
)
_NAV_BODY_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|toc|"
    r"table\s+of\s+contents?|index|home|back\s+to\s+(?:toc|index))\s*$",
    re.IGNORECASE,
)

_MAX_FEED_PAGES = 20
_FEED_PAGE_SIZE = 150
_MIN_CATALOG = 3


def _clean(text: str) -> str:
    return " ".join(unescape(text or "").split()).strip()


def _norm_url(url: str) -> str:
    url = (url or "").split("?")[0].split("#")[0].strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://") :]
    if url and not url.endswith("/"):
        # keep .html as-is; blogger post URLs end with .html
        pass
    return url


def _same_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _HOSTS


def _post_path(url: str) -> str:
    return urlparse(url).path.rstrip("/").lower()


def _is_disclaimer(title: str) -> bool:
    return bool(_DISCLAIMER_RE.search(title or ""))


def _is_chapter_title(title: str) -> bool:
    t = title or ""
    if _is_disclaimer(t):
        return False
    return bool(_CHAPTER_RE.search(t) or _STORY_EXTRA_RE.search(t))


def _is_landing_title(title: str) -> bool:
    t = title or ""
    if _is_disclaimer(t) or _is_chapter_title(t):
        return False
    if _META_TITLE_RE.search(t.strip()):
        return False
    return bool(_clean(t))


def _chapter_number(title: str) -> float | None:
    m = _CHAPTER_RE.search(title or "")
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _chapter_sort_key(title: str, published: str) -> tuple[int, float, str, str]:
    t = title or ""
    num = _chapter_number(t)
    lower = t.lower()
    if num is not None:
        return (1, num, published or "", lower)
    if re.search(r"\bprologue\b", lower):
        return (0, 0.0, published or "", lower)
    # Unnumbered story extras come after numbered chapters.
    if re.search(r"\bepilogue\b", lower):
        return (2, 0.0, published or "", lower)
    if re.search(r"\bafterword\b", lower):
        return (2, 1.0, published or "", lower)
    if re.search(r"\bextra\b|\bside\s+stor", lower):
        return (2, -1.0, published or "", lower)
    if re.search(r"\bfinale\b", lower):
        return (1, 10**9, published or "", lower)
    return (1, 10**8, published or "", lower)


def _text_lines(root: Tag) -> list[str]:
    lines: list[str] = []
    for raw in root.get_text("\n").split("\n"):
        line = " ".join(unescape(raw).replace("\xa0", " ").split()).strip()
        if line:
            lines.append(line)
    return lines


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


class WordsToTellFeelingsToShowCrawler(SoupTemplate):
    base_url = [
        "https://www.wordstotellfeelingstoshow.com/",
        "https://wordstotellfeelingstoshow.blogspot.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    def initialize(self) -> None:
        self._bodies: dict[str, str] = {}
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._resolved_entries: list[dict[str, Any]] | None = None
        self._resolved_label: str | None = None

    # -- feed ---------------------------------------------------------- #

    def _feed_entries(
        self,
        label: str | None = None,
        *,
        with_content: bool = True,
    ) -> list[dict[str, Any]]:
        host = _SITE
        if label:
            base = (
                f"https://{host}/feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&orderby=published&max-results={_FEED_PAGE_SIZE}"
            )
        else:
            base = (
                f"https://{host}/feeds/posts/default"
                f"?alt=json&orderby=published&max-results={_FEED_PAGE_SIZE}"
            )

        entries: list[dict[str, Any]] = []
        start = 1
        for _ in range(_MAX_FEED_PAGES):
            url = f"{base}&start-index={start}"
            data = self.scraper.get_json(url)
            feed = data.get("feed") or {}
            batch = feed.get("entry") or []
            if not batch:
                break
            entries.extend(batch)
            total = int((feed.get("openSearch$totalResults") or {}).get("$t", 0) or 0)
            start += len(batch)
            if start > total:
                break
        else:
            logger.warning(
                "Stopped after %d feed pages for %s: later posts not read",
                _MAX_FEED_PAGES,
                label or "site",
            )
        return entries

    @staticmethod
    def _entry_title(entry: dict[str, Any]) -> str:
        return _clean((entry.get("title") or {}).get("$t") or "")

    @staticmethod
    def _entry_url(entry: dict[str, Any]) -> str | None:
        for link in entry.get("link") or []:
            if link.get("rel") == "alternate" and link.get("href"):
                href = str(link["href"]).strip()
                if href:
                    return href
        return None

    @staticmethod
    def _entry_content(entry: dict[str, Any]) -> str:
        return str((entry.get("content") or {}).get("$t") or "")

    @staticmethod
    def _entry_published(entry: dict[str, Any]) -> str:
        return str((entry.get("published") or {}).get("$t") or "")

    @staticmethod
    def _entry_categories(entry: dict[str, Any]) -> list[str]:
        out: list[str] = []
        for cat in entry.get("category") or []:
            term = _clean(str(cat.get("term") or ""))
            if term:
                out.append(term)
        return out

    # -- classification ------------------------------------------------ #

    @staticmethod
    def _is_novel_label(label: str) -> bool:
        norm = label.strip().lower()
        return bool(norm) and norm not in _NON_NOVEL_LABELS

    def _select_novel_label(self, labels: list[str]) -> str | None:
        candidates = [x for x in labels if self._is_novel_label(x)]
        if not candidates:
            return None

        # Prefer short code-like labels (e.g. DCPxEP, ACWTE).
        def score(name: str) -> tuple[int, int, str]:
            norm = name.strip()
            is_code = 1 if re.fullmatch(r"[A-Za-z0-9]{2,15}", norm) else 0
            return (-is_code, len(norm), norm.lower())

        candidates.sort(key=score)
        return candidates[0]

    def _pick_landing_entry(self, entries: list[dict[str, Any]]) -> dict[str, Any] | None:
        landing: list[dict[str, Any]] = []
        for entry in entries:
            title = self._entry_title(entry)
            if _is_landing_title(title):
                landing.append(entry)
        if not landing:
            return None
        # Prefer the one whose title looks most like a full novel name (longest).
        landing.sort(key=lambda e: len(self._entry_title(e)), reverse=True)
        return landing[0]

    def _chapter_entries(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for entry in entries:
            title = self._entry_title(entry)
            if _is_chapter_title(title):
                out.append(entry)
        out.sort(key=lambda e: _chapter_sort_key(self._entry_title(e), self._entry_published(e)))
        return out

    # -- catalog ------------------------------------------------------- #

    def _site_labels(self) -> list[str]:
        data = self.scraper.get_json(f"https://{_SITE}/feeds/posts/default?alt=json&max-results=0")
        feed = data.get("feed") or {}
        labels: list[str] = []
        for cat in feed.get("category") or []:
            term = _clean(str(cat.get("term") or ""))
            if term and self._is_novel_label(term):
                labels.append(term)
        return labels

    def _build_catalog(self) -> list[dict[str, Any]]:
        labels = self._site_labels()
        if not labels:
            raise LNException("No Blogger labels found while building catalog")

        catalog: list[dict[str, Any]] = []
        attempted = 0
        for label in labels:
            attempted += 1
            entries = self._feed_entries(label)
            if not entries:
                # A label listed by the site but returning no entries is suspicious;
                # skip only when it clearly cannot be a novel (no posts at all).
                logger.info("No feed entries for label %s, skipping", label)
                continue
            chapters = self._chapter_entries(entries)
            if len(chapters) < 2:
                continue
            landing = self._pick_landing_entry(entries)
            if landing is None:
                logger.info("No landing page for label %s, skipping", label)
                continue
            title = self._entry_title(landing)
            url = self._entry_url(landing)
            if not title or not url:
                continue
            catalog.append(
                {
                    "label": label,
                    "title": title,
                    "url": url,
                    "chapter_count": len(chapters),
                }
            )

        if not catalog:
            raise LNException("No novel series found while building catalog")
        if attempted >= 5 and len(catalog) < _MIN_CATALOG:
            raise LNException(
                f"Catalog implausibly small ({len(catalog)} novels from {attempted} labels)"
            )
        catalog.sort(key=lambda x: (-int(x.get("chapter_count") or 0), str(x["title"]).lower()))
        return catalog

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

    def search(self, query: str) -> list[SearchResult]:
        """Search the label catalog by title (no on-site search API)."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        records = self._catalog_records()
        out: list[SearchResult] = []
        for rec in records:
            title = str(rec.get("title") or "")
            if needle not in title.lower():
                continue
            out.append(SearchResult(title=title, url=str(rec.get("url") or "")))
        return out[:50]

    # -- novel --------------------------------------------------------- #

    def _label_from_url(self, url: str) -> str | None:
        m = re.search(r"/search/label/([^/?#]+)", url or "")
        if m:
            return unquote_plus(m.group(1))
        return None

    def _labels_from_soup(self, soup: BeautifulSoup) -> list[str]:
        labels: list[str] = []
        seen: set[str] = set()
        for a in soup.select("a[rel='tag'], .post-labels a, span.post-labels a"):
            href = str(a.get("href") or "")
            m = re.search(r"/search/label/([^/?#]+)", href)
            if not m:
                continue
            name = unquote_plus(m.group(1)).strip()
            norm = name.lower()
            if not name or norm in seen:
                continue
            seen.add(norm)
            labels.append(name)
        return labels

    def _resolve_label(self, url: str) -> str:
        label = self._label_from_url(url)
        if label:
            return label

        soup = self._soup(url)
        labels = self._labels_from_soup(soup)
        if not labels:
            raise LNException(f"No Blogger label found for novel URL: {url}")

        # Validate candidates: pick a label that actually has chapter posts.
        candidates = [x for x in labels if self._is_novel_label(x)]
        candidates = candidates or labels
        # Stable preference order (code-like short labels first).
        ordered = sorted(
            candidates,
            key=lambda n: (
                0 if re.fullmatch(r"[A-Za-z0-9]{2,15}", n.strip()) else 1,
                len(n.strip()),
                n.lower(),
            ),
        )
        for cand in ordered:
            entries = self._feed_entries(cand)
            chapters = self._chapter_entries(entries)
            if len(chapters) >= 1:
                # Cache the entries for read_novel to reuse.
                self._resolved_entries = entries
                self._resolved_label = cand
                return cand

        raise LNException(f"No chapter-bearing Blogger label found for: {url}")

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        self._bodies = {}
        self._resolved_entries = None
        self._resolved_label = None

        label = self._resolve_label(self.novel_url)
        entries = getattr(self, "_resolved_entries", None)
        resolved_label = getattr(self, "_resolved_label", None)
        if not entries or resolved_label != label:
            entries = self._feed_entries(label)

        chapters = self._chapter_entries(entries)
        if not chapters:
            raise LNException(f"No chapter posts found for label {label}")

        landing = self._pick_landing_entry(entries)
        landing_url = self._entry_url(landing) if landing else None
        landing_title = self._entry_title(landing) if landing else None

        # Prefer the landing page for metadata.
        meta_soup: BeautifulSoup | None = None
        if landing_url:
            try:
                meta_soup = self._soup(landing_url)
            except Exception as e:
                logger.warning("Failed to fetch landing page %s: %s", landing_url, e)

        if meta_soup is None:
            # Fallback: try the novel URL itself (it may be the landing page).
            try:
                meta_soup = self._soup(self.novel_url)
            except Exception as e:
                logger.warning("Failed to fetch novel page %s: %s", self.novel_url, e)

        if landing_title:
            novel.title = landing_title
        elif meta_soup is not None:
            novel.title = self._meta_title(meta_soup) or label
        else:
            novel.title = label
        novel.language = self.language

        if meta_soup is not None:
            self._parse_metadata(meta_soup, novel)

        # Build volumes/chapters.
        volume_map = self._volume_map_from_page(meta_soup) if meta_soup else {}
        volume_names = (
            self._volume_names_from_map(meta_soup, volume_map) if (meta_soup and volume_map) else []
        )

        vol_by_name: dict[str, Volume] = {}
        ordered_vols: list[Volume] = []

        def get_or_create_volume(name: str) -> Volume:
            key = name.strip() or "Chapters"
            existing = vol_by_name.get(key.lower())
            if existing is not None:
                return existing
            vol = Volume(id=len(ordered_vols) + 1, title=key)
            vol_by_name[key.lower()] = vol
            ordered_vols.append(vol)
            return vol

        # Pre-create named volumes in TOC order (when available).
        for name in volume_names:
            get_or_create_volume(name)

        seen_urls: set[str] = set()
        last_vol_name = "Chapters"
        for entry in chapters:
            url = self._entry_url(entry)
            title = self._entry_title(entry)
            if not url or not title:
                continue
            norm = _post_path(url)
            if not norm or norm in seen_urls:
                continue
            seen_urls.add(norm)

            content = self._entry_content(entry)
            if content:
                self._bodies[url] = content
                self._bodies[norm] = content

            vol_name = volume_map.get(norm)
            if not vol_name:
                vol_name = last_vol_name if volume_map else "Chapters"
            vol = get_or_create_volume(vol_name)
            last_vol_name = vol.title

            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title,
                    url=url,
                    volume=vol.id,
                )
            )

        # Drop empty pre-created volumes (can happen if TOC map is partial).
        non_empty_ids = {int(c.volume or 0) for c in novel.chapters}
        ordered_vols = [v for v in ordered_vols if int(v.id or 0) in non_empty_ids]

        # Reassign volume ids sequentially.
        remap: dict[int, int] = {}
        for i, v in enumerate(ordered_vols, 1):
            old_id = int(v.id or i)
            remap[old_id] = i
            v.id = i
        for chap in novel.chapters:
            chap.volume = remap.get(int(chap.volume or 1), 1)

        if not ordered_vols:
            ordered_vols = [Volume(id=1, title="Chapters")]
            for chap in novel.chapters:
                chap.volume = 1

        novel.volumes = ordered_vols

        if not novel.chapters:
            raise LNException(f"No readable chapters found for label {label}")

    # -- metadata ------------------------------------------------------ #

    @staticmethod
    def _meta_title(soup: BeautifulSoup) -> str | None:
        for sel in (
            "h1.entry-title",
            "h1.post-title",
            "h3.post-title",
            ".post-title",
            "h1",
            "h2",
        ):
            el = soup.select_one(sel)
            if el:
                text = _clean(el.get_text(" ", strip=True))
                if text:
                    return text
        return None

    def _parse_metadata(self, soup: BeautifulSoup, novel: Novel) -> None:
        body = soup.select_one(".post-body, .entry-content, .post-body.entry-content")
        if body is None:
            body = soup

        # Cover
        cover = self._pick_cover(body)
        if cover:
            novel.cover_url = cover

        # Title fallback
        if not novel.title:
            title = self._meta_title(soup)
            if title:
                novel.title = title

        lines = _text_lines(body)
        self._parse_meta_lines(lines, novel)

    def _pick_cover(self, body: Tag) -> str | None:
        for img in body.select("img"):
            src = (
                img.get("src")
                or img.get("data-src")
                or img.get("data-lazy-src")
                or img.get("data-original")
                or ""
            )
            src = str(src).strip()
            if not src or src.startswith("data:"):
                continue
            abs_src = image_url(self, cast(Any, img))
            if not abs_src:
                continue
            if _BAD_COVER_RE.search(abs_src):
                continue
            alt = str(img.get("alt") or "").lower()
            if any(k in alt for k in ("ko-fi", "kofi", "paypal", "donate", "patreon")):
                continue
            # Skip tiny icons
            try:
                w = int(str(img.get("width") or "0"))
                h = int(str(img.get("height") or "0"))
            except ValueError:
                w = h = 0
            if w and h and (w < 60 or h < 60):
                continue
            return abs_src
        return None

    def _parse_meta_lines(self, lines: list[str], novel: Novel) -> None:
        alt_titles: list[str] = []
        tags: list[str] = []
        synopsis_lines: list[str] = []
        in_desc = False
        saw_desc = False
        pending_tags = False
        pending_alt = False
        has_desc_marker = any(
            _DESC_START_RE.match((line or "").strip())
            or _DESC_INLINE_RE.match((line or "").strip())
            for line in lines
        )

        def add_alt(value: str) -> None:
            v = _clean(value)
            if not v:
                return
            # Split on explicit separators only (not bare commas).
            parts = re.split(r"\s*/\s*|\s*\|\s*|\s*;\s*|\s*\n\s*", v)
            for part in parts:
                p = part.strip(" -–—:|")
                if p and p.lower() not in {x.lower() for x in alt_titles}:
                    alt_titles.append(p)

        def add_tags(value: str) -> None:
            for part in re.split(r"[·•,|/]", value):
                t = part.strip()
                if t and len(t) <= 60 and t.lower() not in {x.lower() for x in tags}:
                    tags.append(t)

        for raw in lines:
            line = raw.strip()
            if not line:
                continue
            lower = line.lower()

            # Handle pending multi-line fields.
            if pending_tags:
                if (
                    not _META_STOP_RE.match(line)
                    and not _TOC_STOP_RE.match(line)
                    and not _PROMO_STOP_RE.match(line)
                ):
                    add_tags(line)
                pending_tags = False
                # don't continue; let the line also be processed for stop markers below if needed
                if _TOC_STOP_RE.match(line):
                    break
                if _META_STOP_RE.match(line):
                    # fall through to meta handling
                    pass
                else:
                    continue

            if pending_alt:
                if (
                    not _META_STOP_RE.match(line)
                    and not _TOC_STOP_RE.match(line)
                    and not _PROMO_STOP_RE.match(line)
                ):
                    add_alt(line)
                pending_alt = False
                if _TOC_STOP_RE.match(line):
                    break
                if _META_STOP_RE.match(line):
                    pass
                else:
                    continue

            # Skip title echo / code / boilerplate
            if novel.title and lower == novel.title.lower():
                continue
            if re.fullmatch(r"\([A-Za-z0-9]{2,15}\)", line):
                continue
            if lower in {
                "novelupdates",
                "pic will be retiring once the translation is completed",
            }:
                continue
            if re.fullmatch(r"[\W_]+", line):
                # separator like "*" or "---"
                if in_desc and synopsis_lines:
                    synopsis_lines.append("")
                continue

            m_alt = re.match(r"^(?:alt(?:ernative)?\s+titles?)\s*:\s*(.*)$", line, re.IGNORECASE)
            if m_alt:
                val = _clean(m_alt.group(1))
                if val:
                    add_alt(val)
                else:
                    pending_alt = True
                in_desc = False
                continue

            m_status = _STATUS_RE.match(line)
            if m_status and not in_desc:
                status = self._parse_status(m_status.group(1))
                if status is not None:
                    novel.status = status.value
                continue

            m_author = _AUTHOR_RE.match(line)
            if m_author and not in_desc:
                author = _clean(m_author.group(1))
                if author and author.lower() not in {
                    "n/a",
                    "na",
                    "unknown",
                    "-",
                    "none",
                }:
                    novel.author = author
                continue

            m_trans = _TRANSLATOR_RE.match(line)
            if m_trans and not in_desc:
                tr = _clean(m_trans.group(1))
                if tr and tr.lower() not in {"n/a", "na", "unknown", "-", "none"}:
                    novel.translators = [tr]
                continue

            m_tags = re.match(
                r"^(?:content\s+tags?|tags?|search\s+keywords?)\s*:\s*(.*)$",
                line,
                re.IGNORECASE,
            )
            if m_tags:
                val = _clean(m_tags.group(1))
                if val:
                    add_tags(val)
                else:
                    pending_tags = True
                in_desc = False
                continue

            # Stop markers
            if _TOC_STOP_RE.match(line):
                break
            if _PROMO_STOP_RE.match(line):
                in_desc = False
                saw_desc = True
                continue
            if _MINI_THEATER_RE.match(line):
                in_desc = False
                saw_desc = True
                continue
            if _META_STOP_RE.match(line):
                in_desc = False
                continue

            # Description start
            m_desc_inline = _DESC_INLINE_RE.match(line)
            if m_desc_inline:
                saw_desc = True
                in_desc = True
                rest = _clean(m_desc_inline.group(1))
                if rest:
                    synopsis_lines.append(rest)
                continue
            if _DESC_START_RE.match(line):
                saw_desc = True
                in_desc = True
                continue

            # Chinese title / alt-title-like line before description
            if not saw_desc and not in_desc:
                # CJK-heavy line is likely original title.
                cjk = sum(1 for ch in line if "\u4e00" <= ch <= "\u9fff")
                if cjk >= 2:
                    # Strip trailing "| NOVELUPDATES" etc.
                    cleaned_title = re.sub(
                        r"\s*\|\s*NOVELUPDATES\s*$", "", line, flags=re.IGNORECASE
                    ).strip()
                    cleaned_title = re.sub(
                        r"\s*NOVELUPDATES\s*$", "", cleaned_title, flags=re.IGNORECASE
                    ).strip()
                    if cleaned_title:
                        add_alt(cleaned_title)
                    continue
                # Only use fallback when no explicit DESCRIPTION marker exists on the page.
                if (not has_desc_marker) and len(line) >= 60:
                    in_desc = True
                    saw_desc = True
                    synopsis_lines.append(line)
                continue

            if in_desc:
                # Don't leak TOC junk
                if lower.startswith("chapters so far"):
                    break
                synopsis_lines.append(line)

        # Clean synopsis
        synopsis = self._clean_synopsis_lines(synopsis_lines)
        if synopsis:
            novel.synopsis = synopsis

        if alt_titles:
            # Dedupe and remove the main title if repeated
            main = (novel.title or "").strip().lower()
            cleaned: list[str] = []
            seen: set[str] = set()
            for a in alt_titles:
                k = a.lower()
                if not k or k == main or k in seen:
                    continue
                seen.add(k)
                cleaned.append(a)
            if cleaned:
                novel.alternative_titles = cleaned

        if tags:
            deduped: list[str] = []
            seen_t: set[str] = set()
            for t in tags:
                k = t.lower()
                if k and k not in seen_t:
                    seen_t.add(k)
                    deduped.append(t)
            if deduped:
                novel.tags = deduped

    @staticmethod
    def _clean_synopsis_lines(lines: list[str]) -> str:
        # Trim trailing empties
        while lines and not lines[-1].strip():
            lines.pop()
        # Remove leading empties
        while lines and not lines[0].strip():
            lines.pop(0)

        out: list[str] = []
        for line in lines:
            s = line.strip()
            if not s:
                if out and out[-1] != "":
                    out.append("")
                continue
            # Stop on obvious footer/promo markers
            if _PROMO_STOP_RE.match(s):
                break
            if _TOC_STOP_RE.match(s) or s.lower().startswith("chapters so far"):
                break
            # Skip lines that are just support/guide promo
            if re.match(
                r"^(?:hi\s+there!?\s+just\s+a\s+little\s+reminder|"
                r"i['’]ve\s+added\s+a\s+guide|thank\s+you\s+and\s+happy\s+reading)\b",
                s,
                re.IGNORECASE,
            ):
                break
            if re.fullmatch(r"(?:guide|author)\s*:?", s, re.IGNORECASE):
                continue
            out.append(s)

        # Collapse multiple blank lines
        cleaned: list[str] = []
        for line in out:
            if line == "" and (not cleaned or cleaned[-1] == ""):
                continue
            cleaned.append(line)
        while cleaned and cleaned[-1] == "":
            cleaned.pop()
        return "\n".join(cleaned).strip()

    @staticmethod
    def _parse_status(value: str) -> NovelStatus | None:
        v = (value or "").strip().lower()
        if not v:
            return None
        # Explicit signals only.
        if re.search(r"\b(?:completed|finished|ended|complete)\b", v):
            return NovelStatus.completed
        if re.search(
            r"\b(?:dropped|discontinued|cancelled|canceled|axed|abandoned"
            r"|will\s+not\s+be\s+continued)\b",
            v,
        ):
            return NovelStatus.cancelled
        if re.search(r"\b(?:hiatus|on\s+hold|paused)\b", v):
            return NovelStatus.hiatus
        if re.search(r"\b(?:ongoing|updating|active|in\s+progress)\b", v):
            return NovelStatus.ongoing
        return None

    def _volume_map_from_page(self, soup: BeautifulSoup) -> dict[str, str]:
        mapping: dict[str, str] = {}
        body = soup.select_one(".post-body, .entry-content, .post-body.entry-content")
        if body is None:
            return mapping

        # Find chapter links grouped by their containing block after TOC.
        # Only consider links to same-host posts.
        toc_started = False
        # Also accept if we never see explicit TOC heading but see grouped chapter links.
        blocks = body.find_all(["table", "div", "ul", "ol", "section"], recursive=False)

        def block_chapter_links(block: Tag) -> list[str]:
            out: list[str] = []
            for a in block.select("a[href]"):
                href = str(a.get("href") or "").strip()
                if not href:
                    continue
                abs_url = self.absolute_url(href)
                if not _same_host(abs_url):
                    continue
                path = _post_path(abs_url)
                if re.search(r"/\d{4}/\d{2}/[^/]+\.html$", path):
                    out.append(path)
            return out

        def block_volume_name(block: Tag) -> str | None:
            # Prefer visible text lines that are not chapter links / disclaimer / ranges only.
            lines: list[str] = []
            for raw in block.get_text("\n").split("\n"):
                s = _clean(raw)
                if not s:
                    continue
                lines.append(s)
            # Remove lines that are just chapter titles or "Disclaimer"
            candidates: list[str] = []
            range_label: str | None = None
            for s in lines:
                if _is_disclaimer(s):
                    continue
                if _CHAPTER_RE.search(s) and len(s) < 80:
                    # looks like a chapter link label
                    continue
                if re.fullmatch(r"chapters?\s+\d+[\s\-–—to]+\d+\s*:?", s, re.IGNORECASE):
                    range_label = s.rstrip(":").strip()
                    continue
                if _TOC_STOP_RE.match(s):
                    continue
                # arc name candidate
                candidates.append(s)

            # Clean candidates
            cleaned: list[str] = []
            for c in candidates:
                c = c.strip()
                # remove wrapping parens artifacts like "Cuckolded Little Hero x Playboy CEO)"
                if c.endswith(")") and "(" not in c:
                    c = c[:-1].strip()
                if c.startswith("(") and ")" not in c:
                    c = c[1:].strip()
                c = c.strip(" -–—:")
                if not c:
                    continue
                if len(c) > 120:
                    continue
                cleaned.append(c)

            if cleaned:
                # Prefer the most descriptive (longest) candidate that isn't a range
                cleaned.sort(key=len, reverse=True)
                return cleaned[0]
            if range_label:
                return range_label
            return None

        # Scan blocks in order
        found_any = False
        for block in blocks:
            text = _clean(block.get_text(" ", strip=True)).lower()
            if not toc_started and "table of contents" in text:
                toc_started = True
                # The TOC heading block itself may also contain links (rare)
            if not toc_started:
                continue
            links = block_chapter_links(block)
            if not links:
                continue
            found_any = True
            name = block_volume_name(block)
            if not name:
                continue
            for path in links:
                # Don't overwrite an existing mapping (first wins)
                mapping.setdefault(path, name)

        # If no TOC marker found, try a looser scan: any blocks with chapter links and a name.
        if not found_any:
            for block in blocks:
                links = block_chapter_links(block)
                if len(links) < 2:
                    continue
                name = block_volume_name(block)
                if not name:
                    continue
                for path in links:
                    mapping.setdefault(path, name)

        return mapping

    def _volume_names_from_map(self, soup: BeautifulSoup, mapping: dict[str, str]) -> list[str]:
        if not mapping:
            return []
        # Preserve order of appearance by scanning the page.
        body = soup.select_one(".post-body, .entry-content, .post-body.entry-content")
        if body is None:
            return []
        names: list[str] = []
        seen: set[str] = set()
        blocks = body.find_all(["table", "div", "ul", "ol", "section"], recursive=False)
        toc_started = False
        for block in blocks:
            text = _clean(block.get_text(" ", strip=True)).lower()
            if not toc_started and "table of contents" in text:
                toc_started = True
            if not toc_started:
                continue
            for a in block.select("a[href]"):
                href = str(a.get("href") or "").strip()
                if not href:
                    continue
                abs_url = self.absolute_url(href)
                if not _same_host(abs_url):
                    continue
                path = _post_path(abs_url)
                name = mapping.get(path)
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    names.append(name)
        # Fallback: preserve mapping order
        if not names:
            for name in mapping.values():
                k = name.lower()
                if k not in seen:
                    seen.add(k)
                    names.append(name)
        return names

    # -- body ---------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        html = self._bodies.pop(chapter.url, None)
        if not html:
            html = self._bodies.pop(_post_path(chapter.url), None)

        if html:
            soup = _make_soup(html)
            root: Tag = soup.body if isinstance(soup.body, Tag) else soup
            self._clean_body(root)
            chapter.body = self.cleaner.extract_contents(root)
            return

        soup = self._soup(chapter.url)
        found = soup.select_one(".post-body, .entry-content, .post-body.entry-content")
        if not isinstance(found, Tag):
            raise LNException(f"No chapter body found: {chapter.url}")
        self._clean_body(found)
        chapter.body = self.cleaner.extract_contents(found)

    def _clean_body(self, root: Tag) -> None:
        # Remove obvious non-content elements.
        for tag in root.select(
            "script, style, iframe, form, noscript, svg, button, input, textarea"
        ):
            tag.decompose()

        # Remove Blogger share/comment widgets if any slipped in.
        for tag in root.select(
            ".post-share-buttons, .post-footer, .comments, #comments, .blog-pager"
        ):
            tag.decompose()

        # Remove nav/promo blocks by text.
        for el in list(
            root.find_all(["p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6", "a", "li"])
        ):
            if not getattr(el, "parent", None):
                continue
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                # keep empty elements for now (may contain images)
                continue
            if _NAV_BODY_RE.match(text):
                el.decompose()
                continue
            if _PROMO_BODY_RE.search(text) and len(text) <= 400:
                el.decompose()
                continue

        # Strip trailing "support the author / guide" promo tail.
        self._strip_support_tail(root)

        # Remove empty trailing separators
        for el in list(root.find_all(["p", "div", "span"])):
            if not getattr(el, "parent", None):
                continue
            text = _clean(el.get_text(" ", strip=True))
            if text:
                continue
            if el.find(["img", "hr", "br", "picture"]):
                continue
            # keep structural empties out
            if not el.get_text(strip=True):
                el.decompose()

    @staticmethod
    def _strip_support_tail(root: Tag) -> None:
        # Find a marker element that starts the "support author / guide" promo tail.
        markers = list(root.find_all(string=True))
        cut_from: Tag | None = None
        for s in markers:
            text = " ".join(str(s).split()).strip().lower()
            if not text:
                continue
            if re.search(
                r"just a little reminder to support the\s*author"
                r"|one more time\s*:?.{0,60}just a little reminder to support"
                r"|support the\s+author\s+if you can",
                text,
            ):
                parent = s.parent
                if isinstance(parent, Tag):
                    # climb to a reasonable block-level container
                    block = parent
                    for _ in range(4):
                        bparent = block.parent
                        if (
                            bparent is not None
                            and bparent.name == "div"
                            and block.name in {"a", "span", "em", "strong", "small"}
                        ):
                            block = bparent
                            continue
                        break
                    cut_from = block
                    break
            # Also catch "Hi there! Just a little reminder..." variant
            if re.search(
                r"^hi there!?\s+just a little reminder to support the\s+author",
                text,
            ):
                parent = s.parent
                if isinstance(parent, Tag):
                    cut_from = parent
                    break

        if cut_from is None:
            return

        # Remove cut_from and subsequent siblings/elements in the same container.
        parent = cut_from.parent
        if parent is None:
            return

        # If the marker is deep inside, walk up until direct child of root-ish container.
        node = cut_from
        while (
            node.parent is not None
            and node.parent != root
            and node.parent.name not in {"body", "[document]"}
        ):
            # if node.parent is root, stop
            if node.parent is root:
                break
            node = node.parent

        started = False
        for child in list(node.parent.children) if node.parent else []:
            if child == node:
                started = True
            if started:
                if isinstance(child, Tag):
                    # Only remove if it looks like promo tail (text contains guide/author/support/thank/purchase)
                    # or is a small trailing element.
                    tail_text = _clean(child.get_text(" ", strip=True)).lower()
                    if not tail_text:
                        child.decompose()
                        continue
                    if (
                        re.search(
                            r"support the author|guide|purchase their works|thank you.*reading"
                            r"|happy reading|buy|ko-?fi|patreon|discord",
                            tail_text,
                        )
                        or len(tail_text) <= 200
                    ):
                        child.decompose()
                        continue
                    # If we hit substantial non-promo text, stop.
                    break
                elif isinstance(child, str):
                    if not child.strip():
                        continue
                    # text node after cut - remove if short/promo-ish
                    if len(child.strip()) < 200:
                        continue
                    break
