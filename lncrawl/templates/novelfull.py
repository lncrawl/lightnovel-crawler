import re
from typing import Iterable, List, Optional, Tuple
from urllib.parse import urlencode

from ..core import Chapter, Novel, PageSoup, SoupTemplate, Volume
from ..exceptions import LNException


class NovelFullTemplate(SoupTemplate):
    is_template = True

    search_item_list_selector = "#list-page .row h3[class*='title'] > a"
    search_item_title_selector = "h3.title"
    search_item_info_selector = "span.chapter"

    # The last of each group is the 2026 theme, which most of these sites have moved to.
    novel_title_selector = "h3.title, h1.tit"
    novel_cover_selector = ".book img, .m-imgtxt .pic img"
    novel_author_selector = (
        ".info a[href*='/a/'], .info a[href*='/au/'], .info a[href*='author'], "
        ".m-imgtxt a[href*='/author/']"
    )
    novel_tags_selector = ".info a[href*='/au/']"
    novel_synopsis_selector = ".desc-text, #novel-summary-inner"

    chapter_list_selector = "ul.list-chapter > li > a[href], select > option[value]"
    chapter_body_selector = "#chr-content, #chapter-content"

    # Some deployments print the whole list on the novel page and stopped emitting the numeric
    # id the ajax route keys on, so that route answers with nothing. Set by those subclasses.
    chapter_list_on_novel_page = False

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}search?{urlencode({'keyword': query})}"

    def parse_search_item_title(self, soup: PageSoup) -> str:
        return soup.get_attr("title") or soup.text

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = []
        info_section = soup.select_one(".info, .info-meta")
        for li in info_section.select("li"):
            header = li.select_one("h3")
            if not header or ("Genre" not in header.text and "Tag" not in header.text):
                continue
            for a in li.select("a"):
                if a and a.text.strip():
                    novel.tags.append(a.text.strip())
        if not novel.tags:
            novel.tags = [a.text.strip() for a in soup.select(".m-imgtxt a[href^='/genre/']")]

    def _fetch_chapter_page(self, url: str, page: int) -> Tuple[List[PageSoup], int, int]:
        data = self.scraper.get_json(f"{url}&page={page}")
        # Asking past the end is answered with the last page again rather than with an error.
        if int(data.get("page") or page) != page:
            raise LNException(f"Requested chapter list page {page}, got {data['page']}")
        tags = self.scraper.make_soup(data.get("html") or "").select("li > a[href]")
        if not tags:
            raise LNException(f"No chapters found on chapter list page {page}")
        return list(tags), int(data.get("totalPage") or 1), int(data.get("totalChapters") or 0)

    def _select_paged_chapters(self, list_tag: PageSoup) -> List[PageSoup]:
        query = urlencode({"novelId": list_tag.get_attr("data-novel-id")})
        url = self.absolute_url(f"{list_tag.get_attr('data-list-url')}?{query}")
        tags, page_count, chapter_count = self._fetch_chapter_page(url, 1)
        futures = [
            self.taskman.submit_task(self._fetch_chapter_page, url, page)
            for page in range(2, page_count + 1)
        ]
        for result in self.taskman.resolve_futures(
            futures, desc="TOC", unit="page", fail_fast=True
        ):
            if result:
                tags += result[0]
        if chapter_count and len(tags) != chapter_count:
            raise LNException(f"Expected {chapter_count} chapters, got {len(tags)}")
        return tags

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        if self.chapter_list_on_novel_page:
            # Not `chapter_list_selector`: its `select > option[value]` half also matches the
            # theme-colour picker, which arrives as forty chapters named "Light gray".
            anchors = tag.select("ul.list-chapter > li > a[href]")
            if anchors:
                return anchors

        list_tag = tag.select_one("#list-chapter[data-novel-id][data-list-url]")
        if list_tag:
            return self._select_paged_chapters(list_tag)

        nl_id = tag.select_one("#rating[data-novel-id]")["data-novel-id"]
        if not nl_id:
            raise LNException("No novel_id found")

        script = tag.find("script", string=re.compile(r"ajaxChapterOptionUrl\s+="))
        if script:
            url = f"{self.scraper.origin}ajax-chapter-option?novelId={nl_id}"
        else:
            url = f"{self.scraper.origin}ajax/chapter-archive?novelId={nl_id}"

        tag = self.scraper.get_soup(url)
        return tag.select("ul.list-chapter > li > a[href], select > option[value]")

    def parse_chapter_url(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.url = self.absolute_url(soup["href"] or soup["value"])

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for div in soup.find_all("div,h1,h2,h3,h4,h5,h6"):
            if not div.find("p"):
                div.decompose()
        chapter.body = self.cleaner.extract_contents(soup)
