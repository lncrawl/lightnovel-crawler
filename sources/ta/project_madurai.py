"""Project Madurai (projectmadurai.org) - public-domain Tamil etexts.

Every work is a static Unicode HTML file under ``/pm_etexts/utf8/`` (long
works are split into ``pmuniNNNN_NN`` parts).  ``/pmworks.html`` is the
official catalogue: one table row per (work, title, author, genre) with the
PDF and Unicode links.  A novel URL is one of those etext files; all files
sharing the same ``pmuniNNNN`` work id become its chapters.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

WORKS_URL = "https://www.projectmadurai.org/pmworks.html"

# Header/acknowledgement/footer boilerplate printed on every etext page.
_BOILERPLATE = (
    "Project Madurai",
    "pmadurai",
    "first put up",
    "last revised",
    "comments and corrections",
    "Preparation of HTML",
    "Etext file was",
    "freely distribute",
)


def _text(tag: PageSoup) -> str:
    return tag.get_text(" ", strip=True) if tag else ""


def _work_id(url: str) -> str:
    match = re.search(r"/pmuni(\d{4})", url or "")
    return match.group(1) if match else ""


def _part_key(url: str) -> Tuple[int, ...]:
    name = (url or "").rsplit("/", 1)[-1]
    match = re.search(r"pmuni\d{4}((?:_\d+)*)\.html$", name)
    if not match or not match.group(1):
        return ()
    return tuple(int(x) for x in re.findall(r"\d+", match.group(1)))


class ProjectMaduraiCrawler(SoupTemplate):
    base_url = "https://www.projectmadurai.org/"
    language = "ta"
    has_manga = False
    has_mtl = False
    can_search = True

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None

    # -- catalogue ----------------------------------------------------- #

    def _load_catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is not None:
            return self._catalog_cache

        soup = self.scraper.get_soup(WORKS_URL)
        rows: List[Dict[str, Any]] = []
        for tr in soup.select("table.sortable tbody tr"):
            cells = tr.find_all("td")
            if len(cells) < 6:
                continue
            links = [
                self.absolute_url(a["href"])
                for a in cells[5].select("a[href]")
                if str(a.get("href", "") or "").startswith("/pm_etexts/utf8/")
            ]
            if not links:
                continue
            rows.append(
                {
                    "title": _text(cells[1]),
                    "author": _text(cells[2]),
                    "genre": _text(cells[3]),
                    "links": links,
                }
            )
        self._catalog_cache = rows
        logger.info("Project Madurai catalogue: %d entries", len(rows))
        return rows

    @staticmethod
    def _results(rows: List[Dict[str, Any]]) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for row in rows:
            url = row["links"][0]
            if not row["title"] or url in seen:
                continue
            seen.add(url)
            results.append(SearchResult(title=row["title"], url=url, info=row["author"] or ""))
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip().lower()
        rows = [
            row
            for row in self._load_catalog()
            if not query
            or query in row["title"].lower()
            or query in row["author"].lower()
            or query in row["genre"].lower()
        ]
        return self._results(rows)[:20]

    # -- novel details ------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        work_id = _work_id(novel.url)
        rows = [r for r in self._load_catalog() if _work_id(r["links"][0]) == work_id]

        if rows:
            exact = next((r for r in rows if novel.url in r["links"]), rows[0])
            novel.title = exact["title"]
            novel.author = exact["author"]
            if exact["genre"]:
                novel.tags = [exact["genre"]]

            others: List[str] = []
            for row in rows:
                if row["title"] and row["title"] != novel.title and row["title"] not in others:
                    others.append(row["title"])
            novel.alternative_titles = others

            links: List[str] = []
            for row in rows:
                for link in row["links"]:
                    if link not in links:
                        links.append(link)
            links.sort(key=_part_key)
        else:
            logger.warning(
                "Work %s not in the catalogue; treating the file as one chapter",
                work_id,
            )
            links = [novel.url]
            self._fallback_title(novel)

        novel.status = NovelStatus.completed.value

        novel.add_volume(title="Volume 1")
        for index, link in enumerate(links, start=1):
            # One file is the whole work; a split work has no title per part.
            title = novel.title if len(links) == 1 else ""
            novel.add_chapter(id=index, volume=1, title=title, url=link)

    def _fallback_title(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        for selector in ("h2", "h3", "title"):
            node = soup.select_one(selector)
            if node and node.get_text(strip=True):
                novel.title = node.get_text(" ", strip=True)
                return
        novel.title = novel.url.rsplit("/", 1)[-1]

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.body or soup

        for img in body.select("img"):
            img.decompose()
        for block in body.select("ul"):
            if "Project Madurai" in block.get_text(" "):
                block.decompose()
        # The usage notice is spread over several text nodes and tags: cut the
        # run from its first line to the "freely distribute" line.
        root = body.tag
        if root is not None:
            start = root.find(string=re.compile(r"This webpage with Tamil Text"))
            end = root.find(string=re.compile(r"freely distribute this file"))
            if start is not None and end is not None:
                run: List[Any] = []
                found_end = False
                for node in start.next_elements:
                    if node is end:
                        found_end = True
                        break
                    run.append(node)
                if found_end:
                    enclosing = [parent for parent in end.parents]
                    for node in run:
                        if any(node is parent for parent in enclosing):
                            continue
                        node.extract()
                    start.extract()
                    end.extract()

            # Single lines of boilerplate (runs above are already gone).
            for text in root.find_all(string=True):
                value = str(text).strip()
                if value and any(marker in value for marker in _BOILERPLATE):
                    text.extract()

        for para in body.find_all("p"):
            if not para.get_text(strip=True) and not para.find("img"):
                para.decompose()

        chapter.body = self.cleaner.extract_contents(body)
