"""toasteful.com — Blogger translation blog, English, human translations.

- Catalog: the blog's label list minus the genre/tag/status vocabulary. The
  vocabulary is read from the "Web Novel" info posts (one per novel, labelled
  with its genres and tags), so genre labels such as "Isekai" are not novels.
- Novel index: the info post whose title matches the novel label (cover,
  author, genres/tags, synopsis, alternative titles, status from labels).
- Chapters: the novel's label feed. Titles read "Volume N Chapter M Name";
  the volume is taken from the title and the title is kept as "Chapter M Name".
- Body: ``div.post-body``; the chapter nav, report link and begging block
  ("Please bookmark this series ...") are removed.
"""

from __future__ import annotations

import difflib
import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_INFO_LABEL = "Web Novel"
_STATUS_LABELS = {"ongoing": NovelStatus.ongoing.value, "completed": NovelStatus.completed.value}
_VOLUME_RE = re.compile(r"^\s*Volume\s+(\d+)\s+(?=Chapter\b)", re.IGNORECASE)
_ADULT_TAGS = {"r18", "r-18", "adult", "mature", "smut", "erotica"}
_LABEL_FIELDS = {
    "Alternative Title(s):",
    "Japanese Raw Title:",
    "Romaji Title:",
    "Author:",
    "Genre:",
    "Tags:",
    "Raw Source:",
    "Synopsis:",
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


class ToastefulCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.toasteful.com/"]
    language = "en"
    has_mtl = False
    body_selector = "div.post-body"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(
            {
                ".ChapterNav",
                "div.char-section",
                "div[style*='text-align-last']",
            }
        )
        self._info_cache: list[dict[str, Any]] | None = None
        self._vocab_cache: set[Any] | None = None
        self._labels_cache: list[str] | None = None

    # -- info posts ---------------------------------------------------- #

    def _info_posts(self) -> list[dict[str, Any]]:
        if self._info_cache is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{_INFO_LABEL.replace(' ', '%20')}"
                "?alt=json&max-results=150"
            )
            entries = data.get("feed", {}).get("entry", []) or []
            self._info_cache = [
                {
                    "title": e.get("title", {}).get("$t", "").strip(),
                    "html": e.get("content", {}).get("$t", ""),
                    "labels": {c.get("term", "").lower() for c in e.get("category", [])},
                    "url": next(
                        (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                        "",
                    ),
                }
                for e in entries
            ]
        return self._info_cache

    def _vocabulary(self) -> set[Any]:
        if self._vocab_cache is None:
            vocab = {_INFO_LABEL.lower(), "ongoing", "completed", "dropped", "featured"}
            vocab |= self.excluded_labels
            for info in self._info_posts():
                vocab |= info["labels"]
            self._vocab_cache = vocab
            return vocab
        return self._vocab_cache

    def _info_for(self, label: str) -> dict[str, Any] | None:
        target = _norm(label)
        if not target:
            return None
        best = None
        fuzzy, fuzzy_score = None, 0.0
        for info in self._info_posts():
            t = _norm(info["title"])
            if not t:
                continue
            if t == target:
                return info
            # Blogger truncates long labels: accept a prefix match of 15+ chars.
            shorter = min(t, target, key=len)
            if (
                len(shorter) >= 15
                and (t.startswith(target) or target.startswith(t))
                and (best is None or len(info["title"]) > len(best["title"]))
            ):
                best = info
            # Label and info title can differ by a word ("But What" / "So What").
            score = difflib.SequenceMatcher(None, t, target).ratio()
            if score > fuzzy_score:
                fuzzy, fuzzy_score = info, score
        if best is None and fuzzy_score >= 0.9:
            return fuzzy
        return best

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        if self._labels_cache is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary?alt=json&max-results=0"
            )
            terms = [c.get("term", "") for c in data.get("feed", {}).get("category", [])]
            vocab = self._vocabulary()
            self._labels_cache = [t for t in terms if t and t.lower() not in vocab]
        return self._labels_cache

    def label_title(self, label: str) -> str:
        info = self._info_for(label)
        return info["title"] if info else label

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        html = chapter.body or ""
        # Each body ends with the novel's label as a plain line; drop it.
        target = _norm(self.novel_label())
        soup = BeautifulSoup(html, "lxml")
        for node in list(soup.find_all("p"))[-3:]:
            if target and _norm(node.get_text(" ", strip=True)) == target:
                node.decompose()
        chapter.body = str(soup.body.decode_contents() if soup.body else soup)

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # Chapter titles carry "Volume N"; split it into real volumes.
        volumes: dict[int, None] = {}
        current = 1
        for chapter in novel.chapters:
            m = _VOLUME_RE.match(chapter.title)
            if m:
                current = int(m.group(1))
                chapter.title = chapter.title[m.end() :].strip()
            chapter.volume = current
            volumes[current] = None
        if len(volumes) > 1:
            novel.volumes = [Volume(id=v, title=f"Volume {v}") for v in volumes]
        else:
            novel.volumes = [Volume(id=current)]
            for chapter in novel.chapters:
                chapter.volume = current

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        info = self._info_for(label)
        if not info:
            return
        soup = BeautifulSoup(info["html"], "lxml")
        img = soup.select_one("img[src]")
        if img and "googleusercontent.com" in img["src"]:
            novel.cover_url = re.sub(r"/s\d+/", "/s0/", str(img["src"]), count=1)

        lines = [x.strip() for x in soup.get_text("\n", strip=True).split("\n") if x.strip()]
        fields: dict[str, list[str]] = {}
        current = None
        for line in lines:
            if line in _LABEL_FIELDS:
                current = line
                fields[current] = []
            elif current:
                fields[current].append(line)

        author = [a for a in fields.get("Author:", []) if a != ","]
        if author:
            novel.author = ", ".join(author)

        novel.tags = [
            t
            for t in dict.fromkeys(fields.get("Genre:", []) + fields.get("Tags:", []))
            if t and t != ","
        ]

        alts: list[Any] = []
        for line in fields.get("Alternative Title(s):", [])[:1]:
            alts += [a.strip() for a in line.split(";") if a.strip()]
        romaji = [r for r in fields.get("Romaji Title:", []) if r]
        novel.alternative_titles = list(dict.fromkeys(alts + romaji))

        synopsis = fields.get("Synopsis:", [])
        novel.synopsis = "".join(f"<p>{p}</p>" for p in synopsis)

        labels = info["labels"]
        for key, value in _STATUS_LABELS.items():
            if key in labels:
                novel.status = value
                break
        if any(t.lower().replace(" ", "") in _ADULT_TAGS for t in novel.tags):
            novel.is_adult = True
