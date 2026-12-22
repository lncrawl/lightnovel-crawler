import logging
from typing import Any, Dict, Iterable, List
from urllib.parse import quote, urlparse, urlunparse

from lncrawl.core import Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# Genre/tag widget is duplicated for desktop and mobile; the author link inside
# ``.book-detail`` is a tag URL too, so it must not leak into the genre list.
_LABELS = {
    "類型": "type",
    "作者": "author",
    "其他書名": "alternative",
    "更新日期": "updated",
}


class EsjZoneCrawler(SoupTemplate):
    base_url = [
        "https://www.esjzone.cc/",
        "https://www.esjzone.me/",
    ]
    language = "zh"
    can_search = True
    chapter_body_selector = "div.forum-content"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {
                ".adsbygoogle",
                ".ad",
                ".alert",
                ".popup",
            }
        )

    def _mirror(self, url: str) -> str:
        """Point a chapter URL back at whichever mirror the user is on.

        Chapter links are hard-coded to ``www.esjzone.cc`` even on the ``.me``
        mirror, so rewrite the host to the configured origin when the two differ.
        """
        url = self.absolute_url(url)
        parsed = urlparse(url)
        if "esjzone" not in parsed.netloc:
            return url
        origin = urlparse(self.scraper.origin)
        return urlunparse(parsed._replace(scheme=origin.scheme, netloc=origin.netloc))

    @staticmethod
    def _info(soup: PageSoup) -> Dict[str, Any]:
        info: Dict[str, Any] = {}
        for li in soup.select(".book-detail ul li"):
            strong = li.find("strong")
            if not strong:
                continue
            label = strong.text.rstrip(":").strip()
            value = li.get_text(" ", strip=True)[len(strong.text) :].strip()
            if label and value:
                info[_LABELS.get(label, label)] = value
        return info

    @staticmethod
    def _tags(soup: PageSoup) -> List[str]:
        tags: List[str] = []
        for a in soup.select(".widget.widget-tags a[href^='/tags/']"):
            name = a.get_text(" ", strip=True)
            if name and name not in tags:
                tags.append(name)
        return tags

    def search(self, query: str) -> Iterable[SearchResult]:
        base = self.scraper.origin.rstrip("/")
        soup = self.scraper.get_soup(f"{base}/tags/{quote(query)}/")
        results: List[SearchResult] = []
        for card in soup.select(".card.mb-30"):
            link = card.select_one(".card-title a") or card.select_one("a.card-img-tiles")
            if not link or not link.get("href"):
                continue
            author = card.select_one(".card-author a")
            cover = card.select_one(".card-img-tiles .lazyload")
            result = SearchResult(
                title=link.get_text(" ", strip=True),
                url=self.absolute_url(link["href"]),
                info=author.get_text(" ", strip=True) if author else "",
            )
            cover_url = image_url(self, cover)
            if cover_url:
                result["cover"] = cover_url
            results.append(result)
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one(".book-detail h2")
        if not title:
            # Members-only/R18 novels redirect to the login page.
            raise LNException("No novel title found (login/R18 gated?)")
        novel.title = title.get_text(" ", strip=True)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = str(self._info(soup).get("author", ""))

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".book-cover img, .product-gallery img, img.book-img")
        if cover:
            src = cover.get("data-src") or cover.get("src")
            if src:
                novel.cover_url = self.absolute_url(src)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".description")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        alternative = self._info(soup).get("alternative")
        if alternative:
            novel.alternative_titles = [
                x.strip() for x in str(alternative).replace("/", ",").split(",") if x.strip()
            ]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        info = self._info(soup)
        novel_type = str(info.get("type", ""))
        novel.genres = self._tags(soup)
        if novel_type:
            novel.tags = [novel_type]

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel_type = str(self._info(soup).get("type", ""))
        if "原創" in novel_type or "原创" in novel_type:
            novel.edition = "Web Novel"
        elif "輕小說" in novel_type or "轻小说" in novel_type:
            novel.edition = "Light Novel"

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        chapter_list = soup.select_one("#chapterList")
        if not chapter_list:
            raise LNException("No readable chapter list (login/R18 gated?)")

        volume = None
        # a heading becomes a Volume only once a chapter sits under it: the site
        # has stacked headings ("第二卷" then "第五章") with nothing between them
        pending_title = None
        for item in chapter_list.find_all(["p", "a"]):
            class_attr = item.attrs.get("class") or []
            if isinstance(class_attr, str):
                classes = class_attr.split()
            else:
                classes = [str(c) for c in class_attr]
            if item.name == "p" and "non" in classes:
                title_txt = item.get_text(" ", strip=True)
                if title_txt:
                    pending_title = title_txt
                continue
            if item.name != "a" or not item.get("href"):
                continue
            if pending_title is not None:
                volume = novel.add_volume(id=len(novel.volumes) + 1, title=pending_title)
                pending_title = None
            novel.add_chapter(
                title=(str(item.get("data-title") or item.get_text(" ", strip=True))).strip(),
                url=self._mirror(str(item["href"])),
                volume=volume.id if volume else None,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

        # Translator = the uploader shown on the reader page. Only translated
        # works (type != 原創) carry a distinct translator; the original author
        # already comes from the detail page.
        novel_type = str(self._info(soup).get("type", ""))
        if novel_type and "原創" not in novel_type and novel.chapters:
            try:
                reader = self.scraper.get_soup(novel.chapters[0].url)
                who = reader.select_one(".single-post-meta a[href^='/my/profile']")
                if who and who.text:
                    novel.translators = [who.text]
            except Exception as e:
                logger.debug("Could not read translator: %s", e)
