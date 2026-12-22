"""redlighttranslations.blogspot.com (Red-Light Translations): English fan translations, Blogger.

One novel per label; announcement/update and seasonal/oneshot labels are excluded.
Arcs named in post titles (``<Arc> - Chapter N``, numbering resets per arc)
become volumes.
The novel page linked from the posts (``/p/<slug>.html``) gives author, synopsis and
cover; the series page states which series are ongoing vs completed. Explicit
erotica: ``is_adult``. Bodies keep the translator's notes; navigation lines and
the "Chapter length N characters." boilerplate are removed.
"""

from __future__ import annotations

import logging
import re

from bs4 import Tag
from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_SERIES_STATUS: dict[str, dict[str, str]] = {}
_NAV = re.compile(r"^\s*(?:<\s*)?(?:toc|table of contents)(?:\s*>)?\s*$", re.IGNORECASE)
_LENGTH = re.compile(r"^Chapter length \d+ characters?\.$")
_ARC_CHAPTER = re.compile(
    r"^(?P<arc>.+?)\s*[-–—]\s*(?P<chapter>(?:Chapter\s+)?\d+.*)$", re.IGNORECASE
)
_STOP = {
    "character list",
    "character page",
    "table of contents",
    "contents",
    "novel updates page",
    "novel updates",
    "illustrations",
    "release rate",
}


def _is_stop(text: str) -> bool:
    return (
        text.lower() in _STOP
        or text.startswith(
            (
                "[Part ",
                "[The normal release rate",
                "(Author included illustrations",
            )
        )
        or text.lower().startswith("note this is a oneshot")
    )


class RedlightTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://redlighttranslations.blogspot.com/"]
    language = "en"
    is_adult = True
    excluded_label_re = re.compile(
        r"^(?:oneshot|.*one-?shots?|halloween releases|christmas releases)$",
        re.IGNORECASE,
    )
    # The novel page titles carry a "~subtitle" with no space after the tilde
    # ("Hero Manufacturing Machine ~A job to make children~").
    page_title_cut_re = re.compile(
        r"\s*[-–—|:~]+\s*(?:table of contents|toc|index|chapter list|chapters)\s*$|\s+~\s*.*$",
        re.IGNORECASE,
    )

    def label_title(self, label: str) -> str:
        title = super().label_title(label)
        return re.sub(r"\s*-\s*Illustrations\s*$", "", title).strip()

    def _page_slug(self, label: str) -> str | None:
        slug = self.novel_page_slug(label)
        if slug:
            return slug
        candidate = slugify(label) + ".html"
        return candidate if candidate in self.pages() else None

    def _series_status(self) -> dict[str, str]:
        """Novel page slug -> status, from the series page lists (cached per host)."""
        cached = _SERIES_STATUS.get(self.home_url)
        if cached is not None:
            return cached
        mapping: dict[str, str] = {}
        try:
            soup = self.raw_soup(f"{self.home_url}p/series.html")
        except LNException:
            logger.warning("Series page unavailable; status unknown")
            _SERIES_STATUS[self.home_url] = mapping
            return mapping
        body = soup.select_one("div.post-body") or soup
        current: str | None = None
        for el in body.descendants:
            if isinstance(el, str):
                text = el.strip().lower()
                if len(text) < 60 and "currently translating" in text:
                    current = NovelStatus.ongoing.value
                elif len(text) < 60 and "have completed" in text:
                    current = NovelStatus.completed.value
            elif isinstance(el, Tag) and el.name == "a" and current is not None:
                href = str(el.get("href") or "")
                if "/p/" in href:
                    mapping[href.rsplit("/p/", 1)[-1]] = current
        _SERIES_STATUS[self.home_url] = mapping
        return mapping

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        names = sorted({novel.title, label} - {""}, key=len, reverse=True)
        if names:
            prefix = re.compile(
                rf"^\s*(?:{'|'.join(re.escape(n) for n in names)})(?:\s*[-–—:]\s*|\s+)",
                re.IGNORECASE,
            )
            for c in novel.chapters:
                stripped = prefix.sub("", c.title).strip()
                if stripped:
                    c.title = stripped
        arc_ids: dict[str | None, int] = {}
        arc_titles: dict[int, str] = {}
        current: int | None = None
        for c in novel.chapters:
            m = _ARC_CHAPTER.match(c.title or "")
            if m:
                arc = re.sub(r"\s+", " ", m.group("arc")).strip(" -–—:")
                if arc:
                    key = re.sub(r"[^0-9a-z]+", " ", arc.lower()).strip()
                    if key not in arc_ids:
                        arc_ids[key] = len(arc_ids) + 1
                        arc_titles[arc_ids[key]] = arc
                    current = arc_ids[key]
                    c.title = m.group("chapter").strip()
            if current is None:
                # Chapters before the first named arc: their own leading
                # volume (empty title is formatted as "Volume <id>").
                if None not in arc_ids:
                    arc_ids[None] = len(arc_ids) + 1
                    arc_titles[arc_ids[None]] = ""
                current = arc_ids[None]
            c.volume = current
        if arc_ids:
            novel.volumes = [Volume(id=i, title=arc_titles[i]) for i in sorted(arc_ids.values())]
        slug = self._page_slug(label)
        if slug:
            status = self._series_status().get(slug)
            if status is not None:
                novel.status = status
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body") or soup.select_one("div.post")
        if body is None:
            return
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        author = ""
        start: int | None = None
        for i, line in enumerate(lines):
            m = re.match(r"^Author\s*:?\s*(.*)$", line, re.IGNORECASE)
            if not m:
                continue
            rest = m.group(1).strip().lstrip(":").strip()
            if rest:
                author = rest
                start = i + 1
                break
            j = i + 1
            if j < len(lines) and lines[j] == ":":
                j += 1
            if j < len(lines):
                author = lines[j]
                start = j + 1
                break
        if author:
            novel.author = author
        if start is not None:
            fragments: list[str] = []
            for line in lines[start : start + 40]:
                if _is_stop(line):
                    break
                fragments.append(line)
            paragraphs: list[str] = []
            # <p> blocks keep nested spans whole; get_text("\n") splits on
            # span boundaries, breaking sentences mid-phrase.
            blocks = [
                re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip() for p in body.find_all("p")
            ]
            blocks = [block for block in blocks if block]
            author_idx = next(
                (
                    i
                    for i, block in enumerate(blocks)
                    if re.match(r"^Author\s*:?\s*", block, re.IGNORECASE)
                ),
                None,
            )
            if fragments and author_idx is not None:
                first_block = blocks[author_idx + 1] if author_idx + 1 < len(blocks) else ""
                first_fragment = re.sub(r"\s+", " ", fragments[0]).strip()
                if first_block and (
                    first_block.startswith(first_fragment) or first_fragment.startswith(first_block)
                ):
                    for block in blocks[author_idx + 1 :]:
                        if _is_stop(block):
                            break
                        paragraphs.append(block)
                        if len(paragraphs) >= 40:
                            break
            if not paragraphs:
                # No matching <p> synopsis (author not in a <p>, or the
                # blurb is not in <p> blocks): merge fragments that do not
                # end a sentence, as in ilover18novel._paragraphs.
                for line in fragments:
                    if paragraphs and not re.search(r"[.!?…。．][\"'”’)]?$", paragraphs[-1]):
                        paragraphs[-1] = re.sub(r"\s+", " ", f"{paragraphs[-1]} {line}")
                    else:
                        paragraphs.append(line)
            if paragraphs:
                novel.synopsis = "\n\n".join(paragraphs)
        img = None
        for candidate in body.select("img"):
            if img is None:
                img = candidate
            src = str(candidate.get("src") or candidate.get("data-src") or "")
            if "cover" in src.lower():
                img = candidate
                break
        if img is not None:
            cover = self.image_url(img)
            if cover:
                novel.cover_url = cover

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if _NAV.fullmatch(text) or _LENGTH.fullmatch(text):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
