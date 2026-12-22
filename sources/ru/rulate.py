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
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# A paragraph holding only the site's own chapter URL.
_SITE_URL_LINE_RE = re.compile(r"\s*(https?://)?(tl\.)?rulate\.ru/\S*\s*")


class RulateCrawler(CrawlerTemplate):
    base_url = [
        "https://tl.rulate.ru/",
    ]
    language = "ru"
    can_login = True
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".thumbnail"])

    def login(self, username_or_email: str, password_or_token: str) -> None:
        login_url = self._home()
        login_data = {"login[login]": username_or_email, "login[pass]": password_or_token}
        self.scraper.post(login_url, data=login_data)

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}search?t={quote_plus(query)}")
        return [
            SearchResult(
                title=a.text.strip(),
                url=self.absolute_url(a["href"]),
                cover=image_url(self, (a.closest("li") or a).select_one(".th img")),
            )
            for a in soup.select(".search-results p.book-tooltip a[href^='/book/']")
            if a.text.strip()
        ][:10]

    def read_novel(self, novel: Novel) -> None:
        logger.debug("Visiting %s", novel.url)
        soup = self.scraper.get_soup(novel.url)

        chapters = soup.select_one("#Chapters")
        if not chapters:
            input_path = soup.find("input", {"name": "path", "type": "hidden"})
            if input_path:
                response = self.scraper.submit_form(
                    url="https://tl.rulate.ru/mature",
                    data={
                        "path": input_path["value"],
                        "ok": "Да",
                    },
                )
                soup = self.scraper.make_soup(response)
                chapters = soup.select_one("#Chapters")

        possible_title = soup.find("h1")
        if possible_title:
            novel.title = possible_title.text.split("/")[-1].strip()
        logger.info("Novel title: %s", novel.title)

        possible_images = soup.find("div", {"class": "span2"})
        if possible_images:
            possible_image = possible_images.find("img")
            if possible_image:
                novel.cover_url = self.absolute_url(possible_image["src"])
        logger.info("Novel cover: %s", novel.cover_url)

        possible_author = soup.find("strong", string="Автор:")
        if possible_author:
            parent = possible_author.parent
            author_tag = parent.find("a") if parent else None
            if author_tag:
                novel.author = author_tag.text
        logger.info("Novel author: %s", novel.author)

        # The full text sits in book-description-full; the summary above it is
        # a truncated copy with the "read more" toggle.
        possible_synopsis = soup.select_one("#Info div.book-description-full") or soup.select_one(
            "#Info > div:nth-child(3)"
        )
        if possible_synopsis:
            # The team's footer (other translations, fanfic source link) is not blurb.
            for marker in possible_synopsis.find_all("p"):
                if re.match(
                    r"(ДРУГИЕ НАШИ ПЕРЕВОДЫ|Фанфик по произведению)",
                    marker.get_text(" ", strip=True),
                    re.IGNORECASE,
                ):
                    marker_tag = marker.tag
                    if marker_tag is not None:
                        previous = marker_tag.find_previous_sibling()
                        if previous is not None and re.fullmatch(r"[_\s]+", previous.get_text()):
                            previous.decompose()
                        for sibling in list(marker_tag.find_next_siblings()):
                            sibling.decompose()
                    marker.decompose()
                    break
            novel.synopsis = self.cleaner.extract_contents(possible_synopsis)
        logger.info("Novel synopsis: %s", novel.synopsis)

        release = soup.find("strong", string="Выпуск:")
        if release and release.parent:
            release_text = release.parent.get_text(" ", strip=True).lower()
            if "продолж" in release_text:
                novel.status = NovelStatus.ongoing.value
            elif "заверш" in release_text or "закончен" in release_text:
                novel.status = NovelStatus.completed.value
            elif "приостанов" in release_text or "заморож" in release_text:
                novel.status = NovelStatus.hiatus.value

        team = soup.find("strong", string="Группа:")
        if team and team.parent:
            novel.translators = [
                name.strip()
                for a in team.parent.find_all("a")
                for name in a.get_text(" ", strip=True).split("|")
                if name.strip()
            ]

        tags: List[str] = [tag.text for tag in soup.find_all("a", {"class": "badge"})]
        if tags:
            novel.tags = tags
        logger.info("Novel tags: %s", novel.tags)

        # The chapter table is paged (100 rows per ?Chapter_page=N).
        # Only classed rows are chapters or volume headings; the header is not.
        rows = list(chapters.find_all("tr")) if chapters else []
        previous_first = next(
            (r.get_text(" ", strip=True) for r in rows if r.has_attr("class")), None
        )
        page = 2
        while chapters and page <= 300:
            page_table = self.scraper.get_soup(
                f"{novel.url.split('?')[0]}?Chapter_page={page}"
            ).select_one("#Chapters")
            page_rows = [
                r for r in (page_table.find_all("tr") if page_table else []) if r.has_attr("class")
            ]
            # Stop past the last page, or when the site repeats an earlier one.
            if not page_rows:
                break
            first = page_rows[0].get_text(" ", strip=True)
            if first == previous_first:
                break
            previous_first = first
            rows.extend(page_rows)
            page += 1

        chap_id = 0
        vol_id = 1
        novel.add_volume(id=vol_id)
        for row in rows:
            if not row.has_attr("class"):
                continue

            classes = str(row.get("class") or "").split()
            if "volume_helper" in classes:
                if chap_id:
                    vol_id = vol_id + 1
                else:
                    novel.volumes.pop()

                novel.add_volume(id=vol_id, title=row.text)
                continue

            if row.find("span", {"class": "disabled"}):
                continue

            possible_chapter_ref = row.find("a", {"class": False, "href": True})
            if possible_chapter_ref:
                chap_id = chap_id + 1
                novel.add_chapter(
                    id=chap_id,
                    volume=vol_id,
                    url=self.absolute_url(possible_chapter_ref["href"], page_url=novel.url),
                    title=possible_chapter_ref.text,
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        contents = soup.select_one(".content-text")
        if not contents:
            chapter.body = ""
            return
        # The site appends a paragraph with the chapter's own URL.
        for p in contents.find_all("p"):
            if _SITE_URL_LINE_RE.fullmatch(p.get_text()):
                p.decompose()
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
