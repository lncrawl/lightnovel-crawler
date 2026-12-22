"""XenForo forum threads as novels (threadmarks, reader mode, post bodies)."""

import logging
import re
from typing import Any, Iterable, List, Optional, Tuple
from urllib.parse import quote

from ..core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, parse_status

logger = logging.getLogger(__name__)


class XenForoTemplate(SoupTemplate):
    """Shared XenForo reader/threadmark logic for forum-based web serials."""

    is_template = True
    can_search = True

    #: Words in an og:image URL that mean the image is the forum icon, not a cover.
    cover_reject_words: Tuple[str, ...] = ("favicon", "logo_icon")
    #: Narrow some sites' search behind a tag page when the search endpoint fails.
    search_fallback_tags = False
    #: Remove the [EXPAND] "Click to expand/shrink" controls before extracting a body.
    strip_expand_links = True

    _thread_re = re.compile(r"/threads/([^/?#]+?)(?:\.(\d+))?(?:/|$)")
    _post_re = re.compile(r"/posts/(\d+)")

    # -- URL helpers --------------------------------------------------- #

    def _forum_base(self) -> str:
        base = self.base_url
        if isinstance(base, (list, tuple)):
            base = base[0]
        return str(base).rstrip("/")

    def _thread_base(self, url: str) -> str:
        match = self._thread_re.search(url)
        if not match:
            return url.rstrip("/") + "/"
        slug = match.group(1)
        if match.group(2):
            slug += "." + match.group(2)
        return f"{self._forum_base()}/threads/{slug}/"

    def build_novel_url(self, novel: Novel) -> str:
        return self._thread_base(self.absolute_url(novel.url))

    def _max_page(self, soup: PageSoup) -> int:
        pages = []
        for node in soup.select(".pageNav-page"):
            text = node.text
            if text.isdigit():
                pages.append(int(text))
        return max(pages) if pages else 1

    # -- search -------------------------------------------------------- #

    def _search_soup(self, query: str) -> PageSoup:
        try:
            return self.scraper.get_soup(
                f"{self._forum_base()}/search/search?keywords={quote(query)}"
            )
        except Exception:
            if not self.search_fallback_tags:
                return PageSoup()
            try:
                tag = quote(query).replace("%20", "-")
                return self.scraper.get_soup(f"{self._forum_base()}/tags/{tag}/")
            except Exception:
                return PageSoup()

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self._search_soup(query)
        results: List[SearchResult] = []
        seen = set()
        for row in soup.select(".contentRow"):
            a = row.select_one(".contentRow-title a[href*='/threads/']")
            if not a:
                continue
            url = self._thread_base(self.absolute_url(a.get("href")))
            if url in seen:
                continue
            seen.add(url)
            results.append(SearchResult(title=a.text, url=url, info="Forum thread"))
        return results[:10]

    # -- novel metadata ----------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one(".p-title-value")
        if title:
            novel.title = title.text

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one('meta[property="og:image"]')
        if not cover:
            return
        value = str(cover.get("content") or "")
        if value and not any(word in value for word in self.cover_reject_words):
            novel.cover_url = self.absolute_url(value)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        first = soup.select_one("article.message")
        if first:
            novel.author = str(first.get("data-author") or "")

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags: List[str] = []
        for a in soup.select("dl.tagList .tagItem") or soup.select(".tagList a"):
            for icon in a.select("i"):
                icon.decompose()
            name = a.text
            if name and name not in tags:
                tags.append(name)
        novel.tags = tags

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for dt in soup.select("dl.pairs dt"):
            if dt.text.lower() != "status":
                continue
            dd = dt.next_sibling
            value = dd.text.lower() if dd else ""
            novel.status = parse_status(value) or "Unknown"
            return

    def _first_post_body(self, soup: PageSoup) -> PageSoup:
        first = soup.select_one("article.message")
        return first.select_one(".message-content .bbWrapper") if first else PageSoup()

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        blurb: Optional[PageSoup] = None
        body = self._first_post_body(soup)
        boundary = None
        if body:
            for node in body.children:
                if node.name == "hr" or re.search(
                    r"text-align\s*:\s*center", str(node.get("style") or ""), re.IGNORECASE
                ):
                    boundary = node
                    break
        if boundary and boundary.tag is not None:
            before = []
            for sib in boundary.tag.previous_siblings:
                if hasattr(sib, "get_text"):
                    before.append(sib.get_text())
                else:
                    before.append(str(sib))
            if "".join(before).strip():
                for sib in list(boundary.tag.next_siblings):
                    if hasattr(sib, "extract"):
                        sib.extract()
                boundary.decompose()
                blurb = body
        if blurb is None:
            blurb = soup.select_one(".threadmarkListingHeader-extraInfoChild .bbWrapper")
        if not blurb:
            return
        html = self.cleaner.extract_contents(blurb)[:4000]
        novel.synopsis = re.sub(r"^(<p>)\s*Synopsis:\s*", r"\1", html, flags=re.IGNORECASE)

    # -- chapter list -------------------------------------------------- #

    def _parse_threadmarks(self, base: str) -> List[Tuple[str, str]]:
        items: List[Tuple[str, str]] = []
        page = 1
        seen = set()
        while True:
            url = f"{base}threadmarks"
            if page > 1:
                url += f"?page={page}"
            try:
                soup = self.scraper.get_soup(url)
            except Exception:
                break
            found = False
            for a in soup.select("a[href*='#post-']"):
                post = self._post_re.search(str(a.get("href")))
                if not post:
                    continue
                found = True
                post_id = post.group(1)
                if post_id in seen:
                    continue
                seen.add(post_id)
                items.append(
                    (a.text or f"Post {post_id}", f"{self._forum_base()}/posts/{post_id}/")
                )
            if not found or page >= self._max_page(soup):
                break
            page += 1
        return items

    def _parse_reader(self, base: str) -> List[Tuple[str, str]]:
        items: List[Tuple[str, str]] = []
        page = 1
        seen = set()
        while True:
            url = f"{base}reader/"
            if page > 1:
                url += f"?page={page}"
            try:
                soup = self.scraper.get_soup(url)
            except Exception:
                return self._parse_posts(base)
            arts = soup.select("article.message[data-content^='post-']")
            if not arts:
                break
            for art in arts:
                post_id = str(art.get("data-content")).split("-", 1)[1]
                if post_id in seen:
                    continue
                seen.add(post_id)
                label = art.select_one(".threadmarkLabel")
                items.append(
                    (
                        (label.text if label else "") or f"Post {post_id}",
                        f"{self._forum_base()}/posts/{post_id}/",
                    )
                )
            if page >= self._max_page(soup):
                break
            page += 1
        return items

    def _parse_posts(self, base: str) -> List[Tuple[str, str]]:
        items: List[Tuple[str, str]] = []
        page = 1
        seen = set()
        while True:
            url = base if page == 1 else f"{base}page-{page}"
            try:
                soup = self.scraper.get_soup(url)
            except Exception:
                break
            arts = soup.select("article.message[data-content^='post-']")
            if not arts:
                break
            for art in arts:
                post_id = str(art.get("data-content")).split("-", 1)[1]
                if post_id in seen:
                    continue
                seen.add(post_id)
                items.append((f"Post {post_id}", f"{self._forum_base()}/posts/{post_id}/"))
            if page >= self._max_page(soup):
                break
            page += 1
        return items

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Any] = None
    ) -> Iterable[PageSoup]:
        base = self._thread_base(self.absolute_url(novel.url))
        items = self._parse_threadmarks(base)
        if not items:
            items = self._parse_reader(base)
        anchors: List[PageSoup] = []
        for title, url in items:
            anchors.append(tag.new_tag("a", attrs={"href": url}, string=title))
        return anchors

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        post = self._post_re.search(chapter.url)
        if not post:
            raise_log = f"Cannot find post id in {chapter.url}"
            logger.warning(raise_log)
            chapter.body = ""
            return
        post_id = post.group(1)
        soup = self.scraper.get_soup(chapter.url)
        node = soup.select_one(f"article.message[data-content='post-{post_id}']")
        if not node:
            node = soup.select_one(f"#post-{post_id}")
        contents = node.select_one(".message-content .bbWrapper") if node else PageSoup()
        if not contents:
            chapter.body = ""
            return
        if self.strip_expand_links:
            for link in contents.select(".bbCodeBlock-expandLink, .bbCodeBlock-shrinkLink"):
                link.decompose()
        self.cleaner.clean_contents(contents)
        chapter.body = contents.outer_html
