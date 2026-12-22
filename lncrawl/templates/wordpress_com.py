"""WordPress.com-hosted blogs (Jetpack, ``*.data.blog``) without ``/wp-json/wp/v2``.

Posts come from the public WordPress.com REST API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/posts/``, oldest first
(``order=ASC``), 100 per page). Each page's ``meta.next_page`` is sent back as ``page_handle``.
The post ``content`` field is the chapter body, so no per-chapter request is
made; a post with empty ``content`` falls back to its page's ``div.entry-content``.

Subclasses set ``novel_key(post)``: the novel name of a post, or ``None`` for
posts that are not chapters (audio drama, song lyrics, pages). A novel URL's
last path segment must slugify to the same value as its name, e.g.
``<home>category/almadinos-eiyuuden/`` for the name "Almadinos Eiyuuden".

A ``category/<slug>/`` or ``tag/<slug>/`` novel URL reads only that term's posts.
A subclass sets ``locked_re``: posts whose text matches it (and posts with a
password form) are locked chapters and are skipped. ``adult_re`` is tested against
the category and tag names of the novel's posts; a hit sets ``is_adult``.

Sites whose novels are categories can mix in ``WordPressComCatalogMixin`` for search.
"""

from html import unescape
import logging
import re
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from ..core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult, Volume
from ..exceptions import LNException

logger = logging.getLogger(__name__)
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_PAGES = 50
# ``date`` is required: without it the API omits ``meta.next_page``.
_FIELDS = "ID,title,URL,content,categories,tags,date"

# Novel-level MTL disclosure verdict (a comparison or a negation does not match).
_MTAIL = r"(?!\s+(?:fans?|readers?|lovers?)\b)"
DISCLOSURE_RE = re.compile(
    r"\b(?:is|was|will be)\s+(?:an?\s+)?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    + _MTAIL
    + r"|(?<!\bnot )(?<!\bno )(?<!\bnot an )\bedited[- ]MTL\b",
    re.IGNORECASE,
)


def _name_slugs(post: Dict[str, Any], name: str) -> Set[str]:
    """Slugs for a novel name: its slugify() and the WordPress slug of a term with that name
    (WordPress slugs "Boss's" as "bosss", slugify as "boss-s")."""
    want = slugify(name)
    slugs = {want}
    for field in ("categories", "tags"):
        for t in (post.get(field) or {}).values():
            if t.get("slug") and slugify(unescape(t.get("name") or "")) == want:
                slugs.add(slugify(unquote(t["slug"])))
    return slugs


def _term_names(post: Dict[str, Any]) -> List[str]:
    """Category and tag names of a post."""
    return [
        t["name"]
        for field in ("categories", "tags")
        for t in (post.get(field) or {}).values()
        if t.get("name")
    ]


class WPComCompatMixin:
    """Compatibility helpers shared by the WordPress.com templates."""

    _novel: Optional[Novel] = None

    if TYPE_CHECKING:
        scraper: Any
        novel_url: str

        def absolute_url(self, any_url: Any, page_url: Optional[str] = None) -> str: ...

    @property
    def _n(self) -> Novel:
        if self._novel is None:
            self._novel = Novel(url=getattr(self, "novel_url", "") or "")
        return self._novel

    @property
    def home_url(self) -> str:
        origin = str(self.scraper.origin or "")
        return origin.rstrip("/") + "/"

    def get_soup(self, url: Any, **kwargs: Any) -> PageSoup:
        return self.scraper.get_soup(url, **kwargs)

    def get_json(self, url: str, **kwargs: Any) -> Any:
        return self.scraper.get_json(url, **kwargs)

    def get_response(self, url: str, **kwargs: Any) -> Any:
        return self.scraper.get(url, **kwargs)

    def make_soup(self, data: Any, encoding: Optional[str] = None) -> PageSoup:
        return self.scraper.make_soup(data, encoding)

    def image_url(self, tag: Any, page_url: Optional[str] = None) -> str:
        """Absolute URL of an ``<img>``, lazy-load attributes first."""
        if not tag:
            return ""
        for attr in ("data-lazy-src", "data-src", "data-original", "_src", "src"):
            value = str(tag.get(attr) or "").strip()
            if value and not value.startswith("data:"):
                return self.absolute_url(value, page_url)
        return ""

    @property
    def novel_title(self) -> str:
        return str(self._n.title or "")

    @novel_title.setter
    def novel_title(self, value: Any) -> None:
        self._n.title = str(value or "")

    @property
    def novel_author(self) -> str:
        return str(self._n.author or "")

    @novel_author.setter
    def novel_author(self, value: Any) -> None:
        if isinstance(value, (list, tuple)):
            self._n.author = ", ".join(str(x) for x in value)
        else:
            self._n.author = str(value or "")

    @property
    def novel_cover(self) -> str:
        return str(self._n.cover_url or "")

    @novel_cover.setter
    def novel_cover(self, value: Any) -> None:
        self._n.cover_url = str(value or "")

    @property
    def novel_synopsis(self) -> str:
        return str(self._n.synopsis or "")

    @novel_synopsis.setter
    def novel_synopsis(self, value: Any) -> None:
        self._n.synopsis = str(value or "")

    @property
    def novel_tags(self) -> List[str]:
        if self._n.tags is None:
            self._n.tags = []
        return self._n.tags

    @novel_tags.setter
    def novel_tags(self, value: Any) -> None:
        self._n.tags = list(value or [])

    tags = novel_tags

    @property
    def genres(self) -> List[str]:
        if self._n.genres is None:
            self._n.genres = []
        return self._n.genres

    @genres.setter
    def genres(self, value: Any) -> None:
        self._n.genres = list(value or [])

    @property
    def translators(self) -> List[str]:
        if self._n.translators is None:
            self._n.translators = []
        return self._n.translators

    @translators.setter
    def translators(self, value: Any) -> None:
        self._n.translators = list(value or [])

    @property
    def editors(self) -> List[str]:
        if self._n.editors is None:
            self._n.editors = []
        return self._n.editors

    @editors.setter
    def editors(self, value: Any) -> None:
        self._n.editors = list(value or [])

    @property
    def alternative_titles(self) -> List[str]:
        if self._n.alternative_titles is None:
            self._n.alternative_titles = []
        return self._n.alternative_titles

    @alternative_titles.setter
    def alternative_titles(self, value: Any) -> None:
        self._n.alternative_titles = list(value or [])

    @property
    def status(self) -> Any:
        return self._n.status

    @status.setter
    def status(self, value: Any) -> None:
        self._n.status = value

    @property
    def chapters(self) -> List[Chapter]:
        return self._n.chapters

    @chapters.setter
    def chapters(self, value: Any) -> None:
        self._n.chapters = list(value or [])

    @property
    def volumes(self) -> List[Volume]:
        return self._n.volumes

    @volumes.setter
    def volumes(self, value: Any) -> None:
        self._n.volumes = list(value or [])

    @property
    def original_publisher(self) -> str:
        return str(self._n.original_publisher or "")

    @original_publisher.setter
    def original_publisher(self, value: Any) -> None:
        self._n.original_publisher = str(value or "")

    @property
    def english_publisher(self) -> str:
        return str(self._n.english_publisher or "")

    @english_publisher.setter
    def english_publisher(self, value: Any) -> None:
        self._n.english_publisher = str(value or "")

    @property
    def novel_edition(self) -> str:
        return str(self._n.edition or "")

    @novel_edition.setter
    def novel_edition(self, value: Any) -> None:
        self._n.edition = str(value or "")

    @property
    def novelupdates_url(self) -> str:
        return str(self._n.novelupdates_url or "")

    @novelupdates_url.setter
    def novelupdates_url(self, value: Any) -> None:
        self._n.novelupdates_url = str(value or "")


class WordPressComBlogTemplate(WPComCompatMixin, CrawlerTemplate):
    is_template = True
    # Subclass hooks: locked_re matches a post's text (Patreon, Ko-fi, early access);
    # adult_re matches the category and tag names of the novel.
    locked_re: Optional[re.Pattern] = None
    adult_re: Optional[re.Pattern] = None
    _bodies: Dict[str, str]

    def novel_key(self, post: Dict[str, Any]) -> Optional[str]:
        """Hook: novel name of a post, or None if the post is not a chapter."""
        raise NotImplementedError()

    def search(self, query: str) -> Iterable[SearchResult]:
        """No catalog: these blogs are read by novel URL only."""
        return []

    def _novel_term(self) -> Optional[str]:
        """Query part for a novel URL ``.../category/<slug>/`` or ``.../tag/<slug>/``."""
        segs = [s for s in urlparse(self.novel_url).path.split("/") if s]
        if len(segs) >= 2 and segs[0] in ("category", "tag"):
            return f"{segs[0]}={quote(unquote(segs[-1]), safe='')}"
        return None

    def _is_locked(self, post: Dict[str, Any]) -> bool:
        """Password-protected, or its text matches ``locked_re``."""
        content = post.get("content") or ""
        if "post-password-form" in content:
            return True
        if self.locked_re is None or not content:
            return False
        return bool(self.locked_re.search(self.make_soup(content).get_text(" ", strip=True)))

    def _posts(self) -> List[Dict[str, Any]]:
        """Posts of the blog, or of the novel's category/tag, oldest first."""
        host = urlparse(self.home_url).netloc
        term = self._novel_term()
        query = f"&{term}" if term else ""
        posts: List[Dict[str, Any]] = []
        handle = None
        seen: Set[str] = set()
        for _ in range(_MAX_PAGES):
            # order=ASC: oldest first, so a page cap drops the newest posts, not the oldest.
            url = f"{_API}{host}/posts/?number=100&fields={_FIELDS}&order=ASC{query}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            # A handle that comes back a second time means the API is looping.
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning("Stopped after %d pages of %s: later posts not read", _MAX_PAGES, host)
        return posts

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        novel.chapters = []
        novel.volumes = []
        self._read_novel(novel)

    def _read_novel(self, novel: Novel) -> None:
        want = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
        matches: List[Any] = []
        for post in self._posts():
            name = self.novel_key(post)
            if name and want in _name_slugs(post, name):
                matches.append((name, post))
        if not matches:
            raise LNException(f"No posts for {self.novel_url}")

        novel.title = matches[0][0]
        if self.adult_re and any(
            self.adult_re.search(n) for _, p in matches for n in _term_names(p)
        ):
            novel.is_adult = True

        self._bodies = {}
        seen = set()
        locked = 0
        for _, post in matches:
            url = post["URL"]
            if url in seen:
                continue
            seen.add(url)
            if self._is_locked(post):
                locked += 1
                continue
            self._bodies[url] = (post.get("content") or "").strip()
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=url,
                    title=unescape(post.get("title") or "").strip(),
                    volume=1,
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if not novel.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")
        novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._download_chapter_body(chapter)

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if html:
            soup2 = self.make_soup(html)
            return self.cleaner.extract_contents(soup2.body or soup2)
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if not tag:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re is not None and self.locked_re.search(tag.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(tag)


# -- catalog search (opt-in) --------------------------------------------- #

# WordPress's default buckets; a site adds its own non-novel categories in ``non_novel_re``.
_NON_NOVEL_RE = re.compile(r"^(no-category|uncategorized)$")
_MENU_SKIP_RE = re.compile(r"/(category|tag)/")


class WordPressComCatalogMixin(WordPressComBlogTemplate):
    """Opt-in search for a WordPress.com blog whose novels are its categories.

    Mix it in ahead of the crawler base: ``class X(WordPressComCatalogMixin, ...)``.
    Every category with posts, except those matching ``non_novel_re``, is a novel. Its series
    page is the home-menu link whose path slug or link text slugifies to the category's slug
    or name. A category with no such link is left out, unless ``category_fallback`` is True:
    then it is listed at ``<home>category/<slug>/``. Results carry ``catalog_info`` as ``info``.
    """

    is_template = True
    non_novel_re: re.Pattern = _NON_NOVEL_RE
    category_fallback: bool = False
    catalog_info: Optional[str] = None

    def _categories(self) -> List[Dict[str, Any]]:
        host = urlparse(self.home_url).netloc
        data = self.get_json(f"{_API}{host}/categories?number=100") or {}
        return [
            c
            for c in data.get("categories") or []
            if c.get("post_count", 0) > 0 and not self.non_novel_re.match(c.get("slug", ""))
        ]

    def _menu_pages(self) -> Dict[str, str]:
        """Series pages linked from the home menu, keyed by path slug and by link text slug."""
        pages: Dict[str, str] = {}
        base = self.home_url.rstrip("/")
        for a in self.get_soup(self.home_url).select("a[href]"):
            href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
            if not href.startswith(base + "/") or _MENU_SKIP_RE.search(href):
                continue
            pages.setdefault(href.rsplit("/", 1)[-1], href + "/")
            text = slugify(a.get_text(" ", strip=True))
            if text:
                pages.setdefault(text, href + "/")
        return pages

    def _page_for(self, cat: Dict[str, Any], pages: Dict[str, str]) -> Optional[str]:
        url = pages.get(cat.get("slug", "")) or pages.get(slugify(cat.get("name", "")))
        if not url and self.category_fallback:
            url = f"{self.home_url}category/{cat['slug']}/"
        return url or None

    def _catalog(self) -> List[SearchResult]:
        pages = self._menu_pages()
        out: List[SearchResult] = []
        for c in self._categories():
            url = self._page_for(c, pages)
            if url:
                out.append(
                    SearchResult(
                        title=unescape(c["name"]).strip(),
                        url=url,
                        info=self.catalog_info or "",
                    )
                )
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]
