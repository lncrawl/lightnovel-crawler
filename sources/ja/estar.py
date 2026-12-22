"""estar.jp (エブリスタ / EveryStar) — Japanese user-submitted web novel site."""

import html as html_lib
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_NOVEL_ID = re.compile(r"/novels/(\d+)")
_NUXT_DATA = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_PAGE_RE = re.compile(r"(\d+)\s*ページ")
_EP_COUNT_RE = re.compile(r"全\d+エピソード")
_STATUS = {
    "連載中": "Ongoing",
    "完結": "Completed",
    "休載中": "Hiatus",
    "休載": "Hiatus",
    "休止中": "Hiatus",
    "終了": "Completed",
}
_WRITING_STATUS = {
    "writing": "連載中",
    "finished": "完結",
    "paused": "休載中",
}
_ADULT_LABELS = {"過激表現", "R18", "18禁", "成人向け"}
_PAYWALL_MARKERS = ("有料", "購入", "課金", "EXコース")
_MAX_SEARCH_PAGES = 2
_MAX_EPISODE_PAGES = 500
_MAX_CHAPTER_VIEWER_PAGES = 1000

_REACTIVE = {"Reactive", "ShallowReactive", "Ref", "ShallowRef"}
_DEVALUE_TAGS = {
    "Reactive",
    "ShallowReactive",
    "Ref",
    "EmptyRef",
    "Date",
    "Set",
    "Map",
    "BigInt",
}


def _devalue_loads(flat: List[Any]) -> Any:
    if not flat:
        return None
    memo: Dict[int, Any] = {}
    bad: Set[int] = set()

    def revive(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, int):
            return value
        if value < 0:
            return None
        if value >= len(flat):
            bad.add(value)
            return None
        if value in memo:
            return memo[value]
        item = flat[value]
        if isinstance(item, dict):
            out: Dict[str, Any] = {}
            memo[value] = out
            for key, child in item.items():
                out[key] = revive(child)
            return out
        if isinstance(item, list):
            head = item[0] if item else None
            if isinstance(head, str) and head in _REACTIVE:
                memo[value] = None
                inner = revive(item[1]) if len(item) == 2 else None
                memo[value] = inner
                return inner
            if isinstance(head, str) and head in _DEVALUE_TAGS:
                memo[value] = None
                return None
            out_list: List[Any] = []
            memo[value] = out_list
            for child in item:
                out_list.append(revive(child))
            return out_list
        memo[value] = item
        return item

    result = revive(0)
    if bad:
        logger.warning(
            "devalue: %d distinct index(es) past the end of a %d-item array (max %d)",
            len(bad),
            len(flat),
            max(bad),
        )
    return result


def _collect_works(node: Any, out: List[Dict[str, Any]], seen: Set[str], visited: Set[int]) -> None:
    if isinstance(node, dict):
        if id(node) in visited:
            return
        visited.add(id(node))
        work_id = node.get("workId")
        title = node.get("title")
        if work_id and title:
            key = str(work_id)
            if key not in seen:
                seen.add(key)
                out.append(node)
            return
        for value in node.values():
            _collect_works(value, out, seen, visited)
    elif isinstance(node, list):
        if id(node) in visited:
            return
        visited.add(id(node))
        for value in node:
            _collect_works(value, out, seen, visited)


class EstarCrawler(CrawlerTemplate):
    base_url = ["https://estar.jp/"]
    language = "ja"
    can_search = True
    request_rate_limit = 3

    def initialize(self) -> None:
        self._ranges: Optional[Dict[int, int]] = None

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @staticmethod
    def _novel_id(url: str) -> str:
        match = _NOVEL_ID.search(url or "")
        if not match:
            raise LNException(f"No estar novel id in {url!r}")
        return match.group(1)

    def _works(self, url: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        response = self.scraper.get(url, params=params)
        text = response.text
        match = _NUXT_DATA.search(text)
        if not match:
            logger.warning("estar: no Nuxt payload at %s", url)
            return []
        try:
            data = _devalue_loads(json.loads(match.group(1)))
        except (TypeError, ValueError) as error:
            raise LNException("Cannot decode the site payload") from error
        out: List[Dict[str, Any]] = []
        _collect_works(data, out, set(), set())
        return [work for work in out if work.get("isPicture") is not True]

    def _result(self, work: Dict[str, Any]) -> Optional[SearchResult]:
        if work.get("isAiGenerated") is True:
            return None
        work_id = str(work.get("workId") or "")
        title = str(work.get("title") or "").strip()
        if not work_id or not title:
            return None
        info_parts: List[str] = []
        status = _WRITING_STATUS.get(str(work.get("writingStatus") or ""))
        if status:
            info_parts.append(status)
        catchphrase = str(work.get("catchphrase") or "").strip()
        if catchphrase:
            info_parts.append(catchphrase[:60])
        cover_name = str(work.get("coverImageName") or "").strip()
        preset_name = str(work.get("coverPresetImageName") or "").strip()
        cover = (
            f"https://img.estar.jp/public/user_upload/{cover_name}"
            if cover_name
            else f"https://img.estar.jp/public/novel_cover_preset/{preset_name}"
            if preset_name
            else ""
        )
        return SearchResult(
            title=title,
            url=f"{self._home()}novels/{work_id}",
            info=" | ".join(info_parts),
            cover=cover,
        )

    def _episodes(self, novel_id: str) -> Tuple[List[Tuple[str, int]], int]:
        episodes: List[Tuple[str, int]] = []
        seen_pages: Set[int] = set()
        locked = 0
        home = self._home()
        for page in range(1, _MAX_EPISODE_PAGES + 1):
            url = f"{home}novels/{novel_id}/episodes"
            soup = (
                self.scraper.get_soup(url)
                if page == 1
                else self.scraper.get_soup(url, params={"page": page})
            )
            added = 0
            for item in soup.select(".episodeList .item"):
                label = item.select_one(".label")
                meta = item.select_one(".meta")
                title = label.get_text(" ", strip=True) if label else ""
                meta_text = meta.get_text(" ", strip=True) if meta else ""
                classes = str(item.get("class") or "").lower()
                if not title or not meta_text.isdigit() or "lock" in classes:
                    locked += 1
                    continue
                start = int(meta_text)
                if start in seen_pages:
                    continue
                seen_pages.add(start)
                episodes.append((title, start))
                added += 1
            if added == 0:
                break
        episodes.sort(key=lambda item: item[1])
        return episodes, locked

    def _total_pages(self, soup: PageSoup) -> Optional[int]:
        if not soup.tag:
            return None
        for node in soup.tag.find_all(string=_EP_COUNT_RE):
            parent = node.parent
            for _ in range(6):
                if parent is None:
                    break
                match = _PAGE_RE.search(parent.get_text(" ", strip=True))
                if match:
                    return int(match.group(1))
                parent = parent.parent
        return None

    def _build_ranges(
        self, episodes: List[Tuple[str, int]], total_pages: Optional[int]
    ) -> Dict[int, int]:
        ranges: Dict[int, int] = {}
        for index, (_, start) in enumerate(episodes):
            if index + 1 < len(episodes):
                ranges[start] = episodes[index + 1][1] - 1
            elif total_pages is not None and total_pages >= start:
                ranges[start] = total_pages
        return ranges

    def _paragraphs(self, content: PageSoup, chapter_url: str) -> List[str]:
        paragraphs: List[str] = []
        if not content.tag:
            return paragraphs
        for node in content.tag.descendants:
            if isinstance(node, NavigableString):
                parent = node.parent
                if isinstance(parent, Tag) and parent.name in ("script", "style"):
                    continue
                for line in str(node).split("\n"):
                    line = line.strip()
                    if line:
                        paragraphs.append(f"<p>{html_lib.escape(line)}</p>")
            elif isinstance(node, Tag) and node.name == "img":
                src = node.get("src") or node.get("data-src")
                if src:
                    url = self.absolute_url(str(src), page_url=chapter_url)
                    paragraphs.append(f'<p><img src="{html_lib.escape(url, quote=True)}" /></p>')
        return paragraphs

    def _ensure_ranges(self, novel_id: str) -> Optional[Dict[int, int]]:
        if self._ranges is not None:
            return self._ranges
        episodes, _ = self._episodes(novel_id)
        if not episodes:
            return None
        total = self._total_pages(self.scraper.get_soup(f"{self._home()}novels/{novel_id}"))
        self._ranges = self._build_ranges(episodes, total)
        return self._ranges

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            params: Dict[str, Any] = {"keyword": query}
            if page > 1:
                params["page"] = page
            added = 0
            for work in self._works(f"{self._home()}novels", params):
                result = self._result(work)
                if result is None or result.url in seen:
                    continue
                seen.add(result.url)
                results.append(result)
                added += 1
            if added == 0 or len(results) >= 50:
                break
        return results[:50]

    def _payload_work(self, text: str, novel_id: str) -> Optional[Dict[str, Any]]:
        match = _NUXT_DATA.search(text or "")
        if not match:
            return None
        try:
            data = _devalue_loads(json.loads(match.group(1)))
        except (TypeError, ValueError):
            return None
        works: List[Dict[str, Any]] = []
        _collect_works(data, works, set(), set())
        for work in works:
            if str(work.get("workId") or "") == novel_id:
                return work
        return None

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Web Novel"
        url = self.absolute_url(novel.url)
        novel_id = self._novel_id(url)
        response = self.scraper.get(url)
        soup = self.scraper.make_soup(response.text)
        payload_work = self._payload_work(response.text, novel_id)
        if payload_work is not None and payload_work.get("isAiGenerated") is True:
            novel.is_mtl = True
        is_restricted = payload_work is not None and payload_work.get("isRestricted") is True

        heading = soup.select_one(".novelData h1.title") or soup.select_one("h1")
        if not heading:
            raise LNException(f"Cannot parse estar title at {novel.url!r}")
        novel.title = heading.get_text(" ", strip=True)

        author = soup.select_one(".novelData a.nickname")
        if author and author.get_text(" ", strip=True):
            novel.author = author.get_text(" ", strip=True)
        else:
            og_title = soup.select_one('meta[property="og:title"]')
            og_text = str(og_title.get("content") or "") if og_title else ""
            novel.author = og_text.rsplit("／", 1)[-1].strip() if "／" in og_text else ""

        cover_meta = soup.select_one('.novelData .image meta[itemprop="url"]') or soup.select_one(
            'meta[property="og:image"]'
        )
        if cover_meta and cover_meta.get("content"):
            novel.cover_url = self.absolute_url(str(cover_meta.get("content") or ""), page_url=url)

        description = soup.select_one('meta[name="description"]')
        if description and description.get("content"):
            novel.synopsis = str(description.get("content") or "").strip()
        else:
            copy = soup.select_one(".novelData .copy")
            if copy:
                novel.synopsis = copy.get_text("\n", strip=True)

        bar = soup.select_one(".novelInformationBar") or soup
        genres: List[str] = []
        status = "Unknown"
        is_adult = False
        for label in bar.select(".labels .label"):
            text = label.get_text(" ", strip=True)
            link = label.select_one("a.tag")
            if link and text:
                genres.append(text)
            elif text in _STATUS:
                status = _STATUS[text]
            if text in _ADULT_LABELS or "R18" in text:
                is_adult = True
        novel.status = status

        tags: List[str] = []
        tags_box = soup.select_one(".tags")
        if tags_box:
            for link in tags_box.select("a.tag"):
                text = link.get_text(" ", strip=True)
                if text and text not in genres and text not in tags:
                    if text in _ADULT_LABELS or "R18" in text:
                        is_adult = True
                    tags.append(text)
        novel.is_adult = is_adult or is_restricted
        novel.genres = list(dict.fromkeys(genres))
        novel.tags = tags

        episodes, locked = self._episodes(novel_id)
        self._ranges = self._build_ranges(episodes, self._total_pages(soup))
        if locked:
            logger.info("%s: skipped %d locked episode(s)", novel.url, locked)

        volume = novel.add_volume()
        for title, start in episodes:
            novel.add_chapter(
                title=title,
                url=f"{self._home()}novels/{novel_id}/viewer/?page={start}",
                volume=volume.id,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.absolute_url(chapter.url)
        novel_id = self._novel_id(url)
        match = re.search(r"[?&]page=(\d+)", url)
        if not match:
            raise LNException(f"No viewer page in {chapter.url}")
        start = int(match.group(1))
        ranges = self._ensure_ranges(novel_id)
        end = ranges.get(start) if ranges else None

        parts: List[str] = []
        paywalled = False
        previous_html = ""
        page = start
        home = self._home()
        while page - start < _MAX_CHAPTER_VIEWER_PAGES:
            soup = self.scraper.get_soup(
                f"{home}novels/{novel_id}/viewer/",
                params={"page": page},
            )
            main = soup.select_one(".mainBody")
            content = soup.select_one(".mainBody .content")
            title_only = soup.select_one(".mainBody h1.titleOnly")
            if main and not content and not title_only:
                main_text = main.get_text(" ", strip=True)
                if main_text and any(m in main_text for m in _PAYWALL_MARKERS):
                    paywalled = True
            if content:
                content_html = str(content)
                if end is None and page > start and content_html == previous_html:
                    break
                previous_html = content_html
                for node in content.select("rt, rp"):
                    node.decompose()
                parts.extend(self._paragraphs(content, url))
            elif end is None and page > start and title_only:
                break
            page += 1
            if end is not None and page > end:
                break

        body = "\n".join(parts)
        if not body and paywalled:
            raise LNException(f"Chapter is locked: {chapter.url}")
        if not body.strip():
            raise LNException(f"No prose: {chapter.url}")
        chapter.body = body
