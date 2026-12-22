"""futiledevices.blog (Futile Devices) - Chinese BL fan translations.

WordPress block theme. The home page embeds a JSON index (``script#fd-auto-projects-data``,
``routes``) of the novels the site lists, with URL, code, title, status, author and genres;
search reads it. Project pages the index omits (discontinued or prototype pages) are found
in the WP REST ``pages`` collection by their ``CODE – Title`` title. A novel page lists its
chapters in the table of contents as dated post links (``/YYYY/MM/DD/slug/``); bodies are
the post pages. Announcement and review posts are not chapters.
"""

import html
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Set, cast

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume, parse_status
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_POST_RE = re.compile(r"^https://futiledevices\.blog/\d{4}/\d{2}/\d{2}/[^/]+/$")
_PROJECT_TITLE = re.compile(r"^([A-Z][A-Z0-9]{0,3})\s+[–-]\s+")
_MAX_PAGE_PAGES = 5
_NAV_SEL = (
    ".sharedaddy, .sd-block, .jetpack-likes-widget-unloaded, .fd-universal-chapter-navigation"
)
_NON_CHAPTER_RE = re.compile(
    r"(?:^|-)(?:discontinu|announcement|project-update|notice|novel-review)"
)
_AUTHOR_RE = re.compile(
    r"Project Details\s+Author:\s*(.+?)\s+(?:Native Title:|Genre:|Tags:|Table of Contents)"
)


def _text(tag: PageSoup) -> str:
    return " ".join(tag.get_text(separator=" ", strip=True).split()) if tag else ""


def _is_nav_p(paragraph: PageSoup, site: str) -> bool:
    """A paragraph made only of same-site links and separators ("Main Page · Next Chapter →")."""
    links = paragraph.select("a[href]")
    if not links or any(not str(a.get("href") or "").startswith(site) for a in links):
        return False
    own = paragraph.text
    for link in links:
        own = own.replace(link.text, "", 1)
    return re.sub(r"[·←→\s]", "", own) == ""


class FutileDevicesCrawler(SoupTemplate):
    base_url = ["https://futiledevices.blog/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._routes: List[Dict[str, Any]] = []
        self._routes_loaded = False

    def _index(self) -> List[Dict[str, Any]]:
        if not self._routes_loaded:
            node = self.scraper.get_soup(self.scraper.origin).select_one(
                "script#fd-auto-projects-data"
            )
            if not node or not node.string:
                raise LNException("futiledevices novel index not found on the home page")
            routes = json.loads(node.string)["routes"]
            known = {r["url"].rstrip("/") for r in routes}
            routes += self._project_pages(known)
            self._routes = routes
            self._routes_loaded = True
        return cast(List[Dict[str, Any]], self._routes)

    def _project_pages(self, known: Set[str]) -> List[Dict[str, Any]]:
        recs: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGE_PAGES + 1):
            batch = (
                self.scraper.get_json(
                    f"{self.scraper.origin}wp-json/wp/v2/pages"
                    f"?per_page=100&page={page}&_fields=link,title"
                )
                or []
            )
            recs += batch
            if len(batch) < 100:
                break
        found: List[Dict[str, Any]] = []
        for rec in recs:
            title = html.unescape(rec.get("title", {}).get("rendered", "")).strip()
            match = _PROJECT_TITLE.match(title)
            if not match or not rec.get("link") or rec["link"].rstrip("/") in known:
                continue
            found.append(
                {
                    "code": match.group(1),
                    "name": title[match.end() :].strip(),
                    "url": rec["link"],
                    "status": "",
                    "author": self._page_author(rec["link"]),
                    "genres": "",
                }
            )
        return found

    def _page_author(self, url: str) -> str:
        ec = self.scraper.get_soup(url).select_one(".entry-content")
        match = _AUTHOR_RE.search(" ".join(ec.get_text(separator=" ").split())) if ec else None
        return match.group(1).strip() if match else ""

    @staticmethod
    def _result(route: Dict[str, Any]) -> SearchResult:
        info = " · ".join(
            x for x in (route.get("status", "").title(), route.get("author", "")) if x
        )
        return SearchResult(title=route["name"], url=route["url"], info=info)

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.strip().lower()
        hits = [
            route
            for route in self._index()
            if q in route["name"].lower() or q in route.get("author", "").lower()
        ]
        return [self._result(route) for route in hits]

    def read_novel(self, novel: Novel) -> None:
        route = next(
            (r for r in self._index() if r["url"].rstrip("/") == novel.url.rstrip("/")),
            {},
        )
        soup = self.scraper.get_soup(novel.url)
        ec = soup.select_one(".entry-content")
        if not ec:
            raise LNException(f"No novel content at {novel.url}")
        text = " ".join(ec.get_text(separator=" ").split())

        novel.title = route.get("name") or _text(soup.select_one("h1"))
        novel.author = ", ".join(
            part.strip() for part in route.get("author", "").split("/") if part.strip()
        )
        novel.status = parse_status(route.get("status", "")) or "Unknown"
        native = re.search(r"Native Title:\s*(.+?)\s+Genre:", text)
        if native:
            novel.alternative_titles = [native.group(1).strip()]
        tags = re.search(r"Tags:\s*(.+?)\s+(?:Table of Contents|Chapters)", text)
        genres = [g.strip() for g in route.get("genres", "").split("·") if g.strip()]
        tag_list = [t.strip() for t in tags.group(1).split("·")] if tags else []
        novel.tags = list(dict.fromkeys(genres + tag_list))
        syn = re.search(r"Synopsis\s+(.+?)\s+Project Details", text)
        novel.synopsis = syn.group(1).strip() if syn else ""
        og = soup.find("meta", attrs={"property": "og:image"})
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "")

        seen = set()
        for a in ec.select("a[href]"):
            url = str(a.get("href") or "").split("#")[0]
            slug = url.rstrip("/").split("/")[-1]
            if not _POST_RE.match(url) or url in seen or _NON_CHAPTER_RE.search(slug):
                continue
            seen.add(url)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=_text(a) or url.rstrip("/").split("/")[-1],
                    url=url,
                    volume=1,
                )
            )
        novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        ec = self.scraper.get_soup(chapter.url).select_one(".entry-content")
        if not ec:
            raise LNException(f"No content at {chapter.url}")
        for el in ec.select(f"script, style, {_NAV_SEL}"):
            el.decompose()
        for p in ec.find_all("p"):
            if _is_nav_p(p, self.scraper.origin):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(ec)
