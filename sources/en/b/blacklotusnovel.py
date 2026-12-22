"""Black Lotus Novel (blacklotusnovel.com) - WordPress (GeneratePress), REST API.

Each novel is a WP category; its page is ``/<slug>/`` (same slug). Chapters are
posts. Patreon-only "Extra" chapters are not published on the site, so there
is nothing to skip. Novel page gives cover, status (badge) and a synopsis.
"""

import re
from typing import Any, Dict

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

_TITLE_RE = re.compile(r"^.*?[–—-]\s*(Chapter\s*\d+(?:\.\d+)?)\s*$")
_HEAD_RE = re.compile(r"^Chapter\s*\d+(?:\.\d+)?\b.{0,120}$")


class BlackLotusNovelCrawler(WpCategoryTemplate):
    base_url = ["https://blacklotusnovel.com/"]
    language = "en"
    has_mtl = False
    locked_body_re = None

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def _cat_result(self, c: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=str(c.get("name") or "").strip(),
            url=f"{self.home_url}{c['slug']}/",
            info=f"{c.get('count', 0)} chapters",
        )

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        for chapter in novel.chapters:
            m = _TITLE_RE.match(chapter.title or "")
            if m:
                chapter.title = m.group(1)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for el in soup.children:
            if not el or not el.text.strip():
                continue
            if _HEAD_RE.match(el.get_text(" ", strip=True)):
                el.decompose()
            break
        chapter.body = self.cleaner.extract_contents(soup)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page = self.scraper.get_soup(novel.url)
        body = page.select_one(".entry-content")
        if not body:
            return

        classes = set(str((page.select_one("article") or page).get("class") or "").split())
        if "tag-ongoing" in classes:
            novel.status = NovelStatus.ongoing.value
        elif "tag-completed" in classes:
            novel.status = NovelStatus.completed.value

        img = body.select_one("figure img[data-orig-file], figure img[src]")
        if img:
            novel.cover_url = str(img.get("data-orig-file") or self.image_url(img) or "")

        heading = body.find(
            lambda t: t.name in ("h2", "h3") and t.get_text(strip=True) == "Synopsis"
        )
        if heading:
            lines = []
            sib = heading.next_sibling
            while sib:
                if sib.name != "p":
                    break
                text = sib.get_text(" ", strip=True)
                if text:
                    lines.append(text)
                sib = sib.next_sibling
            if lines:
                novel.synopsis = "\n".join(lines)
