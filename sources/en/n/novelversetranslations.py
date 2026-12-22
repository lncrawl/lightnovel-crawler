"""Novel Verse Translations (novelversetranslations.com), WordPress (Astra).

One WordPress category per novel, posts are chapters (REST API). Pseudo
categories ``completed-novels`` / ``ongoing-novels`` are excluded. The novel
info (Complete badge, Author, Raws, Chapters, Tags, blurb) sits on a separate
Page named after the novel, sometimes with a ``-2`` suffix, so the Page is
matched by slug tokens. Chapter titles are "<Novel> chapter N"; the novel
name is trimmed. Body: ``.entry-content`` of the post via the REST API.
"""

import logging
import re
from typing import Any, Dict, List, Optional

from lncrawl.core import Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_STOP_WORDS = {"the", "a", "an", "of", "in", "to", "with", "is", "im", "my", "and"}
_LABEL = re.compile(r"^\s*(Author|Raws|Chapters|Tags)\s*[:：]", re.IGNORECASE)
_STOP_BLURB = re.compile(
    r"^\s*(?:\d+|>>|<<|next|previous)?\s*$|^.{0,120}\bchapter\s*\d+\s*$|^question\s*[:：]",
    re.IGNORECASE,
)
_CHAPTER_TITLE = re.compile(r"(chapter\s*\d+(?:\.\d+)?)\s*$", re.IGNORECASE)
_STATUS = {
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
}
# Ko-fi / Patreon begging lines and prev/next nav that some posts carry.
_WATERMARK = re.compile(
    r"(?:support|buy|join|follow)\b.{0,40}\b(?:ko-?fi|patreon)|ko-?fi\.com|patreon\.com"
    r"|enjoying the story\?|start reading"
    r"|^\s*(?:←|→|«|»)?\s*(?:previous|next)(?: chapter)?\s*(?:←|→|«|»)?\s*$",
    re.IGNORECASE,
)


def _tokens(slug: str) -> List[str]:
    return [t for t in slug.lower().split("-") if t and t not in _STOP_WORDS]


def _chapter_title(title: str) -> str:
    title = title.strip()
    m = _CHAPTER_TITLE.search(title)
    if not m:
        return title
    return re.sub(r"^chapter", "Chapter", m.group(1), flags=re.IGNORECASE)


class NovelVerseTranslationsCrawler(WpCategoryTemplate):
    base_url = ["https://novelversetranslations.com/"]
    language = "en"

    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "completed-novels",
        "ongoing-novels",
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(_WATERMARK)

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        for chapter in novel.chapters:
            chapter.title = _chapter_title(chapter.title or "")

    def _novel_page_url(self, cat: Dict[str, Any]) -> Optional[str]:
        want = _tokens(cat.get("slug", ""))
        if not want:
            return None
        pages = self._api(
            f"pages?search={cat['name'].replace(' ', '%20')}&per_page=20&_fields=slug,link"
        )
        best = None
        for page in pages if isinstance(pages, list) else []:
            slug = page.get("slug", "")
            have = set(_tokens(slug))
            if all(t in have for t in want) and (best is None or len(slug) < len(best["slug"])):
                best = page
        return best["link"] if best else None

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        # The category description holds the info block, not a blurb.
        novel.synopsis = ""
        url = self._novel_page_url(cat)
        if not url:
            logger.info("No novel page found for %s", cat.get("slug"))
            return
        page = self.scraper.get_soup(url)
        content = page.select_one(".entry-content")
        if not content:
            return

        og = page.select_one("meta[property='og:image']")
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "").strip()

        badge = content.find("div")
        badge_text = badge.get_text(" ", strip=True).lower() if badge else ""
        paras = [p for p in content.find_all("p")]
        texts = [p.get_text(" ", strip=True) for p in paras]

        tags_idx = None
        for i, text in enumerate(texts):
            if not text:
                continue
            if m := re.match(r"^Author\s*[:：]\s*(.+)$", text, re.IGNORECASE):
                novel.author = m.group(1).strip()
            elif m := re.match(r"^Raws\s*[:：]\s*(.+)$", text, re.IGNORECASE):
                raw = m.group(1).strip()
                if raw:
                    novel.alternative_titles = [*novel.alternative_titles, raw]
            elif re.match(r"^Chapters\s*[:：]", text, re.IGNORECASE):
                m = re.search(r"\((completed|ongoing|hiatus)\)", text, re.IGNORECASE)
                if m:
                    novel.status = _STATUS[m.group(1).lower()].value
            elif re.match(r"^Tags\s*[:：]", text, re.IGNORECASE):
                tags_idx = i
                for a in paras[i].find_all("a"):
                    for piece in a.get_text(" ", strip=True).split(","):
                        piece = piece.strip()
                        if piece and piece not in novel.tags:
                            novel.tags = [*novel.tags, piece]

        if not novel.status or novel.status == NovelStatus.unknown.value:
            for key, status in _STATUS.items():
                if key in badge_text:
                    novel.status = status.value
                    break

        blurb: List[str] = []
        start = (tags_idx or 0) + 1 if tags_idx is not None else 0
        for text in texts[start:]:
            if not text or not text.strip(" \xa0"):
                continue
            if _STOP_BLURB.match(text) or _LABEL.match(text):
                break
            blurb.append(text)
            if len(blurb) >= 2:
                break
        novel.synopsis = "\n".join(blurb)
