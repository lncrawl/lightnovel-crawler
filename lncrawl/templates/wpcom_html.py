r"""WordPress.com blogs without a public REST API, read from their HTML pages.

For blogs whose novels are listed on HTML index pages and that do not serve
``/wp-json``. Everything comes from the rendered pages:

- catalog: each URL in ``novel_index`` (a list, or a method returning one) is
  an index page. ``<index>/page/N/`` is followed until a page yields no new
  novel link. A novel link matches ``novel_link_selector``, points to a single
  path segment on the blog's host, and has no query string.
- novel URL: the page given to the crawler. Its chapter links are the anchors
  inside ``body_selector`` (else ``main``) whose URL path matches
  ``chapter_link_re``. ``/page/N/`` is followed as for an index.
- chapter order: oldest first by the date in the URL when every chapter link
  has a date; a page that runs newest first is reversed; otherwise page order
  is kept.
- adult: ``adult_re`` (off by default) is tested against the novel page's
  ``a[rel~=tag]`` links; a hit sets ``is_adult``.
- body: ``body_selector``, falling back to ``article .entry-content``. Share,
  like, related-posts, post-navigation and Previous/Next button blocks are
  removed before cleaning.
- ``use_feed_fallback`` (off by default): when the novel page has no chapter
  link, ``<novel>feed/`` is read, then ``<home>feed/``. A WordPress feed holds
  only its 10 newest items, so a full feed is reported as partial. Enable it
  only for a blog that carries one novel.
- ``max_pages`` (50): cap on the ``/page/N/`` followers. Reaching it logs a
  warning.
- ``newest_first`` (None): ``True`` reverses the page order, ``False`` keeps
  it, ``None`` reverses only when the dated links run newest first.
- ``is_chapter(url, title) -> bool``: keeps every link; override it to drop
  some after paging.
- Paging stops at the first page that yields no new link (an empty page
  included), or at a missing page after page 1. ``_paged``, ``_novel_links``
  and ``_chapter_links`` are the internal extraction methods: a subclass that
  overrides one must keep its return shape.
"""

from datetime import timedelta
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup

from ..core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
    Volume,
)
from ..exceptions import LNException
from .wordpress_com import DISCLOSURE_RE, WPComCompatMixin

logger = logging.getLogger(__name__)
_CATALOG_TTL = timedelta(days=7)
_BODY_FALLBACK = "article .entry-content"
_CHROME_CSS = "#jp-post-flair, .sharedaddy, .sd-sharing, #likes-widget-container, .jp-relatedposts, .post-navigation, .wp-post-navigation, .nav-links, nav.navigation, .post-author, .wp-block-post-author"
_NAV_TEXT_RE = re.compile(r"^\W*(previous|next|prev)\b", re.IGNORECASE)
_GENERIC_TEXT_RE = re.compile(
    r"^\W*(read|continue|more|previous|next|prev|click|here)\b"
    r"|^\d{1,2}(st|nd|rd|th)?\s+\w+\s+\d{4}",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"/(\d{4})/(\d{2})/(\d{2})/")


def _date_key(url: str) -> Tuple[int, ...]:
    m = _DATE_RE.search(url)
    return tuple(int(x) for x in m.groups()) if m else ()


def _slug_title(url: str) -> str:
    slug = unquote(urlparse(url).path.rstrip("/").split("/")[-1])
    return slug.replace("-", " ").strip().title()


def _text(tag: Any) -> str:
    if not tag:
        return ""
    return " ".join(tag.get_text(" ", strip=True).split())


_PAGING_KEYS = ("paged", "page")


def _drop_paging_keys(query: str) -> str:
    """The query without the ``paged`` and ``page`` keys; other keys and their order are kept."""
    pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k not in _PAGING_KEYS]
    return urlencode(pairs)


def _page_base(url: str) -> str:
    """Page 1 of a paged list: no fragment or ``/page/N/``; query kept minus ``paged``/``page``; trailing slash."""
    p = urlparse(url)
    path = re.sub(r"/page/\d+/?$", "", p.path.rstrip("/")) + "/"
    return urlunparse((p.scheme, p.netloc, path, "", _drop_paging_keys(p.query), ""))


def _page_url(first: str, page: int) -> str:
    p = urlparse(first)
    path = p.path.rstrip("/") + f"/page/{page}/"
    return urlunparse((p.scheme, p.netloc, path, "", _drop_paging_keys(p.query), ""))


# Public names for sources that page their own archives.
page_base = _page_base
page_url = _page_url


_MTL_DISCLOSURE_RE = DISCLOSURE_RE
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_NAV_ONLY_RE = re.compile(
    r"^(\W*(toc|table of contents?|index|next|previous|prev|home)\W*)+$", re.IGNORECASE
)
_COMMENTS_RE = re.compile(r"Leave a Reply|Liked by \d+|^share this\b", re.IGNORECASE)
_CREDIT_RE = re.compile(r"^\W*(translators?|editors?)\s*:\s*(.+)$", re.IGNORECASE)
_CREDIT_SPLIT_RE = re.compile(r"(?=\b(?:translators?|editors?)\s*:)", re.IGNORECASE)
_NAME_SPLIT_RE = re.compile(r",|&| and ")


def _field(text: str, label: str) -> str:
    m = re.search(rf"^\s*{label}\s*:\s*(.+)$", text, re.MULTILINE | re.IGNORECASE)
    return m.group(1).strip() if m else ""


def _names(value: str) -> List[str]:
    return [n.strip() for n in _NAME_SPLIT_RE.split(value) if n.strip()]


def _credit_lines(body: Any) -> Tuple[List[str], List[str]]:
    """Remove "Translator:" / "Editor:" blocks from body; return (translators, editors)."""
    tr: List[str] = []
    ed: List[str] = []
    for el in body.find_all(["p", "div", "h1", "h2", "h3", "h4"]):
        if el.decomposed:
            continue
        text = el.get_text(" ", strip=True)
        if not _CREDIT_RE.match(text):
            continue
        # A block may hold several labels ("Translator: A Editors: B"): split before matching.
        for piece in _CREDIT_SPLIT_RE.split(text):
            m = _CREDIT_RE.match(piece.strip())
            if m:
                (tr if m.group(1).lower().startswith("translat") else ed).extend(_names(m.group(2)))
        el.decompose()
    return tr, ed


def _cut_comments(body: Any) -> None:
    """Cut the comment thread: the first top-level block that starts it, and all after it."""
    for kid in [k for k in body.children if getattr(k, "name", None)]:
        if _COMMENTS_RE.search(kid.get_text(" ", strip=True)):
            for sib in [kid] + list(kid.tag.find_next_siblings()):
                sib.decompose()
            break


class WPComHTMLTemplate(WPComCompatMixin, SoupTemplate):
    is_template = True

    # Set by subclasses.
    novel_index: Any = []
    novel_link_selector: str = "div.entry-content a[href]"
    chapter_link_re: str = r"/\d{4}/\d{2}/\d{2}/[^/]+/?$"
    body_selector: str = "div.entry-content"
    # Tried in order; the first match gives the title.
    title_selectors: Sequence[str] = ("h1.entry-title", "h1")
    use_feed_fallback: bool = False
    max_pages: int = 50
    newest_first: Optional[bool] = None
    # Tested against the novel page's tag links (a[rel~=tag]); a hit sets is_adult.
    adult_re: Optional[re.Pattern] = None

    def initialize(self) -> None:
        pass

    @property
    def _host(self) -> str:
        return urlparse(self.home_url).netloc

    def _index_urls(self) -> List[str]:
        idx: Any = type(self).novel_index
        if isinstance(idx, list):
            return list(idx)
        return list(idx())

    # -- link extraction ----------------------------------------------- #

    def _paged(
        self,
        first_url: str,
        extract: Callable[[Any, str], List[Tuple[str, str]]],
        first_soup: Optional[Any] = None,
    ) -> List[Tuple[str, str]]:
        """Items of ``first_url`` and of its ``/page/N/`` followers.

        Stops at the first page that yields no new URL (an empty page too), or
        that is missing (an HTTP 404 or 410 after page 1). Reaching ``max_pages``
        logs a warning.
        """
        first_url = _page_base(first_url)
        out: List[Tuple[str, str]] = []
        seen = set()
        for page in range(1, self.max_pages + 1):
            url = first_url if page == 1 else _page_url(first_url, page)
            if page == 1 and first_soup is not None:
                soup = first_soup
            else:
                try:
                    soup = self.get_soup(url)
                except Exception as e:
                    code = getattr(getattr(e, "response", None), "status_code", None)
                    if page == 1 or code not in (404, 410):
                        raise
                    logger.warning("Stopped paging at page %d of %s: %s", page, first_url, e)
                    break
            new: List[Tuple[str, str]] = []
            for item_url, title in extract(soup, url):
                if item_url not in seen:
                    seen.add(item_url)
                    new.append((item_url, title))
            if not new:
                break
            out += new
        else:
            logger.warning(
                "Stopped after %d pages of %s: later pages not read",
                self.max_pages,
                first_url,
            )
        return out

    def _own_novel_href(self, href: Any, page_url: str) -> Optional[str]:
        url = self.absolute_url(href or "", page_url)
        p = urlparse(url)
        segs = [s for s in p.path.split("/") if s]
        # A static page is ``/<slug>/`` or, on the home path, ``?page_id=N`` / ``?p=N``.
        static_by_id = not segs and re.fullmatch(r"(?:page_id|p)=\d+", p.query or "")
        if (
            p.netloc != self._host
            or p.fragment
            or not (static_by_id or (len(segs) == 1 and not p.query))
        ):
            return None
        url = url.rstrip("/")
        if url == page_url.rstrip("/"):
            return None
        return url

    def _novel_links(self, soup: Any, page_url: str) -> List[Tuple[str, str]]:
        found: List[Tuple[str, str]] = []
        for a in soup.select(self.novel_link_selector):
            url = self._own_novel_href(a.get("href", ""), page_url)
            if not url:
                continue
            title = _text(a)
            if not title or _GENERIC_TEXT_RE.search(title):
                # e.g. "Read Now" under a series heading: use the nearest heading.
                title = ""
                for h in a.tag.find_all_previous(["h1", "h2", "h3", "h4"]):
                    title = _text(h)
                    if title:
                        break
            found.append((url, title or _slug_title(url)))
        return found

    def _chapter_href(self, href: Any, page_url: str) -> Optional[str]:
        url = self.absolute_url(href or "", page_url)
        p = urlparse(url)
        if p.netloc != self._host or not re.search(self.chapter_link_re, p.path):
            return None
        return urlunparse((p.scheme, p.netloc, p.path, "", "", ""))

    def _chapter_links(self, soup: Any, page_url: str) -> List[Tuple[str, str]]:
        areas = (
            soup.select(self.body_selector)
            or soup.select(_BODY_FALLBACK)
            or soup.select("main")
            or [soup]
        )
        found: List[Tuple[str, str]] = []
        for area in areas:
            for a in area.select("a[href]"):
                url = self._chapter_href(a["href"], page_url)
                if url:
                    text = _text(a)
                    title = text if text and not _GENERIC_TEXT_RE.search(text) else _slug_title(url)
                    found.append((url, title))
        return found

    def _feed_items(self) -> List[Tuple[str, str]]:
        """Chapter links from the novel's feed, else from ``<home>feed/``.

        The novel's own feed is tried only when its URL is a category or tag archive.
        A feed serves its 10 newest items; a full feed is reported as partial. Comment
        items (a ``#`` in the link) and repeated URLs are dropped.
        """
        novel_p = urlparse(self.novel_url)
        feeds: List[str] = []
        base_path = urlparse(_page_base(self.novel_url)).path
        if re.search(r"/(?:category|tag)/.+/$", base_path):
            feeds.append(
                urlunparse((novel_p.scheme, novel_p.netloc, base_path + "feed/", "", "", ""))
            )
        feeds.append(f"{self.home_url}feed/")
        for feed_url in feeds:
            try:
                resp = self.get_response(feed_url)
            except Exception as e:
                logger.info("No feed at %s: %s", feed_url, e)
                continue
            feed = BeautifulSoup(resp.text, "xml")
            items = feed.find_all("item")
            out: List[Tuple[str, str]] = []
            seen: set = set()
            for item in items[:10]:
                link = item.find("link")
                raw = link.get_text(strip=True) if link else ""
                if "#" in raw:
                    continue
                url = self._chapter_href(raw, self.home_url)
                if url and url not in seen:
                    seen.add(url)
                    title = item.find("title")
                    out.append((url, _text(title) if title else _slug_title(url)))
            if out:
                if len(items) >= 10:
                    logger.warning(
                        "Feed %s holds only its 10 newest items; chapters may be missing",
                        feed_url,
                    )
                else:
                    logger.info("Chapter links taken from the feed %s", feed_url)
                return out
        return []

    # -- catalog ------------------------------------------------------- #

    def _crawl_novels(self) -> List[Dict[str, str]]:
        """Walk the index pages (network). Raises when no novel is found."""
        found: Dict[str, str] = {}
        for index in self._index_urls():
            for url, title in self._paged(index, self._novel_links):
                found.setdefault(url, title)
        if not found:
            raise LNException(f"No novels found on the index pages of {self.home_url}")
        return [{"title": t, "url": u} for u, t in found.items()]

    def _catalog(self) -> List[SearchResult]:
        return [SearchResult(title=r["title"], url=r["url"]) for r in self._crawl_novels()]

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        return [r for r in self._catalog() if q in r.title.lower()][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        novel.chapters = []
        novel.volumes = []
        self._read_novel(novel)

    def _read_novel(self, novel: Novel) -> None:
        soup = self.get_soup(self.novel_url)
        h1: Any = None
        for sel in self.title_selectors:
            h1 = soup.select_one(sel)
            if h1:
                break
        og_title = soup.select_one("meta[property='og:title']")
        self.novel_title = (
            _text(h1) if h1 else (str(og_title.get("content") or "") if og_title else "")
        )
        og_image = soup.select_one("meta[property='og:image']")
        if og_image and og_image.get("content"):
            self.novel_cover = self.absolute_url(og_image["content"], self.novel_url)
        desc = soup.select_one("meta[name='description']")
        if desc and desc.get("content"):
            self.novel_synopsis = str(desc.get("content") or "").strip()
        if self.adult_re and any(
            self.adult_re.search(_text(a)) for a in soup.select("a[rel~=tag]")
        ):
            novel.is_adult = True

        items = self._paged(self.novel_url, self._chapter_links, first_soup=soup)
        if not items and self.use_feed_fallback:
            items = self._feed_items()
        items = [(u, t) for u, t in items if self.is_chapter(u, t)]
        if not items:
            raise LNException(f"No chapter links found on {self.novel_url}")
        keys = [_date_key(u) for u, _ in items]
        dated = [k for k in keys if k]
        # A newest-first page is reversed; dated links are then sorted by date.
        if self.newest_first is True or (
            self.newest_first is None and len(dated) > 1 and dated[0] > dated[-1]
        ):
            items.reverse()
        if all(keys):
            items.sort(key=lambda it: _date_key(it[0]))
        novel.chapters = [
            Chapter(id=i, url=u, title=t, volume=1) for i, (u, t) in enumerate(items, 1)
        ]
        novel.volumes = [Volume(id=1)]

    def is_chapter(self, url: str, title: str) -> bool:
        """Keep a link as a chapter. Called for each link after paging; override to drop some."""
        return True

    # -- body ---------------------------------------------------------- #

    def _strip_chrome(self, body: Any) -> None:
        for el in body.select(_CHROME_CSS):
            el.decompose()
        pat = re.compile(self.chapter_link_re)
        for a in body.select("a[href]"):
            if a.decomposed or not _NAV_TEXT_RE.search(_text(a)):
                continue
            if not pat.search(urlparse(str(a["href"])).path):
                continue
            block: Any = None
            parents_attr = getattr(a, "parents", [])
            parents: Any = parents_attr() if callable(parents_attr) else parents_attr
            for anc in parents:
                if anc is body or getattr(anc, "tag", None) is getattr(body, "tag", None):
                    break
                raw_cls = anc.get("class") if hasattr(anc, "get") else None
                cls: str = raw_cls if isinstance(raw_cls, str) else " ".join(raw_cls or [])
                if re.search(r"\bwp-block-buttons?\b", cls):
                    block = anc
                    break
            if block is None:
                parent = a.parent
                if (
                    parent
                    and parent is not body
                    and parent.name in ("p", "div")
                    and _text(parent) == _text(a)
                ):
                    block = parent
            if (block or a) is body:
                continue
            (block or a).decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._download_chapter_body(chapter)

    def _download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Locked chapter (password): {chapter.url}")
        body = soup.select_one(self.body_selector) or soup.select_one(_BODY_FALLBACK)
        if not body:
            raise LNException(f"No post body at {chapter.url}")
        self._strip_chrome(body)
        return self.cleaner.extract_contents(body)
