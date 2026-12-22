import logging
import re
from typing import List
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)

logger = logging.getLogger(__name__)
search_url = "https://yomou.syosetu.com/search.php?word=%s"


class SyosetuCrawler(CrawlerTemplate):
    has_mtl = False
    base_url = "https://ncode.syosetu.com/"
    request_rate_limit = 2
    can_search = True

    def initialize(self) -> None:
        self.parser = "lxml"

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(search_url % quote_plus(query))
        results: List[SearchResult] = []
        for tab in soup.select(".searchkekka_box"):
            a = tab.select_one(".novel_h a")
            latest = tab.select_one(".left").get_text(
                separator=" ", strip=True
            )  # e.g.: 連載中 (全604部分)
            votes = tab.select_one(".attention").text.strip()  # e.g.: "総合ポイント： 625,717 pt"
            if not a:
                continue
            results.append(
                SearchResult(
                    title=a.text.strip(),
                    url=self.absolute_url(a["href"]),
                    info=f"{latest} | {votes}",
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Web Novel"
        soup = self.scraper.get_soup(novel.url)

        title_tag = soup.select_one(".p-novel__title")
        if title_tag:
            novel.title = title_tag.text.strip()
        logger.debug("Novel title: %s", novel.title)

        # No novel cover.

        author_tag = soup.select_one(".p-novel__author") or soup.select_one(".novel_writername a")
        if author_tag:
            novel.author = author_tag.get_text(strip=True).replace("作者：", "").strip()

        self._parse_infotop(novel)

        synopsis_tag = soup.select_one(".p-novel__summary") or soup.select_one("#novel_ex")
        if synopsis_tag:
            novel.synopsis = synopsis_tag.get_text("\n", strip=True)
        logger.debug("Novel synopsis: %s", novel.synopsis)

        # Syosetu calls parts "chapters"
        pager_last = soup.select_one(".c-pager__item--last")
        if pager_last and pager_last.get("href"):
            page_num = int(str(pager_last["href"]).split("=")[-1])
            pages = [self.scraper.get_soup(f"{novel.url}?p={x}") for x in range(1, page_num + 1)]
        else:
            pages = [soup]

        volume_id = 0
        chapter_id = 0
        for page_soup in pages:
            eplist = page_soup.select_one(".p-eplist")
            if not eplist:
                continue
            for tag in eplist:
                if "p-eplist__chapter-title" in tag.get("class"):
                    # Part/volume (there might be none)
                    volume_id += 1
                    novel.add_volume(id=volume_id, title=tag.text.strip())
                else:
                    link = tag.select_one("a")
                    if not link:
                        continue
                    # Chapter
                    chapter_id += 1
                    novel.add_chapter(
                        id=chapter_id,
                        volume=volume_id,
                        title=link.text.strip(),
                        url=self.absolute_url(link["href"], page_url=novel.url),
                    )

        if not novel.chapters:
            if soup.select_one(".p-novel__body"):
                # Short stories (短編) have no chapter list: the body is on the novel page.
                if not novel.volumes:
                    novel.add_volume(id=1, title="Volume 1")
                novel.add_chapter(
                    id=1,
                    volume=novel.volumes[0].id,
                    title=novel.title,
                    url=novel.url,
                )
            else:
                logger.warning("No chapters found and no short-story body on %s", novel.url)

        # Novels without 部分 (parts) have no volume markers; keep them in a
        # single volume instead of leaving every chapter at volume 0.
        if not novel.volumes:
            novel.add_volume(id=1, title="Volume 1")
            for chapter in novel.chapters:
                chapter.volume = 1

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        contents = soup.select_one(".p-novel__body")
        chapter.body = self.cleaner.extract_contents(contents)

    def _parse_infotop(self, novel: Novel) -> None:
        match = re.search(r"/(n[a-z0-9]+)/?$", self.absolute_url(novel.url).rstrip("/"))
        if not match:
            return
        info_url = self.absolute_url(f"/novelview/infotop/ncode/{match.group(1)}/")
        info = self.scraper.get_soup(info_url)
        status_tag = info.select_one(".p-infotop-type__type")
        if status_tag:
            status_text = status_tag.get_text(strip=True)
            if "連載" in status_text:
                novel.status = NovelStatus.ongoing.value
            elif "完結" in status_text:
                novel.status = NovelStatus.completed.value
        for dt in info.select(".p-infotop-data__title"):
            label = dt.get_text(strip=True)
            dd = dt.next_sibling
            if not dd:
                continue
            if "あらすじ" in label:
                # Short stories have no summary block on the novel page.
                novel.synopsis = dd.get_text("\n", strip=True)
            elif "キーワード" in label:
                novel.tags = [x for x in dd.get_text(" ", strip=True).split() if x]
            elif "ジャンル" in label:
                novel.genres = [dd.get_text(strip=True)]
