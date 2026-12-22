import csv
import io
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set
import zipfile

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult

logger = logging.getLogger(__name__)

INDEX_URL = "https://www.aozora.gr.jp/index_pages/list_person_all_extended_utf8.zip"

_WORK_INDEX: Optional[List[Dict[str, Any]]] = None


class AozoraCrawler(CrawlerTemplate):
    """Aozora Bunko: public-domain Japanese literature."""

    base_url = "https://www.aozora.gr.jp/"
    language = "ja"
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip().lower()
        if not query:
            return []
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for row in self._load_index():
            if query not in row["title"].lower() and query not in row["reading"].lower():
                continue
            if row["id"] in seen or not row["card"]:
                continue
            seen.add(row["id"])
            results.append(
                SearchResult(
                    title=row["title"],
                    url=row["card"],
                    info=", ".join(row["authors"]),
                )
            )
            if len(results) >= 20:
                break
        return results

    def _load_index(self) -> List[Dict[str, Any]]:
        global _WORK_INDEX
        if _WORK_INDEX is not None:
            return _WORK_INDEX

        response = self.scraper.get(INDEX_URL)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            data = archive.read(archive.namelist()[0]).decode("utf-8-sig")

        works: Dict[str, Dict[str, Any]] = {}
        for row in csv.DictReader(io.StringIO(data)):
            work_id = (row.get("作品ID") or "").strip()
            if not work_id:
                continue
            entry = works.get(work_id)
            if entry is None:
                entry = {
                    "id": work_id,
                    "title": (row.get("作品名") or "").strip(),
                    "reading": (row.get("作品名読み") or "").strip(),
                    "card": (row.get("図書カードURL") or "").strip(),
                    "authors": [],
                }
                works[work_id] = entry
            name = "{} {}".format(
                (row.get("姓") or "").strip(), (row.get("名") or "").strip()
            ).strip()
            if name and name not in entry["authors"]:
                entry["authors"].append(name)

        _WORK_INDEX = list(works.values())
        logger.info("Aozora index: %d works", len(_WORK_INDEX))
        return _WORK_INDEX

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(self.absolute_url(novel.url))

        title_table = soup.select_one('table[summary="タイトルデータ"]')
        novel.title = self._cell(title_table, "作品名")
        novel.author = self._cell(title_table, "著者名")
        reading = self._cell(title_table, "作品名読み")
        if reading:
            novel.alternative_titles = [reading]

        work_table = soup.select_one('table[summary="作品データ"]')
        novel.synopsis = self._cell(work_table, "作品について")
        classification = self._cell(work_table, "分類")
        novel.genres = [classification] if classification else []
        notation = self._cell(work_table, "文字遣い種別")
        novel.tags = [notation] if notation else []
        novel.status = "Completed"

        base_table = soup.select_one('table[summary="底本データ"]')
        novel.original_publisher = self._cell(base_table, "出版社")

        editors: List[str] = []
        for table in soup.select('table[summary="工作員データ"]'):
            for td in table.select("td.header"):
                if td.get_text(strip=True).rstrip("：:") not in ("入力", "校正"):
                    continue
                sibling = self._next_td(td)
                if sibling:
                    value = sibling.get_text(" ", strip=True)
                    if value and value not in editors:
                        editors.append(value)
        novel.editors = editors

        translators: List[str] = []
        for table in soup.select('table[summary="作家データ"]'):
            role = self._cell(table, "分類")
            if role and "翻訳" in role:
                name = self._cell(table, "作家名")
                if name and name not in translators:
                    translators.append(name)
        novel.translators = translators

        volume = novel.add_volume(title="Volume 1")
        seen: Set[str] = set()
        for anchor in soup.select('table.download a[href$=".html"]'):
            href = anchor.get("href")
            if not href or href.startswith("http") or "/files/" not in href:
                continue
            if href in seen:
                continue
            seen.add(href)
            novel.add_chapter(
                volume=volume.id,
                title=novel.title,
                url=self.absolute_url(href),
            )
        if len(novel.chapters) > 1:
            for index, chapter in enumerate(novel.chapters, 1):
                chapter.title = f"{novel.title} ({index})"

    @staticmethod
    def _next_td(tag: PageSoup) -> PageSoup:
        sibling = tag.next_sibling
        while sibling and sibling.name != "td":
            sibling = sibling.next_sibling
        return sibling

    @staticmethod
    def _cell(table: PageSoup, label: str) -> str:
        if not table:
            return ""
        for td in table.select("td.header"):
            if label in td.get_text(strip=True):
                sibling = AozoraCrawler._next_td(td)
                if sibling:
                    return sibling.get_text(" ", strip=True)
        return ""

    def download_chapter(self, chapter: Chapter) -> None:
        response = self.scraper.get(self.absolute_url(chapter.url))
        raw = response.content
        encoding = "shift_jis"
        match = re.search(rb"""charset=["']?([A-Za-z0-9_-]+)""", raw[:3000])
        if match:
            encoding = match.group(1).decode("ascii", "ignore").strip().lower()
            if encoding in ("shift-jis", "x-sjis", "sjis"):
                encoding = "shift_jis"

        soup = self.scraper.make_soup(raw, encoding)
        body = soup.select_one(".main_text")
        if not body:
            logger.warning("No main_text in %s", chapter.url)
            chapter.body = ""
            return

        for tag in body.select("rp, rt"):
            tag.decompose()
        for tag in body.select("ruby, rb"):
            if tag.tag is not None:
                tag.tag.unwrap()
        for node in [body, *body.find_all(True)]:
            if node.tag is not None:
                node.tag.smooth()

        chapter.body = self.cleaner.extract_contents(body)
