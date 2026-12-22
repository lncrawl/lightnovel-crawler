import logging
import re
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

LABEL_PATH = "/search/label/"
LABEL_INDEX_PATH = "/2000/01/list.html"
CHAPTER_NUM_RE = re.compile(r"第\s*(\d+)\s*[章回节话集]")
PROLOGUE_RE = re.compile(r"序|前言|楔子|简介|prologue", re.IGNORECASE)
MAX_PAGES = 500


class XbookcnCrawler(SoupTemplate):
    base_url = ["https://book.xbookcn.net/"]
    language = "zh"
    is_adult = True
    can_search = True
    chapter_body_selector = "div.post-body"
    _posts_cache: Dict[str, List[Tuple[str, str]]]

    def initialize(self) -> None:
        self._posts_cache = {}

    def _site(self) -> str:
        return self.scraper.origin.rstrip("/")

    def _label_url(self, name: str) -> str:
        return f"{self._site()}{LABEL_PATH}{quote(name)}"

    def _label_name(self, url: str) -> str:
        return unquote(urlparse(url).path[len(LABEL_PATH) :]).strip("/")

    def _label_names(self) -> List[str]:
        """Novel labels in directory order, deduplicated (cached per run)."""
        cached = getattr(self, "_xbook_labels", None)
        if cached is not None:
            return cached
        names: List[str] = []
        seen: Set[str] = set()
        try:
            soup = self.scraper.get_soup(f"{self._site()}{LABEL_INDEX_PATH}")
        except Exception as e:
            logger.warning("Could not read the label directory: %s", e)
            # Not cached: the next call retries the fetch.
            return names
        for a in soup.select("a[href]"):
            path = urlparse(str(a.get("href") or "")).path
            if not path.startswith(LABEL_PATH):
                continue
            name = unquote(path[len(LABEL_PATH) :]).strip().strip("/")
            if name and name not in seen:
                seen.add(name)
                names.append(name)
        self._xbook_labels = names
        return names

    def _posts(self, soup: PageSoup) -> List[Tuple[str, str]]:
        posts: List[Tuple[str, str]] = []
        for a in soup.select("h3.post-title a, h2.post-title a"):
            href = str(a.get("href") or "")
            title = a.get_text(" ", strip=True)
            if href and title:
                posts.append((title, self.absolute_url(href)))
        return posts

    def _older_link(self, soup: PageSoup) -> Optional[str]:
        a = soup.select_one("a.blog-pager-older-link") or soup.select_one(
            "#blog-pager-older-link a"
        )
        if a and a.get("href"):
            return self.absolute_url(str(a["href"]))
        return None

    def _label_posts(self, label_url: str) -> List[Tuple[str, str]]:
        """All posts of one label, following the older-posts pager."""
        cache = getattr(self, "_posts_cache", None)
        if cache is None:
            cache = {}
            self._posts_cache = cache
        if label_url in cache:
            return cache[label_url]
        posts: List[Tuple[str, str]] = []
        seen_pages: Set[str] = set()
        url: Optional[str] = label_url
        while url and url not in seen_pages and len(seen_pages) < MAX_PAGES:
            seen_pages.add(url)
            soup = self.scraper.get_soup(url)
            posts.extend(self._posts(soup))
            url = self._older_link(soup)
        cache[label_url] = posts
        return posts

    @staticmethod
    def _sort_key(title: str, idx: int) -> Tuple[int, int]:
        match = CHAPTER_NUM_RE.search(title)
        if match:
            return (1, int(match.group(1)) * 100000 + idx)
        if PROLOGUE_RE.search(title):
            return (0, idx)
        return (2, idx)

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        names = self._label_names()
        needle = query.lower()
        results: List[SearchResult] = []
        seen: Set[str] = set()

        def add(name: str) -> None:
            if name in seen:
                return
            seen.add(name)
            results.append(SearchResult(title=name, url=self._label_url(name)))

        # Novels whose label contains the query.
        for name in names:
            if needle in name.lower():
                add(name)
                if len(results) >= 10:
                    return results

        # Posts matching the query; map each post title to its longest label.
        try:
            soup = self.scraper.get_soup(f"{self._site()}/search?q={quote(query)}")
        except Exception as e:
            logger.warning("Search failed: %s", e)
            return results
        for title, _url in self._posts(soup):
            matches = [n for n in names if title.startswith(n + " ")]
            if matches:
                add(max(matches, key=len))
            if len(results) >= 10:
                break
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        name = self._label_name(novel.url)
        if not name:
            raise LNException(f"Not a novel label URL: {novel.url}")
        novel.title = name

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        pass

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        pass

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        pass

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        pass

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        name = self._label_name(novel.url)
        posts = self._label_posts(novel.url)
        synopsis_url = None
        for title, url in posts:
            if not title.startswith(name + " "):
                continue
            rest = title[len(name) + 1 :].strip()
            if rest.startswith("内容简介"):
                synopsis_url = url
                break
        if not synopsis_url:
            return
        try:
            soup_post = self.scraper.get_soup(synopsis_url)
            body = soup_post.select_one("div.post-body")
            if body:
                synopsis = self.cleaner.extract_contents(body)
                # The first line of the synopsis post is "作者：<name>".
                match = re.match(r"<p>作者[：:]\s*([^<]+?)\s*</p>", synopsis)
                if match:
                    novel.author = match.group(1)
                    synopsis = synopsis[match.end() :]
                novel.synopsis = synopsis
        except Exception as e:
            logger.warning("Synopsis failed: %s", e)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        name = self._label_name(novel.url)
        posts = self._label_posts(novel.url)
        logger.info("Found %d posts under label %s", len(posts), name)

        synopsis_seen = False
        chapter_posts: List[Tuple[int, str, str]] = []
        seen: Set[str] = set()
        for idx, (title, url) in enumerate(posts):
            if not title.startswith(name + " ") or url in seen:
                continue
            seen.add(url)
            rest = title[len(name) + 1 :].strip()
            if rest.startswith("内容简介") and not synopsis_seen:
                synopsis_seen = True
                continue
            chapter_posts.append((idx, title, url))

        chapter_posts.sort(key=lambda p: self._sort_key(p[1], p[0]))
        for i, (_idx, title, url) in enumerate(chapter_posts, start=1):
            # Post titles are "<novel name> 第N章 <title>"; keep the chapter part.
            chapter_title = title[len(name) + 1 :].strip()
            novel.add_chapter(id=i, title=chapter_title, url=url)
        logger.info("Found %d chapters", len(novel.chapters))
