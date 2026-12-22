"""chipoholictranslations.blogspot.com (Chipoholic Translations): English
translations of Chinese web novels, Blogger, one label per novel.

Catalog: every label (the blog has no non-novel labels). Titles come from the
novel page the label's posts link, else the homepage link that names the label,
else the posts' common title prefix. Short works (one-shots, two-shots) count as
novels; a trailing "[Oneshot]"-style tag is cut from the title. Chapter bodies
are full text.

The "Previous | TOC | Next" footer is a centred block of links; it is dropped
on download.

The novel page (/p/<slug>.html, found from the label's posts) gives the cover
(og:image, skipping novelupdates CDN images) and the blurb. The blog has no
author, status or tag fields.
"""

from __future__ import annotations

import re
from typing import Any, cast
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel
from lncrawl.templates.blogger import _MAX_PAGES, BloggerLabelTemplate, _alt_link
from lncrawl.utils.source_tools import drop_matching, sub_text

_FOOTER_RE = re.compile(r"\A(?:Previous|TOC|Next|┃|\s)+\Z")
_FOOTER_MAX_LEN = 80
_BLURB_STOP_RE = re.compile(
    r"^(TOC|Note\s*:?|Translator\s*:?|Translator's summary:?)$", re.IGNORECASE
)
_BLURB_MAX_LEN = 1500
_NU_HOST = "novelupdates"
# inline credit the blog pastes into chapter text: "This is stolen from https://...",
# "Work stolen from https://...", "This work has been stolen from https://..."
_WATERMARK_RE = re.compile(
    r"(?:Work|This(?: work)?(?: is| has been)?)\s+stolen\s+from\s+https?://\S+",
    re.IGNORECASE,
)
# homepage link texts that are archive or date labels, never a novel title
_HOME_LINK_SKIP_RE = re.compile(r"^(?:\d{4}|[A-Za-z]+ \d{4}|.*\d{1,2}:\d{2}.*)$")
# a trailing bracket tag on a title: "[Oneshot]", "[Two-shot]"
_SHOT_TAG_RE = re.compile(r"\s*\[[^\[\]]*shots?\s*\]\s*$", re.IGNORECASE)


def _plain(url: str) -> str:
    """A permalink without its fragment or query."""
    return url.split("#")[0].split("?")[0]


class ChipoholicTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://chipoholictranslations.blogspot.com/"]
    language = "en"
    #: the blog's nav bar links "homepage.html" from every post; it is not a novel page
    excluded_page_re = re.compile(
        r"^(?:home(?:page)?|index|about|contact|privacy|disclaimer|terms|faq|donat|support"
        r"|ko-?fi|patreon|raw-provider|raws?|glossary|novel-list|novels|projects|series|toc"
        r"|table-of-contents)(?:-|$)",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(r"^(Previous|TOC|Next|┃)(\s*┃?\s*(Previous|TOC|Next))*$")
        self._oldest: dict[str, dict[str, Any] | None] = {}
        self._members: dict[str, set[str]] = {}

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        chapter.body = self._clean_body(chapter.body or "")

    @staticmethod
    def _clean_body(body: str) -> str:
        body = sub_text(body, _WATERMARK_RE, "")
        return drop_matching(body, _FOOTER_RE, max_length=_FOOTER_MAX_LEN)

    def label_title(self, label: str) -> str:
        """The template's title, unless it only falls back to the label. Then the
        homepage link that names the label ("boring tale" -> "A Boring Tale"), else
        the homepage link to the label's oldest post, else one for a label on that
        post. A trailing "[Oneshot]"-style tag is cut."""
        title = super().label_title(label)
        if title.lower() == label.lower():
            found = self._title_from_homepage(label)
            if found:
                self._cache()["titles"][label] = found
                title = found
        return _SHOT_TAG_RE.sub("", title).strip()

    def _label_feed(self, label: str, start: int, size: int) -> dict[str, Any]:
        url = (
            f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
            f"?alt=json&max-results={size}&start-index={start}"
        )
        return self.scraper.get_json(url).get("feed", {}) or {}

    def _oldest_post(self, label: str) -> dict[str, Any] | None:
        """The label's oldest post: the feed entry at start-index = total (the feed is newest first)."""
        if label not in self._oldest:
            total = int(
                self._label_feed(label, 1, 1).get("openSearch$totalResults", {}).get("$t", 0) or 0
            )
            entries = (self._label_feed(label, total, 1).get("entry") or []) if total else []
            self._oldest[label] = entries[0] if entries else None
        return self._oldest[label]

    def _label_members(self, label: str) -> set[str]:
        """Permalinks of every post that carries the label (the label feed, all pages)."""
        if label not in self._members:
            links: set[str] = set()
            start = 1
            for _ in range(_MAX_PAGES):
                feed = self._label_feed(label, start, 150)
                batch = feed.get("entry") or []
                links.update(_plain(x) for x in (_alt_link(e) for e in batch) if x)
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
                start += len(batch)
                if not batch or start > total:
                    break
            self._members[label] = links
        return self._members[label]

    def _home_links(self) -> Any:
        if not hasattr(self, "_home_link_list"):
            soup = self.raw_soup(self.home_url)
            links: list[Any] = []
            for a in soup.select("a[href]"):
                href, text = a["href"], a.get_text(" ", strip=True)
                if not str(href).startswith(self.home_url) or "/search/" in href or not text:
                    continue
                if str(href).rstrip("/").endswith(
                    ("/homepage", "/index")
                ) or _HOME_LINK_SKIP_RE.match(text):
                    continue
                links.append((str(href).split("#")[0], text))
            self._home_link_list = links
        return self._home_link_list

    def _title_from_homepage(self, label: str) -> str:
        # only homepage links that point to one of the label's posts count
        members = self._label_members(label)
        links = [(h, t) for h, t in self._home_links() if _plain(h) in members]
        lab = label.strip().lower()
        # 1. a homepage link whose text names the label, exact match first
        for href, text in links:
            if text.lower() == lab:
                return cast(str, text)
        pat = re.compile(r"(?<!\w)" + re.escape(lab) + r"(?!\w)", re.IGNORECASE)
        for href, text in links:
            if pat.search(text):
                return cast(str, text)
        # 2. the homepage link to the label's oldest post, then to the posts' other labels
        post = self._oldest_post(label)
        if not post:
            return ""
        cats = [c.get("term", "") for c in post.get("category", [])]
        first = _alt_link(post) or ""
        for href, text in links:
            if first and _plain(href) == _plain(first):
                return cast(str, text)
        for other in cats:
            o = other.strip().lower()
            if o and o != lab:
                o_pat = re.compile(r"(?<!\w)" + re.escape(o) + r"(?!\w)", re.IGNORECASE)
                for href, text in links:
                    if o_pat.search(text):
                        return cast(str, text)
        return ""

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Cover and blurb from the novel page the label's posts link to."""
        slug = self.novel_page_slug(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        og = soup.select_one("meta[property='og:image']")
        cover = og.get("content", "") if og else ""
        if cover and _NU_HOST not in cover:
            novel.cover_url = str(cover or "")
        post = soup.select_one("div.post-body, div.post")
        lines = post.get_text("\n", strip=True).split("\n") if post else []
        blurb: list[Any] = []
        for line in lines:
            if _BLURB_STOP_RE.match(line.strip()):
                break
            blurb.append(line.strip())
        text = "\n".join(blurb).strip()
        novel.synopsis = text[:_BLURB_MAX_LEN]
