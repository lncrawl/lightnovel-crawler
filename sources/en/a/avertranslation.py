"""avertranslation.blogspot.com (AVER Translation) — English translations, Blogger.

One label = one novel. Catalog, novel titles (static-pages feed) and chapter
order come from ``lncrawl.templates.blogger.BloggerLabelTemplate``. Posts
without a novel label (announcements, old volume releases) are not read.

A label is listed only if it has on-site story text: a long post, or a post
whose text lives on a same-site ``/p/`` page. Labels whose only text is off-site
(link shorteners, other domains) are not listed.

Bodies: translator's notes are kept. Short posts that hold only a pointer are
replaced by the body of the same-site page they link to. Footer lines that
are whole short paragraphs (link-shortener notices, subscription asks,
reader-view notes) are removed. The novel page supplies the synopsis.
"""

from __future__ import annotations

import re
from typing import Any, cast
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import _CHAPTER_PAGE_RE, BloggerLabelTemplate

# Footer lines: a whole short paragraph that matches one of these. Matching
# is anchored to the paragraph, so prose that merely contains a word is kept.
_FOOTER_RE = re.compile(
    r"adf\.?ly"
    r"|click on images for the links.{0,80}"
    r"|read (?:only )?(?:at|on) [\w-]+(?:\.[\w-]+)+[.!]?"
    r"|(?:please )?(?:subscribe|donate)\b.{0,80}"
    r"|join (?:our|the) discord.{0,60}"
    r"|(?:patreon|ko-?fi)\b.{0,60}"
    r"|safe for (?:both )?reader view.{0,60}",
    re.IGNORECASE,
)
_FOOTER_MAX_LEN = 200
# A post shorter than this that links to a same-site page keeps only a pointer.
_SHORT_POST_WORDS = 200
# A post with at least this many words is story text on its own.
_STORY_MIN_WORDS = 100
_CHAPTER_NUM_RE = re.compile(r"\bchapter\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
# Release posts ("Release: Title Chapter 3") carry a label-like prefix.
_RELEASE_PREFIX_RE = re.compile(r"^\s*(?:release|announcement)\s*[:：]\s*", re.IGNORECASE)
# Novel page fields, as plain "Label: value" lines.
_SYNOPSIS_HEAD_RE = re.compile(r"^(?:story\s+)?synopsis\s*[:：]?$", re.IGNORECASE)
_SYNOPSIS_STOP_RE = re.compile(
    r"^(?:raw|romanji|jp title|title|author|part\s+\d|chapter\s+\d|prologue|volume)\b",
    re.IGNORECASE,
)
_AUTHOR_RE = re.compile(r"^(?:original\s+)?(?:author|writer)\s*[:：]\s*(.+)$", re.IGNORECASE)


class AverTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://avertranslation.blogspot.com/"]
    language = "en"
    chapter_page_re = _CHAPTER_PAGE_RE

    def label_title(self, label: str) -> str:
        title = _RELEASE_PREFIX_RE.sub("", super().label_title(label)).strip()
        return title or label

    def novel_page_slug(self, label: str, entries: Any = None) -> str | None:
        """The template reads only the label's five newest posts, and those
        often do not link the novel page. Use the full label feed instead."""
        if entries is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&max-results=150"
            )
            entries = (data.get("feed") or {}).get("entry") or []
        return super().novel_page_slug(label, entries)

    def list_labels(self) -> list[str]:
        return [label for label in super().list_labels() if self._has_onsite_story(label)]

    def _has_onsite_story(self, label: str) -> bool:
        for entry in self.label_posts(label):
            soup = self.raw_make_soup(entry.get("content", {}).get("$t", ""))
            if self._site_page_href(soup) or _word_count(soup) >= _STORY_MIN_WORDS:
                return True
        return False

    def _site_page_href(self, node: Any) -> str | None:
        """The first link to a same-site ``/p/`` page inside ``node``."""
        prefix = self.home_url + "p/"
        for a in node.find_all("a"):
            href = a.get("href") or ""
            if href.startswith(prefix) or href.startswith("/p/"):  # noqa: PIE810 -- see code
                return href if href.startswith("http") else self.home_url.rstrip("/") + href
        return None

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        for chapter in novel.chapters:
            chapter.title = _RELEASE_PREFIX_RE.sub("", chapter.title).strip() or chapter.title
        # Posts can go up out of order (chapter 5 before 4). When every title
        # carries a chapter number, the number is the reading order.
        nums = [_CHAPTER_NUM_RE.search(c.title) for c in novel.chapters]
        if novel.chapters and all(nums):
            order = sorted(
                range(len(novel.chapters)),
                key=lambda i: float(cast("re.Match[str]", nums[i]).group(1)),
            )
            novel.chapters = [novel.chapters[i] for i in order]
            for n, chapter in enumerate(novel.chapters, 1):
                chapter.id = n

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Synopsis and author from the novel page's plain text fields. The
        novel pages carry no cover image, so no cover is set."""
        slug = self.novel_page_slug(label)
        if not slug:
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one(self.body_selector)
        if body is None:
            return
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n")]
        for i, line in enumerate(lines):
            if _SYNOPSIS_HEAD_RE.match(line):
                out: list[Any] = []
                for nxt in lines[i + 1 :]:
                    if not nxt or _SYNOPSIS_STOP_RE.match(nxt):
                        break
                    out.append(nxt)
                novel.synopsis = "\n".join(out)
                break
        for line in lines:
            m = _AUTHOR_RE.match(line)
            if m:
                novel.author = m.group(1).strip()
                break

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        _strip_footers(body)

        if _word_count(body) < _SHORT_POST_WORDS:
            href = self._site_page_href(body)
            if href:
                page_body = self.raw_soup(href).select_one(self.body_selector)
                if page_body is not None:
                    _strip_footers(page_body)
                    body = page_body

        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return


def _word_count(node: Any) -> int:
    return len(node.get_text(" ", strip=True).split())


def _strip_footers(node: Any) -> None:
    for el in node.find_all(["p", "div", "span", "li", "h2", "h3", "a", "b", "i"]):
        text = el.get_text(" ", strip=True)
        if text and len(text) <= _FOOTER_MAX_LEN and _FOOTER_RE.fullmatch(text):
            el.decompose()
