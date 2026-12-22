# -*- coding: utf-8 -*-
import logging
import re
from typing import Iterable, Optional, Tuple
import unicodedata
from urllib.parse import quote_plus, urlencode

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# Site watermarks: the site name written with lookalike letters (Cyrillic,
# mathematical styled letters) between matching decorations, e.g.
# "❀ Novelight ❀ (Don't copy, read here)", plus a "stolen" sentence.
_WATERMARK_DECOS = "◆◇❀❁✿❖✦✪✧★☆~♦✩✫#➤/°•◈⊛"
_WATERMARK_LOOKALIKES = str.maketrans(
    {
        "а": "a",
        "с": "c",
        "е": "e",
        "г": "g",
        "һ": "h",
        "і": "i",
        "ı": "i",
        "ι": "i",
        "т": "t",
        "ј": "j",
        "о": "o",
        "р": "p",
        "ѕ": "s",
        "у": "y",
        "х": "x",
    }
)
WATERMARK_RE = re.compile(
    rf"((?<!\s)\s*)(?:([{_WATERMARK_DECOS}]{{1,3}})([^<>{_WATERMARK_DECOS}]{{3,40}}?)"
    rf"([{_WATERMARK_DECOS}]{{1,3}})"
    r"|«([^<>«»]{3,40}?)»|\{([^<>{}]{3,40}?)\}|\[([^<>\[\]]{3,40}?)\])"
    r"(\s*\([^()<>]{0,80}\))?(\s*)"
)
STOLEN_RE = re.compile(
    r"\s*(?i:If you are reading this translation anywhere other than"
    r" Novelight\.net or SilkRoadTL, it has been stolen\.)"
)


def _strip_watermark(match: re.Match[str]) -> str:
    name = next(g for g in match.groups()[2:7] if g is not None)
    name = unicodedata.normalize("NFKC", name)
    readings = {name.lower(), name.replace("I", "l").lower()}
    if not any(
        re.sub(r"[^a-z]", "", r.translate(_WATERMARK_LOOKALIKES)) == "novelight" for r in readings
    ):
        return match.group(0)
    spaced = match.group(1) or match.group(9)
    return " " if spaced else ""


class NoveLightCrawler(SoupTemplate):
    base_url = "https://novelight.net/"
    can_search = True

    search_item_list_selector = ".manga-grid-list a.item"

    novel_title_selector = "header.header-manga h1"
    novel_cover_selector = "div.second-information div.poster img"
    novel_synopsis_selector = "div#information section.text-info"
    novel_tags_selector = "div#information section.tags a[href^='/catalog/?tags=']"
    novel_author_selector = ".mini-info a[href^='/character/'] div.info"

    chapter_list_selector = "select#select-pagination-chapter > option"
    chapter_title_selector = ".title"
    chapter_body_selector = ".chapter-text"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(["div.advertisment"])

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}catalog/?search={quote_plus(query.lower())}"

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        return SearchResult(
            title=soup.text.strip(),
            url=self.absolute_url(str(soup.get("href") or "")),
            info="",
            cover=image_url(self, soup.select_one(".poster img")),
        )

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel_synopsis = soup.select_one(self.novel_synopsis_selector)
        if not novel_synopsis:
            return
        for p in novel_synopsis.select("p"):
            if re.match(r"^[「\s✦]*Read .+ Novel\s*✦", p.text.strip()):
                p.decompose()
        novel.synopsis = self.cleaner.extract_contents(novel_synopsis)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags = [
            tag.text.strip() for tag in soup.select(self.novel_tags_selector) if tag.text.strip()
        ]
        novel.is_adult = any(t.upper() == "R-18" for t in tags)
        novel.tags = [t for t in tags if t.upper() != "R-18"]

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        for item in soup.select(".mini-info .item"):
            header = item.select_one(".sub-header")
            if not header:
                continue
            label = header.text.strip().lower()
            info = item.select_one(".info")
            value = info.text.strip().lower() if info else ""
            if label == "genres":
                novel.genres = [a.text.strip() for a in item.select(".info a") if a.text.strip()]
            elif label == "alternative":
                novel.alternative_titles = [
                    d.text.strip() for d in item.select(".info div") if d.text.strip()
                ]
            elif label == "status":
                if "completed" in value:
                    novel.status = "Completed"
                elif "hiatus" in value or "on hold" in value:
                    novel.status = "Hiatus"
                elif "releasing" in value or "ongoing" in value:
                    novel.status = "Ongoing"
            elif label == "type" and info:
                edition = info.text.strip()
                if edition.lower() in ("web novel", "light novel"):
                    novel.edition = edition

    def _extract_book_tokens(self, soup: PageSoup) -> Tuple[str, str]:
        page_scripts = soup.select("body > script:not([src])")
        scripts_joined = "\n".join(str(s) for s in page_scripts)

        book_id_match = re.search(r'.*const BOOK_ID = "(\d+)".*', scripts_joined)
        if not book_id_match:
            raise LNException("Could not extract book_id from novel page")
        book_id = book_id_match.group(1)

        csrf_match = re.search(r'.*window.CSRF_TOKEN = "(\w+)".*', scripts_joined)
        if not csrf_match:
            raise LNException("Could not extract CSRF token from novel page")
        csrf = csrf_match.group(1)

        return book_id, csrf

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        book_id, csrf = self._extract_book_tokens(tag)

        encountered_paid_chapter = False
        chapters_lists = tag.select(self.chapter_list_selector)
        for page in reversed(chapters_lists):
            if encountered_paid_chapter:
                break
            params = {
                "csrfmiddlewaretoken": csrf,
                "book_id": book_id,
                "page": page.get("value"),
            }
            headers = {
                "Accept": "*/*",
                "Referer": novel.url,
                "x-requested-with": "XMLHttpRequest",
            }
            query = urlencode(params, True)
            url = f"{self.scraper.origin}book/ajax/chapter-pagination?{query}"
            data = self.scraper.get_json(url, headers=headers)

            chapters_soup = self.scraper.make_soup(data["html"])
            for a in reversed(chapters_soup.select("a[href^='/book/chapter/']")):
                if a.select_one(".chapter-info .cost"):
                    encountered_paid_chapter = True
                    break
                yield a

        if encountered_paid_chapter:
            logger.warning("Paid chapters are not supported and will be skipped.")

    def download_chapter(self, chapter: Chapter) -> None:
        headers = {
            "Referer": chapter.url,
            "x-requested-with": "XMLHttpRequest",
        }
        url = chapter.url.replace("/book/chapter/", "/book/ajax/read-chapter/")
        data = self.scraper.get_json(url, headers=headers)
        content = WATERMARK_RE.sub(_strip_watermark, data["content"])
        content = STOLEN_RE.sub("", content)
        content = re.sub(r"<div>\s*</div>", "", content)
        soup = self.scraper.make_soup(content)
        contents = soup.select_one(".chapter-text")
        if not contents:
            chapter.body = ""
            return
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
