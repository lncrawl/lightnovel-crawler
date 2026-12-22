"""midnightrambles.in: WordPress (REST API). A novel is a post in category
"Novel" (id 545) whose body is the novel page with a table of contents; each
chapter is its own post (fetched by slug). Lock state measured on all 36
novels: no protected posts, no paywall; TOC entries without a link are not
published and are skipped (logged)."""

from html import unescape
import logging
import re
from typing import Any, List
from urllib.parse import quote_plus, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)
NOVEL_CAT = 545
STATUS = {
    602967745: NovelStatus.completed.value,
    602967746: NovelStatus.ongoing.value,
    602967755: NovelStatus.hiatus.value,
}
CHAPTER_PATH = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")
PLACEHOLDER = re.compile(r"midnight-rambles|^data:|\.svg", re.IGNORECASE)
# Support / sponsor / navigation boilerplate added by the site, not story text.
NOISE = re.compile(
    r"patreon|ko-?fi|for patrons|advance(d)? chapter|bonus chapter|support me|"
    r"adblock|sponsor|become a patron|^translator:|^editor:|table of contents",
    re.IGNORECASE,
)
SYNOPSIS_END = re.compile(
    r"^(NU Link|Schedule|Tags?\s*:|Raw Link|Table of Contents|Translator|Status|"
    r"Alternative|Author|Genre|Why I|Previous|Next)",
    re.IGNORECASE,
)


class MidnightRamblesCrawler(CrawlerTemplate):
    base_url = [
        "https://midnightrambles.in/",
        "https://www.midnightrambles.in/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @property
    def api(self) -> str:
        return f"{self._home()}wp-json/wp/v2/"

    def _novels(self, query: str = "") -> List[Any]:
        out: List[Any] = []
        for page in range(1, 11):  # page cap
            data = self.scraper.get_json(
                f"{self.api}posts?categories={NOVEL_CAT}&per_page=100&page={page}"
                f"&orderby=title&order=asc&_fields=title,link{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    def search(self, query: str) -> List[SearchResult]:
        return [
            SearchResult(title=unescape(d["title"]["rendered"]).strip(), url=d["link"])
            for d in self._novels(f"&search={quote_plus(query)}")
        ]

    def read_novel(self, novel: Novel) -> None:
        slug = urlparse(novel.url).path.rstrip("/").split("/")[-1]
        data = self.scraper.get_json(
            f"{self.api}posts?slug={quote_plus(slug)}&_fields=id,title,categories,content.rendered"
        )
        if not isinstance(data, list) or not data:
            raise LNException(f"No novel post for {novel.url}")
        post = data[0]
        soup = require(
            self.scraper.make_soup(post["content"]["rendered"]).body,
            "novel post content",
            novel.url,
        )
        novel.title = unescape(post["title"]["rendered"]).strip()
        novel.status = next(
            (STATUS[c] for c in post.get("categories", []) if c in STATUS),
            NovelStatus.unknown.value,
        )
        novel.synopsis = self._synopsis(soup)
        tags: List[Any] = []
        for p in soup.find_all("p"):
            m = re.match(r"^Tags?\s*:\s*(.+)$", p.get_text(" ", strip=True), re.IGNORECASE)
            if m:
                tags = [t.strip() for t in m.group(1).split(",") if t.strip()]
        novel.tags = tags
        for img in soup.find_all("img"):
            src = str(img.get("data-src") or img.get("data-orig-file") or img.get("src") or "")
            if src and not PLACEHOLDER.search(src):
                novel.cover_url = (
                    src if src.startswith("http") else self.absolute_url(src, novel.url)
                )
                break
        self._chapters(soup, novel)
        novel.add_volume(id=1)

    def _synopsis(self, soup: PageSoup) -> str:
        lines = [p.get_text(" ", strip=True) for p in soup.find_all(["p", "h2", "h3", "h4"])]
        start = next(
            (
                i + 1
                for i, t in enumerate(lines)
                if re.match(r"^(description|summary)\s*:?$", t, re.IGNORECASE)
            ),
            None,
        )
        if start is None:
            return ""
        out: List[Any] = []
        for t in lines[start:]:
            if SYNOPSIS_END.match(t):
                break
            if t:
                out.append(t)
        return "\n".join(out)

    def _chapters(self, soup: PageSoup, novel: Novel) -> None:
        seen = set()
        for a in soup.find_all("a", href=True):
            u = urlparse(str(a["href"]))
            if u.netloc not in (
                "midnightrambles.in",
                "www.midnightrambles.in",
            ) or not CHAPTER_PATH.match(u.path):
                continue
            url = f"https://midnightrambles.in{u.path.rstrip('/')}/"
            if url in seen or url.rstrip("/") == novel.url.rstrip("/"):
                continue
            seen.add(url)
            novel.add_chapter(
                title=a.get_text(" ", strip=True),
                url=url,
                volume=1,
            )
        locked = sum(
            1
            for td in soup.find_all("td")
            if not td.find("a")
            and re.match(r"(chapter|ch\.?|\d)", td.get_text(strip=True), re.IGNORECASE)
        )
        if locked:
            logger.info(
                "Skipped %d unpublished (unlinked) chapter entries of %s",
                locked,
                novel.url,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        slug = urlparse(chapter.url).path.rstrip("/").split("/")[-1]
        data = self.scraper.get_json(
            f"{self.api}posts?slug={quote_plus(slug)}&_fields=content.rendered"
        )
        soup = self.scraper.make_soup(data[0]["content"]["rendered"]).body
        soup = require(soup, "chapter body", chapter.url)
        for el in soup.find_all(["p", "hr"]):
            text = el.get_text(" ", strip=True)
            if el.name == "hr" or (len(text) < 400 and NOISE.search(text)):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(soup)
