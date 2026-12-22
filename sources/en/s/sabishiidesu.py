"""sabishiidesu.com — English web novel translations, Blogger.

One label = one novel. Chapter posts are read from the label feed. The novel
page (``/p/<slug>.html``, found through the label's posts) carries the English
title line, the synopsis, ``Author:``, ``Other Title:`` and the chapter links
grouped under ``VOLUME <n>`` headings. A chapter's volume is its ``V<n>C<n>`` number
when the title has one, else its page heading; chapters are ordered by volume, then by
the novel page's order. A chapter with neither inherits the previous one's volume.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast

from bs4 import BeautifulSoup

from lncrawl.core.models import Novel, Volume
from lncrawl.templates.blogger import BloggerLabelTemplate, _clean

logger = logging.getLogger(__name__)

#: site-level words that are never a novel label
_NON_NOVEL = re.compile(r"^(?:gallery|illustrations?|art|news|diary|volumes?)$", re.IGNORECASE)
_SYMBOLS = re.compile(r"^[\s◆◇■□●•*\-–—]+")


def _url_key(url: str) -> str:
    return re.sub(r"^https?://(?:www\.)?", "", url or "").split("#")[0].rstrip("/")


_FIELD_AUTHOR = re.compile(r"^author\s*:\s*(.*)$", re.IGNORECASE)
_FIELD_ALT = re.compile(r"^other\s+title\s*:\s*(.*)$", re.IGNORECASE)
#: "V2C16", also "Maou-samaV2C2"; a title that is only the code; "VOLUME 2"; "Chapter 15 - X"
_VC = re.compile(r"V(\d+)\s*C(\d+)(?!\d)", re.IGNORECASE)
_BARE_CODE = re.compile(r"^\s*V\d+\s*C\d+\s*$", re.IGNORECASE)
_ARC_VOL = re.compile(r"\bVOLUME\s*(\d+)\b", re.IGNORECASE)
_LINK_CH = re.compile(r"^Chapter\s+(\d+)\b", re.IGNORECASE)


def _code(title: str) -> tuple[int, int] | None:
    m = _VC.search(title or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def _volume_no(vc: tuple[int, int] | None, arc: str | None) -> int | None:
    """The volume of a chapter: its title code, else the page's "VOLUME <n>" heading."""
    if vc is not None:
        return vc[0]
    m = _ARC_VOL.search(arc or "")
    return int(m.group(1)) if m else None


class SabishiiDesuCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.sabishiidesu.com/"]
    language = "en"
    excluded_label_re = _NON_NOVEL
    menu_page_re = re.compile(r"(?:https?://(?:www\.)?sabishiidesu\.com)?/p/([^/?#]+\.html)")

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        self._page: BeautifulSoup | bool | None = (
            None  # novel page soup of this novel, fetched on demand
        )
        super().parse_toc(soup, novel)
        label = self.novel_label()
        arcs = self._arc_map()
        rows: list[tuple[Any, ...]] = []  # (chapter, (volume, chapter) or None, arc title or None)
        last_arc: str | None = None
        for chapter in novel.chapters:
            # "Saikyou no Butouka 2-25" -> "2-25"; "Maou-samaV2C2" -> "V2C2".
            cut = re.sub(
                rf"^\s*{re.escape(label)}(?:\s+|(?=V\d+\s*C\d+))(?=\S)",
                "",
                chapter.title or "",
                flags=re.IGNORECASE,
            )
            chapter.title = _clean(cut) or chapter.title
            arc, text = arcs.get(_url_key(chapter.url), (None, None))
            arc = arc or last_arc
            last_arc = arc
            vc = _code(chapter.title)
            if text and _BARE_CODE.match(chapter.title or ""):
                # The feed title is only a code: the novel page's link text is the real title.
                chapter.title = text
                m, c = _ARC_VOL.search(arc or ""), _LINK_CH.match(text)
                if m and c:
                    vc = (int(m.group(1)), int(c.group(1)))
            rows.append((chapter, vc, arc))

        # One entry per (volume, chapter); the one with a real title is kept.
        kept: list[tuple[Any, ...]] = []
        at: dict[tuple[Any, ...], int] = {}
        dropped = 0
        for row in rows:
            vc = row[1]
            if vc is None:
                kept.append(row)
            elif vc not in at:
                at[vc] = len(kept)
                kept.append(row)
            else:
                i = at[vc]
                if _BARE_CODE.match(kept[i][0].title or "") and not _BARE_CODE.match(
                    row[0].title or ""
                ):
                    kept[i] = row
                dropped += 1
        if dropped:
            logger.warning(
                "Dropped %d duplicate chapter(s) of %s (same volume and chapter)",
                dropped,
                label,
            )

        # Reading order is the novel page's link order; a chapter the page does not link
        # goes after the linked ones of its volume, by its code.
        pos = {k: i for i, k in enumerate(arcs)}
        numbers = [_volume_no(vc, arc) for _, vc, arc in kept]
        if any(n is not None for n in numbers):
            # Volume = the title code or the page's VOLUME heading; no number takes the previous one's.
            cur = 1
            ordered: list[Any] = []
            for i, ((chapter, vc, arc), n) in enumerate(zip(kept, numbers)):
                cur = n if n is not None else cur
                key = _url_key(chapter.url)
                rank = (0, pos[key], 0) if key in pos else (1, 0, vc[1] if vc else 0)
                ordered.append(((cur,) + rank + (i,), chapter, arc, cur))
            ordered.sort(key=lambda t: t[0])
            volume_nos = sorted({t[3] for t in ordered})
            ids = {n: i for i, n in enumerate(volume_nos, 1)}
            names: dict[int, str] = {}
            for _, _, arc, n in ordered:
                if n not in names and _ARC_VOL.search(arc or ""):
                    names[n] = arc
            novel.volumes = [
                Volume(id=ids[n], title=names.get(n) or f"Volume {n}") for n in volume_nos
            ]
            novel.chapters = [t[1] for t in ordered]
            for i, (_, chapter, _, n) in enumerate(ordered, 1):
                chapter.id = i
                chapter.volume = ids[n]
            return

        for i, (chapter, _, _) in enumerate(kept, 1):
            chapter.id = i
        novel.chapters = [r[0] for r in kept]

        if arcs:
            # No volume codes: one volume per arc run, in page order.
            volumes: list[Volume] = []
            last: str | None = None
            for chapter, _, arc in kept:
                title = arc or ""
                if not volumes or title != last:
                    volumes.append(Volume(id=len(volumes) + 1, title=title))
                    last = title
                chapter.volume = volumes[-1].id
            novel.volumes = volumes

    def _novel_page(self, label: str) -> Any:
        if self._page is None:
            slug = self.label_page_slug(label)
            if slug:
                self._page = self.raw_soup(f"{self.home_url}p/{slug}")
            else:
                self._page = False
        return self._page or None

    def _arc_map(self) -> dict[str, tuple[str, str]]:
        """Chapter URL key -> (arc title, link text), in the novel page's order."""
        page = self._page if isinstance(self._page, BeautifulSoup) else None
        if page is None:
            return {}
        body = page.select_one("div.post-body")
        if body is None:
            return {}
        # An arc heading is a "◆" leaf (a <details> summary, a <b> or a <p>);
        # every link after it, in document order, belongs to that arc.
        found: dict[str, tuple[str, str]] = {}
        current: str | None = None
        for el in body.find_all(True):
            if el.name == "a" and el.get("href"):
                if current:
                    found.setdefault(
                        _url_key(str(el["href"])),
                        (current, _clean(el.get_text(" ", strip=True))),
                    )
                continue
            text = _clean(el.get_text(" ", strip=True))
            if (
                text.startswith("◆")
                and len(text) < 120
                and el.find(["a", "p", "b", "div", "details", "ul"]) is None
            ):
                current = _clean(_SYMBOLS.sub("", text)) or None
        return found

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        page = self._novel_page(label)
        if page is None:
            logger.warning("No novel page for label %s; metadata unavailable", label)
            return
        body = page.select_one("div.post-body")
        if body is None:
            return
        paras = [_clean(p.get_text(" ", strip=True)) for p in body.find_all("p")]
        paras = [p for p in paras if p]

        author_at = next((i for i, p in enumerate(paras) if _FIELD_AUTHOR.match(p)), None)
        other_at = next((i for i, p in enumerate(paras) if _FIELD_ALT.match(p)), None)
        if author_at is not None:
            novel.author = _clean(
                cast("re.Match[str]", _FIELD_AUTHOR.match(paras[author_at])).group(1)
            )
        if other_at is not None:
            alt = _clean(cast("re.Match[str]", _FIELD_ALT.match(paras[other_at])).group(1))
            if alt:
                novel.alternative_titles = [alt]

        # Synopsis: the lines before the Author line, minus the English title
        # line at the top (a short line with no sentence end).
        if author_at is not None and author_at > 0:
            head = paras[:author_at]
            if len(head[0]) < 100 and not re.search(r"[.!?…\"”’)]$", head[0]):
                head = head[1:]
            kept = [p for p in head if not set(p) <= set("*-=~ ")]
            novel.synopsis = "\n".join(kept)

        img = body.find("img")
        if img is not None:
            novel.cover_url = self.image_url(img)
