"""baobeitranslation6.blogspot.com (Baobei Translation): Indonesian translations, Blogger.

Labels are opaque codes ("LABEL A", "LABEL C (QT)", ...). Each novel's label is
shared with a "DAFTAR ISI" index post that carries the title, author, genres,
status, synopsis and cover. The site marks machine translations with "(MT)" in
the label; those novels set ``is_mtl`` and are left out of search.

- Chapters: "Bab N" posts, with a two-letter group code suffix removed from the
  title. Other posts (index, announcements) are skipped.
"""

from __future__ import annotations

import re
from typing import Any, cast
from urllib.parse import quote

from bs4 import BeautifulSoup

from lncrawl.core.models import Novel, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

_STATUS = {
    "complete": NovelStatus.completed.value,
    "completed": NovelStatus.completed.value,
    "ongoing": NovelStatus.ongoing.value,
}
_DASH = re.compile(r"[-\s]")
_INDEX = "DAFTAR ISI"
# Site marker for machine-translated novels, in the label ("LABEL F (MT)").
_MT = re.compile(r"\(MT\)", re.IGNORECASE)


class BaobeiTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://baobeitranslation6.blogspot.com/"]
    language = "id"
    # The index post itself is not a novel label.
    excluded_label_re = re.compile(r"^DAFTAR ISI$", re.IGNORECASE)
    # Only "Bab N" posts are chapters; index and announcement posts are skipped.
    skip_title_re = re.compile(r"^(?!\s*bab\s*\d)", re.IGNORECASE)

    def _index_entry(self, label: str) -> dict[str, Any] | None:
        """The "DAFTAR ISI" index post that carries this label (cached per label)."""
        cache = self._cache()["posts"]
        key = f"{_INDEX}/{label}"
        if key not in cache:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(_INDEX)}/{quote(label)}"
                f"?alt=json&max-results=1"
            )
            entries = (data.get("feed", {}) or {}).get("entry") or []
            cache[key] = entries[0] if entries else None
        return cast(dict[str, Any] | None, cache[key])

    def list_labels(self) -> list[Any]:
        return [t for t in super().list_labels() if not _MT.search(t)]

    def label_title(self, label: str) -> str:
        entry = self._index_entry(label)
        title = (entry or {}).get("title", {}).get("$t", "").strip()
        return title or super().label_title(label)

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        novel.is_mtl = bool(_MT.search(self.novel_label()))
        super().parse_toc(soup, novel)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        for c in novel.chapters:
            c.title = re.sub(r"\s+[A-Z]{2,3}$", "", c.title).strip()
        entry = self._index_entry(label)
        if not entry:
            return
        html = entry.get("content", {}).get("$t", "")
        soup = BeautifulSoup(html, "lxml")
        flat = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

        def field(pattern: str) -> str:
            m = re.search(pattern, flat)
            return m.group(1).strip() if m else ""

        novel.author = field(r"Penulis\s*:\s*(.+?)\s+Genre\s*:")
        genres = [
            g.strip() for g in field(r"Genre\s*:\s*(.+?)\s+Status\s*:").split(",") if g.strip()
        ]
        if any("18+" in g for g in genres):
            novel.is_adult = True
        novel.tags = [g for g in genres if "18+" not in g]
        status = _DASH.sub("", field(r"Status\s*:\s*([\w-]+)").lower())
        if status in _STATUS:
            novel.status = _STATUS[status]
        novel.synopsis = field(
            r"Sinopsis\s*:\s*(.+?)(?=\s*Bab 1 Bab 2|\s*Kata kunci|\s*DAFTAR ISI LENGKAP|$)"
        )
        img = soup.find("img")
        if img and img.get("src"):
            novel.cover_url = str(img["src"] or "")
