"""APNA - Academy of the Punjab in North America (apnaorg.com).

Scope: works published as a poem browser on a WordPress page, currently the
Roman-English transliterations (e.g. ``/wp/bulleh-shah-roman-english/``). Each
poem is a ``section.apna-rb-poem[data-rb-panel=<n>]`` whose text lives in
``div.apna-rb-content``, and its menu title is ``button.apna-rb-btn[data-rb=<n>]``.
Each poem becomes one chapter, addressed as ``<page>#<n>``.

Most Gurmukhi/Shahmukhi books are scanned page images (the ``/books/...book``
viewer serves GIFs with no text layer), and the Kalam Nanak pages are images
too, so those pages are rejected with an error rather than returning empty text.
"""

import logging
import re
from typing import Dict

from lncrawl.core import Chapter, Novel, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import sub_text

logger = logging.getLogger(__name__)

# Bare page-navigation label after each poem.
_HOME_LABEL = "BACK TO HOME PAGE"


class ApnaCrawler(SoupTemplate):
    base_url = [
        "https://apnaorg.com/",
        "http://apnaorg.com/",
        "https://www.apnaorg.com/",
        "http://www.apnaorg.com/",
    ]
    language = "pa"

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        page_url = novel.url.split("#", 1)[0].rstrip("/")
        soup = self.scraper.get_soup(page_url)

        poems = soup.select("section.apna-rb-poem[data-rb-panel]")
        if not poems:
            raise LNException(
                "No readable poem text on this APNA page (scanned images or an unsupported layout)"
            )

        heading = soup.select_one("h1")
        if heading:
            novel.title = heading.get_text(" ", strip=True)
        logger.info("Novel title: %s", novel.title)

        menu: Dict[str, str] = {}
        for btn in soup.select("button.apna-rb-btn[data-rb]"):
            key = btn.get("data-rb")
            if key:
                menu[key] = btn.get_text(" ", strip=True)

        novel.add_volume(title="Volume 1")
        for index, poem in enumerate(poems, start=1):
            panel = poem.get("data-rb-panel")
            novel.add_chapter(
                id=index,
                volume=1,
                title=menu.get(panel) or f"Poem {index}",
                url=f"{page_url}#{panel}",
            )
        logger.info("Found %d poems", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        page_url, _, panel = chapter.url.partition("#")
        soup = self.scraper.get_soup(page_url)
        section = soup.select_one(f'section.apna-rb-poem[data-rb-panel="{panel}"]')
        content = section.select_one("div.apna-rb-content") if section else None
        if not content:
            chapter.body = ""
            return
        root = content.tag
        if root:
            for label in root.find_all(string=lambda s: s is not None and s.strip() == _HOME_LABEL):
                label.extract()
        body = self.cleaner.extract_contents(content)
        chapter.body = sub_text(body, r"\s*" + re.escape(_HOME_LABEL), "")
