"""rj-translations.blogspot.com (RJ Translations): English fan translations, Blogger.

One novel per label; labels carry a leading ``#`` (stripped from titles) and the
type labels ``Light Novel (JP)`` / ``Web Novel (JP)`` plus ``#losing heroines``
are not novels. Post titles are ``[Vol N] <Title> Chapter N``: the volume tag
groups chapters into volumes and is cut, with the novel title, from chapter
titles. Novels with a novel page give description, genres, status, associated
names and cover; the rest are titled from their (``#``-stripped) label. Chapter
bodies open with a ``.double-underline`` heading repeating the chapter title;
it is removed.
"""

from __future__ import annotations

import logging
import re

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_VOL_TAG = re.compile(r"^\s*\[Vol\.?\s*(\d+)\]\s*(.*)$", re.IGNORECASE)
_KIND = {
    "illustration": "illustration",
    "illustrations": "illustration",
    "prologue": "prologue",
    "epilogue": "epilogue",
}
_GENRE_PHRASES = (
    "science fiction",
    "slice of life",
    "school life",
    "martial arts",
    "historical fiction",
)


def _genres(value: str) -> list[str]:
    """Split a space-separated genre line ("Comedy Romance School Life") into
    genre phrases, keeping known multi-word genres whole."""
    tags: list[str] = []
    for part in re.split(r"\s*,\s*", value):
        words = part.split()
        i = 0
        while i < len(words):
            matched = 0
            for phrase in _GENRE_PHRASES:
                n = len(phrase.split())
                if " ".join(w.lower() for w in words[i : i + n]) == phrase:
                    matched = n
                    break
            if matched:
                tag = " ".join(words[i : i + matched])
                i += matched
            else:
                tag = words[i].strip("·•")
                i += 1
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def _field(lines: list[str], name: str) -> tuple[str, int]:
    """(value, next index) of a ``Name:`` / ``Name`` line: same-line remainder,
    else the following line. ("", -1) when absent."""
    pat = re.compile(rf"^{re.escape(name)}\s*:?\s*(.*)$", re.IGNORECASE)
    for i, line in enumerate(lines):
        m = pat.match(line)
        if not m:
            continue
        rest = m.group(1).strip().lstrip(":").strip()
        if rest:
            return rest, i + 1
        if i + 1 < len(lines):
            return lines[i + 1], i + 2
        return "", i + 1
    return "", -1


class RjTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://rj-translations.blogspot.com/"]
    language = "en"
    excluded_label_re = re.compile(
        r"^(?:#losing heroines|light novel \(jp\)|web novel \(jp\))$", re.IGNORECASE
    )

    def label_title(self, label: str) -> str:
        title = super().label_title(label)
        title = re.sub(r"^\[Vol\.?\s*\d+\]\s*", "", title, flags=re.IGNORECASE)
        return title.lstrip("#").strip()

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        label_clean = label.lstrip("#").strip()
        prefixes = sorted({novel.title, label_clean, label} - {""}, key=len, reverse=True)
        volume: int | None = None
        seen_volumes: set[int] = set()
        for c in novel.chapters:
            m = _VOL_TAG.match(c.title or "")
            if m:
                volume = int(m.group(1))
                rest = m.group(2).strip()
            else:
                rest = (c.title or "").strip()
            for prefix in prefixes:
                if rest.lower().startswith(prefix.lower()):
                    rest = rest[len(prefix) :].strip()
                    break
            rest = rest.lstrip(" -–—:|")
            if rest:
                c.title = rest
            words = re.sub(r"^\W+", "", rest).split()
            kind = _KIND.get(words[0].strip(".,:;!?").lower()) if words else None
            if kind:
                c.update(kind=kind)
            c.volume = volume if volume is not None else 1
            seen_volumes.add(c.volume)
        if seen_volumes:
            novel.volumes = [Volume(id=v, title=f"Volume {v}") for v in sorted(seen_volumes)]
        slug = self.label_page_slug(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body") or soup.select_one("div.post")
        if body is None:
            return
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        # Description (same-line remainder is the first prose line) up to Genre.
        for i, line in enumerate(lines):
            m = re.match(r"^Description\s*:?\s*(.*)$", line, re.IGNORECASE)
            if not m:
                continue
            synopsis: list[str] = []
            if m.group(1).strip().lstrip(":").strip():
                synopsis.append(m.group(1).strip().lstrip(":").strip())
            for x in lines[i + 1 :]:
                if re.match(r"^Genre\b", x, re.IGNORECASE):
                    break
                synopsis.append(x)
            if synopsis:
                novel.synopsis = "\n".join(synopsis)
            break
        genre_value, _ = _field(lines, "Genre")
        if genre_value:
            novel.tags = _genres(genre_value)
        status_value, _ = _field(lines, "Status")
        lowered = status_value.lower()
        if "ongoing" in lowered or "on going" in lowered:
            novel.status = NovelStatus.ongoing.value
        elif "complet" in lowered:
            novel.status = NovelStatus.completed.value
        elif any(x.lower() == "ongoing" for x in lines):
            novel.status = NovelStatus.ongoing.value
        elif any(x.lower() == "completed" for x in lines):
            novel.status = NovelStatus.completed.value
        alt_value, alt_next = _field(lines, "Associated Names")
        if alt_next > 0:
            alts: list[str] = []
            if alt_value and alt_value not in alts:
                alts.append(alt_value)
            for x in lines[alt_next:]:
                if re.match(r"^Volume\s+\d+$", x) or x in (
                    "Illustrations",
                    "Download",
                    "Epub",
                ):
                    break
                if ", " in x and any(a in x for a in alts):
                    continue  # the comma-joined dump of the names above
                if x not in alts:
                    alts.append(x)
            alts = [a for a in alts if a != novel.title]
            if alts:
                novel.alternative_titles = alts
        for img in body.select("img"):
            src = str(img.get("src") or img.get("data-src") or "")
            if "reader" in src.lower():
                continue
            cover = self.image_url(img)
            if cover:
                novel.cover_url = cover
                break

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for heading in body.select(".double-underline"):
            heading.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
