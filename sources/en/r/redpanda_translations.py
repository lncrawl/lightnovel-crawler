"""Redpanda Translations (redpanda-translations.com) — WordPress MangaStream translation group."""

from lncrawl.core import PageSoup
from lncrawl.templates.mangastream import MangaStreamTLTemplate


class RedpandaTranslations(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://redpanda-translations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_tag_text_pairs.update(
            {
                "p": [
                    r"^\s*\[ai_playlist[^\]]*\]\s*$",
                    r"Subscribe Monthly on KoFi to Read More\. EPUB and PDF",
                ]
            }
        )

    def select_chapter_body(self, soup: PageSoup) -> PageSoup:
        body = soup.select_one("div.tts_content_wrapper_1")
        return body if body else super().select_chapter_body(soup)
