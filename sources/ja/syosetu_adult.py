import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

search_url = "https://noc.syosetu.com/search/search/?word=%s"


class SyosetuAdultCrawler(SoupTemplate):
    has_mtl = False
    is_adult = True
    base_url = [
        "https://novel18.syosetu.com/",
        "https://nocturne.syosetu.com/",
        "https://moonlight.syosetu.com/",
        "https://mnlt.syosetu.com/",
        "https://noc.syosetu.com/",
    ]
    language = "ja"
    can_search = True

    def initialize(self) -> None:
        self.scraper.set_cookie("over18", "yes")

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(search_url % quote_plus(query))
        results: List[SearchResult] = []
        for tab in soup.select(".searchkekka_box"):
            anchor = tab.select_one(".novel_h a")
            if not anchor:
                continue
            latest = tab.select_one(".left")
            results.append(
                SearchResult(
                    title=anchor.text.strip(),
                    url=self.absolute_url(anchor.get("href")),
                    info=latest.get_text(" ", strip=True) if latest else "",
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Web Novel"
        url = self.absolute_url(novel.url)
        soup = self.scraper.get_soup(url)

        title_tag = soup.select_one(".p-novel__title")
        novel.title = title_tag.text.strip() if title_tag else ""
        logger.debug("Novel title: %s", novel.title)

        author_tag = soup.select_one(".p-novel__author") or soup.select_one(".novel_writername a")
        if author_tag:
            novel.author = author_tag.get_text(strip=True).replace("作者：", "").strip()

        self._parse_infotop(novel, url)

        synopsis_tag = soup.select_one(".p-novel__summary") or soup.select_one("#novel_ex")
        if synopsis_tag:
            novel.synopsis = synopsis_tag.get_text("\n", strip=True)

        soups = [soup]
        pager_last = soup.select_one(".c-pager__item--last")
        if pager_last and pager_last.has_attr("href"):
            page_num = int(str(pager_last.get("href")).split("=")[-1])
            soups += [self.scraper.get_soup(f"{url}?p={x}") for x in range(2, page_num + 1)]

        volume_id = 0
        chapter_id = 0
        for page in soups:
            eplist = page.select_one(".p-eplist")
            if not eplist:
                continue
            for tag in eplist:
                if "p-eplist__chapter-title" in str(tag.get("class") or ""):
                    volume_id += 1
                    novel.add_volume(id=volume_id, title=tag.text.strip())
                else:
                    links = tag.select("a")
                    if not links:
                        continue
                    link = links[0]
                    chapter_id += 1
                    novel.add_chapter(
                        id=chapter_id,
                        volume=volume_id,
                        title=link.text.strip(),
                        url=self.absolute_url(link.get("href"), page_url=url),
                    )

        if not novel.chapters:
            if soup.select_one(".p-novel__body"):
                if not novel.volumes:
                    novel.add_volume(id=1, title="Volume 1")
                novel.add_chapter(
                    id=1,
                    volume=novel.volumes[0].id,
                    title=novel.title,
                    url=url,
                )
            else:
                logger.warning("No chapters found and no short-story body on %s", novel.url)

        if not novel.volumes:
            novel.add_volume(id=1, title="Volume 1")
            for chapter in novel.chapters:
                chapter.volume = 1

    def _parse_infotop(self, novel: Novel, novel_url: str) -> None:
        match = re.search(r"/(n[a-z0-9]+)/?$", novel_url.rstrip("/"))
        if not match:
            return
        info_url = self.absolute_url(f"/novelview/infotop/ncode/{match.group(1)}/")
        info = self.scraper.get_soup(info_url)
        status_tag = info.select_one(".p-infotop-type__type")
        if status_tag:
            status_text = status_tag.get_text(strip=True)
            if "連載" in status_text:
                novel.status = "Ongoing"
            elif "完結" in status_text:
                novel.status = "Completed"
        for dt in info.select(".p-infotop-data__title"):
            label = dt.get_text(strip=True)
            dd = dt.next_sibling
            while dd and dd.name != "dd":
                dd = dd.next_sibling
            if not dd:
                continue
            if "あらすじ" in label:
                novel.synopsis = dd.get_text("\n", strip=True)
            elif "キーワード" in label:
                novel.tags = [x for x in dd.get_text(" ", strip=True).split() if x]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        contents = soup.select_one(".p-novel__body")
        chapter.body = self.cleaner.extract_contents(contents) if contents else ""
