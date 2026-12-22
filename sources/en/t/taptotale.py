"""taptotale.com - self-hosted WordPress, REST API, one category = one novel.

Novel metadata lives in the category description: an Author / Translator /
Schedule / Synopsis block and a cover image. Read from the category itself,
so no extra request per novel. The template's generic buckets (uncategorized,
announcements, ...) are the only exclusions needed.

- Synopsis: the labelled "Synopsis:" block when present, otherwise the first
  prose paragraph of the description (text only, no HTML).
- Chapters: a translator / proofreader credit block at the top of a body is
  removed.
"""

import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

_LABEL = re.compile(r"^(Author|Translator|Schedule|Synopsis|Table of Contents)\s*:?$")
_SPLIT = re.compile(r"\s*[;,]\s*")
# Credit block opening a chapter body: "Translator: X from Site", "Proofreader: Y".
_CREDIT = re.compile(r"^\s*(Translator|Proofreader|Editor)\s*:", re.IGNORECASE)
_PROSE_MIN = 40


class TapToTaleCrawler(WpCategoryTemplate):
    base_url = ["https://taptotale.com/"]
    language = "en"
    has_mtl = False
    is_adult = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for el in list(soup.find_all(recursive=False)):
            text = " ".join(el.get_text(" ", strip=True).split())
            if len(text) <= 200 and _CREDIT.search(text):
                el.decompose()
        super().parse_chapter_body(soup, chapter)

    @staticmethod
    def _prose_paragraph(soup: PageSoup) -> List[str]:
        """First paragraph of plain prose (no label line), as text lines."""
        for p in soup.find_all("p"):
            lines = [x.strip() for x in p.get_text("\n", strip=True).split("\n") if x.strip()]
            if not lines or any(_LABEL.match(x) for x in lines):
                continue
            if len(" ".join(lines)) >= _PROSE_MIN:
                return lines
        return []

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        desc = cat.get("description") or ""
        if not desc:
            return
        body = self.scraper.make_soup(desc).body
        if not body:
            return
        fields: Dict[str, str] = {}
        synopsis: List[str] = []
        key = None
        for line in body.get_text("\n", strip=True).split("\n"):
            line = line.strip()
            m = _LABEL.match(line)
            if m:
                key = m.group(1)
                continue
            if key == "Synopsis":
                synopsis.append(line)
            elif key in ("Author", "Translator", "Schedule") and line and key not in fields:
                fields[key] = line

        def names(value: str) -> List[str]:
            return [n for n in _SPLIT.split(value) if n]

        if fields.get("Author"):
            novel.author = ", ".join(names(fields["Author"]))
        if fields.get("Translator"):
            novel.translators = names(fields["Translator"])
        if not synopsis:
            synopsis = self._prose_paragraph(body)
        if synopsis:
            novel.synopsis = "\n".join(synopsis)
        img = body.find("img")
        if img:
            novel.cover_url = self.image_url(img)
        novel.status = NovelStatus.unknown.value
