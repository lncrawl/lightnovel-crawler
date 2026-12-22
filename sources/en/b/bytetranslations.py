"""ByteTranslations (bytetranslations.com). English WordPress site, custom post types.

- Catalog: REST ``novel`` posts (``/wp-json/wp/v2/novel``), 9 novels at last check.
- Chapter list: the ``parent_novel`` taxonomy term of the novel, whose slug is
  ``novel-<novel post id>``; ``chapter?parent_novel=<term id>`` is a server-side
  filter, so only that novel's chapters are fetched.
- Body: ``chapter/<post id>`` ``content.rendered``.
- Metadata: the novel page (author, tags, status badge, blurb, cover).

Patreon-gated chapters are not returned by the REST API (401 on the post, and
absent from the term). The novel page lists them as well, so they are counted
by comparing the two lists and logged as skipped.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote_plus, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    parse_status,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)
_PER_PAGE = 100
_MAX_PAGES = 20  # 2000 chapters per novel


class ByteTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://bytetranslations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @property
    def api(self) -> str:
        return f"{self._home}wp-json/wp/v2/"

    # -- catalog ------------------------------------------------------- #

    def _status_names(self) -> Dict[Any, str]:
        data = self.scraper.get_json(f"{self.api}novel_status?per_page=100&_fields=id,name")
        return {s["id"]: s.get("name", "") for s in data or []}

    def _result(self, n: Dict[str, Any], statuses: Dict[Any, str]) -> SearchResult:
        title = unescape(n.get("title", {}).get("rendered", "")).strip()
        media = ((n.get("_embedded") or {}).get("wp:featuredmedia") or [{}])[0]
        status = ", ".join(statuses[i] for i in n.get("novel_status") or [] if i in statuses)
        return SearchResult(
            title=title,
            url=self.absolute_url(str(n["link"]), page_url=self._home),
            info=status,
            cover=(
                self.absolute_url(str(media["source_url"]), page_url=self._home)
                if media.get("source_url")
                else ""
            ),
        )

    def search(self, query: str) -> List[SearchResult]:
        data = self.scraper.get_json(
            f"{self.api}novel?search={quote_plus(query)}&per_page=50&_embed"
        )
        statuses = self._status_names()
        return [self._result(n, statuses) for n in data or []][:50]

    # -- novel --------------------------------------------------------- #

    def _novel_slug(self, url: str) -> str:
        return [s for s in urlparse(url).path.split("/") if s][-1]

    def _novel_term(self, title: str, url: str) -> Dict[str, Any]:
        novel = self.scraper.get_json(f"{self.api}novel?slug={self._novel_slug(url)}&_fields=id")
        if isinstance(novel, list) and novel:
            terms = self.scraper.get_json(
                f"{self.api}parent_novel?slug=novel-{novel[0]['id']}&_fields=id,name,count"
            )
            if isinstance(terms, list) and terms and isinstance(terms[0], dict):
                return terms[0]
        # Fallback: exact name match on the term list
        terms = self.scraper.get_json(
            f"{self.api}parent_novel?search={quote_plus(title)}&_fields=id,name,count"
        )
        for term in terms if isinstance(terms, list) else []:
            if unescape(term.get("name", "")).strip() == title:
                return term
        raise LNException(f"No chapter collection for {url}")

    def _parse_page(self, soup: PageSoup, novel: Novel) -> None:
        info = soup.select_one(".novel-info")
        if not info:
            raise LNException(f"Novel page layout not recognised: {novel.url}")

        title_el = info.select_one(".novel-title")
        novel.title = title_el.get_text(" ", strip=True) if title_el else ""

        author_el = info.select_one(".novel-author")
        if author_el:
            raw = re.sub(r"^\s*Author:\s*", "", author_el.get_text(" ", strip=True))
            names = [n.strip() for n in raw.split(" / ") if n.strip()]
            novel.author = ", ".join(names)

        novel.tags = []
        seen = set()
        for tag in info.select(".novel-tag"):
            name = tag.get_text(" ", strip=True)
            if name and name.lower() not in seen:
                seen.add(name.lower())
                novel.tags.append(name)

        desc = info.select_one(".novel-description")
        if desc:
            paras = ["\n".join(p.get_text("\n", strip=True).splitlines()) for p in desc.select("p")]
            paras = [p for p in paras if p]
            novel.synopsis = "\n\n".join(paras) if paras else desc.get_text("\n", strip=True)

        badge = soup.select_one(".cover-status")
        label = badge.get_text(" ", strip=True).lower() if badge else ""
        novel.status = parse_status(label) or NovelStatus.unknown.value

        img = soup.select_one("img.novel-cover")
        if img:
            novel.cover_url = image_url(self, img, page_url=novel.url)

    def _page_chapters(self, soup: PageSoup, slug: str) -> Dict[str, str]:
        """Chapter slug -> the chapter's own name, from the novel page rows.

        The REST title only carries "Chapter N"; the row has the name in
        ``.bt-ch-title`` (the date in ``.bt-ch-date`` is left out).
        """
        out: Dict[str, str] = {}
        for a in soup.select("a.bt-ch[href], a.chapter-row[href]"):
            path = [s for s in urlparse(str(a["href"])).path.split("/") if s]
            if len(path) == 2 and path[0] == slug and re.fullmatch(r"chapter-[\w-]+", path[1]):
                name = a.select_one(".bt-ch-title")
                out[path[1]] = name.get_text(" ", strip=True) if name else ""
        for a in soup.select("a[href]"):
            path = [s for s in urlparse(str(a["href"])).path.split("/") if s]
            if len(path) == 2 and path[0] == slug and re.fullmatch(r"chapter-[\w-]+", path[1]):
                out.setdefault(path[1], "")
        return out

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        self._parse_page(soup, novel)
        slug = self._novel_slug(novel.url)
        page_chapters = self._page_chapters(soup, slug)
        page_slugs = set(page_chapters)

        term = self._novel_term(novel.title, novel.url)
        posts: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(
                f"{self.api}chapter?parent_novel={term['id']}&per_page={_PER_PAGE}"
                f"&page={page}&orderby=date&order=asc"
                "&_fields=id,link,title,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < _PER_PAGE:
                break

        prefix = re.compile(r"^\s*" + re.escape(novel.title) + r"\s*[–—-]\s*")
        locked = 0
        seen = set()
        for post in posts:
            link = post.get("link", "")
            title = unescape(post.get("title", {}).get("rendered", "")).strip()
            if (post.get("content") or {}).get("protected") or title.lower().startswith(
                ("protected:", "private:")
            ):
                locked += 1
                continue
            if link in seen:
                continue
            seen.add(link)
            slug_ = urlparse(link).path.strip("/").split("/")[-1]
            title = page_chapters.get(slug_) or prefix.sub("", title, count=1).strip()
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                title=title,
                url=link,
                volume=1,
                post_id=post["id"],
            )

        listed = {urlparse(c.url).path.strip("/").split("/")[-1] for c in novel.chapters}
        gated = len(page_slugs - listed)
        if gated or locked:
            logger.info(
                "Skipped %d Patreon-gated and %d protected chapter(s) of %s",
                gated,
                locked,
                novel.url,
            )
        novel.add_volume(id=1)

    def download_chapter(self, chapter: Chapter) -> None:
        post_id = chapter.get("post_id")
        if not post_id:
            raise LNException(f"No post id for {chapter.url}")
        data = self.scraper.get_json(f"{self.api}chapter/{post_id}?_fields=content.rendered")
        html = (data.get("content") or {}).get("rendered", "")
        if not html:
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(self.scraper.make_soup(html).body)
