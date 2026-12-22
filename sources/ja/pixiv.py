"""Pixiv novels (www.pixiv.net) - Japanese."""

import html
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

SITE = "https://www.pixiv.net"
API = SITE + "/ajax"
SEARCH_PAGE_SIZE = 30
SERIES_PAGE_SIZE = 30
MAX_PAGES = 100

_SERIES_RE = re.compile(r"/novel/series/(\d+)")
_NOVEL_RE = re.compile(r"(?:novel/show\.php\?id=|/novel/)(\d+)")
_INLINE_RE = re.compile(r"\[\[(\w+):([^\[\]]*)\]\]")
_SINGLE_RE = re.compile(r"\[(?:i|b|u|s):([^\[\]]*)\]")
_DROP_RE = re.compile(r"\[(?:uploadedimage|pixivimage|jump):[^\[\]]*\]")
_CHAPTER_RE = re.compile(r"^\[chapter:(.*)\]$")
_BR_RE = re.compile(r"(?i)<br\s*/?>")
_TAG_RE = re.compile(r"<[^>]+>")


def _to_paragraphs(raw: str) -> str:
    text = _BR_RE.sub("\n", raw or "")
    text = html.unescape(_TAG_RE.sub("", text))
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(f"<p>{html.escape(line)}</p>" for line in lines if line)


def _body_to_html(content: str) -> str:
    text = content.replace("[newpage]", "\n")
    text = _DROP_RE.sub("", text)
    text = re.sub(r"(\[chapter:[^\[\]]*\])", r"\n\1\n", text)
    while True:
        new_text = _INLINE_RE.sub(lambda m: m.group(2).split(">", 1)[0].strip(), text)
        if new_text == text:
            break
        text = new_text
    text = _SINGLE_RE.sub(lambda m: m.group(1), text)

    paragraphs: List[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        heading = _CHAPTER_RE.match(line)
        if heading:
            title = heading.group(1).strip()
            if title:
                paragraphs.append(f"<h3>{html.escape(title)}</h3>")
            continue
        paragraphs.append(f"<p>{html.escape(line)}</p>")
    return "\n".join(paragraphs)


def _strip_series_prefix(title: str, series: str) -> str:
    if series and title.startswith(series):
        rest = title[len(series) :]
        if rest[:1].isspace() or not rest[:1].isascii():
            return rest.strip()
    return title


def _pixiv_tags(tags_obj: Any) -> List[str]:
    items = tags_obj.get("tags") if isinstance(tags_obj, dict) else tags_obj
    out: List[str] = []
    for item in items or []:
        name = item.get("tag") if isinstance(item, dict) else item
        if isinstance(name, str):
            name = name.strip()
            if name and name not in out:
                out.append(name)
    return out


class PixivCrawler(CrawlerTemplate):
    base_url = "https://www.pixiv.net/"
    language = "ja"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def _api(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        try:
            payload = self.scraper.get_json(f"{API}/{path}", params=params)
        except Exception as error:
            logger.warning("Pixiv request failed (%s): %s", path, error)
            return None
        if not isinstance(payload, dict) or payload.get("error"):
            message = payload.get("message") if isinstance(payload, dict) else ""
            logger.warning("Pixiv returned an error (%s): %s", path, message)
            return None
        return payload.get("body")

    def _search_page(self, word: str, order: str, page: int) -> List[SearchResult]:
        body = self._api(
            f"search/novels/{quote(word, safe='')}",
            params={"word": word, "order": order, "mode": "safe", "p": page},
        )
        data = ((body or {}).get("novel") or {}).get("data") or []
        results: List[SearchResult] = []
        for item in data:
            novel_id = str(item.get("id") or "")
            if not novel_id:
                continue
            results.append(
                SearchResult(
                    title=(item.get("title") or "").strip(),
                    url=f"{SITE}/novel/show.php?id={novel_id}",
                    info=item.get("userName") or "",
                    cover=self.absolute_url(item.get("url")) or "",
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        return self._search_page(query, "popular_d", 1)

    @staticmethod
    def _novel_id(url: str) -> Optional[str]:
        match = _NOVEL_RE.search(url or "")
        return match.group(1) if match else None

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        url = self.absolute_url(novel.url)
        series_id = None
        match = _SERIES_RE.search(url)
        if match:
            series_id = match.group(1)
        else:
            novel_id = self._novel_id(url)
            if not novel_id:
                raise LNException(f"Unsupported Pixiv URL: {novel.url}")
            body = self._api(f"novel/{novel_id}")
            if not body:
                raise LNException(f"Could not load Pixiv novel {novel_id}")
            nav = body.get("seriesNavData") or {}
            if nav.get("seriesId"):
                series_id = str(nav["seriesId"])
            else:
                self._read_standalone(body, novel_id, novel)
                return
        self._read_series(series_id, novel)

    def download_chapter(self, chapter: Chapter) -> None:
        novel_id = self._novel_id(self.absolute_url(chapter.url))
        if not novel_id:
            chapter.body = ""
            return
        body = self._api(f"novel/{novel_id}")
        content = (body or {}).get("content") or ""
        if not content.strip():
            logger.warning(
                "Pixiv novel %s has no readable body (login required or unavailable); skipping",
                novel_id,
            )
            chapter.body = ""
            return
        chapter.body = _body_to_html(content)

    def _read_standalone(self, body: Dict[str, Any], novel_id: str, novel: Novel) -> None:
        novel.title = (body.get("title") or "").strip()
        novel.author = body.get("userName") or ""
        novel.cover_url = body.get("coverUrl") or ""
        novel.synopsis = _to_paragraphs(body.get("description") or "")
        novel.tags = _pixiv_tags(body.get("tags"))
        novel.add_chapter(
            id=1,
            title=novel.title or "Chapter 1",
            url=f"{SITE}/novel/show.php?id={novel_id}",
        )

    def _read_series(self, series_id: str, novel: Novel) -> None:
        info = self._api(f"novel/series/{series_id}")
        if not info:
            raise LNException(f"Could not load Pixiv series {series_id}")
        novel.title = (info.get("title") or "").strip()
        novel.author = info.get("userName") or ""
        urls = (info.get("cover") or {}).get("urls") or {}
        novel.cover_url = urls.get("1200x1200") or urls.get("480mw") or ""
        novel.synopsis = _to_paragraphs(info.get("caption") or "")
        novel.tags = _pixiv_tags(info.get("tags"))
        novel.status = "Completed" if info.get("isConcluded") else "Ongoing"

        for index, (_, episode_id, title) in enumerate(self._series_episodes(series_id), 1):
            title = _strip_series_prefix(title, novel.title)
            novel.add_chapter(
                id=index,
                title=title or f"Episode {index}",
                url=f"{SITE}/novel/show.php?id={episode_id}",
            )

    def _series_episodes(self, series_id: str) -> List[Tuple[int, str, str]]:
        episodes: List[Tuple[int, str, str]] = []
        seen: Set[str] = set()
        last_order = 0
        for _ in range(MAX_PAGES):
            body = self._api(
                f"novel/series_content/{series_id}",
                params={
                    "limit": SERIES_PAGE_SIZE,
                    "last_order": last_order,
                    "order_by": "asc",
                },
            )
            items = ((body or {}).get("page") or {}).get("seriesContents") or []
            if not items:
                break
            progressed = False
            page_start = last_order
            for offset, item in enumerate(items, 1):
                episode_id = str(item.get("id") or "")
                raw_order = (item.get("series") or {}).get("contentOrder")
                order = int(raw_order) if raw_order is not None else page_start + offset
                last_order = max(last_order, order)
                if not episode_id or episode_id in seen:
                    continue
                seen.add(episode_id)
                episodes.append((order, episode_id, (item.get("title") or "").strip()))
                progressed = True
            if not progressed:
                break
        episodes.sort(key=lambda item: item[0])
        return episodes
