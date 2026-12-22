"""dndtranslation.blogspot.com (DND Translation) — English translations of
Japanese light/web novels, Blogger, one label per novel.

Volume sub-labels ("RGC 11", "Step Sisters 2") end in a bare number and are
never novels; the novel label stays. Chapters are the label's feed posts;
posts titled "... Vol. N ..." are grouped into volumes under their number,
and front/back matter (Illustration, Prologue, Epilogue, Afterword, Bonus)
keeps the site's kind. Status and author are not stated on the site.

Author, synopsis, alternative title and volume covers come from the novel's
static page: the page whose table of contents links the label's posts. The
TOC link order is the reading order, and each portrait image is the cover
of the volume whose "VOLUME n" heading is nearest to it (the wide banner
is not a cover).
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

#: a volume sub-label is a short code-like label ending in a bare number
#: ("RGC 11", "MOB 1", "Step Sisters 2"): at most 12 characters before the
#: trailing number, so a genuine longer sequel label ending in a number
#: ("Fellow Losers 2") is not dropped as a volume sub-label
_VOLUME_LABEL_RE = re.compile(r"^[\w .&'-]{1,12}\s\d+$")
#: "Vol. 11" inside a post title
_VOL_RE = re.compile(r"\bvol(?:ume)?\.?\s*(\d+)", re.IGNORECASE)
#: the part-kind marker inside a post title
_MARKER_RE = re.compile(
    r"\b(illustration|prologue|opening|finale|epilogue|afterword"
    r"|bonus\s+chapter|extra\s+chapter|chapter\s*\d+(?:\.\d+)?"
    r"|step\s*\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
#: a "VOLUME n" heading text node on the novel page
_VOLUME_HEADING_RE = re.compile(r"VOLUME\s+(\d+)", re.IGNORECASE)
#: <<PREV | TOC | NEXT>> navigation at the foot of a chapter post
_NAV_RE = re.compile(r"<<[^>]*\b(?:prev|next|toc)\b[^>]*>>", re.IGNORECASE)
#: a text node left over from decomposed nav links ("<<", " | ", ">>")
_NAV_FRAG_RE = re.compile(r"^[\s<>«»|/]*$")
_NAV_LINE_RE = re.compile(r"[^A-Za-z]*(?:prev|previous|next|toc)[^A-Za-z]*", re.IGNORECASE)
_NAV_WORDS = {"prev", "previous", "next", "toc"}
#: sort order of front/back matter inside a volume (numbered chapters sit between)
_PART_ORDER = {
    "illustration": 0,
    "prologue": 1,
    "opening": 2,
    "finale": 899,
    "epilogue": 900,
    "afterword": 901,
}
#: post-title part word -> chapter kind
_KIND = {
    "illustration": "illustration",
    "prologue": "prologue",
    "epilogue": "epilogue",
    "afterword": "side",
    "bonus chapter": "side",
    "extra chapter": "side",
}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _part_key(title: str) -> tuple[int, float]:
    """(volume, order-in-volume) for a post title: the chapter number for
    numbered chapters, a fixed slot for front/back matter."""
    vol_m = _VOL_RE.search(title)
    volume = int(vol_m.group(1)) if vol_m else 1
    m = _MARKER_RE.search(title)
    if not m:
        return volume, 500.0
    word = _clean(m.group(1)).lower()
    if word.startswith(("chapter", "step")):
        num_m = re.search(r"\d+(?:\.\d+)?", word)
        return volume, 100.0 + (float(num_m.group()) if num_m else 0.0)
    if word.startswith(("bonus", "extra")):
        return volume, 902.0
    return volume, float(_PART_ORDER.get(word, 500))


def _portrait(img: Tag) -> bool:
    """True for a portrait image (a volume cover), by its declared size."""
    try:
        width = int(str(img.get("width") or 0))
        height = int(str(img.get("height") or 0))
    except ValueError:
        return False
    return height > width > 0


class DndTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://dndtranslation.blogspot.com/"]
    language = "en"
    excluded_label_re = _VOLUME_LABEL_RE

    def novel_page_slug(
        self, label: str, entries: list[dict[str, Any]] | None = None
    ) -> str | None:
        """The static page whose table of contents links the most of the
        label's posts (every post also links the other novels' pages from a
        sidebar, so link counting alone cannot tell them apart)."""
        slugs = self._cache()["slugs"]
        if label in slugs:
            cached = slugs[label]
            return cached if cached is None or isinstance(cached, str) else None
        if entries is None:
            entries = self.label_posts(label)
        post_urls = {
            link["href"]
            for e in entries
            for link in e.get("link", [])
            if link.get("rel") == "alternate" and link.get("href")
        }
        best_n, best = 0, None
        for slug in self.pages():
            if self.excluded_page_re.search(slug[:-5]):
                continue
            n = len(self._page_links(slug) & post_urls)
            if n > best_n:
                best_n, best = n, slug
        slugs[label] = best
        return best

    def _page_body(self, slug: str) -> Tag | None:
        cache = self._cache().setdefault("page_bodies", {})
        if slug not in cache:
            cache[slug] = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        body: Tag | None = cache[slug]
        return body

    def _page_links(self, slug: str) -> set[str]:
        body = self._page_body(slug)
        if body is None:
            return set()
        return {str(a["href"]) for a in body.select("a[href]") if a.get("href")}

    def label_title(self, label: str) -> str:
        """The fuller English title from the novel page's "Alternative Titles"
        block when it starts with the label; the page-title (often the
        Japanese original) is only the fallback."""
        title = super().label_title(label)
        slug = self.novel_page_slug(label)
        body = self._page_body(slug) if slug else None
        if body is not None:
            english = self._english_title(body, label)
            if english:
                return english
        return title

    @classmethod
    def _english_title(cls, body: Tag, label: str) -> str | None:
        """The block title that starts with the label and says more than it."""
        for text in cls._alt_block_texts(body):
            if (
                text.lower().startswith(label.lower())
                and text.lower() != label.lower()
                and len(text) <= 200
            ):
                return text
        return None

    @staticmethod
    def _alt_block_texts(body: Tag) -> list[str]:
        """Every text between the "Alternative Titles" heading and "Book Link"."""
        out: list[str] = []
        inside = False
        for el in body.find_all(recursive=False):
            text = _clean(el.get_text(" ", strip=True))
            if el.name == "h2" and text.lower().startswith("alternative titles"):
                inside = True
                continue
            if el.name == "h2" and text.lower().startswith("book link"):
                break
            if inside and text:
                out.append(text)
        return out

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        self._regroup_chapters(novel, label)
        self._fill_from_novel_page(novel, label)

    def _toc_entries(self, label: str) -> dict[str, tuple[int, int]]:
        """Chapter URL (and basename) -> (volume, position) from the novel
        page's table of contents, whose links are in reading order under
        their "VOLUME n" headings. Empty when the page has no TOC."""
        slug = self.novel_page_slug(label)
        body = self._page_body(slug) if slug else None
        if body is None:
            return {}
        out: dict[str, tuple[int, int]] = {}
        volume = 1
        for node in body.descendants:
            if isinstance(node, NavigableString):
                m = _VOLUME_HEADING_RE.fullmatch(_clean(str(node)))
                if m:
                    volume = int(m.group(1))
            elif isinstance(node, Tag) and node.name == "a" and node.get("href"):
                href = str(node["href"])
                entry = (volume, len(out))
                out.setdefault(href, entry)
                out.setdefault(href.rstrip("/").rsplit("/", 1)[-1], entry)
        return out

    def _regroup_chapters(self, novel: Novel, label: str) -> None:
        """Sort chapters into reading order, group "Vol. N" posts into volumes,
        drop the novel-name prefix from titles and mark front/back matter.

        Reading order and volume come from the novel page's TOC link order
        when the chapter is linked there (unmarked posts such as Opening,
        Step N and Finale carry no chapter number to sort by); chapters the
        TOC does not link fall back to their title part slot, then to post
        order as listed."""
        toc = self._toc_entries(label)

        def toc_entry(ch: Chapter) -> tuple[int, int] | None:
            return toc.get(ch.url) or toc.get(ch.url.rstrip("/").rsplit("/", 1)[-1])

        def volume_of(ch: Chapter) -> int:
            vol_m = _VOL_RE.search(ch.title)
            if vol_m:
                return int(vol_m.group(1))
            entry = toc_entry(ch)
            return entry[0] if entry else 1

        indexed = list(enumerate(novel.chapters))

        def sort_key(pair: tuple[int, Chapter]) -> tuple[Any, ...]:
            idx, ch = pair
            _, order = _part_key(ch.title)
            entry = toc_entry(ch)
            if entry is not None:
                return volume_of(ch), 0, entry[1], idx
            return volume_of(ch), 1, order + idx / 1000.0, idx

        indexed.sort(key=sort_key)
        volumes: dict[int, list[Chapter]] = {}
        for _, ch in indexed:
            volumes.setdefault(volume_of(ch), []).append(ch)
        multi = (
            len(volumes) > 1
            or any(_VOL_RE.search(c.title) for c in novel.chapters)
            or any(v > 1 for v in volumes)
        )
        ordered: list[Chapter] = []
        vol_objs: list[Volume] = []
        for volume in sorted(volumes):
            vol_objs.append(Volume(id=volume, title=f"Volume {volume}" if multi else ""))
            for ch in volumes[volume]:
                ch.volume = volume
                ch.title = self._chapter_title(ch.title, label)
                m = _MARKER_RE.search(ch.title)
                if m:
                    kind = _KIND.get(_clean(m.group(1)).lower())
                    if kind:
                        ch.update(kind=kind)
                ordered.append(ch)
        for new_id, ch in enumerate(ordered, start=1):
            ch.id = new_id
        novel.chapters = ordered
        novel.volumes = vol_objs

    def _volume_covers(self, body: Tag) -> dict[int, str]:
        """Volume number -> cover URL: each portrait image paired with the
        volume whose "VOLUME n" heading is nearest to it on the page (the
        cover sits just before its heading, so a plain positional zip would
        shift every volume after an extra portrait such as a future
        volume's cover)."""
        headings: list[tuple[int, int]] = []
        portraits: list[tuple[int, Tag]] = []
        for pos, node in enumerate(body.descendants):
            if isinstance(node, NavigableString):
                m = _VOLUME_HEADING_RE.fullmatch(_clean(str(node)))
                if m:
                    headings.append((pos, int(m.group(1))))
            elif isinstance(node, Tag) and node.name == "img" and _portrait(node):
                portraits.append((pos, node))
        best: dict[int, tuple[int, str]] = {}
        for pos, img in portraits:
            if not headings:
                break
            head_pos, volume = min(headings, key=lambda h: abs(h[0] - pos))
            dist = abs(head_pos - pos)
            url = self.image_url(img)
            if url and (volume not in best or dist < best[volume][0]):
                best[volume] = (dist, url)
        return {v: url for v, (_d, url) in best.items()}

    def _chapter_title(self, title: str, label: str) -> str:
        """The part marker onwards ("Rich Girl Caretaker Vol. 11 Chapter 4" ->
        "Chapter 4"); failing that, the title without the label prefix."""
        m = _MARKER_RE.search(title)
        if m:
            return _clean(title[m.start() :])
        cut = re.sub(rf"^\s*{re.escape(label)}\s+", "", title, flags=re.IGNORECASE)
        return _clean(cut)

    def _fill_from_novel_page(self, novel: Novel, label: str) -> None:
        """Alternative title, synopsis and covers from the novel page. The
        "Alternative Titles" block holds the original title and, when it
        starts with this site's English label, the fuller English title."""
        slug = self.novel_page_slug(label)
        if not slug:
            logger.warning("No novel page for label %s", label)
            return
        body = self._page_body(slug)
        if body is None:
            logger.warning("No novel page text for %s", label)
            return

        titles = self._alt_block_texts(body)
        synopsis: list[str] = []
        in_synopsis = False
        for el in body.find_all(recursive=False):
            text = _clean(el.get_text(" ", strip=True))
            if el.name == "h2" and text.lower().startswith("book link"):
                in_synopsis = True
                continue
            if not in_synopsis:
                continue
            if re.match(r"◆|VOLUME\s+\d+", text):
                break
            # a bare book-store link is not a synopsis
            if text and not re.match(r"https?://", text):
                synopsis.append(text)
        if synopsis:
            novel.synopsis = "\n".join(synopsis)

        english = self._english_title(body, label)
        if english:
            alts = [t for t in titles if t.lower() != english.lower()]
            if label.lower() != english.lower() and label not in alts:
                alts.append(label)
            if english.lower() != novel.title.lower():
                alts.append(novel.title)
                novel.title = english
            novel.alternative_titles = [
                a for a in dict.fromkeys(alts) if a and a.lower() != english.lower()
            ]
        elif titles:
            novel.alternative_titles = [
                t for t in titles if t.lower() != novel.title.lower() and len(t) <= 200
            ]

        portraits = [img for img in body.select("img") if _portrait(img)]
        covers = self._volume_covers(body)
        if not covers and novel.volumes and len(portraits) == len(novel.volumes):
            # No VOLUME headings to pair against: only assign positionally
            # when there is exactly one portrait per volume.
            covers = {
                volume.id: url
                for volume, img in zip(novel.volumes, portraits)
                if (url := self.image_url(img))
            }
        if covers.get(1):
            novel.cover_url = covers[1]
        for volume in novel.volumes:
            if volume.id in covers:
                volume.cover_url = covers[volume.id]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        # the nav words are separate links (<<PREV | TOC | NEXT>>), so the
        # whole line rarely sits in one text node: drop the links first,
        # then the separator fragments they leave behind
        for a in body.find_all("a"):
            word = re.sub(r"[^a-z]", "", a.get_text(" ", strip=True).lower())
            if word in _NAV_WORDS:
                a.decompose()
        for s in body.find_all(string=True):
            t = str(s)
            if _NAV_RE.search(t) and len(t.strip()) <= 60:
                s.extract()
            elif _NAV_RE.search(t):
                s.replace_with(_NAV_RE.sub(" ", t))
            elif (
                t.strip()
                and _NAV_FRAG_RE.match(t)
                or len(t.strip()) <= 30
                and _NAV_LINE_RE.fullmatch(t.strip())
            ):
                s.extract()
        for el in body.find_all(["p", "div", "span", "b", "i"]):
            if not el.get_text(strip=True) and not el.find("img"):
                el.decompose()
        if not body.get_text(strip=True) and not body.find("img"):
            raise LNException(f"No chapter text left at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return
