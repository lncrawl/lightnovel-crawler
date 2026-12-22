"""moonlittranslates.wordpress.com (Moonlit Translations) - human translations of Chinese BL novels.

WordPress.com blog. Each novel is a post category and its chapters are the posts
(``WpCategoryTemplate``). WordPress.com does not serve ``/wp-json`` on the blog
host, so the REST calls go to the public WordPress.com API for the site.

The novel page is a flat ``/<slug>/`` page (same slug as the category) whose
text is labelled plain text: ``Title``, ``Author``, ``Chapters``, ``Translator``,
``Status`` and ``Synopsis``. The labels give the author, status, translator,
alternative titles and synopsis. The first image on the page is the cover.

Chapter titles end with " – <novel title>"; that suffix is removed. Body: the
REST ``content.rendered`` with the "← Previous Chapter / Next Chapter →" button
rows and the "Table of Contents" list removed.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_FIELD_NAMES = r"Title|English Title|Original Title|Author|Chapters|Translator|Status|Original raws? link|Raws? Link"
_FIELD_RE = re.compile(
    rf"({_FIELD_NAMES})\s*:\s*(.*?)(?=\s(?:{_FIELD_NAMES}|Synopsis)\s*:|\sSynopsis\b|$)",
    re.IGNORECASE,
)
_LABEL_LINE_RE = re.compile(rf"^(?:{_FIELD_NAMES}|Synopsis)\b", re.IGNORECASE)
# Button rows between chapters: "← Previous Chapter Next Chapter →"
_NAV_RE = re.compile(r"^(?:[←→«»\s|]|previous|next|chapter|toc|table of contents)+$", re.IGNORECASE)
_TOC_HEAD_RE = re.compile(r"table of contents", re.IGNORECASE)
# Translator credit and support appeals (short paragraphs only)
_CREDIT_RE = re.compile(
    r"^Translated by Moonlit Translates$|Ko-?fi|early access chapters|Each tip helps keep this cozy translation corner",
    re.IGNORECASE,
)
_CHAPTER_NO = re.compile(r"Chapter\s+(\d+(?:\.\d+)*)", re.IGNORECASE)
# Post tags kept as novel tags (the other tags are site-wide: fiction, novel, translations...)
_NOVEL_TAGS = {"bl", "danmei", "romance"}
_TOC_COUNT_RE = re.compile(r"(\d+) Chapters? \+ (\d+) Extras?", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hiatus": NovelStatus.hiatus,
}


class MoonlitTranslatesCrawler(WpCategoryTemplate):
    base_url = ["https://moonlittranslates.wordpress.com/"]
    language = "en"
    # Chapters + extras the novel page lists; the difference from the blog feed is not downloaded.
    _toc_total: int = 0

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    @property
    def api(self) -> str:
        return "https://public-api.wordpress.com/wp/v2/sites/moonlittranslates.wordpress.com/"

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        if self._toc_total > len(novel.chapters):
            logger.info(
                "%s: novel page lists %d chapters + extras, %d read from the blog; the rest is not posted on the blog and is not downloaded",
                novel.title,
                self._toc_total,
                len(novel.chapters),
            )
        # Posts are listed by publish date, which is not reading order (chapters 1-9
        # were posted after 67-106): order by the chapter number in the title.
        keys: List[Optional[Tuple[int, ...]]] = []
        for ch in novel.chapters:
            m = _CHAPTER_NO.search(ch.title or "")
            keys.append(tuple(int(x) for x in m.group(1).split(".")) if m else None)
        if all(k is not None for k in keys):
            order = sorted(range(len(keys)), key=lambda i: keys[i] or ())
            novel.chapters = [novel.chapters[i] for i in order]
            for n, ch in enumerate(novel.chapters, 1):
                ch.id = n
        # Words are matched separately: titles may use a non-breaking space where the category name does not.
        name = r"\s+".join(re.escape(w) for w in novel.title.split())
        tail = re.compile(r"\s*[–—-]\s*" + name + r"$")
        for ch in novel.chapters:
            ch.title = tail.sub("", ch.title or "").strip()
            ch["novel_title"] = novel.title

    # -- novel page metadata ------------------------------------------- #

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        self._parse_tags(cat["id"], novel)
        data = self._api(f"pages?slug={quote_plus(cat['slug'])}&_fields=content.rendered")
        if not data:
            logger.warning("No novel page for %s", cat["slug"])
            return
        page = self.scraper.make_soup(data[0]["content"]["rendered"])
        lines = [" ".join(x.split()) for x in page.get_text("\n").split("\n")]
        lines = [x for x in lines if x]
        toc = next((m for m in map(_TOC_COUNT_RE.match, lines) if m), None)
        if toc:
            self._toc_total = int(toc.group(1)) + int(toc.group(2))
        self._parse_labels(lines, novel)
        img = page.select_one("img")
        if img:
            url = self.image_url(img) or ""
            novel.cover_url = url.split("?")[0]

    def _parse_tags(self, cat_id: int, novel: Novel) -> None:
        """Novel tags: the bl / danmei / romance tags carried by its posts."""
        ids = set()
        for page in range(1, 4):
            posts = self._api(f"posts?categories={cat_id}&per_page=100&page={page}&_fields=tags")
            if not isinstance(posts, list) or not posts:
                break
            ids.update(t for p in posts for t in p.get("tags", []))
            if len(posts) < 100:
                break
        if ids:
            tags = self._api(
                f"tags?include={','.join(map(str, sorted(ids)))}&per_page=100&_fields=name,slug"
            )
            novel.tags = [t["name"] for t in tags if t.get("slug") in _NOVEL_TAGS]

    def _parse_labels(self, lines: List[str], novel: Novel) -> None:
        flat = " ".join(lines)
        fields: Dict[str, str] = {}
        for m in _FIELD_RE.finditer(flat):
            fields.setdefault((m.group(1) or "").lower(), (m.group(2) or "").strip())

        if fields.get("author"):
            novel.author = fields["author"]
        if fields.get("translator"):
            novel.translators = [fields["translator"]]
        status = _STATUS.get(fields.get("status", "").lower())
        if status:
            novel.status = status.value
        # "Title: <name> / <name>" and the English / original title lines
        titles: List[str] = []
        for key in ("title", "english title", "original title"):
            titles += [t.strip() for t in fields.get(key, "").split(" / ")]
        own = novel.title.lower()
        novel.alternative_titles = [t for t in dict.fromkeys(titles) if t and t.lower() != own]

        # Synopsis: the lines after the "Synopsis" label, up to the table of contents.
        start = next((i for i, x in enumerate(lines) if re.search(r"\bSynopsis\b", x)), None)
        if start is not None:
            synopsis: List[str] = []
            first = re.split(r"Synopsis", lines[start], maxsplit=1)[-1].strip()
            if first:
                synopsis.append(first)
            for line in lines[start + 1 :]:
                if _TOC_HEAD_RE.search(line) or _LABEL_LINE_RE.match(line):
                    break
                if line.lower() == "start reading":
                    continue
                synopsis.append(line)
            text = "\n".join(synopsis).strip()
            if text:
                novel.synopsis = text

    # -- chapter body -------------------------------------------------- #

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        # The downloader adds the chapter title as a heading: drop the copy in the body.
        num = _CHAPTER_NO.search(chapter.title or "")
        for p in list(soup.find_all("p"))[:4]:
            text = " ".join(p.get_text(" ", strip=True).split())
            if (
                num
                and len(text) < 120
                and re.match(
                    rf"Chapter\s+{re.escape(num.group(1))}(?![\d.])",
                    text,
                    re.IGNORECASE,
                )
            ):
                p.decompose()
        novel_title = str(chapter.get("novel_title") or "")
        for p in list(soup.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and (
                (novel_title and text == novel_title)
                or (len(text) < 250 and _CREDIT_RE.search(text))
            ):
                p.decompose()
        for el in list(soup.find_all(["p", "div", "h1", "h2", "h3", "h4"])):
            if el.parent is not None:
                text = " ".join(el.get_text(" ", strip=True).split())
                if text and len(text) < 80 and _NAV_RE.match(text):
                    el.decompose()
        chapter.body = "".join(str(c) for c in soup.contents)
