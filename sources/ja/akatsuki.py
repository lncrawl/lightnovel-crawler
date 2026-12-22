"""Akatsuki (暁 〜小説投稿サイト〜, www.akatsuki-novels.com) - Japanese."""

import html
import logging
import re
from typing import Iterable, List, Optional, Set, Tuple

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

SITE = "https://www.akatsuki-novels.com"
MAX_PAGES = 200
_SEARCH_LIMIT = 20

_NOVEL_ID_RE = re.compile(r"novel_id~(\d+)")
_STORY_RE = re.compile(r"/stories/view/(\d+)/novel_id~(\d+)")
_AUTHOR_RE = re.compile(r"（作者：\s*(.+?)\s*）")
_BR_RE = re.compile(r"(?i)<br\s*/?>")
_TAG_RE = re.compile(r"<[^>]+>")
_JUNK = ".affiliate-box, .story-affiliate-bottom, .paging_for_view, .table_of_contents"


def _html_to_paragraphs(raw: str) -> str:
    text = _BR_RE.sub("\n", raw or "")
    text = html.unescape(_TAG_RE.sub("", text))
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(f"<p>{html.escape(line)}</p>" for line in lines if line)


def _block_lines(block: PageSoup) -> List[str]:
    for br in block.find_all("br"):
        br.replace_with("\n")
    for bold in block.find_all(["b", "strong"]):
        bold.replace_with(f"\x01{bold.get_text()}\x02")
    lines: List[str] = []
    for line in block.get_text(separator="", strip=False).replace("\xa0", " ").split("\n"):
        line = line.strip()
        if not line:
            continue
        escaped = html.escape(line).replace("\x01", "<b>").replace("\x02", "</b>")
        lines.append(f"<p>{escaped}</p>")
    return lines


class AkatsukiCrawler(CrawlerTemplate):
    base_url = "https://www.akatsuki-novels.com/"
    language = "ja"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    @staticmethod
    def _site_url(path: str) -> str:
        return f"{SITE}/{path.lstrip('/')}"

    def _search_results(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for anchor in soup.select('a.novel-title[href*="/stories/index/novel_id~"]'):
            match = _NOVEL_ID_RE.search(str(anchor.get("href") or ""))
            if not match or match.group(1) in seen:
                continue
            title = anchor.get_text(" ", strip=True)
            if not title:
                continue
            seen.add(match.group(1))
            card = next(anchor.parents(".topicsBox"), PageSoup())
            author = _AUTHOR_RE.search(card.get_text(" ", strip=True)) if card else None
            results.append(
                SearchResult(
                    title=title,
                    url=self._site_url(f"stories/index/novel_id~{match.group(1)}"),
                    info=author.group(1) if author else "",
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        keyword = " ".join(query.split())
        if not keyword:
            return []
        response = self.scraper.submit_form(
            self._site_url("novels/index/"),
            data={
                "_method": "POST",
                "data[Novel][multi_keyword]": keyword,
                "data[Novel][original_keywords]": "",
                "data[Novel][categories_keyword]": "",
            },
        )
        soup = self.scraper.make_soup(response)
        results = self._search_results(soup)
        next_link = soup.select_one('a[href*="multi_keyword~"][href$="/page~2"]')
        if next_link and len(results) < _SEARCH_LIMIT:
            href = str(next_link.get("href") or "")
            if href.startswith("/"):
                href = SITE + href
            else:
                href = self.absolute_url(href, page_url=self._site_url("novels/index/"))
            seen = {r.url for r in results}
            for item in self._search_results(self.scraper.get_soup(href)):
                if item.url not in seen:
                    results.append(item)
        return results[:_SEARCH_LIMIT]

    @staticmethod
    def _novel_id(url: str) -> Optional[str]:
        match = _NOVEL_ID_RE.search(url or "") or re.search(r"/novels/view/(\d+)", url or "")
        return match.group(1) if match else None

    @staticmethod
    def _field(soup: PageSoup, label: str) -> PageSoup:
        for th in soup.select("th"):
            if th.get_text(strip=True) != label:
                continue
            value = th.next_sibling
            if not value or value.name != "td":
                row = th.parent
                next_row = row.next_sibling if row else PageSoup()
                value = next_row.find("td") if next_row else PageSoup()
            return value
        return PageSoup()

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Web Novel"
        novel_id = self._novel_id(self.absolute_url(novel.url))
        if not novel_id:
            raise LNException(f"Unsupported Akatsuki URL: {novel.url}")

        toc = self.scraper.get_soup(self._site_url(f"stories/index/novel_id~{novel_id}"))
        title = toc.select_one("a.LookNovel")
        novel.title = title.get_text(" ", strip=True) if title else ""
        for heading in toc.select("h3"):
            author = heading.select_one('a[href^="/users/view/"]')
            if author and "作者" in heading.get_text():
                novel.author = author.get_text(" ", strip=True)
                break

        view = self.scraper.get_soup(self._site_url(f"novels/view/{novel_id}"))
        synopsis = self._field(view, "あらすじ")
        if synopsis:
            novel.synopsis = _html_to_paragraphs(synopsis.inner_html)

        tags: List[str] = []
        original = self._field(view, "原作")
        if original:
            tags.append(original.get_text(" ", strip=True))
        keywords = self._field(view, "キーワード")
        if keywords:
            tags.extend(t for t in re.split(r"[,、　\s]+", keywords.get_text(" ", strip=True)) if t)
        genre = self._field(view, "ジャンル")
        if genre:
            tags.append(genre.get_text(" ", strip=True))
        novel.tags = list(dict.fromkeys(t for t in tags if t))

        completion = self._field(view, "完結設定")
        state = completion.get_text(strip=True) if completion else ""
        if "完結" in state:
            novel.status = "Completed"
        elif "連載" in state:
            novel.status = "Ongoing"

        for index, (story_id, title_text) in enumerate(self._toc_stories(novel_id), 1):
            novel.add_chapter(
                id=index,
                title=title_text or f"Chapter {index}",
                url=self._site_url(f"stories/view/{story_id}/novel_id~{novel_id}"),
            )

    def _toc_stories(self, novel_id: str) -> List[Tuple[str, str]]:
        stories: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        for number in range(1, MAX_PAGES + 1):
            url = self._site_url(f"stories/index/novel_id~{novel_id}")
            if number > 1:
                url += f"/page~{number}"
            soup = self.scraper.get_soup(url)
            new_count = 0
            for anchor in soup.select('a[href^="/stories/view/"]'):
                match = _STORY_RE.search(str(anchor.get("href") or ""))
                if not match or match.group(2) != novel_id or match.group(1) in seen:
                    continue
                seen.add(match.group(1))
                new_count += 1
                stories.append((match.group(1), anchor.get_text(" ", strip=True)))
            if new_count == 0:
                break
        return stories

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        for junk in soup.select(_JUNK):
            junk.decompose()
        lines: List[str] = []
        for block in soup.select("div.body-novel"):
            lines.extend(_block_lines(block))
        chapter.body = "\n".join(lines)
