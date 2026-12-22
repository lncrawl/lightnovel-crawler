"""www.cardboardtranslation.com (Cardboard Translation) — English, Blogger.

One label per novel (genre labels excluded). Chapter bodies come
from the feed JSON content, so no per-post page fetch: the label feed is read
as ``posts/default`` (which carries ``content``) instead of ``posts/summary``.

Novel metadata comes from the novel's intro post, titled as the label or as
"(Part N) <label>": "Judul Alternative", "Synopsis", "Author", "Serialization"
and an optional "Genre:" line. That post is fetched once per novel. It is a
landing page, not a chapter, so it is dropped from the chapter list.
"""

from __future__ import annotations

import html
import re
from typing import Any

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

_GENRE_LABELS = {
    "10.0",
    "series",
    "english",
    "gender bender",
    "comedy",
    "romance",
    "school life",
    "drama",
    "action",
    "yuri",
    "adventure",
}
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}
_STOP = re.compile(r"^(Year|Author|Artist|Serialization|>>)", re.IGNORECASE)
_PART_RE = re.compile(r"^\s*\(part \d+\)\s*", re.IGNORECASE)
_VOL_RE = re.compile(r"^\[Vol\. (\d+)\]\s*")
# First block of a body, to spot a "[Vol. N] Chapter ..." line the <h1> would repeat.
_FIRST_BLOCK_RE = re.compile(
    r"\s*<(?P<tag>p|h[1-6]|div|strong|b|em|i|span|center)(?:\s[^>]*)?>(?P<inner>.*?)</(?P=tag)\s*>",
    re.DOTALL | re.IGNORECASE,
)


def _norm(text: str) -> str:
    # Alphanumerics only, so "Won't" and "Wont" compare equal.
    return re.sub(r"[^a-z0-9]", "", text.lower())


class CardboardTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.cardboardtranslation.com/"]
    language = "en"
    excluded_labels = BloggerLabelTemplate.excluded_labels | _GENRE_LABELS

    def initialize(self) -> None:
        super().initialize()
        self._bodies: dict[str, str] = {}
        self._titles: dict[str, str] = {}

    def _feed(self, path: str, **params: Any) -> Any:
        # The chapter list asks the summary feed; the full feed carries each
        # post's body and title, which this source reads from the feed itself.
        feed = super()._feed(path.replace("/posts/summary/", "/posts/default/", 1), **params)
        for e in feed.get("entry") or []:
            link = self.entry_link(e)
            if link:
                self._bodies[link] = str((e.get("content") or {}).get("$t") or "")
                self._titles[link] = str((e.get("title") or {}).get("$t") or "")
        return feed

    def _landing_link(self, label: str) -> str | None:
        """The label's intro post: its title is the label, or "(Part N)" + the label."""
        want = _norm(label)
        return next(
            (u for u, t in self._titles.items() if _norm(_PART_RE.sub("", t)) == want),
            None,
        )

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        landing = self._landing_link(self.novel_label())
        novel.chapters = [c for c in novel.chapters if c.url != landing]
        for i, c in enumerate(novel.chapters, 1):
            c.id = i
        # "[Vol. N] Chapter ..." titles -> Volume N; untagged chapters keep the previous volume.
        vols: dict[int, Volume] = {}
        volume = None  # no [Vol. N] tag seen yet
        for c in novel.chapters:
            m = _VOL_RE.match(c.title or "")
            if m:
                volume = int(m.group(1))
                rest = c.title[m.end() :]
                # A bare "[Vol. N]" title keeps its original text rather than going blank.
                if rest.strip():
                    c.title = rest
            # Untagged posts before the first tagged one go to volume 1;
            # later untagged posts keep the volume of the previous tagged post.
            if volume is None:
                c.volume = 1
            else:
                c.volume = volume
            vols.setdefault(c.volume, Volume(id=c.volume))
        novel.volumes = [vols[k] for k in sorted(vols)]

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        link = self._landing_link(label)
        if link is None:
            return
        soup = self.raw_soup(link)
        body = soup.select_one("div.post-body")
        if body is None:
            return
        lines = [s for s in (x.strip() for x in body.get_text("\n", strip=True).split("\n")) if s]

        img = body.find("img")
        if img:
            novel.cover_url = self.image_url(img)

        def value(key: str) -> str:
            for i, line in enumerate(lines):
                if line.lower() == key.lower() and i + 1 < len(lines):
                    return lines[i + 1]
            return ""

        novel.author = value("Author")
        alt = value("Judul Alternative")
        if alt:
            novel.alternative_titles = [alt]
        status = _STATUS.get((value("Serialization") or value("Status")).lower())
        if status:
            novel.status = status

        for i, line in enumerate(lines):
            if line.lower().startswith("synopsis"):
                # The text on the "Synopsis" line is a title or a shared header: not synopsis.
                syn: list[Any] = []
                for m in lines[i + 1 :]:
                    if _STOP.match(m):
                        break
                    syn.append(m)
                novel.synopsis = "\n".join(syn)
                break

        genres = value("Genre") or value("Genres")
        novel.tags = [t.strip() for t in genres.split(",") if t.strip()]

    def download_chapter(self, chapter: Chapter) -> None:
        body = self.raw_make_soup(self._bodies.get(chapter.url, "")).body
        if body is None:
            chapter.body = ""
            return
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        html_body = self.cleaner.extract_contents(body)
        # The first line is "[Vol. N] Chapter ...", a repeat of the title. Drop it here:
        # the downloader only drops a first line that equals the stripped title.
        m = _FIRST_BLOCK_RE.match(html_body)
        if m and not re.search(r"<img\b", m.group("inner"), re.IGNORECASE):
            text = html.unescape(re.sub(r"<[^>]+>", "", m.group("inner")))
            rest = html_body[m.end() :]
            if _VOL_RE.match(text.strip()) and rest.strip():
                chapter.body = rest
                return
        chapter.body = html_body
        return
