import html
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Pattern, Set
from urllib.parse import quote_plus

from ..core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from ..exceptions import LNException

logger = logging.getLogger(__name__)

_STRAIGHTEN = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


class WpCategoryTemplate(SoupTemplate):
    """WordPress sites where a novel is a category and each chapter is a post in it.

    These themes render only a page or two of the newest chapters and often offer no pager
    at all, so the list comes from the REST feed instead. The feed reports its own page
    count in ``X-WP-TotalPages``, which means the walk has a known length rather than
    stopping when a page looks empty — the way a partial list gets mistaken for a whole one.

    Ordering is publication date. Chapter numbers are deliberately not used: sites running
    this shape bundle chapters into one post ("Chapter 01 - 05"), number by volume
    ("Volumen 1. Capítulo 1.1."), and carry the occasional six-digit typo, so any ordering
    derived from the numbers is worse than the one the site already has.
    """

    is_template = True

    api_root = "wp-json/wp/v2"
    novel_url_pattern = r"/category/([^/?#]+)"
    posts_per_page = 100

    # Kept narrow because these feeds are walked a hundred posts at a time and the full
    # rendered body of each is tens of kilobytes. Add a field where one is needed to decide
    # whether a post is a chapter, such as `content.protected`.
    post_fields = "link,title"

    # Several of these themes link the novel's own info post as a "read" button. That post
    # sits in the category but is not a chapter, and its position in the feed varies, so the
    # site naming it is the only reliable way to leave it out.
    landing_link_selector = "a.btn[href]"

    # Hardcoded defaults are common in forks that rely on the site engine directly.
    excluded_categories: Set[str] = {
        "uncategorized",
        "announcements",
        "announcement",
        "news",
        "teasers",
        "updates",
    }
    # Opt-in: search through the paged category feed and its exclusions.
    category_search = False
    # Opt-in: skip protected / locked posts in the TOC and count them in the log.
    skip_locked_posts = False
    # Opt-in: read chapter bodies from the REST `content.rendered` field.
    body_from_rest = False
    locked_title_re: Optional[Pattern[str]] = re.compile(r"^\s*(Protected|Private):", re.IGNORECASE)
    locked_body_re: Optional[Pattern[str]] = re.compile(
        r"Premium Chapter Locked|This chapter is locked|unlock this chapter",
        re.IGNORECASE,
    )

    _category: Dict[str, Any] = {}

    @property
    def home_url(self) -> str:
        origin = str(self.scraper.origin or "")
        return origin if origin.endswith("/") else origin + "/"

    @property
    def api(self) -> str:
        return f"{self.home_url}{self.api_root}/"

    def _api(self, path: str) -> Any:
        return self.scraper.get_json(f"{self.api}{path}")

    def image_url(self, tag: PageSoup, page_url: Optional[str] = None) -> str:
        if not tag:
            return ""
        for attr in ("data-lazy-src", "data-src", "data-original", "_src", "src"):
            value = str(tag.get(attr) or "").strip()
            if value and not value.startswith("data:"):
                return self.absolute_url(value, page_url=page_url)
        return ""

    def novel_slug(self, url: str) -> str:
        found = re.search(self.novel_url_pattern, url)
        if not found:
            raise ValueError(f"Not a novel url: {url}")
        return found.group(1)

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}{self.api_root}/categories?search={query}&per_page=20"

    def _categories(self, query: str, pages: int) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            data = self._api(
                f"categories?per_page=100&page={page}&hide_empty=true"
                f"&_fields=id,name,slug,link,count,description,parent{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += [
                c for c in data if str(c.get("slug", "")).lower() not in self.excluded_categories
            ]
            if len(data) < 100:
                break
        return out

    def _cat_result(self, c: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=html.unescape(str(c.get("name") or "")).strip(),
            url=str(c.get("link") or f"{self.home_url}category/{c['slug']}/"),
            info=f"{c.get('count', 0)} chapters",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        if self.category_search:
            cats = self._categories(f"&search={quote_plus(query)}", 1)
            return [self._cat_result(c) for c in cats][:50]
        rows = self._api(
            f"categories?search={query}&per_page=20&_fields=id,name,slug,count,parent,link"
        )
        return (
            SearchResult(
                title=html.unescape(str(row.get("name") or "")),
                url=str(row.get("link") or ""),
                info=f"{row.get('count')} chapters",
            )
            for row in rows
            if not (row.get("parent") or not row.get("count"))
        )

    def novel_category(self, novel: Novel) -> Dict[str, Any]:
        slug = self.novel_slug(self.absolute_url(novel.url))
        rows = self._api(
            f"categories?slug={quote_plus(slug)}&_fields=id,name,slug,link,count,description,parent"
        )
        if not rows:
            raise ValueError(f"No novel found for {novel.url}")
        return rows[0]

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        self._category = self.novel_category(novel)
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        novel.title = html.unescape(str(self._category.get("name") or ""))

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        description = str(self._category.get("description") or "")
        if description:
            novel.synopsis = self.cleaner.clean_text(self.scraper.make_soup(description).text)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        # An empty `keywords` meta is common on these themes, and the inherited default
        # turns it into a single blank tag.
        tags = soup.select_one(self.novel_tags_selector)
        raw = str(tags.get("content") or tags.text) if tags else ""
        novel.tags = [t.strip() for t in raw.split(",") if t.strip()]

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self.parse_novel_extras(self._category, soup, novel)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        """Opt-in hook for category-page / novel-page metadata extraction."""

    def is_locked_post(self, row: Dict[str, Any], title: Optional[str] = None) -> bool:
        if (row.get("content") or {}).get("protected"):
            return True
        if title is None:
            title = html.unescape(str(row.get("title", {}).get("rendered") or "")).strip()
        return bool(self.locked_title_re and self.locked_title_re.search(title))

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        rows = self.fetch_chapter_posts()
        skip = self.landing_url(tag)
        prefix = str(self._category.get("name") or "").strip()

        anchors = []
        seen = set()
        locked = 0
        for row in rows:
            link = str(row.get("link") or "")
            if skip and link.rstrip("/") == skip:
                continue
            if not self.is_chapter_post(row):
                continue
            title = html.unescape(str(row.get("title", {}).get("rendered") or "")).strip()
            if self.skip_locked_posts:
                if self.is_locked_post(row, title):
                    locked += 1
                    continue
                if link in seen:
                    continue
                seen.add(link)
            attrs = {"href": link}
            if (self.body_from_rest or self.skip_locked_posts) and row.get("id"):
                attrs["data-post-id"] = str(row["id"])
            anchors.append(
                tag.new_tag(
                    "a",
                    attrs=attrs,
                    string=self.chapter_title(title, prefix),
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        return anchors

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        post_id = str(soup.get("data-post-id") or "")
        if post_id:
            chapter["post_id"] = int(post_id) if post_id.isdigit() else post_id
        return chapter

    def fetch_chapter_posts(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        page = 1
        while True:
            response = self.scraper.get(
                f"{self.api}posts"
                f"?categories={self._category['id']}&per_page={self.posts_per_page}&page={page}"
                f"&orderby=date&order=asc&_fields={self.post_fields}"
            )
            rows.extend(response.json())
            total = int(response.headers.get("X-WP-TotalPages") or 1)
            if page >= total:
                break
            page += 1
        return rows

    def landing_url(self, soup: PageSoup) -> str:
        if not self.landing_link_selector:
            return ""
        tag = soup.select_one(self.landing_link_selector)
        return self.absolute_url(str(tag.get("href"))).rstrip("/") if tag else ""

    def is_chapter_post(self, row: Dict[str, Any]) -> bool:
        """Decide whether a post in the category is a chapter. Override to exclude more."""
        return True

    def chapter_title(self, title: str, prefix: str) -> str:
        """Drop the novel's name, which these themes repeat in every chapter title."""
        if not prefix:
            return title
        # A title often curls the quotes its category name leaves straight, so the two
        # spellings have to be flattened before they can be compared.
        flat = title.translate(_STRAIGHTEN).lower()
        if not flat.startswith(prefix.translate(_STRAIGHTEN).lower()):
            return title
        rest = title[len(prefix) :].strip(" -–—:.")
        # A title of "Off Guard 278" reduces to "278", which reads as nothing at all in a
        # chapter list. Where the name is all that makes the number a chapter, keep it.
        if not rest or rest.isdigit():
            return title
        return rest

    def chapter_post_id(self, chapter: Chapter) -> Any:
        post_id = chapter.get("post_id")
        if post_id:
            return post_id
        extra = chapter.get("extra")
        if isinstance(extra, dict):
            return extra.get("post_id")
        return None

    def fetch_chapter_html(self, chapter: Chapter, check_locked: bool = True) -> str:
        post_id = self.chapter_post_id(chapter)
        if post_id:
            data = self._api(f"posts/{post_id}?_fields=content")
            html = str((data.get("content") or {}).get("rendered") or "")
        else:
            slug = quote_plus(str(chapter.url).rstrip("/").split("/")[-1])
            data = self._api(f"posts?_fields=content&slug={slug}")
            if isinstance(data, list):
                row = data[0] if data else {}
                html = str((row.get("content") or {}).get("rendered") or "")
            else:
                html = str(
                    (data or {}).get("content")
                    or {}
                    and (data.get("content") or {}).get("rendered")
                    or ""
                )
        if check_locked and self.locked_body_re and self.locked_body_re.search(html[:3000]):
            raise LNException(f"Locked chapter: {chapter.url}")
        return html

    def download_chapter(self, chapter: Chapter) -> None:
        if not self.body_from_rest:
            return super().download_chapter(chapter)
        soup = self.scraper.make_soup(self.fetch_chapter_html(chapter))
        self.parse_chapter_body(soup.body or soup, chapter)
