"""Manlyflower Translations (manlyflower.com) — English fan translations of
Japanese novels and light novels, hosted on a self-hosted WordPress site.

Novels are WordPress pages arranged in a hierarchy under /projects/. A novel
page holds the synopsis and a table-of-contents linking to chapter pages
(children of that page). One-shot short stories are single leaf pages under a
short-stories container. Chapters are read from the page HTML; the WP REST API
is used to enumerate pages and to detect password-protected (locked) chapters.
Locked chapters are skipped. No server-side search; the catalog is discovered
from the WP pages tree.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlparse

from bs4 import Tag

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "manlyflower.com"
_SITE_NETLOCS = {_HOST, f"www.{_HOST}"}
_API = "https://manlyflower.com/wp-json/wp/v2/pages"
_MIN_CHAPTERS = (
    2  # exclude 0-resolvable novels; 1-chapter one-shots also excluded by this >=2 floor
)
_MAX_PAGE_PAGES = 5

# Slugs/titles that mark a page as a chapter-like child (not a novel/one-shot).
_CHAPTER_SLUG_RE = re.compile(
    r"(?i)(?:^|/)(?:chapter|part-\d|prologue|epilogue|afterword|illustration"
    r"|interlude|extra|side-story|episode|volume-\d+-)"
)
_CHAPTER_TITLE_RE = re.compile(
    r"(?i)^\s*(?:prologue|epilogue|afterword|illustration|interlude|extra"
    r"|side\s*story|episode\b|chapter\b|part\b|volume\b|book\b|last\s+episode\b)"
)

# Container/utility slugs directly under /projects/ or at top level.
_SKIP_SLUGS = {
    "projects",
    "about",
    "contact-me",
    "commissions",
    "miscellaneous",
}

# Metadata labels on novel pages.
_WRITTEN_BY_RE = re.compile(
    r"(?i)\bwritten\s+by\s+(.+?)(?=\s+(?:illustrated\s+by|novel\s+image\s+by"
    r"|published\s+(?:by|on)|translated\s+by|isbn\b)|\s*$)"
)
_ALT_TITLE_RE = re.compile(r"[「『](.+?)[」』]")

# Status / hold markers on a novel page.
_HIATUS_RE = re.compile(
    r"(?i)\b(?:translation\s+on\s+indefinite\s+hold|on\s+indefinite\s+hold"
    r"|on\s+hiatus|hiatus)\b"
)
_DROPPED_RE = re.compile(
    r"(?i)\b(?:dropped|discontinued|cancelled|canceled|will\s+not\s+be\s+continued)\b"
)
_COMPLETED_RE = re.compile(r"(?i)\b(?:completed|finished|ended)\b")

# MTL markers (site-wide scan / per-novel guard).
_MTL_RE = re.compile(
    r"(?i)\b(?:mtl|machine[\s-]*translat(?:ed|ion)?|ai[\s-]*translat(?:ed|ion)?"
    r"|google\s+translate|deepl|chatgpt|\bgpt\b|edited\s+mtl|raw\s+mtl)\b"
)

# Chapter body noise.
_NAV_TEXT_RE = re.compile(
    r"(?i)^(?:main\s+page|previous|prev|next|back|table\s+of\s+contents|toc|home|index)$"
)
_PROMO_RE = re.compile(
    r"(?i)(?:patreon\.com|ko-?fi\.com|buymeacoffee\.com|discord\.gg|discord\.com/invite"
    r"|join\s+(?:our|my|the)\s+discord|support\s+me\s+on|check\s+out\s+my\s+other"
    r"|read\s+more\s+than\s+\d+\s+(?:translated\s+)?chapters?"
    r"|if\s+you(?:'re| are)\s+reading\s+this\s+(?:on|at|somewhere)"
    r"|read\s+(?:this|it)\s+(?:at|on)\s+\S+\.(?:com|net|org|site|me|io))"
)
_WATERMARK_RE = re.compile(r"(?i)(?:read\s+(?:at|on)\s+manlyflower|manlyflower\s+translations?)")


def _clean_text(value: str) -> str:
    return " ".join(unescape(value or "").replace("\xa0", " ").split()).strip()


def _page_title(page: Dict[str, Any]) -> str:
    title = page.get("title")
    if isinstance(title, dict):
        title = title.get("rendered") or ""
    return _clean_text(str(title or ""))


def _is_site_url(url: str) -> bool:
    """True if *url* is relative or points to this site (http/https)."""
    url = (url or "").strip()
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme and scheme not in {"http", "https"}:
        return False
    netloc = (parsed.hostname or "").lower()
    if not netloc:
        return scheme in {"", "http", "https"}
    return netloc in _SITE_NETLOCS


def _norm_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url.rstrip("/")
    if not _is_site_url(url):
        return ""
    path = unquote(parsed.path or "").rstrip("/")
    return f"https://{_HOST}{path}/" if path else f"https://{_HOST}/"


def _slug_of(url: str) -> str:
    try:
        path = unquote(urlparse(url).path or "")
    except ValueError:
        path = url or ""
    return path.rstrip("/").rsplit("/", 1)[-1].lower()


def _is_chapter_like_page(page: Dict[str, Any]) -> bool:
    slug = str(page.get("slug") or "").lower()
    title = _page_title(page)
    if _CHAPTER_SLUG_RE.search(slug):
        return True
    return bool(_CHAPTER_TITLE_RE.search(title))


def _chapter_sort_key(page: Dict[str, Any]) -> Tuple[Any, ...]:
    """Sort child pages into reading order.

    Old Knight uses volume-0-chapter-1 ... volume-2-chapter-1; Goodbye Fairy
    uses prologue / part-1-chapter-1 / part-1-chapter-3. Fall back to menu_order
    then numeric tokens then title.
    """
    slug = str(page.get("slug") or "").lower()
    menu = int(page.get("menu_order") or 0)
    # Extract numeric groups (volume, chapter, part, trailing number).
    nums = [int(n) for n in re.findall(r"\d+", slug)]
    # Named positions that should sort before numbered chapters.
    if "prologue" in slug:
        kind = 0
    elif "epilogue" in slug:
        kind = 2
    elif "afterword" in slug:
        kind = 3
    elif "illustration" in slug:
        kind = 4
    else:
        kind = 1
    return (menu, kind if not nums else 1, nums, kind, slug)


class ManlyflowerCrawler(CrawlerTemplate):
    base_url = ["https://manlyflower.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {
                ".sharedaddy",
                ".jp-relatedposts",
                ".post-nav",
                ".page-links",
                ".wp-block-buttons",
                ".maxbutton",
                ".easy-footnotes-wrapper",
                "#comments",
                ".comments-area",
                ".sidebar-s1",
                ".sidebar-s2",
            }
        )
        self.cleaner.bad_tag_text_pairs.update(
            {
                "h1": re.compile(r"(?i)^(?:comments?|responses?)$"),
                "h2": re.compile(r"(?i)^(?:comments?|responses?|leave a reply)$"),
                "h3": re.compile(r"(?i)^(?:comments?|responses?|leave a reply)$"),
            }
        )

    # -- WP API -------------------------------------------------------- #

    def _fetch_all_pages(self) -> List[Dict[str, Any]]:
        pages: List[Dict[str, Any]] = []
        for page_no in range(1, _MAX_PAGE_PAGES + 1):
            data = self.scraper.get_json(
                _API,
                params={
                    "per_page": 100,
                    "page": page_no,
                    "_fields": "id,slug,link,parent,title,type,status,menu_order,content",
                },
            )
            if not isinstance(data, list) or not data:
                break
            # We only need content.protected, not the full rendered body.
            for item in data:
                content = item.get("content")
                if isinstance(content, dict):
                    item["content_protected"] = bool(content.get("protected"))
                    item.pop("content", None)
            pages.extend(data)
            if len(data) < 100:
                break
        else:
            logger.warning("Stopped after %d page batches: some pages not read", _MAX_PAGE_PAGES)
        return pages

    def _fetch_page_by_slug(self, slug: str, page_url: str = "") -> Optional[Dict[str, Any]]:
        data = self.scraper.get_json(
            _API,
            params={
                "slug": slug,
                "per_page": 20,
                "_fields": "id,slug,link,parent,title,type,status,menu_order,content",
            },
        )
        if not isinstance(data, list):
            return None
        items: List[Dict[str, Any]] = []
        for item in data:
            content = item.get("content")
            if isinstance(content, dict):
                item["content_protected"] = bool(content.get("protected"))
                item.pop("content", None)
            items.append(item)

        want = _norm_url(page_url) if page_url else ""
        if want:
            for item in items:
                if _norm_url(str(item.get("link") or "")) == want:
                    return item

        for item in items:
            if str(item.get("slug") or "") == slug:
                # If we didn't have a URL to match, prefer project pages.
                link = str(item.get("link") or "")
                if not want and "/projects/" in link:
                    return item

        for item in items:
            if str(item.get("slug") or "") == slug:
                return item
        return items[0] if items else None

    def _fetch_children(self, parent_id: int) -> List[Dict[str, Any]]:
        children: List[Dict[str, Any]] = []
        for page_no in range(1, _MAX_PAGE_PAGES + 1):
            data = self.scraper.get_json(
                _API,
                params={
                    "parent": parent_id,
                    "per_page": 100,
                    "page": page_no,
                    "_fields": "id,slug,link,parent,title,type,status,menu_order,content",
                },
            )
            if not isinstance(data, list) or not data:
                break
            for item in data:
                content = item.get("content")
                if isinstance(content, dict):
                    item["content_protected"] = bool(content.get("protected"))
                    item.pop("content", None)
            children.extend(data)
            if len(data) < 100:
                break
        return children

    # -- catalog ------------------------------------------------------- #

    def _is_novel_page(
        self,
        page: Dict[str, Any],
        children: Dict[int, List[Dict[str, Any]]],
    ) -> bool:
        kids = children.get(int(page["id"]), [])
        if len(kids) < _MIN_CHAPTERS:
            return False
        # Children must be leaves (no grandchildren) and mostly chapter-like.
        chapter_like = 0
        for kid in kids:
            if children.get(int(kid["id"])):
                # A child that itself has children means this is a container.
                return False
            if _is_chapter_like_page(kid):
                chapter_like += 1
        return chapter_like >= _MIN_CHAPTERS

    def _download_catalog(self) -> List[Dict[str, Any]]:
        pages = self._fetch_all_pages()
        if not pages:
            raise LNException("No pages returned while building catalog")

        children: Dict[int, List[Dict[str, Any]]] = {}
        for p in pages:
            parent = int(p.get("parent") or 0)
            children.setdefault(parent, []).append(p)

        # Find the /projects/ root.
        projects_root: Optional[int] = None
        for p in pages:
            if str(p.get("slug") or "") == "projects" and int(p.get("parent") or 0) == 0:
                projects_root = int(p["id"])
                break
        if projects_root is None:
            raise LNException("Projects root page not found")

        catalog: List[Dict[str, Any]] = []
        seen_urls: Set[str] = set()

        def add_novel(page: Dict[str, Any]) -> None:
            url = _norm_url(str(page.get("link") or ""))
            if not url or url in seen_urls:
                return
            # Exclude known non-novel slugs.
            slug = str(page.get("slug") or "").lower()
            if slug in _SKIP_SLUGS:
                return
            kids = children.get(int(page["id"]), [])
            # Count resolvable (non-protected) chapter-like children.
            resolvable = [
                k for k in kids if not k.get("content_protected") and _is_chapter_like_page(k)
            ]
            # Also allow pages where children are chapter-like even if some
            # are not strictly named "chapter" (e.g. extras) as long as >=2.
            if len(resolvable) < _MIN_CHAPTERS:
                # Try counting all non-protected leaf children.
                resolvable = [k for k in kids if not k.get("content_protected")]
            if len(resolvable) < _MIN_CHAPTERS:
                return
            seen_urls.add(url)
            catalog.append(
                {
                    "id": int(page["id"]),
                    "title": _page_title(page),
                    "url": url,
                    "slug": slug,
                }
            )

        def walk(parent_id: int) -> None:
            for page in children.get(parent_id, []):
                if self._is_novel_page(page, children):
                    add_novel(page)
                else:
                    # Container: recurse.
                    walk(int(page["id"]))

        walk(projects_root)

        if not catalog:
            raise LNException("No novels found while building catalog")

        return catalog

    def _catalog(self) -> List[Dict[str, Any]]:
        return self._download_catalog()

    # -- search --------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        if not query:
            return []
        needle = _clean_text(query).lower()
        if not needle:
            return []
        results: List[SearchResult] = []
        for item in self._catalog():
            title = str(item.get("title") or "")
            if needle not in title.lower():
                continue
            results.append(
                SearchResult(
                    title=title,
                    url=str(item.get("url") or ""),
                    info="Manlyflower Translations",
                )
            )
        return results

    # -- read_novel ---------------------------------------------------- #

    def _content_root(self, soup: PageSoup) -> PageSoup:
        for sel in (
            ".entry-inner",
            ".entry-content",
            "article .entry",
            "article",
            "main",
        ):
            el = soup.select_one(sel)
            if el:
                return el
        if soup.body:
            return soup.body
        return soup

    def _parse_metadata(self, root: PageSoup, page_url: str, novel: Novel) -> None:
        # Title
        h1 = root.select_one("h1")
        if not h1 and root.tag:
            prev = root.tag.find_previous("h1")
            if isinstance(prev, Tag):
                h1 = PageSoup(prev)
        title = _clean_text(h1.get_text(" ", strip=True) if h1 else "")
        if not title:
            # fall back to page slug
            title = _slug_of(page_url).replace("-", " ").title()
        novel.title = title

        # Cover: first content image
        for img in root.select("img"):
            src = self.absolute_url(
                img.get("data-src") or img.get("data-lazy-src") or img.get("src") or ""
            )
            if not src:
                continue
            if "wp-content/uploads/" not in src:
                continue
            if re.search(r"(?i)(?:logo|icon|avatar|placeholder|gravatar|pixel)", src):
                continue
            novel.cover_url = src
            break

        # Collect text blocks for metadata.
        # Look for Japanese alt title in 「...」 and author line.
        alt_titles: List[str] = []
        authors: List[str] = []
        synopsis_parts: List[str] = []
        in_synopsis = False
        saw_synopsis_heading = False
        status = NovelStatus.unknown

        for el in root.children:
            name = (el.name or "").lower()
            text = _clean_text(el.get_text(" ", strip=True))
            if not text and name != "img":
                continue

            # Skip obvious non-content
            classes = str(el.get("class") or "")
            if "sharedaddy" in classes or "jp-relatedposts" in classes:
                continue

            lower = text.lower()

            # Headings
            if name in {"h2", "h3", "h4", "h5", "h6"}:
                if "synopsis" in lower:
                    in_synopsis = True
                    saw_synopsis_heading = True
                    continue
                if "table of contents" in lower or lower == "toc":
                    in_synopsis = False
                    break
                if "download" in lower:
                    in_synopsis = False
                    break
                if in_synopsis:
                    # Another heading ends synopsis
                    in_synopsis = False
                continue

            # Detect status/hold markers anywhere in metadata area
            if _HIATUS_RE.search(text):
                status = NovelStatus.hiatus
            if _DROPPED_RE.search(text):
                status = NovelStatus.cancelled
            if (
                status == NovelStatus.unknown
                and _COMPLETED_RE.search(text)
                and len(text) < 120
                and re.match(r"(?i)^(?:status\s*:?\s*)?(?:completed|finished|ended)\b", text)
            ):
                status = NovelStatus.completed

            # Alt title from 「...」
            for m in _ALT_TITLE_RE.finditer(text):
                alt = _clean_text(m.group(1))
                if alt and alt not in alt_titles and alt.lower() != title.lower():
                    alt_titles.append(alt)

            # Author
            author_match = _WRITTEN_BY_RE.search(text)
            if author_match:
                raw_author = _clean_text(author_match.group(1))
                # Strip trailing noise like "Novel Image by ..." remnants
                raw_author = re.split(
                    r"(?i)\s+(?:novel\s+image|cover\s+image|image\s+by)\b",
                    raw_author,
                )[0].strip(" ,;")
                if raw_author and raw_author.lower() not in {"unknown", "n/a"}:
                    # May contain multiple authors separated by / or &
                    parts = re.split(r"\s*[/&]\s*|\s+and\s+", raw_author)
                    for part in parts:
                        part = _clean_text(part)
                        if part and part not in authors:
                            authors.append(part)

            # Synopsis collection
            if in_synopsis and name in {"p", "blockquote", "div"}:
                # Stop on TOC/download markers embedded in text
                if re.match(r"(?i)^(?:table\s+of\s+contents|downloads?)\s*:?\s*$", lower):
                    in_synopsis = False
                    continue
                if _MTL_RE.search(text) and len(text) < 200:
                    # MTL marker in synopsis/meta - record but do not block here
                    pass
                synopsis_parts.append(text)
                continue

            # If no explicit synopsis heading, don't guess aggressively.

        if not saw_synopsis_heading:
            # Fallback: do not guess synopsis.
            pass

        if authors:
            novel.author = ", ".join(authors)

        # de-dup alt titles
        seen_alt: Set[str] = set()
        for alt in alt_titles:
            k = alt.lower()
            if k in seen_alt or k == title.lower():
                continue
            seen_alt.add(k)
            novel.alternative_titles.append(alt)

        if synopsis_parts:
            filtered: List[str] = []
            for part in synopsis_parts:
                pl = part.lower().strip()
                if re.match(r"(?i)^\(translation\s+on\s+indefinite\s+hold\)$", part.strip()):
                    continue
                if re.match(r"(?i)^table\s+of\s+contents\s*:?\s*$", pl):
                    break
                if re.match(r"(?i)^downloads?\s*:?\s*$", pl):
                    break
                filtered.append(part)
            synopsis = "\n\n".join(filtered).strip()
            if synopsis:
                novel.synopsis = synopsis

        # Status: scan full visible text for explicit hold/drop markers.
        if status == NovelStatus.unknown:
            full_text = root.get_text("\n", strip=True)
            if _DROPPED_RE.search(full_text):
                status = NovelStatus.cancelled
            elif _HIATUS_RE.search(full_text):
                status = NovelStatus.hiatus
            elif re.search(r"(?im)^\s*status\s*:\s*(completed|finished|ended)\s*$", full_text):
                status = NovelStatus.completed

        novel.status = status.value

    def _parse_toc(self, root: PageSoup, page_url: str) -> List[Tuple[str, str, str]]:
        """Return list of (volume_name, chapter_title, chapter_url)."""
        # Find TOC heading
        toc_heading: Optional[PageSoup] = None
        for el in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
            if "table of contents" in _clean_text(el.get_text(" ", strip=True)).lower():
                toc_heading = el
                break

        entries: List[Tuple[str, str, str]] = []
        current_volume = ""
        volume_index = 0

        def next_volume_name() -> str:
            nonlocal volume_index
            volume_index += 1
            return f"Volume {volume_index}"

        if not toc_heading:
            # Fallback: collect all project links that look like chapter children
            seen_urls: Set[str] = set()
            for link in root.select("a[href]"):
                href = self.absolute_url(link.get("href") or "")
                if not href:
                    continue
                if not _is_site_url(href):
                    logger.debug("Skipping off-site TOC link: %s", href)
                    continue
                nu = _norm_url(href)
                if not nu.startswith(_norm_url(page_url)):
                    continue
                if nu == _norm_url(page_url):
                    continue
                if nu in seen_urls:
                    continue
                seen_urls.add(nu)
                link_text = _clean_text(link.get_text(" ", strip=True))
                if not link_text or _NAV_TEXT_RE.match(link_text):
                    continue
                if not current_volume:
                    current_volume = next_volume_name()
                entries.append((current_volume, link_text, nu))
            return entries

        # Walk elements after the TOC heading
        started = False
        raw_heading = toc_heading.tag
        for raw_node in raw_heading.next_elements if raw_heading else []:
            if not isinstance(raw_node, Tag):
                continue
            node = PageSoup(raw_node)
            # Only consider direct-ish elements in the content flow
            name = node.name.lower()

            # Stop conditions
            if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                heading_text = _clean_text(node.get_text(" ", strip=True)).lower()
                if "table of contents" in heading_text:
                    continue
                if "download" in heading_text:
                    break
                # Any other heading after TOC started ends the TOC
                if started:
                    break
                continue

            if name == "p":
                text = _clean_text(node.get_text(" ", strip=True))
                if not text:
                    continue
                # Skip hold/status notices
                if _HIATUS_RE.search(text) or re.match(r"(?i)^\(.*hold.*\)$", text.strip()):
                    continue
                # Skip navigation-like paragraphs
                if "maxbutton" in str(node):
                    continue
                # A short label like "Part 1 – ..." is a volume label.
                if (
                    started
                    and len(text) <= 120
                    and not text.endswith(".")
                    and re.match(r"(?i)^(?:part|volume|book|arc|section|act)\b", text)
                ):
                    current_volume = text
                    continue
                # If we haven't started and it's not a label, ignore
                continue

            if name == "ul" or name == "ol":
                # Only take top-level TOC lists (not nested inside li of another ul we handle)
                parent = node.parent
                if parent.name in {"li", "ul", "ol"}:
                    continue
                started = True
                # If no explicit volume name set for this group, assign one
                group_volume = ""
                # Accordion/details: use the summary as volume name.
                details = node.closest("details")
                if details:
                    summary = details.find("summary", recursive=False)
                    if summary:
                        group_volume = _clean_text(summary.get_text(" ", strip=True))
                if not group_volume:
                    group_volume = current_volume
                if not group_volume:
                    # Peek at first link to maybe derive volume from slug
                    first_link = node.find("a", href=True)
                    if first_link:
                        href = self.absolute_url(first_link.get("href") or "")
                        group_volume = self._volume_name_from_url(href, volume_index + 1)
                    else:
                        group_volume = next_volume_name()
                elif group_volume == current_volume:
                    # consume the explicit label so next unlabeled group gets a new name
                    current_volume = ""
                # If we derived a name, bump index
                if group_volume.startswith("Volume "):
                    try:
                        volume_index = max(volume_index, int(group_volume.split()[1]))
                    except (ValueError, IndexError):
                        volume_index += 1

                for li in node.find_all("li", recursive=False):
                    anchor = li.find("a", href=True)
                    if not anchor:
                        # No link = not published yet
                        continue
                    href = self.absolute_url(anchor.get("href") or "")
                    if not href:
                        continue
                    if not _is_site_url(href):
                        logger.debug("Skipping off-site TOC link: %s", href)
                        continue
                    nu = _norm_url(href)
                    if not nu.startswith(f"https://{_HOST}/"):
                        # Off-site / unnormalizable link: skip
                        continue
                    if "/projects/" not in nu:
                        continue
                    title = _clean_text(anchor.get_text(" ", strip=True))
                    if not title:
                        continue
                    if _NAV_TEXT_RE.match(title):
                        continue
                    entries.append((group_volume, title, nu))
                continue

            # Stop if we hit sidebar/widget markers
            classes = str(node.get("class") or "")
            if "sidebar" in classes or "widget" in classes:
                break

        # Deduplicate by URL keeping first
        seen_chapter_urls: Set[str] = set()
        deduped: List[Tuple[str, str, str]] = []
        for vol_name, title, chapter_url in entries:
            if chapter_url in seen_chapter_urls:
                continue
            seen_chapter_urls.add(chapter_url)
            deduped.append((vol_name, title, chapter_url))
        return deduped

    def _volume_name_from_url(self, url: str, fallback_index: int) -> str:
        slug = _slug_of(url)
        m = re.search(r"volume[_-]?(\d+)", slug)
        if m:
            num = int(m.group(1))
            # volume 0 is often a prologue volume on this site
            if num == 0:
                return "Volume 0"
            return f"Volume {num}"
        return f"Volume {fallback_index}"

    def read_novel(self, novel: Novel) -> None:
        url = novel.url
        soup = self.scraper.get_soup(url)
        root = self._content_root(soup)

        # If the h1 is outside the root, still use it.
        if not root.select_one("h1"):
            h1 = soup.select_one(".title-box h1, h1")
            if h1:
                # don't inject, just use in metadata
                pass

        # The h1 may be in .title-box outside .entry-inner.
        h1 = soup.select_one("h1")
        if h1 and not root.select_one("h1"):
            # Prepend a fake h1 context by setting title directly later
            pass

        # Parse metadata from the entry-inner
        self._parse_metadata(root, url, novel)
        # Prefer the page h1 (often outside .entry-inner in this theme)
        if h1:
            h1_text = _clean_text(h1.get_text(" ", strip=True))
            if h1_text:
                novel.title = h1_text

        # Parse TOC from HTML
        toc_entries = self._parse_toc(root, url)

        # Supplement with child pages from WP API (missing TOC entries).
        slug = _slug_of(url)
        child_pages: List[Dict[str, Any]] = []
        try:
            page = self._fetch_page_by_slug(slug, url) if slug else None
            if page and page.get("id") is not None:
                child_pages = self._fetch_children(int(page["id"]))
        except LNException as err:
            logger.debug("Could not fetch WP child pages for %s: %s", url, err)

        # Filter out protected chapters (WP password-protected pages).
        protected_urls = {
            _norm_url(str(c.get("link") or "")) for c in child_pages if c.get("content_protected")
        }
        if protected_urls:
            before = len(toc_entries)
            toc_entries = [
                (v, t, u) for v, t, u in toc_entries if _norm_url(u) not in protected_urls
            ]
            dropped = before - len(toc_entries)
            if dropped:
                logger.info("Skipped %d locked (password-protected) chapters", dropped)

        # Build a map of TOC urls
        toc_urls = {_norm_url(u) for _, _, u in toc_entries}

        # Add missing child pages that are chapter-like and not protected
        extra: List[Tuple[str, str, str]] = []
        for child in child_pages:
            if child.get("content_protected"):
                continue
            child_url = _norm_url(str(child.get("link") or ""))
            if not child_url or child_url in toc_urls:
                continue
            if not child_url.startswith(f"https://{_HOST}/projects/"):
                continue
            # Only add if it looks like a chapter or if the TOC already exists
            # (i.e. this is a novel page with chapters)
            if not _is_chapter_like_page(child) and toc_entries:
                # Skip non-chapter-like extras unless they look like real content
                title = _page_title(child)
                if not title:
                    continue
                # accept it as a chapter-like extra (afterword/illustration etc.)
            title = _page_title(child)
            if not title:
                continue
            # Infer volume: try to match by slug prefix to existing TOC entries
            vol = self._infer_volume_for_child(child, toc_entries)
            extra.append((vol, title, child_url))

        # Merge: keep TOC order, then append extras sorted by sort key
        merged = list(toc_entries)
        if extra:
            # Sort extras by their child page sort key
            child_by_url = {_norm_url(str(c.get("link") or "")): c for c in child_pages}
            extra.sort(
                key=lambda item: _chapter_sort_key(
                    child_by_url.get(_norm_url(item[2]), {"slug": _slug_of(item[2])})
                )
            )
            # Insert extras in position: try to place near same-volume entries
            for vol, title, ch_url in extra:
                if _norm_url(ch_url) in toc_urls:
                    continue
                # Find insertion point: after last entry of same volume
                insert_at = len(merged)
                for i, (v, _, _) in enumerate(merged):
                    if v == vol:
                        insert_at = i + 1
                merged.insert(insert_at, (vol, title, ch_url))
                toc_urls.add(_norm_url(ch_url))

        # If no TOC entries and no children, treat as one-shot
        if not merged:
            # One-shot: the page itself is the chapter
            # But only if it looks like a real story page (has content)
            body_text = root.get_text(" ", strip=True)
            if len(body_text) < 200:
                return
            # Avoid treating container pages as one-shots
            if child_pages:
                return
            chapter_url = _norm_url(url)
            novel.add_volume(id=1, title="Volume 1")
            novel.add_chapter(
                id=1,
                volume=1,
                url=chapter_url,
                title=novel.title or "Chapter 1",
            )
            return

        # Build volumes and chapters
        volume_ids: Dict[str, int] = {}

        for vol_name, ch_title, ch_url in merged:
            if vol_name not in volume_ids:
                vid = len(novel.volumes) + 1
                volume_ids[vol_name] = vid
                novel.add_volume(id=vid, title=vol_name)
            vid = volume_ids[vol_name]
            novel.add_chapter(
                volume=vid,
                url=ch_url,
                title=ch_title,
            )

    def _infer_volume_for_child(
        self,
        child: Dict[str, Any],
        toc_entries: List[Tuple[str, str, str]],
    ) -> str:
        child_slug = str(child.get("slug") or "").lower()
        # Match by volume/part number in slug
        m = re.search(r"(?:part|volume)[_-]?(\d+)", child_slug)
        if m:
            num = m.group(1)
            for vol_name, _, url in toc_entries:
                s = _slug_of(url).lower()
                m2 = re.search(r"(?:part|volume)[_-]?(\d+)", s)
                if m2 and m2.group(1) == num:
                    return vol_name
            # Also match by label text
            for vol_name, _, _ in toc_entries:
                if re.search(rf"(?i)\b(?:part|volume)\s*{re.escape(num)}\b", vol_name):
                    return vol_name
        # Fallback: last volume
        if toc_entries:
            return toc_entries[-1][0]
        return "Volume 1"

    # -- download_chapter ---------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        root = soup.select_one(".entry-inner")
        if not root:
            root = self._content_root(soup)

        # Detect password-protected WP pages.
        if soup.select_one("form.post-password-form, form[action*='postpass']"):
            raise LNException("Password-protected chapter")
        page_text = root.get_text(" ", strip=True)
        if (
            re.search(r"(?i)this content is password[- ]protected", page_text)
            and len(page_text) < 400
        ):
            raise LNException("Password-protected chapter")

        # Remove junk elements.
        for sel in (
            ".sharedaddy",
            ".jp-relatedposts",
            ".post-nav",
            ".page-links",
            ".wp-block-buttons",
            "#comments",
            ".comments-area",
            "script",
            "style",
            "noscript",
            "iframe",
            "form",
            "ins",
        ):
            for el in root.select(sel):
                el.decompose()

        # Remove nav paragraphs (maxbutton prev/next/main page).
        for el in list(root.find_all(["p", "div", "nav"])):
            if el.select("a.maxbutton, a[class*='maxbutton']"):
                # Only remove if it's essentially just nav
                text = _clean_text(el.get_text(" ", strip=True))
                if len(text) <= 80:
                    el.decompose()
                    continue
            # Text-only nav lines
            text = _clean_text(el.get_text(" ", strip=True))
            if text and len(text) <= 60 and _NAV_TEXT_RE.match(text):
                el.decompose()

        # Remove promo/watermark paragraphs.
        for el in list(root.find_all(["p", "div"])):
            text = _clean_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if (
                _PROMO_RE.search(text)
                and len(text) < 500
                and (
                    len(text) < 300
                    or re.search(r"(?i)^(?:support|join|check out|read more than)", text)
                )
            ):
                el.decompose()
                continue
            if _WATERMARK_RE.search(text) and len(text) < 300:
                el.decompose()

        # Remove trailing "Main Page" / nav-only paragraphs that survived.
        for el in list(root.find_all("p")):
            links = el.find_all("a")
            if not links:
                continue
            text = _clean_text(el.get_text(" ", strip=True))
            if len(text) <= 60 and re.fullmatch(
                r"(?i)[\s←→\-\u2013\u2014|]*(?:main\s+page|back|next|previous|prev)[\s←→\-\u2013\u2014|]*(?:(?:main\s+page|back|next|previous|prev)[\s←→\-\u2013\u2014|]*)*",
                text,
            ):
                el.decompose()

        root = self.cleaner.clean_contents(root)

        # Drop leading/trailing empty paragraphs
        for el in list(root.find_all("p")):
            if not _clean_text(el.get_text(" ", strip=True)) and not el.find("img"):
                # only remove if it's truly empty
                if not el.get_text(strip=True):
                    el.decompose()
            else:
                break

        chapter.body = "".join(str(child) for child in root.contents).strip()
