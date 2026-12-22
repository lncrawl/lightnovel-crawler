"""megatranslations5.wordpress.com (MegaTranslations) — English light novel translations.

WordPress.com theme without the REST API (wp-json and ?rest_route return 404).
Each series page (``/redo-of-healer/``) has ``h3`` headings per volume and links to its
chapter sub-pages (``/redo-of-healer/redo-of-healer-volume-1-chapter-1-.../``). Volume
headings carry PDF/EPUB links; those are skipped. Chapter text is the sub-page ``.entry-content``.
The catalog is the WordPress.com categories with posts, each read from its series page in the home menu.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, urlsplit

from lncrawl.core import PageSoup
from lncrawl.core.crawler import Crawler
from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComCatalogMixin
from lncrawl.utils.source_tools import tag_text

logger = logging.getLogger(__name__)

_VOLUME_RE = re.compile(r"^\s*Volume\s+(\d+)", re.IGNORECASE)
# PDF/EPUB link text after a volume heading, e.g. "Volume 1 ( PDF – Epub )": not part of the title.
_FILE_LABEL_RE = re.compile(
    r"\s*\(\s*(?:(?:pdf|epub|mobi|azw3?)\s*[–—\-/,&]*\s*)+\)\s*$", re.IGNORECASE
)
_FILE_RE = re.compile(r"\.(pdf|epub|jpe?g|png|zip)(\?|$)", re.IGNORECASE)
_NAV_RE = re.compile(
    r"^\s*((index|content|contents|previous|prev|next|chapter|table of contents|toc|back to top|[«»←→|])\s*)+$",
    re.IGNORECASE,
)
_SUPPORT_RE = re.compile(
    r"^\s*(support the series|want to give me a thank you|ko-fi)", re.IGNORECASE
)
# Start of the reader-comment area: "5 responses to ..." (or "Leave a Reply" when there are none).
_COMMENTS_RE = re.compile(r"^(?:\d+ responses? to |One response to |Leave a Reply)")
# Full chapter nav line ("Previous Chapter | TOC | Next Chapter"); the reader comments follow it.
# Only a whole short line matches, so prose such as "Next chapter will be out Friday..." does not.
_NAV_PART = r"(?:table of contents|toc|afterword|previous(?: chapter)?|next(?: chapter)?)"
_NAV_END_RE = re.compile(
    rf"^(?:(?:previous|next) chapter(?:\s*\|\s*{_NAV_PART})*|(?:previous|next)(?:\s*\|\s*{_NAV_PART})+)\s*$",
    re.IGNORECASE,
)
_NAV_END_MAX_LEN = 80


# Minimum body text that must precede the nav line before it is treated as the end of the story.
# A copy of the nav above the story would otherwise empty the chapter.
_NAV_MIN_BEFORE = 200
# The non-nav text after the cut nav line may total at most this many characters. More than that is
# story text, so the nav line is kept as a mid-chapter copy.
_NAV_TRAILING_MAX = 200


def _is_nav_block(tag: PageSoup) -> bool:
    """True for a nav line, or for a wrapper div whose only content is nav lines."""
    text = tag_text(tag)
    if len(text) <= _NAV_END_MAX_LEN and _NAV_END_RE.match(text):
        return True
    if tag.name != "div":
        return False
    kids = list(tag.children)
    return bool(kids) and all(_is_nav_block(k) for k in kids)


def _drop_from_nav(root: Any) -> bool:
    """Remove the chapter nav line and every top-level block after it. Return True if cut.

    The cut is made only when at least ``_NAV_MIN_BEFORE`` characters of text precede the
    nav line and the non-nav blocks after it total under ``_NAV_TRAILING_MAX`` characters.
    Story text after the nav line (a long paragraph, or many short dialogue lines) means the
    nav line is a mid-chapter copy, so it is left for the short-line pass to remove.
    """
    blocks = list(root.find_all(recursive=False))
    before = 0
    for i, tag in enumerate(blocks):
        if _is_nav_block(tag):
            after = blocks[i + 1 :]
            trailing = sum(len(tag_text(b)) for b in after if not _is_nav_block(b))
            if before >= _NAV_MIN_BEFORE and trailing < _NAV_TRAILING_MAX:
                for later in [tag, *after]:
                    later.decompose()
                return True
            logger.info(
                "Nav line after %d chars of text, with %d chars of story text after it; scanning on",
                before,
                trailing,
            )
        before += len(tag_text(tag))
    return False


class MegaTranslationsCrawler(WordPressComCatalogMixin, Crawler):
    base_url = ["https://megatranslations5.wordpress.com/"]
    language = "en"
    non_novel_re = re.compile(r"^(no-category|uncategorized|ramblings|title-and-status)$")
    version = 2
    # v2 drops the reader comments that v1 stored after the story (no refetch).

    # -- search -------------------------------------------------------- #

    # Search comes from WordPressComCatalogMixin (lncrawl/templates/wordpress_com.py).

    # -- novel --------------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        soup = self.get_soup(self.novel_url)
        content = soup.select_one("div.entry-content")
        if not content:
            raise LNException(f"No novel content at {self.novel_url}")

        # The page <title> is "Series – MegaTranslations"; the site name follows the dash.
        raw = soup.title.get_text(" ", strip=True) if soup.title else ""
        self.novel_title = re.split(r"\s+[|–]\s+", raw)[0].strip()
        if not self.novel_title:
            raise LNException(f"No title on {self.novel_url}")

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])

        # Walk the page in order: "Author:" line, "Synopsis" section, volume headings and chapter links.
        series = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        section = ""
        synopsis: list[str] = []
        other_names: list[str] = []
        # Chapters above the first "Volume N" heading (e.g. a Prologue) belong to volume 1.
        volume_id = 1
        volume_titles: dict[int, str] = {}
        seen = set()
        for el in content.find_all(["h2", "h3", "h4", "p", "a"]):
            if el.name == "a":
                href = str(el.get("href") or "").split("?")[0].split("#")[0]
                text = el.get_text(" ", strip=True)
                # Chapters sit one level under the series page; volume 1 of some series is at the site root.
                slug = href.rstrip("/").rsplit("/", 1)[-1]
                if (
                    (
                        (
                            href.startswith(self.novel_url)
                            and href.rstrip("/").count("/")
                            == self.novel_url.rstrip("/").count("/") + 1
                        )
                        or (href.startswith(self.home_url) and slug.startswith(f"{series}-volume-"))
                    )
                    and ("-chapter-" in slug or "-volume-" in slug)
                    and href.rstrip("/") != self.novel_url.rstrip("/")
                    and "comment" not in href
                    and not _FILE_RE.search(href)
                    and text
                    and href not in seen
                ):
                    seen.add(href)
                    self.chapters.append(
                        Chapter(
                            id=len(self.chapters) + 1,
                            url=href,
                            title=text,
                            volume=volume_id,
                        )
                    )
                continue

            text = el.get_text(" ", strip=True)
            if el.name in ("h2", "h3", "h4"):
                section = text.lower()
                m = _VOLUME_RE.match(text)
                if m:
                    volume_id = int(m.group(1))
                    volume_titles[volume_id] = _FILE_LABEL_RE.sub("", text)
                continue
            if el.name == "p" and not el.find("a", href=re.compile(re.escape(self.novel_url))):
                if text.lower().startswith("author:") and not self.novel_author:
                    self.novel_author = text.split(":", 1)[1].strip()
                elif section.startswith("synopsis") and text and not _SUPPORT_RE.match(text):
                    synopsis.append(text)
                elif section.startswith("other names") and text:
                    other_names.append(text)

        self.novel_synopsis = "\n".join(synopsis)
        self.alternative_titles = [n for n in other_names if n.lower() not in ("other names",)]
        # Every volume id a chapter uses must exist; a volume without a heading gets an empty title.
        self.volumes = [
            Volume(id=v, title=volume_titles.get(v, ""))
            for v in sorted({c.volume for c in self.chapters if c.volume is not None})
        ]

        if not self.chapters:
            self._read_category_chapters(series)
        if not self.chapters:
            logger.warning("No chapters found for %s", self.novel_url)

    def _read_category_chapters(self, series: str) -> None:
        """Series whose chapters are not linked from the page: use the posts of the category with the same slug."""
        host = urlsplit(self.home_url).netloc
        handle = None
        for _ in range(50):
            url = f"https://public-api.wordpress.com/rest/v1.1/sites/{host}/posts/?number=100&order=ASC&fields=ID,title,URL,date&category={quote(series, safe='')}"
            if handle:
                url += f"&page_handle={handle}"
            data = self.get_json(url) or {}
            batch = data.get("posts") or []
            for post in batch:
                href = post.get("URL") or ""
                title = unescape(post.get("title") or "").strip()
                if href and title:
                    self.chapters.append(
                        Chapter(id=len(self.chapters) + 1, url=href, title=title, volume=1)
                    )
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch:
                break
        if self.chapters:
            self.volumes = [Volume(id=1)]

    # -- chapter ------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one("div.entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")

        # Comments go first: their text would otherwise count as story and block the nav cut.
        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, .wpcom-remote-login, .wp-block-buttons, .wp-block-comments, .comment-respond"
        ):
            bad.extract()
        # Cut at the bottom nav before the short-line pass: that pass now also matches the nav
        # line, which would remove it and leave anything after it uncut.
        _drop_from_nav(body)
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if (
                not text
                and not p.find("img")
                or (len(text) <= 60 and (_NAV_RE.match(text) or _NAV_END_RE.match(text)))
                or _SUPPORT_RE.match(text)
            ):
                p.extract()

        return self.cleaner.extract_contents(body)
