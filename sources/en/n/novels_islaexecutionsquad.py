"""Isla Execution Squad Novels (novels.islaexecutionsquad.com) - English fan
translations of Japanese light novels.

Self-hosted WordPress site. Novel hub pages list volume sub-pages or a direct
chapter query loop; volume pages list chapter posts in reading order via the
WP block query loop. Chapter bodies are standard WP post content.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_NON_NOVEL_SLUGS = {
    "",
    "about",
    "copyright",
    "privacy-policy",
    "wp-admin",
    "feed",
}

_THUMB_RE = re.compile(r"-\d+x\d+(?=\.[a-zA-Z0-9]+(?:[?#].*)?$)")
_SITE_SUFFIX_RE = re.compile(r"\s*[|–—-]\s*Isla Execution Squad Novels\s*$", re.IGNORECASE)
_BYLINE_RE = re.compile(
    r"^(?P<role>Authored|Adapted|Written|Translated|Proofread|Compiled(?:\s+and\s+redrawn)?|Redrawn|Edited)"
    r"\s+by\s+(?P<who>.+?)\s*$",
    re.IGNORECASE,
)
_DATE_RANGE_RE = re.compile(r"\s+(?:from|in)\s+.+$", re.IGNORECASE)
_PRESENT_RE = re.compile(r"\b(?:present|ongoing|current)\b", re.IGNORECASE)
_ENDED_RANGE_RE = re.compile(
    r"\b(?:from\s+.+\s+[–—-]\s+.+\d{4}|from\s+\w+\s*[–—-]\s*\w+\s+\d{4})\b",
    re.IGNORECASE,
)
_COMPLETED_RE = re.compile(r"\b(?:completed|finished|ended)\b", re.IGNORECASE)
_CANCELLED_RE = re.compile(
    r"\b(?:dropped|discontinued|will\s+not\s+be\s+continued|cancel+ed)\b",
    re.IGNORECASE,
)
_MTL_RE = re.compile(
    r"\b(?:MTL|machine[\s-]*translat\w*|AI[\s-]*translat\w*|google\s+translate"
    r"|DeepL|ChatGPT|\bGPT\b|edited\s+MTL|raw\s+MTL)\b",
    re.IGNORECASE,
)
_PROMO_RE = re.compile(
    r"patreon\.com|ko-?fi\.com|buymeacoffee\.com|paypal\.me"
    r"|discord\.gg|discord\.com/invite|discord\s+channel"
    r"|join\s+(?:our|the|my)\s+discord"
    r"|become\s+(?:a\s+|my\s+)?patron"
    r"|check\s+out\s+my\s+other\b[^.!\n]{0,120}\b(?:project|novel|work|series|translation)s?\b"
    r"|read\s+more\s+than\s+\d+\s+(?:translated\s+)?chapters?\b"
    r"|read\s+(?:the\s+)?advance[d]?\s+chapters?\b"
    r"|if\s+you(?:'re| are)\s+reading\s+this\s+(?:on|at|somewhere)"
    r"|read\s+(?:this|it)\s+(?:at|on)\s+\S+\.(?:com|net|org|site|me|io)"
    r"|originally\s+(?:posted|translated)\s+(?:at|on)\s+",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|toc|"
    r"table\s+of\s+contents?|home|index|back\s+to\s+index)\s*$",
    re.IGNORECASE,
)
_JUNK_IMG_RE = re.compile(
    r"gravatar\.com|pixel\.wp\.com|facebook\.com/tr|google-analytics"
    r"|doubleclick|/pixel\.|/tracking\.|data:image/gif"
    r"|ko-fi\.com|buymeacoffee|patreon|discord",
    re.IGNORECASE,
)
_BANNER_NAME_RE = re.compile(r"banner", re.IGNORECASE)
_DOWNLOAD_LINE_RE = re.compile(
    r"^(?:free\s+)?(?:mega\s+)?downloads?\b|^download\s+(?:epub|pdf)\b",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:authored|adapted|written|translated|proofread|compiled|redrawn|edited)\s+by\b"
    r"|^(?:illustrator|status|translator|editor|genre|tags?|author|original\s+language|source)\s*:",
    re.IGNORECASE,
)
_IMAGE_NOTE_RE = re.compile(
    r"^(?:\*?\s*(?:image|photo|art|cover)\s+(?:taken|from)\b"
    r"|\*?\s*took\s+this\s+(?:image|photo|art|cover)\b)",
    re.IGNORECASE,
)
_SPOILER_LABEL_RE = re.compile(r"^(?:spoilers?|synopsis)\s*[:\-]", re.IGNORECASE)
_SPINOFF_RE = re.compile(r"^(?:sequel|prequel|spin-?off)\s*:", re.IGNORECASE)


def _clean_text(text: str) -> str:
    return " ".join(unescape(text or "").split()).strip()


def _norm_url(url: str) -> str:
    url = (url or "").split("?")[0].split("#")[0].strip()
    if url and not url.endswith("/"):
        url += "/"
    return url


def _same_site(url: str, home: str) -> bool:
    host = urlparse(url).netloc.lower()
    if not host:
        return True
    home_host = urlparse(home).netloc.lower()
    return host == home_host or host == "www." + home_host or ("www." + host) == home_host


def _slug_path(url: str) -> str:
    return urlparse(url).path.strip("/")


def _is_junk_chapter_url(url: str) -> bool:
    path = _slug_path(url).lower()
    if not path:
        return True
    return path in _NON_NOVEL_SLUGS


def _fullsize_cover(url: str) -> str:
    if not url:
        return ""
    return _THUMB_RE.sub("", url)


def _extract_byline_name(text: str) -> str:
    match = _BYLINE_RE.match(text.strip())
    if not match:
        return ""
    who = match.group("who").strip()
    # strip trailing date range / year info
    who = _DATE_RANGE_RE.sub("", who).strip(" -–—:,")
    # strip trailing parenthetical notes
    who = re.sub(r"\s*\([^)]*\)\s*$", "", who).strip()
    return " ".join(who.split())


def _status_from_lines(lines: List[str]) -> NovelStatus:
    # Prefer explicit translation-line signals.
    for line in lines:
        low = line.lower()
        if not low.startswith(("translated by", "translation")):
            continue
        if _CANCELLED_RE.search(line):
            return NovelStatus.cancelled
        if _PRESENT_RE.search(line):
            return NovelStatus.ongoing
        if _COMPLETED_RE.search(line):
            return NovelStatus.completed
        if _ENDED_RANGE_RE.search(line):
            return NovelStatus.completed
    # Fallback: explicit status words anywhere in meta lines.
    for line in lines:
        if _CANCELLED_RE.search(line):
            return NovelStatus.cancelled
        if _COMPLETED_RE.search(line):
            return NovelStatus.completed
    return NovelStatus.unknown


def _is_mtl_text(text: str) -> bool:
    return bool(_MTL_RE.search(text or ""))


def _is_promo_text(text: str) -> bool:
    return bool(_PROMO_RE.search(text or ""))


def _is_nav_text(text: str) -> bool:
    return bool(_NAV_TEXT_RE.match((text or "").strip()))


class IslaExecutionSquadCrawler(SoupTemplate):
    base_url = ["https://novels.islaexecutionsquad.com/"]
    has_mtl = False
    language = "en"
    can_search = True
    request_rate_limit = 1

    chapter_body_selector = ".entry-content"

    def initialize(self) -> None:
        self.cleaner.bad_tags.update({"nav", "aside", "form", "iframe"})
        self._catalog_records_cache: Optional[List[Dict[str, Any]]] = None

    # -- URL helpers --------------------------------------------------- #

    def _normalize_site_url(self, url: str) -> Optional[str]:
        url = unescape(url or "").strip()
        if not url:
            return None
        if url.startswith("//"):
            url = "https:" + url
        if url.startswith("/"):
            url = urljoin(self.scraper.origin, url)
        if url.startswith("http://"):
            url = "https://" + url[len("http://") :]
        if not _same_site(url, self.scraper.origin):
            return None
        return _norm_url(url)

    def _page_title(self, soup: PageSoup) -> str:
        og = soup.select_one('meta[property="og:title"]')
        raw = str(og.get("content") or "") if og else ""
        if not raw:
            title = soup.select_one("title")
            raw = title.get_text(" ", strip=True) if title else ""
        raw = _clean_text(raw)
        raw = _SITE_SUFFIX_RE.sub("", raw).strip()
        return raw

    # -- catalog ------------------------------------------------------- #

    def _extract_home_novel_urls(self) -> List[str]:
        soup = self.scraper.get_soup(self.scraper.origin)
        content = soup.select_one(".entry-content") or soup
        seen = set()
        out: List[str] = []
        for a in content.select("a[href]"):
            url = self._normalize_site_url(str(a.get("href") or ""))
            if not url:
                continue
            path = _slug_path(url)
            if not path or path.lower() in _NON_NOVEL_SLUGS:
                continue
            norm = _norm_url(url).lower()
            if norm in seen:
                continue
            seen.add(norm)
            out.append(url)
        return out

    def _count_query_loop_items(self, soup: PageSoup) -> int:
        content = soup.select_one(".entry-content") or soup
        items = content.select(".wp-block-query li.wp-block-post")
        if items:
            return len(items)
        links = content.select(".wp-block-query .wp-block-post-title a[href]")
        return len(links)

    def _extract_volume_page_links(self, soup: PageSoup) -> List[str]:
        content = soup.select_one(".entry-content")
        if not content:
            return []
        seen = set()
        out: List[str] = []
        for a in content.select("a[href]"):
            url = self._normalize_site_url(str(a.get("href") or ""))
            if not url:
                continue
            path = _slug_path(url)
            if not path or path.lower() in _NON_NOVEL_SLUGS:
                continue
            norm = _norm_url(url).lower()
            if norm in seen:
                continue
            seen.add(norm)
            out.append(url)
        return out

    def _chapter_count_for_novel_page(self, soup: PageSoup) -> int:
        count = self._count_query_loop_items(soup)
        if count > 0:
            return count
        total = 0
        for vol_url in self._extract_volume_page_links(soup):
            vol_soup = self.scraper.get_soup(vol_url)
            total += self._count_query_loop_items(vol_soup)
        return total

    def _build_catalog(self) -> List[Dict[str, Any]]:
        novel_urls = self._extract_home_novel_urls()
        if not novel_urls:
            raise LNException("No novel links found on Isla Execution Squad home page")

        out: List[Dict[str, Any]] = []
        for url in novel_urls:
            soup = self.scraper.get_soup(url)
            title = self._page_title(soup)
            if not title:
                continue
            chapter_count = self._chapter_count_for_novel_page(soup)
            page_text = soup.get_text(" ", strip=True)
            is_mtl = _is_mtl_text(page_text)
            status = self._extract_status_from_soup(soup)
            author, translator = self._extract_authors_from_soup(soup)
            out.append(
                {
                    "title": title,
                    "url": _norm_url(url),
                    "chapter_count": chapter_count,
                    "is_mtl": is_mtl,
                    "status": status.value if status else "unknown",
                    "author": author,
                    "translator": translator,
                }
            )

        if not out:
            raise LNException("Isla Execution Squad catalog is empty")
        if len(out) < 3:
            raise LNException(f"Isla Execution Squad catalog implausibly small ({len(out)} novels)")
        return out

    def _catalog_records(self) -> List[Dict[str, Any]]:
        cached = getattr(self, "_catalog_records_cache", None)
        if cached is not None:
            return cached
        try:
            records = self._build_catalog()
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"Catalog not available: {e}") from e
        self._catalog_records_cache = records
        return records

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        """Search the cached novel catalog by title (no on-site search)."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        records = self._catalog_records()
        out: List[SearchResult] = []
        for rec in records:
            if int(rec.get("chapter_count") or 0) < 2:
                continue
            if rec.get("is_mtl"):
                continue
            title = str(rec.get("title") or "")
            if needle not in title.lower():
                continue
            info = ""
            status = str(rec.get("status") or "")
            if status and status != "unknown":
                info = status.title()
            out.append(SearchResult(title=title, url=str(rec.get("url") or ""), info=info))
        return out[:50]

    # -- metadata extraction ------------------------------------------ #

    def _iter_content_blocks(self, soup: PageSoup) -> List[PageSoup]:
        content = soup.select_one(".entry-content")
        if not content:
            return []
        return content.children

    def _meta_lines(self, soup: PageSoup) -> List[str]:
        lines: List[str] = []
        for el in self._iter_content_blocks(soup):
            text = _clean_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _META_LINE_RE.match(text):
                lines.append(text)
        content = soup.select_one(".entry-content")
        if content:
            for p in content.select("p"):
                text = _clean_text(p.get_text(" ", strip=True))
                if text and _META_LINE_RE.match(text) and text not in lines:
                    lines.append(text)
        return lines

    def _extract_status_from_soup(self, soup: PageSoup) -> NovelStatus:
        return _status_from_lines(self._meta_lines(soup))

    def _extract_authors_from_soup(self, soup: PageSoup) -> Any:
        author = ""
        translator = ""
        for line in self._meta_lines(soup):
            match = _BYLINE_RE.match(line.strip())
            if not match:
                continue
            role = match.group("role").lower()
            name = _extract_byline_name(line)
            if not name:
                continue
            if role in ("authored", "adapted", "written"):
                if not author:
                    author = name
            elif role == "translated" and not translator:
                translator = name
        return author, translator

    def _extract_synopsis(self, soup: PageSoup, novel_title: str) -> str:
        content = soup.select_one(".entry-content")
        if not content:
            return ""
        title_norm = _clean_text(novel_title).casefold()
        paras: List[str] = []
        for el in self._iter_content_blocks(soup):
            classes = set(str(el.get("class") or "").split())
            if "wp-block-query" in classes or "wp-block-columns" in classes:
                break
            if "wp-block-separator" in classes or "wp-block-spacer" in classes:
                continue
            if "wp-block-cover" in classes:
                continue
            if el.select_one(".wp-block-query, .wp-block-post-template"):
                break
            text = _clean_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if title_norm and text.casefold() == title_norm:
                continue
            if _META_LINE_RE.match(text):
                break
            if _DOWNLOAD_LINE_RE.match(text):
                break
            if _IMAGE_NOTE_RE.match(text):
                continue
            if _SPINOFF_RE.match(text):
                continue
            if _SPOILER_LABEL_RE.match(text):
                break
            if _is_promo_text(text):
                continue
            if _is_nav_text(text):
                continue
            if re.fullmatch(r"(?:volume\s+\d+\s*(?:\([^)]*\))?\s*)+", text, re.IGNORECASE):
                continue
            if el.name == "div":
                if el.select("li.wp-block-post, .wp-block-query"):
                    break
                links = el.select("a[href]")
                if len(links) > 2:
                    if _DOWNLOAD_LINE_RE.search(text) or _META_LINE_RE.search(text):
                        break
                    continue
            paras.append(text)

        cleaned: List[str] = []
        for p in paras:
            if not p:
                continue
            if cleaned and cleaned[-1] == p:
                continue
            cleaned.append(p)
        return "\n\n".join(cleaned).strip()

    def _extract_cover(self, soup: PageSoup) -> Optional[str]:
        content = soup.select_one(".entry-content")
        if not content:
            return None

        def img_src(img: PageSoup) -> str:
            for attr in ("data-src", "data-lazy-src", "data-orig-file", "src"):
                val = str(img.get(attr) or "").strip()
                if not val or val.startswith("data:"):
                    continue
                return self.absolute_url(val)
            srcset = str(img.get("srcset") or img.get("data-srcset") or "").strip()
            if srcset:
                parts = [p.strip() for p in srcset.split(",") if p.strip()]
                if parts:
                    last = parts[-1].split()[0]
                    if last and not last.startswith("data:"):
                        return self.absolute_url(last)
            return ""

        def is_bad_cover(url: str) -> bool:
            low = url.lower()
            if not low:
                return True
            if "banner-1.png" in low:
                return True
            if _BANNER_NAME_RE.search(urlparse(low).path):
                return True
            return bool(_JUNK_IMG_RE.search(low))

        for img in content.select(".wp-block-columns a img, .wp-block-columns img"):
            src = img_src(img)
            if not src or is_bad_cover(src):
                continue
            return _fullsize_cover(src)

        for img in content.select("img"):
            if img.closest(".wp-block-query"):
                continue
            if img.closest(".wp-block-cover"):
                continue
            src = img_src(img)
            if not src or is_bad_cover(src):
                continue
            return _fullsize_cover(src)

        return None

    def _extract_volume_cover_map(self, soup: PageSoup) -> Dict[str, str]:
        """Map normalized volume page URL -> cover URL from hub page."""
        content = soup.select_one(".entry-content")
        if not content:
            return {}
        out: Dict[str, str] = {}
        for a in content.select("a[href]"):
            img = a.select_one("img")
            if not img:
                continue
            href = self._normalize_site_url(str(a.get("href") or ""))
            if not href:
                continue
            src = ""
            for attr in ("data-src", "data-lazy-src", "data-orig-file", "src"):
                val = str(img.get(attr) or "").strip()
                if not val or val.startswith("data:"):
                    continue
                src = self.absolute_url(val)
                break
            if not src:
                srcset = str(img.get("srcset") or img.get("data-srcset") or "").strip()
                if srcset:
                    parts = [p.strip() for p in srcset.split(",") if p.strip()]
                    if parts:
                        last = parts[-1].split()[0]
                        if last and not last.startswith("data:"):
                            src = self.absolute_url(last)
            if not src:
                continue
            low = src.lower()
            if "banner-1.png" in low or _BANNER_NAME_RE.search(urlparse(low).path):
                continue
            if _JUNK_IMG_RE.search(low):
                continue
            out[_norm_url(href).lower()] = _fullsize_cover(src)
        return out

    # -- chapter list extraction --------------------------------------- #

    def _extract_chapters_from_soup(self, soup: PageSoup) -> List[Any]:
        """Return [(title, url)] from a WP query-loop post list."""
        content = soup.select_one(".entry-content") or soup
        items = content.select(".wp-block-query li.wp-block-post")
        out: List[Any] = []
        seen = set()
        for item in items:
            a = item.select_one(".wp-block-post-title a[href]") or item.select_one("a[href]")
            if not a:
                continue
            href = self._normalize_site_url(str(a.get("href") or ""))
            if not href:
                continue
            norm = _norm_url(href).lower()
            if norm in seen:
                continue
            if _is_junk_chapter_url(href):
                continue
            title = _clean_text(a.get_text(" ", strip=True))
            if not title:
                slug = _slug_path(href)
                title = slug.replace("-", " ").strip() if slug else ""
            if not title:
                continue
            seen.add(norm)
            out.append((title, href))
        return out

    # -- SoupTemplate hooks -------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = self._page_title(soup)
        if not title:
            raise LNException("No novel title found")
        novel.title = title

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author, translator = self._extract_authors_from_soup(soup)
        novel.author = author
        if translator:
            novel.translators = [translator]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = self._extract_synopsis(soup, novel.title)
        if synopsis:
            novel.synopsis = synopsis

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = self._extract_cover(soup)
        if cover:
            novel.cover_url = cover

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = []

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        novel.status = self._extract_status_from_soup(soup).value

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        if _is_mtl_text(soup.get_text(" ", strip=True)):
            novel.is_mtl = True

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one(".entry-content")
        has_query = bool(content and content.select(".wp-block-query li.wp-block-post"))

        if has_query:
            chapters = self._extract_chapters_from_soup(soup)
            if not chapters:
                raise LNException("No chapters found")
            volume = novel.add_volume(id=1, title=novel.title)
            for title, url in chapters:
                novel.add_chapter(title=title, url=url, volume=volume.id)
            return

        volume_links = self._extract_volume_page_links(soup)
        if not volume_links:
            raise LNException("No chapters or volume pages found")

        cover_map = self._extract_volume_cover_map(soup)
        chapter_no = 0
        seen_chapters = set()

        for vol_index, vol_url in enumerate(volume_links, start=1):
            vol_soup = self.scraper.get_soup(vol_url)
            vol_title = self._page_title(vol_soup) or f"Volume {vol_index}"
            vol_chapters = self._extract_chapters_from_soup(vol_soup)
            if not vol_chapters:
                logger.debug("No chapters found on volume page %s", vol_url)
                continue
            vol_cover = cover_map.get(_norm_url(vol_url).lower())
            extra = {"cover_url": vol_cover} if vol_cover else {}
            volume = novel.add_volume(id=vol_index, title=vol_title, **extra)
            for title, url in vol_chapters:
                norm = _norm_url(url).lower()
                if norm in seen_chapters:
                    continue
                seen_chapters.add(norm)
                chapter_no += 1
                novel.add_chapter(
                    id=chapter_no,
                    title=title,
                    url=url,
                    volume=volume.id,
                )

        if not novel.chapters:
            raise LNException("No chapters found")

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return

        for tag in soup.select(
            "script, style, noscript, iframe, form, nav, aside, svg, "
            ".wp-block-spacer, .sharedaddy, .jp-relatedposts, "
            ".wp-block-post-navigation-link, .post-navigation, .nav-links"
        ):
            tag.decompose()

        for img in list(soup.select("img")):
            src = str(img.get("src") or "")
            if not src or src.startswith("data:"):
                img.decompose()
                continue
            if _JUNK_IMG_RE.search(src):
                img.decompose()
                continue
            img.attrs = {
                key: str(value)
                for key, value in img.attrs.items()
                if key in ("src", "alt", "title", "width", "height")
            }
            img.attrs = {**img.attrs, "src": self.absolute_url(src)}

        for el in list(soup.select("p, div, h1, h2, h3, h4, h5, h6, li, blockquote")):
            text = _clean_text(el.get_text(" ", strip=True))
            if not text and not el.select("img, figure, picture") and not el.select("hr"):
                el.decompose()
                continue
            if text and _is_nav_text(text):
                el.decompose()
                continue
            if text and _is_promo_text(text) and len(text) <= 500:
                el.decompose()
                continue
            if not text:
                links = el.select("a[href]")
                if links:
                    hrefs = " ".join(str(a.get("href") or "") for a in links)
                    if _PROMO_RE.search(hrefs):
                        el.decompose()
                        continue
            if (
                el.name in ("h1", "h2", "h3", "h4", "h5", "h6")
                and text
                and (_is_promo_text(text) or _is_nav_text(text))
            ):
                el.decompose()
                continue

        for el in list(soup.select("p, div")):
            if el.select("img, figure, picture, hr, iframe"):
                continue
            if _clean_text(el.get_text(" ", strip=True)):
                continue
            if el.name == "div" and el.find(True, recursive=False):
                continue
            el.decompose()

        chapter.body = self.cleaner.extract_contents(soup)
