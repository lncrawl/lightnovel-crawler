"""Mochiguma Translations (mochiguma.com) - English fan translations of
Japanese novels, hosted on a static Astro site.

Catalog from /works/; each work page lists chapter links, and chapter bodies
are read from the static HTML pages.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_WORKS_PATH = "/works/"

# Chapter links: /works/<slug>/<chapter-seg> (exactly one extra segment).
_CHAPTER_HREF_RE = re.compile(r"^/works/([^/]+)/([^/]+)/?$")

# Site-wide MTL keywords (per-novel scan).
_MTL_RE = re.compile(
    r"(?i)\b(?:mtl|machine[ -]?translat\w*|ai[ -]?translat\w*"
    r"|google\s+translate|deepl|chatgpt|\bgpt\b|edited\s+mtl|raw\s+mtl)\b"
)

# Synopsis cleanup.
_IMAGE_NOTE_RE = re.compile(
    r"(?i)^\s*\(?\s*(?:took\s+this\s+(?:image|photo|art|cover)"
    r"|(?:cover|image|photo|art)(?:\s+art)?\s+taken\s+from"
    r"|image\s+(?:credit|source)\s*:)"
)
_SYNOPSIS_STOP_RE = re.compile(
    r"(?i)^(?:author|status|illustrator|title|translator|synopsis|genre|tags?"
    r"|original\s+language|chapters?|episodes?)\s*[:：]"
)
_SPINOFF_LABEL_RE = re.compile(r"(?i)^(?:sequel|prequel|spin[\s-]?off)\s*[:：]")
_SPOILER_RE = re.compile(r"(?i)^(?:spoilers?|translator(?:'s)?\s+synopsis)\b")

# Promo / nav / watermark lines in chapter bodies.
_PROMO_RE = re.compile(
    r"(?i)(?:patreon\.com|ko-?fi\.com|buymeacoffee\.com|paypal\.me"
    r"|discord\.gg|discord\.com/invite"
    r"|join\s+(?:our|my|the)\s+discord"
    r"|support\s+(?:me|us)\s+on\s+(?:patreon|ko-?fi)"
    r"|read\s+(?:more\s+than\s+\d+|ahead|early\s+access)"
    r"|check\s+out\s+my\s+other"
    r"|if\s+you(?:'re| are)\s+reading\s+this\s+(?:on|at|somewhere)"
    r"|read\s+(?:this|it)\s+(?:at|on)\s+\S+\.(?:com|net|org|site|me|io)"
    r"|originally\s+(?:posted|translated)\s+(?:at|on)\s+)"
)

_NAV_TEXT_RE = re.compile(
    r"(?i)^(?:prev(?:ious)?(?:\s+(?:chapter|part|episode))?"
    r"|next(?:\s+(?:chapter|part|episode))?"
    r"|table\s+of\s+contents?|toc|index|home|back\s+to\s+(?:toc|index))\s*$"
)


def _clean_text(value: str) -> str:
    text = " ".join(unescape(value or "").split())
    # Fix spacing artifacts from inline-tag joins (e.g. "<em>x</em>." -> "x .").
    return re.sub(r"\s+([.,!?;:])", r"\1", text)


def _attr_str(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return ""


def _attr_list(value: object) -> List[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        return value.split()
    return []


def _is_image_note(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if _IMAGE_NOTE_RE.search(t):
        return True
    # Parenthesized short image-credit line.
    if t.startswith("(") and t.endswith(")") and len(t) <= 160:
        low = t.lower()
        if any(
            k in low
            for k in (
                "image from",
                "art from",
                "cover from",
                "photo from",
                "taken from",
            )
        ):
            return True
    return False


def _is_promo_text(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    return bool(_PROMO_RE.search(t))


def _is_nav_text(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    return bool(_NAV_TEXT_RE.match(t))


class MochigumaCrawler(SoupTemplate):
    base_url = ["https://mochiguma.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        # Preserve anchor hrefs (e.g. footnote refs) when cleaning chapter bodies.
        self.cleaner.whitelist_attributes.add("href")
        self._catalog_records_cache: Optional[List[Dict[str, Any]]] = None

    # -- url helpers --------------------------------------------------- #

    def _work_slug(self, url: str) -> Optional[str]:
        path = urlparse(unescape(url or "")).path
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "works":
            return parts[1]
        return None

    def _chapter_seg(self, url: str) -> Optional[str]:
        path = urlparse(unescape(url or "")).path
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 3 and parts[0] == "works":
            return parts[2]
        return None

    def _novel_url_for_slug(self, slug: str) -> str:
        return f"{self.scraper.origin}works/{slug}/"

    def _is_same_work_chapter(self, href: str, slug: str) -> Optional[str]:
        """Return chapter segment if href is a chapter link for slug."""
        if not href:
            return None
        origin = self.scraper.origin
        abs_url = urljoin(origin, href)
        parsed = urlparse(abs_url)
        netloc = urlparse(origin).netloc.lower()
        if parsed.netloc and parsed.netloc.lower() not in {netloc, "www." + netloc}:
            return None
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 3 and parts[0] == "works" and parts[1] == slug:
            return parts[2]
        return None

    # -- parsing ------------------------------------------------------- #

    def _page_title(self, soup: PageSoup) -> str:
        h2 = soup.find("h2")
        if h2:
            title = _clean_text(h2.get_text(" ", strip=True))
            if title:
                return title
        title_tag = soup.find("title")
        if title_tag:
            return _clean_text(title_tag.get_text(" ", strip=True))
        return ""

    def _extract_cover(self, soup: PageSoup) -> Optional[str]:
        # Prefer the synopsis-area image.
        for sel in (
            "div.h-auto img[src]",
            "div.max-w-225 img[src]",
            "section img[src]",
        ):
            img = soup.select_one(sel)
            if not img:
                continue
            src = _attr_str(img.get("src")).strip()
            if not src:
                continue
            # Skip obvious non-cover assets.
            lower = src.lower()
            if any(
                k in lower
                for k in (
                    "logo",
                    "icon",
                    "avatar",
                    "favicon",
                    "placeholder",
                    "donat",
                    "kofi",
                    "ko-fi",
                    "paypal",
                    "gravatar",
                    "pixel",
                    "firework",
                )
            ):
                continue
            return self.absolute_url(src)
        return None

    def _extract_synopsis(self, soup: PageSoup, novel_title: str) -> str:
        container = soup.select_one("div.h-auto.overflow-hidden")
        if not container:
            container = soup.select_one("div.max-w-225")
        if not container:
            return ""

        # Collect paragraphs in order, skipping images.
        paras: List[str] = []
        for p in container.find_all("p"):
            text = _clean_text(p.get_text(" ", strip=True))
            if not text:
                continue
            if _is_image_note(text):
                continue
            if _SPOILER_RE.match(text):
                break
            if _SYNOPSIS_STOP_RE.match(text):
                break
            if _SPINOFF_LABEL_RE.match(text):
                continue
            paras.append(text)

        # Fallback: if no <p> tags yielded anything, use container text minus image.
        if not paras:
            for img in container.find_all("img"):
                img.decompose()
            raw = _clean_text(container.get_text(" ", strip=True))
            if raw and not _is_image_note(raw):
                paras = [raw]

        # Clean title echo at start.
        if novel_title and paras:
            first = paras[0]
            if first.lower() == novel_title.lower():
                paras = paras[1:]
            elif first.lower().startswith(novel_title.lower() + " "):
                trimmed = first[len(novel_title) :].strip(" -:–—")
                paras[0] = trimmed if trimmed else ""
                paras = [p for p in paras if p]

        # Remove duplicate consecutive paragraphs.
        deduped: List[str] = []
        for para in paras:
            if not para:
                continue
            if deduped and deduped[-1] == para:
                continue
            deduped.append(para)
        return "\n\n".join(deduped).strip()

    def _extract_chapters(self, soup: PageSoup, slug: str) -> List[Any]:
        """Return [(url, title), ...] in reading order."""
        items: List[Any] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = _attr_str(a.get("href")).strip()
            seg = self._is_same_work_chapter(href, slug)
            if not seg:
                continue
            url = self._novel_url_for_slug(slug).rstrip("/") + "/" + seg
            key = url.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            title = _clean_text(a.get_text(" ", strip=True))
            items.append((url, title))
        return items

    def _is_mtl_page(self, soup: PageSoup) -> bool:
        text = soup.get_text(" ", strip=True)
        return bool(_MTL_RE.search(text))

    def _parse_work_page(self, soup: PageSoup, url: str) -> Dict[str, Any]:
        slug = self._work_slug(url) or ""
        title = self._page_title(soup)
        cover = self._extract_cover(soup)
        synopsis = self._extract_synopsis(soup, title)
        chapters = self._extract_chapters(soup, slug)
        has_mtl = self._is_mtl_page(soup)
        return {
            "slug": slug,
            "title": title,
            "url": self._novel_url_for_slug(slug) if slug else url,
            "cover": cover,
            "synopsis": synopsis,
            "chapters": chapters,
            "chapter_count": len(chapters),
            "has_mtl": has_mtl,
        }

    # -- catalog ------------------------------------------------------- #

    def _download_catalog(self) -> List[Dict[str, Any]]:
        works_url = urljoin(self.scraper.origin, _WORKS_PATH)
        soup = self.scraper.get_soup(works_url)

        slugs: List[str] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = _attr_str(a.get("href")).strip()
            abs_url = urljoin(self.scraper.origin, href)
            slug = self._work_slug(abs_url)
            if not slug:
                continue
            # Only direct work links (/works/<slug>/), not chapter links.
            if self._chapter_seg(abs_url) is not None:
                continue
            if slug in seen:
                continue
            seen.add(slug)
            slugs.append(slug)

        if not slugs:
            raise LNException("No works found on mochiguma.com works page")

        records: List[Dict[str, Any]] = []
        for slug in slugs:
            novel_url = self._novel_url_for_slug(slug)
            page_soup = self.scraper.get_soup(novel_url)
            info = self._parse_work_page(page_soup, novel_url)
            title = str(info.get("title") or slug)
            chapter_count = int(info.get("chapter_count") or 0)
            has_mtl = bool(info.get("has_mtl"))
            # Exclude MTL novels and 0-resolvable / 1-chapter lone teasers.
            if has_mtl:
                logger.info("Excluding MTL novel from catalog: %s", title)
                continue
            if chapter_count < 2:
                logger.info(
                    "Excluding low-chapter novel from catalog (%d): %s",
                    chapter_count,
                    title,
                )
                continue
            records.append(
                {
                    "title": title,
                    "url": str(info.get("url") or novel_url),
                    "slug": slug,
                    "chapter_count": chapter_count,
                    "cover": info.get("cover") or "",
                }
            )

        if len(records) < 5:
            raise LNException(
                f"Catalog implausibly small ({len(records)} novels from {len(slugs)} works)"
            )

        return records

    def _catalog_records(self) -> List[Dict[str, Any]]:
        cached = getattr(self, "_catalog_records_cache", None)
        if cached is not None:
            return cached
        try:
            records = self._download_catalog()
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"Catalog not available: {e}") from e
        self._catalog_records_cache = records
        return records

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        """Search the works catalog by title (no on-site search)."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        out: List[SearchResult] = []
        for rec in self._catalog_records():
            title = str(rec.get("title") or "")
            if needle not in title.lower():
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=str(rec.get("url") or ""),
                    info=f"{rec.get('chapter_count', 0)} chapters",
                )
            )
        return out

    # -- novel --------------------------------------------------------- #

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        slug = self._work_slug(novel.url)
        if not slug:
            raise LNException(f"No mochiguma work slug in URL: {novel.url}")
        novel.url = self._novel_url_for_slug(slug)
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        slug = self._work_slug(novel.url) or ""
        title = self._page_title(soup)
        if not title:
            title = slug.replace("-", " ").strip().title()
        novel.title = title

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = self._extract_cover(soup)
        if cover:
            novel.cover_url = str(cover)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = self._extract_synopsis(soup, novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = ""

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = []

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        novel.status = NovelStatus.unknown.value

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        if self._is_mtl_page(soup):
            novel.is_mtl = True

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        slug = self._work_slug(novel.url) or ""
        chapters = list(self._extract_chapters(soup, slug))
        if not chapters:
            raise LNException(f"No chapters found for {novel.url}")
        volume = novel.add_volume(id=1, title="Volume 1")
        for idx, (url, ch_title) in enumerate(chapters, start=1):
            novel.add_chapter(
                id=idx,
                volume=volume.id,
                url=self.absolute_url(url),
                title=ch_title,
            )

    # -- chapter ------------------------------------------------------- #

    def _is_promo_element(self, el: PageSoup) -> bool:
        text = _clean_text(el.get_text(" ", strip=True))
        if not text:
            # Empty element containing only promo images/links.
            if el.name in {"div", "p"}:
                imgs = el.find_all("img")
                links = el.find_all("a", href=True)
                if imgs or links:
                    for a in links:
                        href = _attr_str(a.get("href")).lower()
                        if any(
                            k in href
                            for k in (
                                "patreon",
                                "ko-fi",
                                "kofi",
                                "discord",
                                "paypal",
                                "buymeacoffee",
                            )
                        ):
                            return True
                    for img in imgs:
                        src = _attr_str(img.get("src")).lower()
                        if any(
                            k in src
                            for k in (
                                "patreon",
                                "ko-fi",
                                "kofi",
                                "discord",
                                "paypal",
                                "donat",
                            )
                        ):
                            return True
            return False
        if _is_nav_text(text):
            return True
        return bool(_is_promo_text(text) and len(text) <= 400)

    def _clean_body(self, body: PageSoup) -> None:
        # Remove obvious non-content tags.
        for tag in body.select(
            "script, style, iframe, form, noscript, nav, button, input, textarea"
        ):
            tag.decompose()

        # Remove promo/nav paragraphs and divs.
        for el in list(body.find_all(["p", "div", "aside", "section"])):
            if not el.parent:
                continue
            # Keep footnotes section.
            classes = _attr_list(el.get("class"))
            el_id = _attr_str(el.get("id")).lower()
            if "footnotes" in classes or el_id == "footnotes":
                continue
            if self._is_promo_element(el):
                if el.name == "section":
                    continue
                if el.name == "div":
                    own_text = _clean_text(el.get_text(" ", strip=True))
                    if len(own_text) > 500:
                        continue
                el.decompose()

        # Remove nav/promo headings (but keep real content headings).
        for h in list(body.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])):
            if not h.parent:
                continue
            text = _clean_text(h.get_text(" ", strip=True))
            if not text:
                continue
            classes = _attr_list(h.get("class"))
            if "sr-only" in classes:
                continue
            if _is_nav_text(text):
                h.decompose()
                continue
            if _is_promo_text(text) and len(text) <= 200:
                h.decompose()

        # Remove off-site promo images (small/tracking) and promo links.
        for img in list(body.find_all("img")):
            src = _attr_str(img.get("src")).lower()
            if not src:
                continue
            if any(
                k in src
                for k in (
                    "patreon",
                    "ko-fi",
                    "kofi",
                    "discord",
                    "buymeacoffee",
                    "paypal",
                    "donat",
                    "gravatar",
                    "pixel",
                    "tracking",
                    "statcounter",
                    "google-analytics",
                )
            ):
                img.decompose()

        # Remove empty anchors that were nav.
        for a in list(body.find_all("a")):
            if not a.parent:
                continue
            text = _clean_text(a.get_text(" ", strip=True))
            href = _attr_str(a.get("href")).lower()
            if _is_nav_text(text):
                parent = a.parent
                a.decompose()
                if (
                    parent.name in {"p", "div"}
                    and not _clean_text(parent.get_text(" ", strip=True))
                    and not parent.find("img")
                ):
                    parent.decompose()
                continue
            if _is_promo_text(text) and len(text) <= 200:
                a.decompose()
                continue
            if any(
                k in href for k in ("patreon.com", "ko-fi.com", "discord.gg", "buymeacoffee.com")
            ):
                a.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.border-t-2.border-white")
        if not body:
            body = soup.select_one("main section") or soup.select_one("article")
        if not body:
            raise LNException(f"No chapter body found: {chapter.url}")

        self._clean_body(body)
        self.cleaner.clean_contents(body)

        for img in body.select("img[src]"):
            img.attrs = {**img.attrs, "src": self.absolute_url(str(img.get("src")))}
        for a in body.select("a[href]"):
            href = _attr_str(a.get("href")).strip()
            if href and not href.startswith("#"):
                a.attrs = {**a.attrs, "href": self.absolute_url(href)}

        content = body.inner_html.strip()
        if not content:
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = content
