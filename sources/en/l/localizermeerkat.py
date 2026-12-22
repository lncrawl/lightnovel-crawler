"""localizermeerkat.github.io (Literature Localizer Meerkat) — English fan
translations of Japanese light novels, static WordPress export on GitHub Pages.

The queue host ``localizermeerkat.pages.dev`` redirects to
``localizermeerkat.github.io`` (identical bytes through the scraper), so the
github.io host is canonical and the pages.dev host is kept as an alias;
pasted pages.dev URLs are forced back to the canonical host. The home page
is the project list ("Project List :") and the catalog route. The site has
no search (no search form on the static export), so ``search`` filters the
catalog built from the home page.

Each novel page is one post made of per-volume sections: a ``VOLUME N``
heading (sometimes with a subtitle on the heading or the line after it),
the volume cover, an Amazon link, a ``SYPNOSIS:``/``Synopsis:`` block and a
``Chapter List :`` table of contents. Licensed-volume boilerplate ("Volume
N is licensed...", the Wayback PS) inside those blocks is dropped. A few
long novel posts are split over ``/<novel>/<n>/`` pages whose chapter lists
differ, so the numbered pages of the same post are merged by volume.

Novel-page TOCs lag the posts: the newest chapter of several novels is
missing from every TOC while linked from Recent Updates. ``read_novel``
therefore supplements the TOC from the ``/recent-updates/`` list (when that
list is unavailable the TOC alone is trusted). A recent post belongs to the novel
when its slug matches a digit-run template learned from the novel's own TOC
chapter URLs, and it is appended at the end of its volume.

In a chapter list, a parent entry ("Chapter 1", "Prologue", "Extra 1",
"Chapter 2.5", ...) is a heading: its link may point to a Ko-fi bundle post
or be plain text, and the "part M" links under it are the actual chapter
posts. Every on-site part post (and every on-site single-post parent) is a
chapter titled "<parent> Part <M>", so the shared numbering parser reads
the parent's chapter number. Chapters hosted off-site (Ko-fi bundles and
their not-yet-free parts) are not read. Illustration links are galleries,
not text chapters, and are skipped. Sampled on-site chapters are complete
free text; 13 of the 26 novels have at least 80% of their part posts on
site. No author, translator, status, genre or tag field is shown on the
novel pages, so none is invented.

Chapter bodies are ``.entry-content``: the story may be a few giant
paragraphs separated by ``<br>`` runs (the cleaner re-paragraphs them) with
a "READ THE ORIGINAL TRANSLATION AT ..." watermark paragraph in the middle
of the text, and ends with site chrome (a friend's-novel promo, the
request-page plug, a Table-of-Contents/Next table and the Ko-fi support
block), which is cut from the first chrome paragraph on. Sampled bodies
(early and late chapters of three novels) are human translations: no MTL
disclosure and coherent translator-voiced prose throughout.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# /recent-updates/ is used instead of the home page's Recent Updates widget
# (capped at 10 posts, so a TOC lagging by more than the newest 10 posts
# would fall off it): page 1 plus the next sequential page it links, up
# to this cap (never a far pagination jump such as /page/117/).
_MAX_RECENT_PAGES = 5
_RECENT_PATH = "/recent-updates/"
_SITE_HOSTS = frozenset(("localizermeerkat.github.io", "localizermeerkat.pages.dev"))
_CANONICAL_HOST = "localizermeerkat.github.io"
_SITE = "https://localizermeerkat.github.io/"
_MAX_NOVEL_PAGES = 5

_VOLUME_RE = re.compile(r"^VOLUME\s+(\d+)(?:\s*[–—-]\s*(.+))?$")
_SYNOPSIS_RE = re.compile(r"^(?:SYPNOSIS|SYNOPSIS)\s*:?$", re.IGNORECASE)
_CHAPTER_LIST_RE = re.compile(r"^Chapter Lists?\s*:?$", re.IGNORECASE)
_PART_RE = re.compile(r"^part(?:\s*(\d+))?$", re.IGNORECASE)
_PARENT_RE = re.compile(
    r"^(?:chapter\s*[\d.]+|prologue|epilogue|extra\b.*|afterword"
    r"|interlude\b.*|side story\b.*)$",
    re.IGNORECASE,
)
_ILLUSTRATIONS_RE = re.compile(r"^illustrations?$", re.IGNORECASE)
_SPECIAL_KIND_RE = re.compile(r"^(prologue|epilogue|extra|afterword)\b", re.IGNORECASE)
_SPECIAL_KINDS = {
    "prologue": "prologue",
    "epilogue": "epilogue",
    "extra": "side",
    "afterword": "epilogue",
}
_LICENSED_RE = re.compile(r"^Volume\s+\d+\s+is licensed\b", re.IGNORECASE)
_ARCHIVE_PS_RE = re.compile(r"^PS\.:\s*Please check\b", re.IGNORECASE)
_WATERMARK_RE = re.compile(
    r"^READ THE ORIGINAL TRANSLATION AT LOCALIZERMEERKAT\.(?:GITHUB\.IO|PAGES\.DEV)\s*$",
    re.IGNORECASE,
)
_CHROME_START_RE = re.compile(
    r"^(?:My friend just started writing|Visit the request page"
    r"|Support the Author by Buying)\b"
)
_LOCKED_RE = re.compile(
    r"this chapter is locked|get instant access to all chapters"
    r"|login to (?:read|buy|unlock)",
    re.IGNORECASE,
)
_PROJECT_MARKER = "Project List :"
_RECENT_MARKER = "Recent Updates"
_NON_NOVEL_PATHS = frozenset(("/", "/request-page/", "/recent-updates/"))
_DATE_LIKE_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}\b")
_RECENT_PAGE_RE = re.compile(r"^/recent-updates/(?:page/)?(\d+)/?$")


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def _slug(url: str) -> str:
    """Last path segment of a post URL, without surrounding slashes."""
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def _slug_template(slug: str) -> str:
    """Slug with every digit run generalized (``...-chapter-2/`` and
    ``...-chapter2/`` both -> ``...-chapter#/``: the dash before a digit
    run is dropped so both spellings share one template)."""
    return re.sub(r"\d+", "#", slug).replace("-#", "#")


def _recent_page_number(url: str) -> Optional[int]:
    """Page number of a ``/recent-updates/`` URL (``/2/``, ``/page/2/`` or
    ``?page=2``/``?paged=2`` forms); 1 for the bare path, else None."""
    parsed = urlparse(url)
    match = _RECENT_PAGE_RE.match(parsed.path)
    if match:
        return int(match.group(1))
    if parsed.path.rstrip("/") == "/recent-updates":
        query = parse_qs(parsed.query)
        for key in ("page", "paged"):
            values = query.get(key) or []
            if values and values[0].isdigit():
                return int(values[0])
        return 1
    return None


def _recent_anchor_title(post_title: str) -> Optional[str]:
    """Chapter title from a Recent Updates post title (``<Novel> Volume 2
    Chapter 5 part 1`` -> ``Chapter 5 Part 1``); None when the anchor does
    not state one (date, ``Read More``, a bare novel name, ...)."""
    text = _clean(post_title)
    if not text or text.lower() == "read more" or _DATE_LIKE_RE.match(text):
        return None
    volume_match = re.search(r"\bvolume\s*\d+\b\s*", text, re.IGNORECASE)
    if volume_match:
        text = text[volume_match.end() :].lstrip(" :–—-").strip()
    if not text:
        return None
    text = re.sub(r"\bpart(?=\d)", "Part ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bpart\s+", "Part ", text, flags=re.IGNORECASE)
    text = text[0].upper() + text[1:]
    if re.match(
        r"^(?:chapter|prologue|epilogue|extra|afterword|interlude|side story)\b",
        text,
        re.IGNORECASE,
    ):
        return text
    return None


def _slug_chapter_title(slug: str, examples: List[Tuple[int, str, str]]) -> Optional[str]:
    """Chapter title parsed from a post slug, as a fallback when the Recent
    Updates anchor states none. ``chapter-2-5`` is a decimal (Chapter 2.5)
    or a part (Chapter 2 Part 5) as this novel's own TOC chapters with the
    same slug shape title it."""
    lowered = slug.lower()
    part_match = re.search(r"(?:^|-)part-?(\d+)", lowered) or re.search(r"part(\d+)", lowered)
    part = part_match.group(1) if part_match else None
    parent: Optional[str] = None
    if "prologue" in lowered:
        parent = "Prologue"
    elif "epilogue" in lowered:
        parent = "Epilogue"
    elif "extra" in lowered and not re.search(r"chapter-?\d", lowered):
        extra_match = re.search(r"extra-(\d+)", lowered)
        parent = f"Extra {extra_match.group(1)}" if extra_match else "Extra"
        if extra_match:
            part = None
    elif "interlude" in lowered:
        parent = "Interlude"
    elif "side-story" in lowered:
        parent = "Side Story"
    else:
        chapter_match = re.search(r"chapter-?(\d+(?:-\d+)?)", lowered)
        if chapter_match:
            raw = chapter_match.group(1)
            if "-" in raw:
                first, second = raw.split("-", 1)
                is_decimal = False
                is_part = False
                for _, ex_title, ex_url in examples:
                    ex_match = re.search(r"chapter-?(\d+)(?:-(\d+))?", _slug(ex_url).lower())
                    if not ex_match or not ex_match.group(2):
                        continue
                    if re.search(
                        rf"Chapter\s*{ex_match.group(1)}\.{ex_match.group(2)}\b",
                        ex_title,
                    ):
                        is_decimal = True
                    if re.search(rf"\bPart\s*{ex_match.group(2)}\b", ex_title):
                        is_part = True
                if is_part and not is_decimal:
                    parent = f"Chapter {first}"
                    part = part or second
                else:
                    parent = f"Chapter {first}.{second}"
            else:
                parent = f"Chapter {raw}"
        elif "afterword" in lowered:
            parent = "Afterword"
    if parent is None:
        return None
    return f"{parent} Part {part}" if part else parent


def _canonical(url: str) -> str:
    """An on-site URL rewritten to the canonical host (query/fragment kept)."""
    parts = urlparse(url)
    if parts.hostname in _SITE_HOSTS and parts.netloc != _CANONICAL_HOST:
        parts = parts._replace(netloc=_CANONICAL_HOST)
        return parts.geturl()
    return url


def _is_onsite(url: str) -> bool:
    return urlparse(url).hostname in _SITE_HOSTS


def _special_kind(title: str) -> Optional[str]:
    """The kind the site itself marks: Prologue/Epilogue parents (and their
    parts), Extra side chapters and Afterwords; None for main chapters."""
    match = _SPECIAL_KIND_RE.match(title)
    return _SPECIAL_KINDS[match.group(1).lower()] if match else None


class LocalizerMeerkatCrawler(SoupTemplate):
    base_url = [
        "https://localizermeerkat.github.io/",
        "https://localizermeerkat.pages.dev/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        """The home page's project list: linked cover image + title link
        per novel, between the "Project List :" and "Recent Updates"
        markers. Raises unless BOTH markers are seen (without the Recent
        marker the sweep would take recent chapter links for novels) or
        the list is implausibly small, so a partial catalog is never stored."""
        soup = self.scraper.get_soup(_SITE)
        entry = soup.select_one(".entry-content")
        if entry is None:
            raise LNException(f"No entry content at {_SITE}")
        records: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        in_project_list = False
        found_project = False
        found_recent = False
        last_cover: Optional[str] = None
        last_cover_url = ""
        for child in entry.find_all(recursive=False):
            text = _clean(child.get_text(" ", strip=True))
            if text == _PROJECT_MARKER:
                in_project_list = True
                found_project = True
                continue
            if in_project_list and text.startswith(_RECENT_MARKER):
                found_recent = True
                in_project_list = False
                break
            if not in_project_list:
                continue
            if child.name == "figure":
                img = child.find("img")
                link = child.find("a", href=True)
                if img is not None and img.get("src"):
                    last_cover = image_url(self, img)
                    last_cover_url = (
                        _canonical(urljoin(_SITE, str(link["href"]))) if link is not None else ""
                    )
                continue
            for a in child.find_all("a", href=True):
                title = _clean(a.get_text(" ", strip=True))
                if not title:
                    continue
                url = _canonical(urljoin(_SITE, str(a["href"]))).split("#")[0]
                if not _is_onsite(url) or urlparse(url).path in _NON_NOVEL_PATHS or url in seen:
                    continue
                seen.add(url)
                records.append(
                    {
                        "title": title,
                        "url": url,
                        "cover": last_cover if last_cover_url == url else None,
                    }
                )
        if not found_project or not found_recent or len(records) < 5:
            raise LNException(
                f"Home project list unusable: {len(records)} novels found "
                f"(project marker: {found_project}, recent marker: {found_recent})"
            )
        logger.info("Catalog: %d novels from the home project list", len(records))
        return records

    # -- recent updates -------------------------------------------------- #

    def _recent_article_post(self, article: PageSoup) -> Optional[Tuple[str, str]]:
        """(title, url) of one Recent Updates article: its entry-title
        anchor when present (the real list keeps the title in
        ``h2.entry-title`` outside ``.entry-content``, whose only link
        is "Read more"), else that Read-more link (its ``title``
        attribute or the heading text is the title), else the article's
        first meaningful link."""
        heading = article.select_one(".entry-title") or article.select_one(
            ".wp-show-posts-entry-title"
        )
        heading_title = _clean(heading.get_text(" ", strip=True)) if heading is not None else ""
        anchor = heading.find("a", href=True) if heading is not None else None
        if anchor is None:
            for candidate in article.find_all("a", href=True):
                if _clean(candidate.get_text(" ", strip=True)).lower() == "read more":
                    anchor = candidate
                    if not heading_title:
                        heading_title = _clean(str(candidate.get("title") or ""))
                    break
        if anchor is None:
            for candidate in article.find_all("a", href=True):
                text = _clean(candidate.get_text(" ", strip=True))
                if text and text.lower() != "read more" and not _DATE_LIKE_RE.match(text):
                    anchor = candidate
                    heading_title = text
                    break
        if anchor is None:
            return None
        url = _canonical(urljoin(_SITE, str(anchor["href"]))).split("#")[0]
        if (
            not _is_onsite(url)
            or urlparse(url).path in _NON_NOVEL_PATHS
            or _recent_page_number(url) is not None
        ):
            return None
        title = _clean(anchor.get_text(" ", strip=True))
        if not title or title.lower() == "read more" or _DATE_LIKE_RE.match(title):
            title = heading_title
        return title, url

    def _next_recent_page_url(self, soup: Any, page_number: int) -> Optional[str]:
        """URL of the next sequential Recent Updates page (``page_number+
        1``) as linked from ``soup``; None when the page links none.
        Far pagination (``/page/117/``) is never followed, so fetching
        stays sequential and newest-first order is preserved."""
        for a in soup.find_all("a", href=True):
            url = _canonical(urljoin(_SITE, str(a["href"]))).split("#")[0]
            if _is_onsite(url) and _recent_page_number(url) == page_number + 1:
                return url
        return None

    def _build_recent_posts(self) -> List[Dict[str, Any]]:
        """The ``/recent-updates/`` list: one record per ``<article>``
        (innermost articles only, so a wrapper article around the
        wp-show-posts grid is not itself a post), page 1 plus the next
        sequential page it links, up to ``_MAX_RECENT_PAGES`` pages,
        stopping when a page adds nothing new or links no next page, as
        {title, url} per distinct post in newest-first order. Raises
        when page 1 has implausibly few articles (< 5) or the total is
        implausibly small, so a partial list is never stored. The same
        list serves every novel read from one build instead
        of one fetch per novel."""
        posts: Dict[str, Dict[str, Any]] = {}
        page_url = urljoin(_SITE, _RECENT_PATH.lstrip("/"))
        seen_pages = {page_url}
        fetched = 0
        page_number = 1
        while fetched < _MAX_RECENT_PAGES:
            soup = self.scraper.get_soup(page_url)
            fetched += 1
            articles = [
                article for article in soup.find_all("article") if not article.find("article")
            ]
            if page_number == 1 and len(articles) < 5:
                raise LNException(
                    f"Recent updates list unusable: {len(articles)} articles "
                    f"on page 1 at {_RECENT_PATH}"
                )
            new = 0
            for article in articles:
                post = self._recent_article_post(article)
                if post is None:
                    continue
                title, url = post
                if url in posts:
                    continue
                posts[url] = {"title": title, "url": url}
                new += 1
            if new == 0 or fetched >= _MAX_RECENT_PAGES:
                break
            next_url = self._next_recent_page_url(soup, page_number)
            if next_url is None or next_url in seen_pages:
                break
            seen_pages.add(next_url)
            page_url = next_url
            page_number += 1
        records = list(posts.values())
        if len(records) < 5:
            raise LNException(
                f"Recent updates list unusable: {len(records)} posts found at {_RECENT_PATH}"
            )
        logger.info("Recent updates: %d posts from %d page(s)", len(records), fetched)
        return records

    @staticmethod
    def _record(rec: Dict[str, Any]) -> SearchResult:
        return SearchResult(title=rec["title"], url=rec["url"], cover=rec.get("cover"))

    def search(self, query: str) -> List[SearchResult]:
        """No site search (static export): filter the catalog."""
        words = query.lower().split()
        if not words:
            return []
        results = []
        for rec in self._build_catalog():
            slug = urlparse(rec["url"]).path.replace("-", " ").replace("/", " ")
            text = f"{rec['title']} {slug}".lower()
            if all(word in text for word in words):
                results.append(self._record(rec))
        return results[:50]

    # -- novel page ------------------------------------------------------ #

    def _novel_base_path(self, url: str) -> str:
        """Path of the novel post's first page. A pasted ``/<novel>/<n>/``
        continuation URL loses its trailing page number, so page 1 is
        fetched and the continuation is found from there like any other."""
        path = re.sub(r"/\d+/?$", "/", urlparse(url).path)
        if not path.endswith("/"):
            path += "/"
        return path

    def _extra_page_urls(self, soup: Any, base_path: str) -> List[str]:
        """Numbered continuations (``/<novel>/<n>/``) of the same novel post,
        linked from the article pagination."""
        numbers: Set[int] = set()
        article = soup.find("article") or soup
        for a in article.find_all("a", href=True):
            href = str(a["href"])
            path = urlparse(urljoin(_SITE, href)).path
            match = re.fullmatch(re.escape(base_path) + r"(\d+)/?", path)
            if match:
                numbers.add(int(match.group(1)))
        return [
            urljoin(_SITE, f"{base_path.lstrip('/')}{n}/")
            for n in sorted(numbers)
            if 1 < n <= _MAX_NOVEL_PAGES
        ]

    def _parse_entry(
        self,
        entry: PageSoup,
        volumes: Dict[int, Dict[str, Any]],
        seen_urls: Set[str],
    ) -> int:
        """Merge one novel-post page into ``volumes``; returns the number of
        chapter links skipped because they are hosted off-site."""
        skipped = 0
        blocks = [
            el
            for el in entry.find_all(["p", "h1", "h2", "h3", "h4", "figure", "li"])
            if not (el.name == "p" and el.closest("li"))
        ]
        current: Optional[Dict[str, Any]] = None
        in_synopsis = False
        in_chapter_list = False
        parent: Optional[str] = None
        for index, el in enumerate(blocks):
            if el.name == "figure":
                if current is not None and not in_chapter_list and not current["cover"]:
                    img = el.find("img")
                    if img is not None:
                        current["cover"] = image_url(self, img)
                continue
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                continue
            volume_match = _VOLUME_RE.match(text)
            if volume_match:
                number = int(volume_match.group(1))
                subtitle = (volume_match.group(2) or "").strip()
                if not subtitle:
                    for nxt in blocks[index + 1 : index + 4]:
                        if nxt.name == "figure":
                            break
                        next_text = _clean(nxt.get_text(" ", strip=True))
                        if not next_text:
                            continue
                        if _SYNOPSIS_RE.match(next_text) or next_text.lower() == ("amazon link"):
                            break
                        subtitle = next_text
                        break
                title = f"Volume {number} – {subtitle}" if subtitle else f"Volume {number}"
                if number not in volumes:
                    volumes[number] = {
                        "title": title,
                        "cover": None,
                        "synopsis": [],
                        "chapters": [],
                    }
                elif subtitle and volumes[number]["title"] == f"Volume {number}":
                    volumes[number]["title"] = title
                current = volumes[number]
                in_synopsis = False
                in_chapter_list = False
                parent = None
                continue
            if _SYNOPSIS_RE.match(text):
                in_synopsis = True
                in_chapter_list = False
                parent = None
                continue
            if _CHAPTER_LIST_RE.match(text):
                in_chapter_list = True
                in_synopsis = False
                parent = None
                continue
            if current is None:
                continue
            if in_synopsis:
                if (
                    _LICENSED_RE.match(text)
                    or _ARCHIVE_PS_RE.match(text)
                    or text.lower() == "amazon link"
                ):
                    continue
                link_tags = el.find_all("a", href=True)
                if (
                    len(link_tags) == 1
                    and str(link_tags[0].get("href") or "").startswith("#")
                    and _clean(link_tags[0].get_text(" ", strip=True)) == text
                ):
                    continue  # a lone footnote marker paragraph
                if text not in current["synopsis"]:
                    current["synopsis"].append(text)
                continue
            if not in_chapter_list or el.name == "li":
                continue
            links = [
                (str(a["href"]), _clean(a.get_text(" ", strip=True)))
                for a in el.find_all("a", href=True)
            ]
            if not links:
                if _PARENT_RE.match(text):
                    parent = text
                continue
            if len(links) > 1:
                # A part entry split across two anchors (``p`` + ``art 8``
                # on-site/Ko-fi, or Ko-fi ``part`` + on-site ``4``): the
                # fragments jointly spell the part label although no single
                # fragment carries its number. Treat them as one entry on
                # the unique on-site href among the fragments.
                joined = "".join(link_text for _, link_text in links)
                joined_match = _PART_RE.match(joined)
                has_numbered_part = False
                for _, link_text in links:
                    fragment_match = _PART_RE.match(link_text)
                    if fragment_match and fragment_match.group(1):
                        has_numbered_part = True
                        break
                if joined_match and joined_match.group(1) and not has_numbered_part:
                    onsite_urls = {
                        _canonical(urljoin(_SITE, href)).split("#")[0]
                        for href, _ in links
                        if _is_onsite(_canonical(urljoin(_SITE, href)))
                    }
                    if len(onsite_urls) == 1:
                        url = next(iter(onsite_urls))
                        part_number = joined_match.group(1)
                        title = f"{parent} Part {part_number}" if parent else f"Part {part_number}"
                        if url not in seen_urls:
                            seen_urls.add(url)
                            current["chapters"].append((title, url))
                        continue
                    if not onsite_urls:
                        skipped += 1
                        continue
            for href, link_text in links:
                if not link_text:
                    continue
                url = _canonical(urljoin(_SITE, href)).split("#")[0]
                onsite = _is_onsite(url)
                if _ILLUSTRATIONS_RE.match(link_text):
                    parent = None
                    continue
                part_match = _PART_RE.match(link_text)
                if part_match:
                    part_number = part_match.group(1)
                    if not part_number:
                        slug_match = re.search(r"-(\d+)/?$", urlparse(url).path)
                        part_number = slug_match.group(1) if slug_match else ""
                    title = f"{parent} Part {part_number}" if parent else link_text
                    if onsite:
                        if url not in seen_urls:
                            seen_urls.add(url)
                            current["chapters"].append((title, url))
                    else:
                        skipped += 1
                    continue
                if _PARENT_RE.match(link_text):
                    parent = link_text
                    if onsite:
                        if url not in seen_urls:
                            seen_urls.add(url)
                            current["chapters"].append((link_text, url))
                    else:
                        skipped += 1
                    continue
        return skipped

    # -- recent-updates supplement (TOC lag) --------------------------- #

    @staticmethod
    def _recent_chapter_info(
        post_title: str,
        url: str,
        examples: List[Tuple[int, str, str]],
        volumes: Dict[int, Dict[str, Any]],
    ) -> Optional[Tuple[str, int]]:
        """(Title, volume number) for a recent post matching this novel's
        TOC slug templates. The volume comes from the post title, else the
        slug, else the digit run that tracks the volume number in this
        novel's TOC chapters; the last volume is the fallback."""
        slug = _slug(url)
        volume_number: Optional[int] = None
        match = re.search(r"\bvolume\s*(\d+)", post_title, re.IGNORECASE) or re.search(
            r"volume-?(\d+)", slug, re.IGNORECASE
        )
        if match:
            volume_number = int(match.group(1))
        if volume_number is None:
            digits = re.findall(r"\d+", slug)
            for idx, digit in enumerate(digits):
                if all(
                    idx < len(re.findall(r"\d+", _slug(ex_url)))
                    and int(re.findall(r"\d+", _slug(ex_url))[idx]) == ex_volume
                    for ex_volume, _, ex_url in examples
                ):
                    volume_number = int(digit)
                    break
        if volume_number is None:
            volume_number = max(volumes) if volumes else examples[0][0]
        title = _recent_anchor_title(post_title) or _slug_chapter_title(slug, examples)
        if title is None:
            return None
        return title, volume_number

    def _supplement_from_recent(
        self,
        volumes: Dict[int, Dict[str, Any]],
        seen_urls: Set[str],
        novel_url: str,
    ) -> None:
        """Append Recent Updates posts the TOC has not caught up with.

        A post is appended when its slug matches a digit-run template
        learned from this novel's own TOC chapter URLs (so a variant slug
        shape this novel already uses, e.g. ``...-volume1prologue``, is its
        own template), at the end of its volume in chronological order
        (the recent list is newest-first, hence reversed here), creating
        a plain ``Volume N`` when the TOC has none yet. Posts matching no
        template are other novels' chapters and are not appended.

        Fail-soft: when the recent list is unavailable the TOC chapters
        are returned as-is with a warning, because the
        supplement is a lag catch-up on top of a working TOC read (the
        lupus-sensei posts-feed precedent), not a condition of it."""
        try:
            recent = self._build_recent_posts()
        except LNException as exc:
            logger.warning(
                "Recent updates list unavailable for %s; trusting the TOC: %s",
                novel_url,
                exc,
            )
            return
        templates: Dict[str, List[Tuple[int, str, str]]] = {}
        for volume_number, volume in volumes.items():
            for title, url in volume["chapters"]:
                templates.setdefault(_slug_template(_slug(url)), []).append(
                    (volume_number, title, url)
                )
        if not templates:
            return
        created_volume = False
        orphans: List[str] = []
        added = 0
        for post in reversed(recent):
            url = _canonical(str(post.get("url") or "")).split("#")[0]
            if not url or url in seen_urls:
                continue
            examples = templates.get(_slug_template(_slug(url)))
            if not examples:
                orphans.append(url)
                continue
            info = self._recent_chapter_info(str(post.get("title") or ""), url, examples, volumes)
            if info is None:
                orphans.append(url)
                continue
            title, volume_number = info
            if volume_number not in volumes:
                volumes[volume_number] = {
                    "title": f"Volume {volume_number}",
                    "cover": None,
                    "synopsis": [],
                    "chapters": [],
                }
                created_volume = True
            volumes[volume_number]["chapters"].append((title, url))
            seen_urls.add(url)
            added += 1
        if created_volume:
            ordered = dict(sorted(volumes.items()))
            volumes.clear()
            volumes.update(ordered)
        if added:
            logger.info(
                "Supplemented %d chapter(s) missing from the TOC of %s from Recent Updates",
                added,
                novel_url,
            )
        if orphans:
            logger.debug(
                "Recent posts matching no TOC template of %s (not appended): %s",
                novel_url,
                ", ".join(orphans),
            )

    def read_novel(self, novel: Novel) -> None:
        base_path = self._novel_base_path(novel.url)
        soup = self.scraper.get_soup(urljoin(_SITE, base_path.lstrip("/")))
        title_el = soup.select_one("article .entry-title") or soup.select_one("title")
        if title_el:
            novel.title = _clean(title_el.get_text(" ", strip=True))

        pages = [soup]
        for url in self._extra_page_urls(soup, base_path):
            pages.append(self.scraper.get_soup(url))

        volumes: Dict[int, Dict[str, Any]] = {}
        seen_urls: Set[str] = set()
        skipped_offsite = 0
        for page in pages:
            entry = page.select_one(".entry-content")
            if not entry:
                raise LNException(f"No entry content at {novel.url}")
            skipped_offsite += self._parse_entry(entry, volumes, seen_urls)

        self._supplement_from_recent(volumes, seen_urls, novel.url)

        first_cover = ""
        for volume in volumes.values():
            if not volume["chapters"]:
                continue
            volume_id = len(novel.volumes) + 1
            cover = str(volume["cover"] or "")
            if not first_cover:
                first_cover = cover
            novel.add_volume(
                id=volume_id,
                title=volume["title"],
                cover_url=cover,
            )
            for title, url in volume["chapters"]:
                novel.add_chapter(
                    title=title,
                    url=url,
                    volume=volume_id,
                )
        if not novel.chapters:
            raise LNException(f"No on-site chapters in the TOC of {novel.url}")
        if skipped_offsite:
            logger.info(
                "%d chapter links of %s are hosted off-site (Ko-fi) and were skipped",
                skipped_offsite,
                novel.url,
            )

        novel.cover_url = first_cover
        for volume in volumes.values():
            if volume["chapters"] and volume["synopsis"]:
                novel.synopsis = "\n\n".join(volume["synopsis"])
                break
        novel.status = NovelStatus.unknown.value

    # -- chapter --------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        entry = soup.select_one(".entry-content")
        if not entry:
            raise LNException(f"No chapter body at {chapter.url}")
        for p in entry.find_all("p"):
            if _WATERMARK_RE.match(_clean(p.get_text(" ", strip=True))):
                p.decompose()
        children = list(entry.find_all(recursive=False))
        chrome_at = next(
            (
                i
                for i, child in enumerate(children)
                if _CHROME_START_RE.match(_clean(child.get_text(" ", strip=True)))
            ),
            None,
        )
        if chrome_at is not None:
            for sibling in children[chrome_at:]:
                sibling.decompose()
            # Drop the separator/spacer elements left dangling before the chrome.
            for sibling in reversed(list(entry.find_all(recursive=False))):
                text = _clean(sibling.get_text(" ", strip=True))
                if sibling.name == "hr" or (
                    not text and sibling.name in ("div", "p") and not sibling.find("img")
                ):
                    sibling.decompose()
                else:
                    break
        result = self.cleaner.extract_contents(entry)
        if _LOCKED_RE.search(result):
            raise LNException(f"Locked chapter: {chapter.url}")
        if len(result.split()) < 20:
            raise LNException(f"Stub chapter (no prose body): {chapter.url}")
        chapter.body = result
