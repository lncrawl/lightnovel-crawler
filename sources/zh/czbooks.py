import logging
import re
from typing import Iterable, List, Set
from urllib.parse import quote

from lncrawl.core import Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_MAX_SEARCH_PAGES = 10
_MAX_SEARCH_RESULTS = 50
_DEFAULT_COVER = "default_no_thumbnail"


class CzbooksCrawler(SoupTemplate):
    base_url = "https://czbooks.net"
    language = "zh"
    has_mtl = False
    can_search = True
    chapter_body_selector = "div.content"

    def _novel_results(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for a in soup.select(".novel-item-cover-wrapper > a[href]"):
            url = self.absolute_url(str(a["href"]))
            if not re.search(r"/n/[^/?#]+/?$", url):
                continue
            item = a.closest(".novel-item")
            info_parts: List[str] = []
            cover = ""
            if item:
                for sel in (".novel-item-state", ".novel-item-newest-chapter"):
                    part = item.select_one(sel)
                    if part:
                        info_parts.append(part.get_text(" ", strip=True))
                img = item.select_one(".novel-item-thumbnail img")
                if img and _DEFAULT_COVER not in str(img.get("src")):
                    cover = image_url(self, img)
            result = SearchResult(
                title=a.get_text(" ", strip=True),
                url=url,
                info=" | ".join(p for p in info_parts if p),
            )
            if cover:
                result["cover"] = cover
            results.append(result)
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        results: List[SearchResult] = []
        seen: Set[str] = set()
        encoded = quote(query, safe="")
        base = self.scraper.origin.rstrip("/")
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            path = f"/s/{encoded}" if page == 1 else f"/s/{encoded}/{page}"
            soup = self.scraper.get_soup(base + path)
            added = 0
            for item in self._novel_results(soup):
                if item.url in seen:
                    continue
                seen.add(item.url)
                results.append(item)
                added += 1
            if not added or len(results) >= _MAX_SEARCH_RESULTS:
                break
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".novel-detail-wrapper") or soup
        title_tag = detail.select_one(".info .title")
        novel.title = title_tag.text.strip("《》") if title_tag else ""
        logger.info("Novel title: %s", novel.title)

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        novel.alternative_titles = re.findall(r"[（(]([^（()）]+)[)）]", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".novel-detail-wrapper") or soup
        author_tag = detail.select_one(".info .author")
        if author_tag:
            novel.author = re.sub(r"^作者[:：]\s*", "", author_tag.get_text(" ", strip=True))

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".novel-detail-wrapper") or soup
        img = detail.select_one(".thumbnail img")
        if img and img.get("src"):
            src = str(img["src"])
            if _DEFAULT_COVER not in src:
                novel.cover_url = self.absolute_url(src)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".novel-detail-wrapper") or soup
        desc = detail.select_one(".description")
        if desc:
            novel.synopsis = "\n".join(desc.get_text("\n", strip=True).splitlines())

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".novel-detail-wrapper") or soup
        tags: List[str] = []
        category = detail.select_one("#novel-category")
        if category:
            tags.append(category.text)
        for a in detail.select(".hashtag li.item a"):
            tags.append(a.text)
        novel.tags = list(dict.fromkeys(tag for tag in tags if tag))

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        detail = soup.select_one(".novel-detail-wrapper") or soup
        novel.status = NovelStatus.unknown.value
        for tr in detail.select(".state tr"):
            cells = tr.find_all("td")
            if len(cells) != 2:
                continue
            key = cells[0].text
            value = cells[1].text
            if "連載狀態" in key:
                if "完結" in value:
                    novel.status = NovelStatus.completed.value
                elif "暫停" in value:
                    novel.status = NovelStatus.hiatus.value
                elif "連載" in value:
                    novel.status = NovelStatus.ongoing.value

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        chapter_list = soup.select_one("ul.chapter-list")
        if not chapter_list:
            logger.warning("Chapter list not found for %s", novel.url)
            return
        seen: Set[str] = set()
        vol_title = ""
        vol_id = 0
        vol_open = False
        for li in chapter_list.select("li"):
            class_attr = li.attrs.get("class") or []
            if isinstance(class_attr, str):
                classes = class_attr.split()
            else:
                classes = [str(c) for c in class_attr]
            if "volume" in classes:
                vol_title = li.text
                vol_open = False
                continue
            a = li.find("a", href=True)
            if not a:
                continue
            url = self.absolute_url(str(a["href"]))
            if url in seen:
                continue
            seen.add(url)
            if not vol_open:
                vol_id += 1
                novel.add_volume(id=vol_id, title=vol_title)
                vol_open = True
            chapter_id = len(novel.chapters) + 1
            novel.add_chapter(
                id=chapter_id,
                url=url,
                title=a.text or f"Chapter {chapter_id}",
                volume=vol_id,
            )
