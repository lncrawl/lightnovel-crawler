"""mandarinmikan.wordpress.com: WordPress.com blog of an English fan translation team.

Route: WordPress.com public API (wordpress_com). Each novel is a category; its posts are the chapters.
A post in a short-story bucket category (a category named like "1-Pg Stories") is a one-shot: each
such post is a work of its own, with the post as its only chapter.

Not read: posts without the site's chapter footer (announcements, notices, teaser pages that are
not story text), posts that only link to a chapter hosted on another site, image pages (manga and
manhua scans), video-only posts and posts the site marks as a fake chapter. A work whose only post
is one teaser preview is not listed. Locked content is not used on this site.

Metadata comes from the work's "Project Page" link. Translator, editor and author credit lines are
recorded (the team's own name is not) and removed from the chapter text. Translator notes are kept.
"""

from __future__ import annotations

from collections import OrderedDict
from html import unescape
import re
from typing import Any, cast
from urllib.parse import urlparse

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import tag_text

# Non-novel buckets, matched on category slugs. A teaser bucket post is a chapter only with its work.
_TEASER = re.compile(r"^teasers?$", re.IGNORECASE)
_NON_NOVEL = re.compile(
    r"^(?:teasers?|announcements?|miscellaneous|no-category|uncategorized)$",
    re.IGNORECASE,
)
# Short-story bucket, matched on category names: each post in it is one work.
_ONE_SHOT = re.compile(r"1-?pg|one-?shot|short[- ]?stor", re.IGNORECASE)
_FAKE = re.compile(r"this was a fake chapter|not part of the original story", re.IGNORECASE)
_TEXT_MIN = 300  # prose characters (paragraphs of 60+ characters) a text post has at least
_IMAGE_MIN = 3  # posts with this many images or more may be image pages
_IMAGE_TEXT = 80  # prose characters per image below which a post is an image page (manga, manhua)
_VIDEO_TEXT = 1000  # a post with an embedded video and less prose than this is video-only
_PROSE_PARA = 60
_ROLES = r"TLC?|PR|Translators?|Editors?|Proofreaders?|Cleaners?|Authors?"
_CREDIT = re.compile(rf"^\s*(?:{_ROLES})\s*:.{{0,250}}$", re.IGNORECASE)
_CREDIT_PAIR = re.compile(rf"\b({_ROLES})\s*:\s*(.*?)(?=\s+(?:{_ROLES})\s*:|$)", re.IGNORECASE)
# The footer labels, as the whole text of one element: prose that merely contains the words is not nav.
_NAV = re.compile(
    r"^[\W_]*(?:(?:Previous Chapter|Next Chapter|Project Page)[\W_]*)+$", re.IGNORECASE
)
_DECOR = re.compile(r"^[\s❀⥳⥴«»|]*$")
_TEAM = {
    "mandarin",
    "mikan",
    "mandarin mikan",
}  # the team's own name: a credit naming it is skipped
_PROJECT = re.compile(r"Project Page", re.IGNORECASE)
_LABEL = re.compile(
    r"^\s*(Alt(?:ernative)?\.?\s*(?:Names?|Titles?)|Author|Synopsis|Status)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_NSFW = re.compile(r"\bNSFW\b")
_DROPPED = re.compile(r"\bdrop(?:ping|ped)\b", re.IGNORECASE)
_STATUS = (
    (re.compile(r"drop|cancel", re.IGNORECASE), NovelStatus.cancelled),
    (re.compile(r"complete|finish", re.IGNORECASE), NovelStatus.completed),
    (re.compile(r"hiatus|on hold", re.IGNORECASE), NovelStatus.hiatus),
    (re.compile(r"ongoing|progress", re.IGNORECASE), NovelStatus.ongoing),
)


def _terms(post: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in (post.get("categories") or {}).values() if c.get("name")]


class MandarinMikanCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://mandarinmikan.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._post_cache: list[dict[str, Any]] | None = None
        self._story_cache: dict[int, bool] = {}

    def _posts(self) -> list[dict[str, Any]]:
        # A novel's category page reads only its own posts; the catalog and one-shots need all.
        if self._novel_term() is not None:
            return super()._posts()
        if self._post_cache is None:
            self._post_cache = super()._posts()
        return self._post_cache

    def _is_story(self, post: dict[str, Any]) -> bool:
        """Text post with real prose and the chapter footer: not an image page, a video, a notice,
        a post that only links to another site, or a fake chapter."""
        pid = post.get("ID")
        if pid in self._story_cache:
            return self._story_cache[pid]
        soup = self.make_soup(post.get("content") or "")
        prose = sum(
            len(t) for t in (tag_text(p) for p in soup.find_all("p")) if len(t) >= _PROSE_PARA
        )
        imgs = len(soup.find_all("img"))
        video = len(soup.find_all(["iframe", "video"]))
        ok = prose >= _TEXT_MIN and any(_NAV.match(tag_text(el)) for el in soup.find_all(True))
        if ok and imgs >= _IMAGE_MIN and prose < _IMAGE_TEXT * imgs:
            ok = False
        if ok and video and prose < _VIDEO_TEXT:
            ok = False
        if ok and _FAKE.search(tag_text(soup)):
            ok = False
        self._story_cache[cast(int, pid)] = ok
        return ok

    def _work(self, post: dict[str, Any]) -> tuple[str, str] | None:
        """(name, novel URL) of the work a post belongs to, or None if it is not a chapter."""
        terms = _terms(post)
        if not self._is_story(post):
            return None
        if any(_ONE_SHOT.search(unescape(c["name"])) for c in terms):
            return unescape(post.get("title") or "").strip(), post["URL"]
        for c in terms:
            if _NON_NOVEL.match(c.get("slug", "")):
                continue
            return unescape(c["name"]).strip(), f"{self.home_url}category/{c['slug']}/"
        return None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        work = self._work(post)
        return work[0] if work else None

    def _catalog(self) -> list[SearchResult]:
        if getattr(self, "_catalog_cache", None) is None:
            # url -> [name, chapter posts, whether any of them is in the teaser bucket]
            groups: OrderedDict[str, list[Any]] = OrderedDict()
            for p in self._posts():
                work = self._work(p)
                if work:
                    name, url = work
                    g = groups.setdefault(url, [name, 0, False])
                    g[1] += 1
                    g[2] = g[2] or any(_TEASER.match(c.get("slug", "")) for c in _terms(p))
            # A work whose only post is a single teaser preview is not listed.
            self._catalog_cache = [
                SearchResult(title=name, url=url, info=f"{n} chapter(s)")
                for url, (name, n, teaser) in groups.items()
                if n >= 2 or not teaser
            ]
        return self._catalog_cache

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        for el in list(soup.find_all(True)):
            t = tag_text(el)
            if _NAV.match(t) or (el.name == "p" and (_CREDIT.match(t) or _DECOR.match(t))):
                el.decompose()
        return str(soup)

    def _read_novel(self, novel: Novel) -> None:
        slug = urlparse(self.novel_url).path.rstrip("/").split("/")[-1]
        url = self.novel_url.rstrip("/")
        self.status = NovelStatus.unknown
        posts = self._posts()
        mine = [(w[0], p) for p in posts if (w := self._work(p)) and w[1].rstrip("/") == url]
        if not mine:
            raise LNException(f"No posts for {self.novel_url}")
        self.novel_title = mine[0][0]
        self._bodies: dict[str, str] = {}
        seen = set()
        for _, p in mine:
            if p["URL"] in seen or self._is_locked(p):
                continue
            seen.add(p["URL"])
            self._bodies[p["URL"]] = (p.get("content") or "").strip()
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=p["URL"],
                    title=unescape(p.get("title") or "").strip(),
                    volume=1,
                )
            )
        if not self.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")
        self.volumes = [Volume(id=1)]
        translators: list[str] = []
        editors: list[str] = []
        authors: list[str] = []
        project: str | None = None
        for p in posts:
            soup = self.make_soup(p.get("content") or "")
            work = self._work(p)
            if work is None:
                # A notice in the work's own bucket can say the project is dropped.
                if any(c.get("slug") == slug for c in _terms(p)) and _DROPPED.search(
                    tag_text(soup)
                ):
                    self.status = NovelStatus.cancelled
                continue
            if work[0] != self.novel_title:
                continue
            for a in soup.find_all("a", href=True):
                # A fragment link (teasers#...) points into a shared page, not the work's own page.
                if project is None and _PROJECT.search(tag_text(a)) and "#" not in a["href"]:
                    project = str(a["href"] or "")
            for el in soup.find_all("p"):
                t = tag_text(el)
                if not _CREDIT.match(t):
                    continue
                for label, value in _CREDIT_PAIR.findall(t):
                    value = value.strip(" .")
                    if label.upper().startswith("AUTHOR"):
                        target = authors
                    elif label.upper() == "TL":
                        target = translators
                    else:
                        target = editors
                    for name in re.split(r"\s*(?:&|/|,|\band\b)\s*", value):
                        name = re.sub(
                            r"\s*\((?:part|partial)\)", "", name, flags=re.IGNORECASE
                        ).strip(" .")
                        if not name or len(name.split()) > 3 or re.search(r"\d", name):
                            continue
                        if name.lower() in _TEAM or name.lower() in (n.lower() for n in target):
                            continue
                        target.append(name)
        self.translators = translators
        self.editors = editors
        if authors:
            self.novel_author = ", ".join(authors)
        if project:
            self._read_project(project)

    def _read_project(self, url: str) -> None:
        """Labelled lines and synopsis of a work's project page, and its cover and NSFW label."""
        soup = self.get_soup(url)
        head = " ".join(tag_text(el) for el in soup.find_all(["title", "h1"]))
        # Collection pages (one-page stories, teasers) name other works: only a page naming this work is its own.
        key = self.novel_title.split(":")[0].strip().lower()
        if not key or key not in head.lower():
            return
        if _NSFW.search(head):
            self._n.is_adult = True
        body = soup.select_one("div.entry-content") or soup.body
        if not body:
            return
        img = body.find("img")
        if img:
            self.novel_cover = self.image_url(img) or self.novel_cover
        for p in body.find_all("p"):
            m = _LABEL.match(tag_text(p))
            if not m:
                continue
            label, value = m.group(1).lower(), m.group(2).strip()
            if label.startswith("alt"):
                self.alternative_titles = [
                    v.strip() for v in re.split(r"\s*;\s*", value) if v.strip()
                ]
            elif label.startswith("author") and value:
                self.novel_author = value
            elif label == "status":
                self.status = next(
                    (s for rx, s in _STATUS if rx.search(value)), NovelStatus.unknown
                )
            elif label.startswith("synopsis"):
                lines = [value] if value else []
                for sib in cast(Tag, p.tag).find_next_siblings():
                    t = tag_text(sib)
                    if sib.name != "p" or not t or sib.find("a") or _LABEL.match(t):
                        break
                    lines.append(t)
                self.novel_synopsis = "\n".join(lines)
