# -*- coding: utf-8 -*-
import logging

from lncrawl.core import Chapter, LegacyCrawler

logger = logging.getLogger(__name__)


class IfreedomCrawler(LegacyCrawler):
    base_url = [
        "https://ifreedom.su/",
        "https://bookhamster.ru/",
        "https://funbook.su/",
    ]

    def read_novel_info(self):
        soup = self.get_soup(self.novel_url)
        # ifreedom.su moved to a theme of its own, and the other two still run the old one.
        if soup.select_one(".book-info"):
            self.read_current_theme(soup)
        else:
            self.read_old_theme(soup)

        for tag in reversed(soup.select(".chapterinfo a[href], .menu-ranobe a[href]")):
            # A chapter still on sale links to the site's wallet instead of to itself.
            if "/koshelek/" in tag["href"]:
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=tag.text.strip(),
                    url=self.absolute_url(tag["href"]),
                )
            )

    def read_current_theme(self, soup):
        self.novel_title = soup.select_one(".book-info h1").text.strip()

        possible_author = soup.select_one(".group-book-info-list .book-info-list")
        if possible_author:
            self.novel_author = possible_author.text.strip()

        self.novel_tags = [a.text.strip() for a in soup.select(".genreslist a")]
        self.novel_synopsis = self.cleaner.extract_contents(
            soup.select_one('.tab-content [data-name="Описание"]')
        )

        possible_image = soup.select_one(".book-img img")
        if possible_image:
            self.novel_cover = self.absolute_url(possible_image["src"])

    def read_old_theme(self, soup):
        possible_title = soup.select_one("h1.entry-title")
        if possible_title:
            self.novel_title = possible_title.get_text()

        for row in soup.select(".data-ranobe"):
            if row.select_one(".dashicons-admin-users"):
                value = row.select_one(".data-value")
                if value and "Не указан" not in value.text:
                    self.novel_author = value.text.strip()

        possible_full_synopsis = soup.select_one("span.open-desc")
        if possible_full_synopsis:
            possible_full_synopsis = possible_full_synopsis["onclick"]
            self.novel_synopsis = possible_full_synopsis.split("= '")[1].strip("';")
        else:
            possible_synopsis = soup.select_one("div.descr-ranobe")
            if possible_synopsis:
                self.novel_synopsis = possible_synopsis.get_text()

        img_src = soup.select_one("div.img-ranobe img")
        if img_src:
            self.novel_cover = self.absolute_url(img_src["src"])

    def download_chapter_body(self, chapter):
        # The address answers 404 without its trailing slash, which `absolute_url` removes.
        soup = self.get_soup(chapter["url"].rstrip("/") + "/")
        content = soup.select_one("div.chapter-content, div.entry-content")
        return self.cleaner.extract_contents(content)
