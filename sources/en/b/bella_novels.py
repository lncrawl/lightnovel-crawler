"""bella-novels.blogspot.com (Bella Novels): English translations, Blogger.

One novel per label. A label is listed when it has a novel page (a post links it,
or a static page is titled as the label), raw-provider pages are never novels, and
its newest chapter pages must carry prose: image-only manga and early-access labels
(whose bodies are a translator's note and a Discord teaser) are not listed. Chapters
whose body is an early-access teaser ("Read Chapter X on Discord") are skipped as locked.

Novel pages (``/p/<slug>.html``) give author, genres, status, associated names,
synopsis and the cover; their "Part N" headings group the chapters into volumes.
Navigation lines ("Last Chapter | TOC | Next Chapter") are removed from bodies.
"""

from __future__ import annotations

import re

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

_PAGES: dict[str, dict[str, tuple[str, str]]] = {}
_READABLE: dict[str, bool] = {}
_MIN_PROSE = 500  # characters of prose in one of a label's newest chapter pages
_NAV = re.compile(
    r"^\W*(Last Chapter\s*\|\s*TOC\s*\|\s*Next Chapter|Last Chapter\s*\|\s*TOC|TOC\s*\|\s*Next Chapter"
    r"|Previous Chapter|Next Chapter|Table of Contents|Last Chapter|TOC)\W*$",
    re.IGNORECASE,
)
_STATUS = {"ongoing": NovelStatus.ongoing.value, "completed": NovelStatus.completed.value}
_DATED = re.compile(r"\(\d{2}/\d{2}/\d{4}\)")
# Early-access / Discord / Patreon promo paragraphs in the translator's note.
_PROMO = re.compile(
    r"early access|discord|boost|advanced chapters|raw provider|newsletter|patreon|ko-?fi",
    re.IGNORECASE,
)
# Translator's-note sentences the site repeats in the same words in nearly every chapter.
_BOILERPLATE = (
    "Hello, I hope you've all been doing well.",
    "Here you go, and I wish you a good read.",
)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


class BellaNovelsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://bella-novels.blogspot.com/"]
    language = "en"
    skip_locked_in_feed = True
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked|Read Chapter \w+ on Discord",
        re.IGNORECASE,
    )

    def _pages_by_key(self) -> dict[str, tuple[str, str]]:
        """Novel page title key -> (page url, page title). Raw-provider pages are not novels."""
        cache = _PAGES.get(self.home_url)
        if cache is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
            )
            cache = {}
            for e in data.get("feed", {}).get("entry") or []:
                link = next(
                    (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                    "",
                )
                if "/p/" not in link or self.excluded_page_re.search(
                    link.rsplit("/p/", 1)[-1][:-5]
                ):
                    continue
                title = e.get("title", {}).get("$t", "").strip()
                cache[_key(title)] = (link, title)
            _PAGES[self.home_url] = cache
        return cache

    def _page_url(self, title: str) -> str | None:
        hit = self._pages_by_key().get(_key(title))
        return hit[0] if hit else None

    def list_labels(self) -> list[str]:
        """Labels with a novel page and a readable chapter."""
        return [
            t
            for t in super().list_labels()
            if (self.novel_page_slug(t) or self._page_url(t)) and self._readable(t)
        ]

    def _readable(self, label: str) -> bool:
        """True when one of the label's two newest chapter pages has prose (cached per label)."""
        key = f"{self.home_url}|{label}"
        if key not in _READABLE:
            urls = [
                next(
                    (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                    "",
                )
                for e in self.label_posts(label)[:2]
            ]
            _READABLE[key] = any(self._prose_chars(u) >= _MIN_PROSE for u in urls if u)
        return _READABLE[key]

    def _prose_chars(self, url: str) -> int:
        """Characters of prose in a chapter page: 0 when locked; translator's-note and promo paragraphs are not prose."""
        body = self.raw_soup(url).select_one(self.body_selector)
        if body is None or (
            self.locked_re and self.locked_re.search(body.get_text(" ", strip=True))
        ):
            return 0
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if _PROMO.search(text) or re.match(r"translator'?s note", text, re.IGNORECASE):
                p.decompose()
        return len(body.get_text(" ", strip=True))

    def label_title(self, label: str) -> str:
        """The title of the novel page with the label's title (punctuation ignored), else the template's cascade."""
        hit = self._pages_by_key().get(_key(label))
        return hit[1] if hit else super().label_title(label)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        for c in novel.chapters:  # "Chapter 85 - Blindness" -> "Chapter 85"
            c.title = re.sub(rf"\s*-\s*{re.escape(novel.title)}\s*$", "", c.title).strip()
        # The label feed is in publish order; a late re-upload ("Chapter 1" after 96-113)
        # would be read out of place. Numbered chapters are put in number order within the
        # slots they hold; unnumbered extras keep their publish position.
        slots = [
            (i, int(m.group(1)))
            for i, c in enumerate(novel.chapters)
            if (m := re.search(r"Chapter\s+(\d+)", c.title))
        ]
        ordered = [novel.chapters[i] for i, _ in sorted(slots, key=lambda s: s[1])]
        for (i, _), c in zip(slots, ordered):
            novel.chapters[i] = c
        for i, c in enumerate(novel.chapters, 1):
            c.id = i
        url = self._page_url(novel.title)
        if not url:
            return
        soup = self.raw_soup(url)
        body = soup.select_one("div.post-body") or soup.select_one("div.post")
        if body is None:
            return
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]

        def value(name: str) -> str:
            for i, x in enumerate(lines[:-1]):
                if x == name:
                    return lines[i + 1]
            return ""

        if "Description" in lines and "Associated Names:" in lines:
            start = lines.index("Description") + 1
            end = lines.index("Associated Names:")
            novel.synopsis = "\n".join(lines[start:end])
        novel.author = re.sub(r"\s*[⋐⋑]\s*$", "", value("Author:")).strip()
        genres = [g.strip() for g in value("Genre:").split(",") if g.strip()]
        novel.tags = genres
        if "Smut" in genres:
            novel.is_adult = True
        alt = value("Associated Names:")
        if alt and alt.upper() != "N/A":
            novel.alternative_titles = [alt]
        status = value("Translation Status:").lower()
        if status in _STATUS:
            novel.status = _STATUS[status]
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            novel.cover_url = str(og["content"] or "")

        # "Part N" headings group the chapters; "Chapter N:" + name lines give
        # the chapter names. A line naming the next chapter with a date is not a name.
        part_of, names, cur = {}, {}, 0
        for i, x in enumerate(lines):
            m = re.match(r"^Part\s+(\d+)$", x)
            if m:
                cur = int(m.group(1))
                continue
            m = re.match(r"^Chapter\s+(\d+):?$", x)
            if m and i + 1 < len(lines):
                num = int(m.group(1))
                name = lines[i + 1].rstrip(":")
                if not re.match(r"^Chapter\s+\d+", name) and not _DATED.search(name):
                    names[num] = name
                if cur:
                    part_of[num] = cur
        vols = set()
        for c in novel.chapters:
            m = re.search(r"Chapter\s+(\d+)", c.title)
            if not m:
                continue
            num = int(m.group(1))
            c.title = f"Chapter {num}: {names[num]}" if names.get(num) else f"Chapter {num}"
            if part_of.get(num):
                c.volume = part_of[num]
                vols.add(c.volume)
        if len(vols) >= 2:
            novel.volumes = [Volume(id=v, title=f"Part {v}") for v in sorted(vols)]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        # Promo paragraphs only; the translator's greeting in the same note is kept.
        for p in body.find_all("p"):
            if _PROMO.search(p.get_text(" ", strip=True)):
                p.decompose()
        for node in body.find_all(string=True):
            if _NAV.match(node.strip() or "x"):
                node.replace_with("")
        # Site-wide translator's-note boilerplate goes; the note's own sentences stay.
        for node in body.find_all(string=True):
            text = str(node)
            clean = text
            for sentence in _BOILERPLATE:
                clean = clean.replace(sentence, "")
            if clean != text:
                node.replace_with(clean)
        for p in body.find_all("p"):
            if p.get_text(" ", strip=True).rstrip(":").strip().lower() in (
                "",
                "translator's note",
            ):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
