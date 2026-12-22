"""Panda Translations (panda-translations.com) — WordPress MangaStream translation group."""

from lncrawl.core import PageSoup
from lncrawl.templates.mangastream import MangaStreamTLTemplate


class PandaTranslations(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://panda-translations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.add("blockquote.wp-embedded-content")
        self.cleaner.bad_tag_text_pairs.update(
            {
                "p": [
                    r"^\s*Dear Panda Reader~?\s*$",
                    r"^\s*Thank you for reading and supporting this series\. To help protect the work\b",
                    r"^\s*If you would like to unlock the remaining chapters\b",
                    r"^\s*Thank you again for your support, and happy reading~?\s*$",
                    r"^\s*How to Access Locked Chapters\s*$",
                ]
            }
        )

    def select_chapter_body(self, soup: PageSoup) -> PageSoup:
        body = soup.select_one("div.epcontent.entry-content")
        return body if body else super().select_chapter_body(soup)
