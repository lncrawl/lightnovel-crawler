"""Nono's Sanctuary Translations (nononosanctuary.xyz) — human fan translations of
light/web novels (mostly Japanese), hosted on a self-hosted WordPress (Astra +
Elementor) site.

Novels are discovered from the site's navigation (TOC links under /novels/*-toc/).
Each TOC page lists chapter links in reading order; some chapters are hosted
off-site (other translation blogs / Google Docs) and are skipped, never followed.
The WP REST API is not public, so pages are scraped as HTML.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_CATALOG_KEY = "nononosanctuary_novels"
_MAX_TOC_PAGES = 20

_MTL_RE = re.compile(
    r"\b(?:MTL|machine[\s-]*translat(?:ed|ion)?|AI[\s-]*translat(?:ed|ion)?"
    r"|google\s+translat(?:e|ed|ion)|DeepL|ChatGPT|\bGPT\b|edited\s+MTL|raw\s+MTL)\b",
    re.IGNORECASE,
)

_PROMO_RE = re.compile(
    r"patreon\.com|\bpatreon\b|ko-?fi\.com|buymeacoffee\.com"
    r"|discord\.gg|discord\s+server|join\s+(?:our|the)\s+discord"
    r"|paypal\.me|trakteer\.id"
    r"|\bread\s+(?:more\s+than\s+)?\d+\s+(?:translated\s+)?chapters?\b"
    r"|\bcheck\s+out\s+my\s+other\b"
    r"|\bsupport\s+(?:me|us|the\s+(?:author|translator))\b"
    r"|\b(?:donate|donation)\b",
    re.IGNORECASE,
)

# Lines that are never synopsis (metadata labels / boilerplate).
_SYNOPSIS_STOP_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|synopsis|author\s*:|translator\s*:|translation\s*:|"
    r"status\s*:|genre\s*:|tags?\s*:|raws?\s*:|source\s*:|illustrator\s*:|"
    r"title\s*:|alternative\s+(?:name|title)s?\s*:|"
    r"support\s+the\s+author\b|you\s+can\s+also\s+use\s+the\s+isbn\b)",
    re.IGNORECASE,
)

# "Support the author..." / buy / ISBN boilerplate that leaks into synopsis blocks.
_SYNOPSIS_JUNK_RE = re.compile(
    r"support\s+the\s+author\b|buy\s+the\s+(?:light\s+)?novels?\b"
    r"|use\s+the\s+isbn\b|\bisbn\b|bookwalker\b|cdjapan\b|amazon\.",
    re.IGNORECASE,
)

_IMG_NOTE_RE = re.compile(
    r"\b(?:took\s+this\s+image\s+from|image\s+(?:source|credit|taken\s+from))\b",
    re.IGNORECASE,
)

_PLACEHOLDER_COVER_RE = re.compile(
    r"noimagefound|no[-_ ]?image|placeholder|default[-_ ]?(?:cover|image|avatar)"
    r"|gravatar|pixel\.|spacer|donat|ko-?fi|patreon|fireworks|cdn-cgi",
    re.IGNORECASE,
)

_NAV_TEXT_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|table\s+of\s+contents|"
    r"toc|index|back\s+to\s+toc|previous|next)$",
    re.IGNORECASE,
)

_MAXBUTTON_RE = re.compile(r"^\s*\[maxbutton\b[^\]]*\]\s*$", re.IGNORECASE)

# Obvious non-story announcement/meta posts.
_ANNOUNCEMENT_RE = re.compile(
    r"^(?:announcement|notice|update|schedule|hiatus|discord|patreon|recruit(?:ing|ment)?"
    r"|poll|giveaway|status\s+update)\b",
    re.IGNORECASE,
)


def _clean_text(value: str) -> str:
    return " ".join(unescape(value or "").replace("\xa0", " ").split()).strip()


def _norm_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    try:
        p = urlparse(url)
    except ValueError:
        return url.rstrip("/")
    scheme = (p.scheme or "https").lower()
    host = (p.netloc or "").lower()
    host = host.removeprefix("www.")
    path = re.sub(r"/{2,}", "/", p.path or "/")
    if path != "/" and not path.endswith("/"):
        path += "/"
    return f"{scheme}://{host}{path}"


def _path_slug(url: str) -> str:
    try:
        path = urlparse(url).path
    except ValueError:
        path = url
    parts = [p for p in path.split("/") if p]
    return parts[-1] if parts else ""


def _is_toc_url(url: str) -> bool:
    slug = _path_slug(url)
    return slug.endswith("-toc")


def _toc_to_series_slug(toc_url: str) -> str:
    slug = _path_slug(toc_url)
    return re.sub(r"-toc$", "", slug, flags=re.IGNORECASE)


def _same_host(url: str, base: str) -> bool:
    try:
        h1 = (urlparse(url).hostname or "").lower()
        h2 = (urlparse(base).hostname or "").lower()
    except ValueError:
        return False
    return h1 == h2 or h1 == "www." + h2 or h2 == "www." + h1


def _is_offsite(url: str, base: str) -> bool:
    if not url:
        return True
    try:
        p = urlparse(url)
    except ValueError:
        return True
    if p.scheme and p.scheme not in ("http", "https"):
        return True
    if not p.netloc:
        return False
    return not _same_host(url, base)


def _series_slug_from_chapter_url(url: str) -> Optional[str]:
    """Return the series slug for a chapter URL under /novels/<series>/<chapter>/."""
    try:
        parts = [p for p in urlparse(url).path.split("/") if p]
    except ValueError:
        return None
    if len(parts) >= 3 and parts[0] == "novels":
        return parts[1]
    return None


def _chapter_number_token(url: str, title: str) -> str:
    hay = f"{_path_slug(url)} {title or ''}".lower()
    # chapter-100-5 / chapter-3-5 / episode-1 / chapter-45-part-2 / chapter-60-a / chapter-66b
    m = re.search(
        r"\b(?:chapter|episode|ch)[-_ ]*"
        r"(\d+(?:[-_.]\d+)*"  # main number (incl. decimals like 100-5)
        r"(?:[-_ ]*part[-_ ]*\d+)?"  # optional part number
        r"(?:[-_]?[a-z](?![a-z]))?"  # optional letter suffix (60-a / 66b)
        r")\b",
        hay,
    )
    if m:
        tok = re.sub(r"[-_. ]+", "-", m.group(1)).strip("-")
        tok = re.sub(r"(\d)([a-z])$", r"\1-\2", tok)
        return "ch:" + tok
    m = re.search(r"\b(prologue|epilogue)\b", hay)
    if m:
        return m.group(1)
    m = re.search(r"\b(?:ss|side[-_ ]?story)[-_ ]*(\d+)\b", hay)
    if m:
        return "ss:" + m.group(1)
    return ""


def _chapter_sort_key(url: str) -> Tuple[int, int, int]:
    """Sort key for chapter ordering.

    Group 0: normal chapters/prologue/epilogue, 2: side stories, 3: unknown.
    """
    slug = _path_slug(url).lower()
    if slug.startswith("ss") or "side-story" in slug:
        m = re.search(r"(\d+)", slug)
        return (2, int(m.group(1)) if m else 0, 0)
    if "prologue" in slug:
        return (0, -1, 0)
    if "epilogue" in slug:
        return (0, 10**7, 0)
    m = re.search(
        r"chapter[-_]?(\d+)(?:[-_.](\d+))?(?:[-_]?part[-_]?(\d+))?(?:[-_]?([a-z])(?![a-z]))?",
        slug,
    )
    if m:
        num = int(m.group(1))
        dec = int(m.group(2)) if m.group(2) else 0
        part = int(m.group(3)) if m.group(3) else 0
        letter = ord(m.group(4)) - ord("a") + 1 if m.group(4) else 0
        sub = dec * 100 + letter * 10 + part
        return (0, num, sub)
    return (3, 0, 0)


def _title_from_chapter_slug(slug: str) -> str:
    slug = (slug or "").strip().lower()
    m = re.match(r"^(?:ss|side[-_ ]?story)[-_ ]*(\d+)$", slug)
    if m:
        return f"Side Story {int(m.group(1))}"
    m = re.match(
        r"^(?:chapter|episode|ch)[-_ ]*(\d+)(?:[-_.](\d+))?(?:[-_]?part[-_]?(\d+))?(?:[-_]?([a-z])(?![a-z]))?$",
        slug,
    )
    if m:
        prefix = "Episode" if slug.startswith("episode") else "Chapter"
        num = int(m.group(1))
        dec = m.group(2)
        part = m.group(3)
        letter = m.group(4)
        base = f"{prefix} {num}"
        if dec:
            base += f".{dec}"
        if letter:
            base += letter.lower()
        if part:
            base += f" Part {int(part)}"
        return base
    if "prologue" in slug:
        return "Prologue"
    if "epilogue" in slug:
        return "Epilogue"
    title = slug.replace("-", " ").replace("_", " ").strip()
    return " ".join(w.capitalize() if w.isalpha() else w for w in title.split())


def _looks_like_chapter_link(url: str, toc_url: str) -> bool:
    try:
        p = urlparse(url)
    except ValueError:
        return False
    path = p.path or ""
    parts = [p for p in path.split("/") if p]
    if not parts:
        return False
    slug = parts[-1].lower()
    if slug.endswith("-toc"):
        return False
    # skip the TOC page itself
    if _norm_url(url) == _norm_url(toc_url):
        return False
    # skip obvious non-content endpoints
    if any(x in slug for x in ("feed", "wp-json", "wp-login", "wp-admin")):
        return False
    # footnote anchor on same page is not a chapter
    if p.fragment.startswith(("comment", "respond", "easy-footnote")):
        return False
    # Accept links under /novels/ ...
    if path.startswith("/novels/"):
        return len(parts) >= 2
    # ... or same-domain chapter-like slugs (e.g. /maoumuji-chapter-23/).
    return bool(re.search(r"\b(?:chapter|episode|ch|prologue|epilogue|ss|side-story)\b", slug))


def _is_announcement_title(title: str) -> bool:
    t = (title or "").strip()
    if not t:
        return False
    return bool(_ANNOUNCEMENT_RE.search(t))


def _is_placeholder_cover(url: str) -> bool:
    if not url:
        return True
    return bool(_PLACEHOLDER_COVER_RE.search(url.lower()))


def _split_alt_titles(title: str) -> Tuple[str, List[str]]:
    """Split an English title from a parenthesized CJK/original title.

    Only splits on explicit parenthesized alternate titles; never splits on commas.
    """
    text = _clean_text(title)
    if not text:
        return "", []
    m = re.match(r"^(.*?)\s*[\(（]([^()（）]{2,})[\)）]\s*$", text)
    if m:
        main = _clean_text(m.group(1))
        alt = _clean_text(m.group(2))
        if main and alt and alt.lower() != main.lower():
            return main, [alt]
    return text, []


def _clean_author(raw: str) -> str:
    text = _clean_text(raw)
    if not text:
        return ""
    # Strip trailing "Raws:" / "Source:" / "Translation..." metadata.
    text = re.split(
        r"\s+(?:Raws?|Source|Translation\s+Status|Status)\s*:",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    text = text.strip(" -–—:|")
    # "CJK Name (Latin Name)" or "Latin Name (CJK Name)" -> prefer Latin.
    m = re.match(r"^(.+?)\s*[\(（]([^()（）]+)[\)）]\s*$", text)
    if m:
        left = _clean_text(m.group(1))
        right = _clean_text(m.group(2))
        left_has_cjk = bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", left))
        right_has_cjk = bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", right))
        left_has_lat = bool(re.search(r"[A-Za-z]", left))
        right_has_lat = bool(re.search(r"[A-Za-z]", right))
        if left_has_cjk and right_has_lat and not right_has_cjk:
            text = right
        elif right_has_cjk and left_has_lat and not left_has_cjk:
            text = left
        elif left_has_lat and right_has_lat:
            # keep the more descriptive/longer Latin form (often "Latin (Alias)")
            text = left
        else:
            text = left or right
    # Drop obvious non-person values.
    if re.fullmatch(r"(?i)(?:unknown|n/?a|none|tbd|-+)\.?", text):
        return ""
    # Strip format markers / role labels.
    text = re.sub(r"^(?:by|author)\s*[:\-]\s*", "", text, flags=re.IGNORECASE).strip()
    return text


def _status_from_text(text: str) -> Optional[NovelStatus]:
    t = (text or "").lower()
    if not t:
        return None
    # explicit signals only
    if re.search(
        r"\b(?:dropped|discontinued|cancelled|canceled|will\s+not\s+be\s+continued)\b",
        t,
    ):
        return NovelStatus.cancelled
    if re.search(r"\b(?:completed|finished|ended)\b", t):
        return NovelStatus.completed
    if re.search(r"\b(?:hiatus|on\s+hold)\b", t):
        return NovelStatus.hiatus
    if re.search(r"\b(?:ongoing|active)\b", t):
        return NovelStatus.ongoing
    return None


class NononoSanctuaryCrawler(SoupTemplate):
    base_url = "https://nononosanctuary.xyz/"
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def home_url(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None
        self.cleaner.bad_css.update(
            {
                ".sharedaddy",
                ".wp-block-jetpack-subscriptions",
                ".wp-block-buttons",
                ".jp-relatedposts",
                ".wpcnt",
                ".nonon-tetri-before-content",
                ".nonon-tetri-after-content",
                ".nonon-before-content",
                ".nonon-after-content",
                ".nonon-jay-before-content",
                ".nonon-jay-after-content",
                ".elementor-post-navigation",
                ".post-navigation",
                ".wpdiscuz-front-actions",
                "#comments",
                ".comments-area",
                ".wp-block-premium-content-login-button",
                ".wp-block-premium-content-logged-out-view",
            }
        )
        self.cleaner.bad_tag_text_pairs.update(
            {
                "h1": _PROMO_RE,
                "h2": _PROMO_RE,
                "h3": _PROMO_RE,
                "h4": _PROMO_RE,
                "h5": _PROMO_RE,
                "h6": _PROMO_RE,
            }
        )

    # ------------------------------------------------------------------
    # HTTP / parsing helpers
    # ------------------------------------------------------------------

    def _fetch_sitemap_locs(self) -> List[str]:
        """Fetch Jetpack sitemap URLs (single sitemap on this site)."""
        locs: List[str] = []
        url = self._abs("/sitemap-1.xml")
        try:
            resp = self.scraper.get(url, timeout=30)
            resp.raise_for_status()
            locs = re.findall(r"<loc>([^<]+)</loc>", resp.text or "")
        except Exception as e:  # noqa: BLE001 -- sitemap is a best-effort supplement
            logger.warning("Failed to fetch sitemap %s: %s", url, e)
        return locs

    def _sitemap_chapters_for_series(self, series_slug: str) -> List[str]:
        """Return chapter URLs from sitemap for a series slug (best-effort)."""
        locs = getattr(self, "_sitemap_locs_cache", None)
        if locs is None:
            locs = self._fetch_sitemap_locs()
            self._sitemap_locs_cache = locs
        series_slug = (series_slug or "").lower().strip()
        if not series_slug:
            return []
        out: List[str] = []
        for loc in locs:
            try:
                parts = [p for p in urlparse(loc).path.split("/") if p]
            except ValueError:
                continue
            if len(parts) < 3 or parts[0] != "novels":
                continue
            folder = parts[1].lower()
            slug = parts[-1].lower()
            if slug.endswith("-toc"):
                continue
            # Match chapters under /novels/<series-slug>/...
            if folder != series_slug:
                continue
            out.append(self._abs(loc))
        return out

    def _supplement_chapters_from_sitemap(
        self, toc_url: str, chapters: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Append same-series chapter URLs found in sitemap but missing from TOC."""
        series_slug = _toc_to_series_slug(toc_url)
        sitemap_urls = self._sitemap_chapters_for_series(series_slug)
        if not sitemap_urls:
            return chapters
        seen = {_norm_url(str(c.get("url") or "")) for c in chapters}
        # Also avoid duplicates by number token when the URL differs.
        seen_num: Set[str] = set()
        for c in chapters:
            tok = _chapter_number_token(str(c.get("url") or ""), str(c.get("title") or ""))
            if tok:
                seen_num.add(tok)
        extras: List[Dict[str, Any]] = []
        for url in sitemap_urls:
            norm = _norm_url(url)
            if norm in seen:
                continue
            if _is_offsite(url, self.home_url):
                continue
            parts = [p for p in urlparse(url).path.split("/") if p]
            if len(parts) < 3 or parts[0] != "novels":
                continue
            if parts[1].lower() != series_slug.lower():
                continue
            slug = parts[-1]
            if slug.lower().endswith("-toc"):
                continue
            # Skip obvious non-chapter endpoints.
            if slug.lower() in {"feed", "amp"}:
                continue
            tok = _chapter_number_token(url, slug)
            if tok and tok in seen_num:
                continue
            seen.add(norm)
            if tok:
                seen_num.add(tok)
            extras.append({"title": _title_from_chapter_slug(slug), "url": url, "volume": ""})
        if extras:
            extras.sort(key=lambda ch: _chapter_sort_key(str(ch.get("url") or "")))
            logger.info(
                "Supplemented %d chapter(s) from sitemap for %s",
                len(extras),
                series_slug,
            )
            for extra in extras:
                key = _chapter_sort_key(str(extra.get("url") or ""))
                if key[0] != 0:
                    chapters.append(extra)
                    continue
                inserted = False
                for i, existing in enumerate(chapters):
                    ekey = _chapter_sort_key(str(existing.get("url") or ""))
                    if ekey[0] == 0 and ekey > key:
                        chapters.insert(i, extra)
                        inserted = True
                        break
                if not inserted:
                    chapters.append(extra)
        return chapters

    def _abs(self, url: str) -> str:
        if not url:
            return ""
        try:
            return self.absolute_url(url)
        except Exception:  # noqa: BLE001 -- defensive URL normalization fallback
            return urljoin(self.home_url, url)

    def _soup(self, url: str) -> PageSoup:
        return self.scraper.get_soup(url, timeout=30)

    def _page_content(self, soup: PageSoup) -> PageSoup:
        return (
            soup.select_one(".elementor-widget-theme-post-content")
            or soup.select_one(".entry-content")
            or soup.select_one("article")
        )

    # ------------------------------------------------------------------
    # Catalog (home nav -> TOC pages)
    # ------------------------------------------------------------------

    def _parse_nav_toc_entries(self, soup: PageSoup) -> List[Dict[str, str]]:
        """Return TOC entries from the site nav menu with status hints."""
        entries: List[Dict[str, str]] = []
        seen: Set[str] = set()
        for li in soup.select("li.menu-item"):
            a = li.find("a", recursive=False)
            if not a:
                continue
            label = _clean_text(a.get_text(" ", strip=True)).lower()
            status_hint = ""
            if label == "ongoing":
                status_hint = "ongoing"
            elif label in {"dropped", "cancelled", "canceled"}:
                status_hint = "dropped"
            elif label == "completed":
                status_hint = "completed"
            elif label in {"hiatus", "on hold"}:
                status_hint = "hiatus"
            else:
                continue
            for sub in li.select("ul a[href]"):
                raw_href = sub.get("href")
                href = self._abs(str(raw_href or ""))
                if not href or not _same_host(href, self.home_url):
                    continue
                if not _is_toc_url(href):
                    continue
                key = _norm_url(href)
                if key in seen:
                    continue
                seen.add(key)
                entries.append({"url": href, "status_hint": status_hint})
        # Fallback: any -toc link on the page.
        if not entries:
            for a in soup.select("a[href]"):
                raw_href = a.get("href")
                href = self._abs(str(raw_href or ""))
                if not href or not _same_host(href, self.home_url) or not _is_toc_url(href):
                    continue
                key = _norm_url(href)
                if key in seen:
                    continue
                seen.add(key)
                entries.append({"url": href, "status_hint": ""})
        return entries

    def _parse_toc_metadata(self, soup: PageSoup, url: str) -> Dict[str, Any]:
        content = self._page_content(soup)
        h1 = soup.select_one("h1")
        title = _clean_text(h1.get_text(" ", strip=True) if h1 else "")
        if not title:
            og = soup.find("meta", property="og:title")
            if og and og.get("content"):
                title = _clean_text(str(og["content"]))
        # Strip site suffix.
        title = re.sub(
            r"\s*[–—|-]\s*Nono'?s\s+Sanctuary.*$", "", title, flags=re.IGNORECASE
        ).strip()
        main_title, alt_titles = _split_alt_titles(title)

        author = ""
        synopsis_parts: List[str] = []
        cover = ""
        status = NovelStatus.unknown

        if content:
            # cover: first non-placeholder image
            for img in content.select("img[src], img[data-src], img[data-lazy-src]"):
                raw_src = img.get("data-src") or img.get("data-lazy-src") or img.get("src") or ""
                src = self._abs(str(raw_src or ""))
                if not src or _is_placeholder_cover(src):
                    continue
                cover = src
                break

            # author + translation status + synopsis
            in_synopsis = False
            for el in content.find_all(
                ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"], recursive=True
            ):
                text = _clean_text(el.get_text(" ", strip=True))
                if not text:
                    continue
                upper = text.upper()

                if el.name in {"h2", "h3", "h4"}:
                    if "SYNOPSIS" in upper:
                        in_synopsis = True
                        continue
                    if "TABLE OF CONTENTS" in upper or upper == "TOC":
                        break
                    # other heading ends synopsis capture
                    if in_synopsis:
                        # a real section heading means synopsis is over
                        in_synopsis = False
                    continue

                # Metadata lines
                m_author = re.match(r"^Author\s*[：:]\s*(.+)$", text, re.IGNORECASE)
                if m_author and not author:
                    author = _clean_author(m_author.group(1))
                    continue

                m_status = re.match(r"^Translation\s+Status\s*[：:]\s*(.+)$", text, re.IGNORECASE)
                if m_status:
                    parsed = _status_from_text(m_status.group(1))
                    if parsed:
                        status = parsed
                    continue

                # Title line like "English (CJK)" at top - skip for synopsis.
                if not in_synopsis and not synopsis_parts:
                    # Skip the title echo / metadata lines before synopsis.
                    if re.match(
                        r"^(?:Raws?|Source|Translation\s+Status|Author)\s*[：:]",
                        text,
                        re.IGNORECASE,
                    ):
                        continue
                    # Skip the novel title echo line (often contains CJK alt in parens)
                    if main_title and (
                        text.lower().startswith(main_title.lower()[:30])
                        or main_title.lower()[:30] in text.lower()
                    ):
                        # also capture alt title if present
                        _, alts = _split_alt_titles(text)
                        for a in alts:
                            if a not in alt_titles and a.lower() != main_title.lower():
                                alt_titles.append(a)
                        continue
                    if _SYNOPSIS_STOP_RE.search(text):
                        continue

                if in_synopsis:
                    if _SYNOPSIS_STOP_RE.search(text):
                        # skip metadata/TOC markers but don't necessarily break on all
                        if re.match(r"^(?:table\s+of\s+contents|toc)\b", text, re.IGNORECASE):
                            break
                        continue
                    if _SYNOPSIS_JUNK_RE.search(text):
                        continue
                    if _IMG_NOTE_RE.search(text):
                        continue
                    # skip pure ISBN/volume shopping lines
                    if re.fullmatch(r"(?:Vol\.?\s*\d+\s*:\s*[\d\-Xx]+\s*)+", text):
                        continue
                    synopsis_parts.append(text)

        # Deduplicate synopsis paragraphs while preserving order.
        seen_para: Set[str] = set()
        deduped: List[str] = []
        for para in synopsis_parts:
            key = para.lower()
            if key in seen_para:
                continue
            seen_para.add(key)
            deduped.append(para)

        synopsis = "\n\n".join(deduped).strip()
        # A final safety: don't return a synopsis that is just the title echo.
        if synopsis and main_title and synopsis.strip().lower() == main_title.strip().lower():
            synopsis = ""

        return {
            "url": url,
            "title": main_title or title,
            "alt_titles": alt_titles,
            "author": author,
            "cover": cover,
            "synopsis": synopsis,
            "status": status,
        }

    def _parse_toc_chapters(self, soup: PageSoup, toc_url: str) -> List[Dict[str, Any]]:
        """Extract chapter links from a TOC page in reading order."""
        content = self._page_content(soup)
        if not content:
            return []

        # Find the TOC heading; start collecting after it.
        started = False
        chapters: List[Dict[str, Any]] = []
        seen_urls: Set[str] = set()
        seen_num_keys: Set[Tuple[str, str]] = set()
        current_volume = ""

        def add_link(a: PageSoup, volume_name: str) -> None:
            raw_href = a.get("href")
            href = str(raw_href or "").strip()
            if not href or href.startswith("#"):
                return
            abs_url = self._abs(href)
            if not abs_url:
                return
            # skip footnote anchors
            try:
                frag = urlparse(abs_url).fragment
            except ValueError:
                frag = ""
            if frag.startswith("easy-footnote"):
                return
            if _is_offsite(abs_url, self.home_url):
                return
            if not _looks_like_chapter_link(abs_url, toc_url):
                return

            norm = _norm_url(abs_url)
            if norm in seen_urls:
                return

            title = _clean_text(a.get_text(" ", strip=True))
            if not title:
                return
            if _is_announcement_title(title):
                return

            # Skip obvious non-chapter nav labels.
            if _NAV_TEXT_RE.match(title):
                return

            series_slug = _series_slug_from_chapter_url(abs_url) or _toc_to_series_slug(toc_url)
            num_key = _chapter_number_token(abs_url, title)
            dedupe_key = (series_slug, num_key) if num_key else None
            if dedupe_key and dedupe_key in seen_num_keys:
                # Same series+number already seen (e.g. duplicate link) -> skip.
                # This is conservative; it only triggers when both have a number token.
                return

            seen_urls.add(norm)
            if dedupe_key:
                seen_num_keys.add(dedupe_key)
            chapters.append(
                {
                    "title": title,
                    "url": abs_url,
                    "volume": volume_name,
                }
            )

        for el in content.find_all(
            ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div"], recursive=True
        ):
            if not started:
                if el.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                    upper = _clean_text(el.get_text(" ", strip=True)).upper()
                    if "TABLE OF CONTENTS" in upper or upper == "TOC":
                        started = True
                continue

            # Skip container divs; process their block children instead to
            # preserve volume/arc labels that appear between chapter links.
            if el.name == "div" and el.find(
                ["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "div"]
            ):
                continue

            # Stop if we hit a clearly unrelated section after TOC (rare).
            if el.name in {"h1", "h2"}:
                upper = _clean_text(el.get_text(" ", strip=True)).upper()
                if upper and "TABLE OF CONTENTS" not in upper and "TOC" != upper:
                    # e.g. comments/share sections are usually not h2; be conservative
                    # but don't stop on legitimate sub-arc h2s.
                    pass

            # Volume/arc label: short text, no chapter links, looks like a label.
            links = el.find_all("a", href=True)
            text = _clean_text(el.get_text(" ", strip=True))
            if not links and text and el.name in {"p", "h3", "h4", "h5", "h6"}:
                if (
                    len(text) <= 80
                    and not _SYNOPSIS_STOP_RE.search(text)
                    and re.search(
                        r"(?:^~.+~$|\barc\b|\bvolume\b|\bbook\b|\bpart\b|^side\s+stor)",
                        text,
                        re.IGNORECASE,
                    )
                ):
                    current_volume = text.strip("~ ").strip()
                # Ignore other plain text lines in TOC (like "Chapter 1 - 14 by Januke Translations")
                continue

            if not links:
                continue

            # If a <p> contains multiple links, it might be a compact chapter list.
            # Also handle the case where the p has text + links mixed (e.g. part 1 + part 2).
            # We iterate links in order.
            for a in links:
                add_link(a, current_volume)

        # Enrich "Part N" titles using previous chapter title.
        for i, ch in enumerate(chapters):
            title = ch["title"]
            m = re.match(r"^(?:\[?\s*)?Part\s*(\d+)\s*(?:\]?)\s*[:.]?\s*$", title, re.IGNORECASE)
            if not m or i == 0:
                continue
            prev = chapters[i - 1]["title"]
            # Previous like "Chapter 80 Part 1: ..." or "... Part 1 ..."
            # (allow optional parenthetical like "Chapter 69(nice) Part 1")
            pm = re.match(
                r"^(.*?\b(?:Chapter|Episode|Ch\.?)\s*\d+(?:\.\d+)?(?:\s*\([^)]*\))?)\s*Part\s*\d+\s*[:.–—-]?\s*(.*)$",
                prev,
                re.IGNORECASE,
            )
            if pm:
                base = pm.group(1).strip()
                suffix = pm.group(2).strip(" :.–—-")
                part_n = m.group(1)
                if suffix:
                    ch["title"] = f"{base} Part {part_n}: {suffix}"
                else:
                    ch["title"] = f"{base} Part {part_n}"

        return chapters

    # ------------------------------------------------------------------
    # Catalog
    # ------------------------------------------------------------------

    def _build_catalog(self) -> List[Dict[str, Any]]:
        home_soup = self._soup(self.home_url)
        entries = self._parse_nav_toc_entries(home_soup)
        if not entries:
            raise LNException("No TOC entries found on home page")

        catalog: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for entry in entries[:_MAX_TOC_PAGES]:
            url = entry["url"]
            norm = _norm_url(url)
            if norm in seen:
                continue
            seen.add(norm)
            try:
                soup = self._soup(url)
            except Exception as e:
                logger.warning("Failed to fetch TOC %s: %s", url, e)
                if not catalog:
                    # first page failure is fatal
                    raise LNException(f"Failed to fetch first TOC page: {url}") from e
                raise LNException(f"Failed to fetch TOC page {url}: {e}") from e

            meta = self._parse_toc_metadata(soup, url)
            chapters = self._parse_toc_chapters(soup, url)
            chapters = self._supplement_chapters_from_sitemap(url, chapters)
            chapter_count = len(chapters)

            status = meta["status"]
            if status == NovelStatus.unknown:
                hint = (entry.get("status_hint") or "").lower()
                status = _status_from_text(hint) or NovelStatus.unknown

            # MTL filter at catalog level (defensive; none observed on this site).
            is_mtl = False
            blob = " ".join([meta.get("title") or "", meta.get("synopsis") or ""])
            if _MTL_RE.search(blob):
                is_mtl = True

            catalog.append(
                {
                    "url": url,
                    "title": meta["title"] or _toc_to_series_slug(url),
                    "cover": meta.get("cover") or "",
                    "author": meta.get("author") or "",
                    "status": status.name if isinstance(status, NovelStatus) else str(status),
                    "chapter_count": chapter_count,
                    "series_slug": _toc_to_series_slug(url),
                    "is_mtl": is_mtl,
                    "alt_titles": meta.get("alt_titles") or [],
                }
            )

        if not catalog:
            raise LNException("No novels found while building catalog")

        # Sanity: this site should have several novels.
        if len(catalog) < 3:
            raise LNException(f"Catalog implausibly small ({len(catalog)} novels)")

        return catalog

    def _fetch_catalog(self, *, build: bool) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_records(self) -> List[Dict[str, Any]]:
        try:
            records = self._fetch_catalog(build=False)
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"Catalog not available: {e}") from e
        if not records:
            raise LNException("Catalog is empty")
        return records

    def _iter_searchable_records(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for rec in self._catalog_records():
            # exclude 0-resolvable / 1-chapter lone teasers and MTL novels
            count = int(rec.get("chapter_count") or 0)
            if count < 2:
                continue
            if rec.get("is_mtl"):
                continue
            out.append(rec)
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        """Search the cached TOC catalog by title (no on-site search API)."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        results: List[SearchResult] = []
        for rec in self._iter_searchable_records():
            title = str(rec.get("title") or "")
            alts = rec.get("alt_titles") or []
            hay = " ".join([title, *[str(a) for a in alts]]).lower()
            if needle not in hay:
                continue
            info_parts: List[str] = []
            count = int(rec.get("chapter_count") or 0)
            if count:
                info_parts.append(f"{count} chapters")
            author = str(rec.get("author") or "").strip()
            if author:
                info_parts.append(author)
            cover = str(rec.get("cover") or "").strip()
            if _is_placeholder_cover(cover):
                cover = ""
            results.append(
                SearchResult(
                    title=title,
                    url=str(rec.get("url") or ""),
                    info=" | ".join(info_parts),
                    cover=cover or None,
                )
            )
        return results

    # ------------------------------------------------------------------
    # Novel info
    # ------------------------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        url = novel.url or self.home_url
        try:
            p = urlparse(url)
            parts = [p for p in (p.path or "").split("/") if p]
        except ValueError:
            parts = []

        toc_url = url
        prefetched_soup: Optional[PageSoup] = None
        if _is_toc_url(url):
            toc_url = self._abs(url)
        elif len(parts) >= 3 and parts[0] == "novels":
            series = parts[1]
            toc_url = self._abs(f"/novels/{series}-toc/")
        else:
            soup = self._soup(url)
            if _is_toc_url(url):
                prefetched_soup = soup
                toc_url = self._abs(url)
            else:
                toc_entries = self._parse_nav_toc_entries(soup)
                slug = parts[-1] if parts else ""
                best = ""
                best_len = -1
                for entry in toc_entries:
                    base = _toc_to_series_slug(entry["url"])
                    if not base:
                        continue
                    if (slug == base or slug.startswith(base) or base in slug) and len(
                        base
                    ) > best_len:
                        best = entry["url"]
                        best_len = len(base)
                if best:
                    toc_url = self._abs(best)
                else:
                    prefetched_soup = soup
                    toc_url = self._abs(url)

        soup = prefetched_soup if prefetched_soup is not None else self._soup(toc_url)
        meta = self._parse_toc_metadata(soup, toc_url)

        title = meta.get("title") or "Untitled"
        novel.title = title
        novel.author = meta.get("author") or ""
        novel.synopsis = meta.get("synopsis") or ""
        novel.cover_url = meta.get("cover") or ""

        for alt in meta.get("alt_titles") or []:
            if alt and alt.lower() != title.lower() and alt not in novel.alternative_titles:
                novel.alternative_titles.append(alt)

        status = meta.get("status")
        if isinstance(status, NovelStatus) and status != NovelStatus.unknown:
            novel.status = status.value
        else:
            nav_status = NovelStatus.unknown
            for entry in self._parse_nav_toc_entries(soup):
                if _norm_url(entry.get("url", "")) == _norm_url(toc_url):
                    nav_status = (
                        _status_from_text(entry.get("status_hint", "")) or NovelStatus.unknown
                    )
                    break
            if nav_status != NovelStatus.unknown:
                novel.status = nav_status.value

        chapters_raw = self._parse_toc_chapters(soup, toc_url)
        chapters_raw = self._supplement_chapters_from_sitemap(toc_url, chapters_raw)
        if not chapters_raw:
            logger.info(f"No local chapters found for {toc_url}")
            return

        vol_id_by_name: Dict[str, int] = {}
        volumes: List[Volume] = []

        def ensure_volume(name: str) -> int:
            key = name or ""
            if key in vol_id_by_name:
                return vol_id_by_name[key]
            vid = len(volumes) + 1
            vol_id_by_name[key] = vid
            volumes.append(Volume(id=vid, title=key or title))
            return vid

        has_named = any((c.get("volume") or "").strip() for c in chapters_raw)
        default_vol = title or "Chapters"

        for idx, ch in enumerate(chapters_raw, start=1):
            vol_name = (ch.get("volume") or "").strip()
            if not vol_name:
                vol_name = default_vol if not has_named else "Chapters"
            vid = ensure_volume(vol_name)
            chap_title = str(ch.get("title") or "").strip()
            novel.chapters.append(
                Chapter(
                    id=idx,
                    volume=vid,
                    title=chap_title,
                    url=str(ch.get("url") or ""),
                )
            )

        novel.volumes = volumes

    # ------------------------------------------------------------------
    # Chapter body
    # ------------------------------------------------------------------

    def _clean_body(self, root: PageSoup) -> None:
        """Remove site junk / promo from a chapter body in place."""
        for bad in root.select(
            "script, style, noscript, iframe, form, nav, "
            ".sharedaddy, .wpcnt, .jp-relatedposts, .wp-block-buttons, "
            ".wp-block-jetpack-subscriptions, .wp-block-premium-content-login-button, "
            ".wp-block-premium-content-logged-out-view, "
            ".nonon-tetri-before-content, .nonon-tetri-after-content, "
            ".nonon-before-content, .nonon-after-content, "
            ".nonon-jay-before-content, .nonon-jay-after-content, "
            ".elementor-post-navigation, .post-navigation, "
            ".wpdiscuz-front-actions, #comments, .comments-area, "
            ".sd-sharing-enabled, .sd-like, .sd-title, .sharedaddy"
        ):
            bad.decompose()

        for div in list(root.find_all("div")):
            if not div.parent:
                continue
            text = _clean_text(div.get_text(" ", strip=True))
            if text:
                continue
            if div.find(["img", "iframe", "video"]):
                continue
            classes = str(div.get("class") or "")
            if "easy-footnote" in classes or not classes.strip() or "wp-block" in classes:
                div.decompose()

        for el in list(
            root.find_all(["p", "div", "span", "li", "h1", "h2", "h3", "h4", "h5", "h6"])
        ):
            if not el.parent:
                continue
            text = _clean_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _MAXBUTTON_RE.match(text):
                el.decompose()
                continue
            if _NAV_TEXT_RE.match(text) and len(text) <= 60:
                el.decompose()
                continue
            if len(text) <= 350 and _PROMO_RE.search(text):
                el.decompose()
                continue
            if len(text) <= 300 and re.search(
                r"\b(?:read\s+(?:this|it)\s+(?:on|at)|if\s+you(?:'re|\s+are)\s+reading\s+this)\b",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
                continue

        for a in list(root.find_all("a", href=True)):
            if not a.parent:
                continue
            text = _clean_text(a.get_text(" ", strip=True))
            raw_href = a.get("href")
            href = str(raw_href or "")
            if not text:
                continue
            if _NAV_TEXT_RE.match(text):
                parent = a.parent
                a.decompose()
                if (
                    parent
                    and parent.parent
                    and parent.name == "p"
                    and not _clean_text(parent.get_text(" ", strip=True))
                    and not parent.find(["img", "iframe"])
                ):
                    parent.decompose()
                continue
            if re.search(r"-toc/?(?:#.*)?$", href) and len(text) <= 80:
                parent = a.parent
                a.decompose()
                if (
                    parent
                    and parent.parent
                    and parent.name == "p"
                    and not _clean_text(parent.get_text(" ", strip=True))
                    and not parent.find(["img", "iframe"])
                ):
                    parent.decompose()

        for p in list(root.find_all("p")):
            if not p.parent:
                continue
            if _clean_text(p.get_text(" ", strip=True)):
                continue
            if p.find(["img", "iframe", "hr", "video", "audio"]):
                continue
            p.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)

        if soup.select_one("form.post-password-form, input[name='post_password']"):
            raise LNException(f"Password-protected chapter: {chapter.url}")

        root = self._page_content(soup)
        if not root:
            raise LNException(f"No chapter body found: {chapter.url}")

        self._clean_body(root)

        body = self.cleaner.extract_contents(root)
        if not body or not _clean_text(self.scraper.make_soup(body).get_text(" ", strip=True)):
            raise LNException(f"Empty chapter body after cleaning: {chapter.url}")
        chapter.body = body
