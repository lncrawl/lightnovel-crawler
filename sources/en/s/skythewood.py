"""skythewood.blogspot.com (Skythewood Translations): English translations
of Japanese light novels, Blogger.

One label = one novel (Gamers is the Gamers! novel; Beta is the support-type
novel), but the label list also holds umbrella labels (Translation, Light
Novel, Web Novel, and genre labels such as Lewd, which sits on other novels'
posts). The catalog keeps only labels whose posts link a static novel page,
one label per page (the oyensblog pattern), so umbrella labels fall out and a
genre alias never duplicates a novel. Chapter posts carry the novel page as
a "Main Page" footer link; the novel page gives the title, the author line,
the first cover image and the synopsis (the prose after the Author/
Illustrator/Publisher lines, before "Contents"). The pages feed is walked
with start-index: one ``max-results=500`` response truncates (36 of 41 pages).

Labels whose posts are all pointer-only (every sampled post under 200 words
in the feed and no numbered chapter title among them) are excluded from the
catalog: Log Horizon is the current instance -- its sole post is a 39-word
archive pointer, and the real text sits in whole-volume static pages
("Log Horizon Volume N"), which are not chapterised yet; whole-volume
static-page support is future work.

Volumes come from the post titles ("Please Leave Me Alone V3 Chapter 4",
"Volume 2 Chapter 1"); chapters without a volume marker keep the previous
chapter's volume. "Special Chapter"/"Afterword" posts are side chapters
(``kind="side"``), keeping their volume.

Feed content is jump-break truncated here, so a label's posts may carry no
Main Page link in the feed even though the post page does: when the feed
tier fails, the label's newest post page is fetched once (the result is
cached in the template slug cache) and its Main Page footer link is the
next evidence, ahead of the gated title-equality, slug and word matching.
Volume pages and the template's excluded pages never match by title, slug
or words. Chapter bodies open with Translator:/Editor: credit lines and
close with a "Previous Chapter | Main Page" nav line; both are removed
(oyensblog pattern), and the translator/editor of the newest chapter (the
first chapter is the fallback) go to ``translators``/``editors``.

Premium rows (a 💫/🔐/🔒 marker in the post title) are dropped at listing
time, and a body opening with a phrase-specific buy-access/coins/unlock
stub is refused as locked, so a stub body is never stored. The site takes
Patreon donations for early access to some novels, so the stub guard
matters here -- a bare Patreon/Ko-fi mention in a translator's note is not
a stub and must not lock a real short chapter.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
import time
from typing import Any
import unicodedata

from bs4 import Tag
from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import _CHAPTER_PAGE_RE, BloggerLabelTemplate

logger = logging.getLogger(__name__)

_MAX_FEED_PAGES = 10
_PAGES_CACHE_TTL = 12 * 3600  # seconds, mirrors the template cache TTL
_VOLUME_TITLE_RE = re.compile(
    r"\b(?:volume|vol\.?)\s*(\d+)|\bV(\d+)\s+(?=Chapter|Prologue|Epilogue|Afterword)",
    re.IGNORECASE,
)
_VOLUME_PAGE_TITLE_RE = re.compile(r"\bvolume\s*\d+\b", re.IGNORECASE)
#: a nav line made only of chapter-navigation link texts
_NAV_RE = re.compile(
    r"(?:(?:previous|next)\s+chapter|main page|table of contents|toc)"
    r"(?:\s*\|\s*(?:(?:previous|next)\s+chapter|main page|table of contents|toc))*\s*",
    re.IGNORECASE,
)
_CREDIT_ONE = (
    r"(?:Translator|Editor|Proofreader|Typesetter)\s*:\s*"
    r"[\w.'-]+(?:\s+[\w.'-]+){0,3}"
)
_CREDIT_RE = re.compile(rf"{_CREDIT_ONE}(?:\s+{_CREDIT_ONE})*\s*", re.IGNORECASE)
_CREDIT_ROLES = r"(?:Translator|Editor|Proofreader|Typesetter)"
_TRANSLATOR_CREDIT_RE = re.compile(
    rf"\bTranslator\s*:\s*([^\n]{{1,59}}?)(?=\s+{_CREDIT_ROLES}\s*:|$)",
    re.IGNORECASE | re.MULTILINE,
)
_EDITOR_CREDIT_RE = re.compile(
    rf"\bEditor\s*:\s*([^\n]{{1,59}}?)(?=\s+{_CREDIT_ROLES}\s*:|$)",
    re.IGNORECASE | re.MULTILINE,
)
#: stub text served instead of a premium chapter's body. Phrase-specific on
#: purpose: a translator's note mentioning Patreon/Ko-fi/early access is
#: content, while an unlock/buy instruction up front is the stub.
_STUB_RE = re.compile(
    r"login to buy access|buy access to this (?:chapter|content)"
    r"|unlock (?:this|the) chapter|insufficient coins?|not enough coins?"
    r"|get instant access"
    r"|\b(?:unlock|get|gain|receive)\b[^.!?\n]{0,50}?"
    r"\b(?:early access|patreon|ko-?fi)\b",
    re.IGNORECASE,
)
_STOP_RE = re.compile(r"^(?:contents|table of contents)\b", re.IGNORECASE)
#: chapter-list and volume headings that end a synopsis (and the meta block)
_LIST_HEADING_RE = re.compile(
    r"^\s*(?:volume|vol\.?)\s*\d+\s*(?:[-–—:].*)?$"
    r"|^(?-i:[IVX]{1,5})$"
    r"|^\s*(?:chapter|chap\.?|ch\.?)\s*\d+\b.*$"
    r"|^\s*(?:prologue|epilogue|afterwords?|intermission|interlude|side story"
    r"|special chapter)\b.*$"
    r"|^Advertisement\s*$",
    re.IGNORECASE,
)
#: novel-page header lines before the synopsis prose
_META_RE = re.compile(
    r"^(?:\*New\*\s*)?(?:Author|Illustrator|Illustrations?|Publisher|Published by"
    r"|Available on Amazon|Web ?Novel|Original (?:Author|Creator|Publisher)"
    r"|Licensed by|Website|Post on dropping|Translation will cease)\b",
    re.IGNORECASE,
)
_SOURCE_LINE_RE = re.compile(
    r"^(?:From|Synopsis from|Sypnosis from)\s+[^:]{1,40}:\s*(.*)$", re.IGNORECASE
)
_WEBSITE_SOURCE_RE = re.compile(r"^Website\s*:\s*(.+)$", re.IGNORECASE)
_BARE_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_SYNOPSIS_HEADING_RE = re.compile(r"^Synopsis\s*:?$", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.*)$", re.IGNORECASE)
#: a post title that states a chapter/volume number ("Chapter 4",
#: "Volume 2", "V1 (6 of 6)")
_NUMBERED_TITLE_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?)\s*\d+|\b(?:volume|vol\.?)\s*\d+"
    r"|\bv\s*\d+\b|\(\d+\s+of\s+\d+\)",
    re.IGNORECASE,
)
_SIDE_TITLE_RE = re.compile(r"\bSpecial Chapter\b|\bAfterword\b", re.IGNORECASE)
_PAGE_HREF_RE = re.compile(r"/p/([^\"'#?<>\s/]+\.html)")

_PAGES_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _fold_words(text: str) -> list[str]:
    """Lowercase ASCII words of a title, accents folded ("Café" -> "cafe")."""
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", folded)


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _feed_words(content: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", content or "").split())


def _text_lines(body: Tag) -> tuple[list[str], list[bool]]:
    """Body text lines with a flag per line: True when the line's text sits
    inside an anchor (a link list has lines of nothing but anchors)."""
    lines: list[str] = []
    anchored: list[bool] = []
    for s in body.find_all(string=True):
        node: Tag | None = s.parent
        is_anchor = False
        skip = False
        while node is not None:
            if node.name == "a":
                is_anchor = True
            elif node.name in ("script", "style"):
                skip = True
            node = node.parent
        if skip:
            continue
        for fragment in s.splitlines():
            text = fragment.strip()
            if text:
                lines.append(text)
                anchored.append(is_anchor)
    return lines, anchored


def _author_from_lines(lines: list[str]) -> str:
    for i, line in enumerate(lines):
        m = _AUTHOR_RE.match(line)
        if not m:
            continue
        value = m.group(1).strip()
        if not value and i + 1 < len(lines) and not _META_RE.match(lines[i + 1]):
            value = lines[i + 1].strip()
        author = re.sub(r"\s*\([^)]*\)\s*$", "", value)
        return author.rstrip(" (").strip()
    return ""


def _synopsis_from_lines(lines_in: list[str], anchored: list[bool]) -> list[str]:
    """Synopsis prose: after the first meta block only (the scan stops at
    Contents/first prose, so meta-looking lines inside the chapter list
    cannot restart it), up to Contents, a volume/chapter-list heading,
    Advertisement, or a run of linked list entries."""
    lines = list(lines_in)
    # "Website: <prose>" carries synopsis text, like a source line; a bare
    # URL after it stays a meta line.
    for i, line in enumerate(lines):
        m = _WEBSITE_SOURCE_RE.match(line)
        if m:
            rest = m.group(1).strip()
            if rest and not _BARE_URL_RE.match(rest) and len(rest.split()) > 1:
                lines[i] = rest
    start: int | None = None
    meta_at = -1
    in_value = False
    balance = 0
    for i, line in enumerate(lines):
        if _STOP_RE.match(line) or _LIST_HEADING_RE.match(line):
            break
        if in_value:
            meta_at = i
            balance += line.count("(") - line.count(")")
            in_value = balance > 0
            continue
        if _META_RE.match(line):
            meta_at = i
            balance = line.count("(") - line.count(")")
            in_value = balance > 0 or line.rstrip().endswith(":")
            continue
        if meta_at >= 0 and len(line) >= 30 and len(line.split()) >= 4:
            start = i
            break
    if start is None:
        start = meta_at + 1 if meta_at >= 0 else 0
    synopsis: list[str] = []
    for idx in range(start, len(lines)):
        line = lines[idx]
        if _STOP_RE.match(line) or _LIST_HEADING_RE.match(line):
            break
        # A linked list (extras/chapter links) starts with anchored lines.
        if (
            synopsis
            and idx < len(anchored)
            and anchored[idx]
            and idx + 1 < len(anchored)
            and anchored[idx + 1]
        ):
            break
        if _BARE_URL_RE.match(line) or _SYNOPSIS_HEADING_RE.match(line):
            continue
        source = _SOURCE_LINE_RE.match(line)
        if source:
            line = source.group(1).strip()
            if not line:
                continue
        synopsis.append(line)
    return synopsis


class SkythewoodCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://skythewood.blogspot.com/"]
    language = "en"
    excluded_labels = BloggerLabelTemplate.excluded_labels | {"translation", "webcomic"}
    require_novel_page = True
    chapter_page_re = _CHAPTER_PAGE_RE
    #: 💫/🔐/🔒 in a post title marks a premium (paid) chapter: drop the row
    skip_title_re = re.compile(
        r"^\s*(?:announcement|notice|index|table of contents)\b|\U0001f4ab|\U0001f510|\U0001f512",
        re.IGNORECASE,
    )
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|login to buy access|buy access to this (?:chapter|content)",
        re.IGNORECASE,
    )

    # -- catalog ------------------------------------------------------- #

    def pages(self) -> dict[str, str]:
        """Static-pages feed, walked by start-index (12 h cache per host,
        like the template; an empty walk is not cached): one large response
        truncates the feed before all pages are listed."""
        cached = _PAGES_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _PAGES_CACHE_TTL:
            return cached[1]
        pages: dict[str, str] = {}
        total: int | None = None
        seen_entries = 0
        start = 1
        for page_no in range(_MAX_FEED_PAGES):
            # First request exactly as the template makes it; the start-index
            # walk only fetches the pages a truncated response dropped.
            suffix = f"&start-index={start}" if page_no else ""
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500{suffix}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = next(
                    (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                    "",
                )
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    if slug not in pages:
                        new += 1
                    pages[slug] = e.get("title", {}).get("$t", "").strip()
            seen_entries += len(batch)
            start += len(batch)
            if not batch or new == 0 or (total and seen_entries >= total):
                break
        if self.chapter_page_re:
            pages = {s: t for s, t in pages.items() if not self.chapter_page_re.search(t or "")}
        if pages:
            _PAGES_CACHE[self.home_url] = (time.time(), pages)
        return pages

    def _is_pointer_only(self, label: str) -> bool:
        """Every sampled post is a short pointer (<200 words in the feed)
        and none carries a numbered chapter title: an archive/announcement
        label, not a novel (Log Horizon today). Feed-truncated chapters
        are short too, but their titles state the number."""
        entries = self.label_posts(label)
        if not entries:
            return False
        if any(_NUMBERED_TITLE_RE.search(e.get("title", {}).get("$t", "") or "") for e in entries):
            return False
        return all(_feed_words(e.get("content", {}).get("$t", "") or "") < 200 for e in entries)

    def _is_volume_page(self, slug: str) -> bool:
        title = self.pages().get(slug)
        return bool(title and _VOLUME_PAGE_TITLE_RE.search(title))

    def _is_eligible_slug(self, slug: str) -> bool:
        """A slug usable as a novel page: not a template-excluded page and
        not a whole-volume page."""
        if self.excluded_page_re.search(slug.removesuffix(".html")):
            return False
        return not self._is_volume_page(slug)

    def _eq_page_slug(self, label: str) -> str | None:
        """The eligible page whose title equals the label, if any."""
        want = _norm(label)
        if not want:
            return None
        for slug, title in self.pages().items():
            if _norm(title) == want and self._is_eligible_slug(slug):
                return slug
        return None

    def _html_footer_slug(self, label: str, entries: Any = None) -> str | None:
        """The /p/ slug linked from the newest post's page body (its Main
        Page footer), for labels whose feed content is jump-break
        truncated. One request, gated on a numbered chapter title among
        the label's posts; the caller caches the result. A "Main Page"
        anchor bypasses ``excluded_page_re`` (volume pages still refused);
        the counts fallback below stays excluded-filtered."""
        posts = entries if entries is not None else self.label_posts(label)
        if not any(
            _NUMBERED_TITLE_RE.search(e.get("title", {}).get("$t", "") or "") for e in posts
        ):
            return None
        newest_url = next((u for e in posts if (u := _alt_link(e)) is not None), None)
        if not newest_url:
            return None
        try:
            soup = self.raw_soup(newest_url)
        except Exception as e:  # noqa: BLE001 -- best-effort URL resolution: fall back to slug/words matching
            logger.warning("Newest post page unavailable for %s: %s", label, e)
            return None
        body = soup.select_one(self.body_selector) or soup
        counts: Counter[str] = Counter()
        main_page: list[str] = []
        for a in body.find_all("a", href=True):
            m = _PAGE_HREF_RE.search(str(a["href"]))
            if not m:
                continue
            slug = m.group(1)
            if a.get_text(" ", strip=True).lower() == "main page":
                # Direct novel-page evidence: bypass the excluded-page slug
                # filter (a bona fide novel page can start with e.g.
                # "support-"), but still refuse a whole-volume page. No
                # pages() membership check: Gamers' footer page is absent
                # from the pages feed, yet the label stays in the catalog.
                if not self._is_volume_page(slug):
                    main_page.append(slug)
                continue
            if not self._is_eligible_slug(slug):
                continue
            counts[slug] += 1
        if main_page:
            return main_page[0]
        return counts.most_common(1)[0][0] if counts else None

    def list_labels(self) -> list[str]:
        """One label per novel page: several labels (genre aliases, short
        codes) can point at the same novel. The label named like the page wins.
        Pointer-only labels (Log Horizon) never enter the catalog."""
        by_slug: dict[str, str] = {}
        order: list[str] = []
        for label in super().list_labels():
            if self._is_pointer_only(label):
                continue
            slug = self.novel_page_slug(label)
            if slug is None:
                continue
            if slug not in by_slug:
                by_slug[slug] = label
                order.append(slug)
            elif _norm(label) == _norm(self.pages().get(slug, "")):
                by_slug[slug] = label
        return [by_slug[s] for s in order]

    def novel_page_slug(self, label: str, entries: Any = None) -> str | None:
        """Evidence order: the page the label's posts link in the feed,
        then the newest post page's Main Page footer (the feed truncates
        at the jump break), then -- only when a link exists, the oyensblog
        gate -- the page whose title equals the label, then the label's
        slug, then the page whose title holds the label's words. Volume
        pages and template-excluded pages never match by title, slug or
        words, and a volume page linked from the feed is refused too.
        Results are cached in the template slug cache, so the HTML tier
        costs one request per label."""
        slugs = self._cache()["slugs"]
        if label in slugs:
            cached_slug: str | None = slugs[label]
            return cached_slug
        linked = super().novel_page_slug(label, entries)
        result: str | None = None
        if linked and self._is_eligible_slug(linked):
            result = self._eq_page_slug(label) or linked
        if result is None:
            html_slug = self._html_footer_slug(label, entries)
            if html_slug:
                result = self._eq_page_slug(label) or html_slug
        if result is None:
            slug_candidate = slugify(label) + ".html"
            if slug_candidate in self.pages() and self._is_eligible_slug(slug_candidate):
                result = slug_candidate
        if result is None:
            # No page link anywhere: match the page whose title holds the
            # label's words in order (short codes: Cafe, Death, Lonely).
            want_words = _fold_words(label)
            best: tuple[int, str] | None = None
            for slug, title in self.pages().items():
                if not self._is_eligible_slug(slug):
                    continue
                words = _fold_words(title)
                it = iter(words)
                if (
                    want_words
                    and all(any(w == x for x in it) for w in want_words)
                    and (best is None or len(words) < best[0])
                ):
                    best = (len(words), slug)
            result = best[1] if best else None
        slugs[label] = result
        return result

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # Volumes from the post titles ("V3 Chapter 4", "Volume 2 ...");
        # a chapter without a marker keeps the previous chapter's volume.
        # Special Chapter/Afterword posts are side chapters in that volume.
        marked = 0
        current: int | None = None
        nums: list[int] = []
        for chapter in novel.chapters:
            if _SIDE_TITLE_RE.search(chapter.title or ""):
                chapter.update(kind="side")
            m = _VOLUME_TITLE_RE.search(chapter.title or "")
            if m:
                marked += 1
                current = int(m.group(1) or m.group(2))
            nums.append(current if current is not None else 1)
        if marked >= 2 and len(set(nums)) >= 2:
            volumes: list[Volume] = []
            by_number: dict[int, Volume] = {}
            for chapter, num in zip(novel.chapters, nums):
                if num not in by_number:
                    by_number[num] = Volume(id=len(by_number) + 1, title=f"Volume {num}")
                    volumes.append(by_number[num])
                chapter.volume = by_number[num].id
            novel.volumes = volumes

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Author, cover and synopsis from the novel page."""
        novel.status = NovelStatus.unknown.value  # the site states no status
        slug = self.novel_page_slug(label)
        if slug:
            try:
                soup = self.raw_soup(f"{self.home_url}p/{slug}")
            except Exception as e:  # noqa: BLE001 -- novel page is optional metadata: credits and chapters still stand without it
                logger.warning("Novel page unavailable for %s: %s", label, e)
                soup = None
            body = (
                soup.select_one("div.post-body") or soup.select_one(self.body_selector)
                if soup is not None
                else None
            )
            if body is not None:
                for img in body.find_all("img"):
                    cover = self.image_url(img)
                    if cover and "googleusercontent.com" in cover:
                        novel.cover_url = cover
                        break
                lines, anchored = _text_lines(body)
                author = _author_from_lines(lines)
                if author:
                    novel.author = author
                synopsis = _synopsis_from_lines(lines, anchored)
                if synopsis:
                    novel.synopsis = "\n".join(synopsis)
        self._parse_credits(novel, label)

    def _parse_credits(self, novel: Novel, label: str) -> None:
        """Translator/Editor credits from the newest chapter body (the
        first chapter is the fallback), searched within the body only."""
        if not novel.chapters:
            return
        translator = ""
        editor = ""
        urls = dict.fromkeys([novel.chapters[-1].url, novel.chapters[0].url])
        for url in urls:
            try:
                soup = self.raw_soup(url)
            except Exception as e:  # noqa: BLE001 -- credit lines are best-effort metadata: a dead chapter page must not fail the novel
                logger.warning("Chapter credits unavailable for %s: %s", label, e)
                continue
            body = soup.select_one(self.body_selector)
            if body is None:
                continue
            text = body.get_text("\n", strip=True)
            if not translator:
                m = _TRANSLATOR_CREDIT_RE.search(text)
                if m:
                    translator = m.group(1).strip().strip(".,;")
            if not editor:
                m = _EDITOR_CREDIT_RE.search(text)
                if m:
                    editor = m.group(1).strip().strip(".,;")
            if translator and editor:
                break
        if translator:
            novel.translators = [translator]
        if editor:
            novel.editors = [editor]

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        # Backstop for a premium row the title filter missed: the stub is
        # served instead of the chapter text (phrase-specific, up front).
        if _STUB_RE.search(text[:500]):
            raise LNException(f"Locked chapter (premium stub): {chapter.url}")
        for el in list(body.find_all(["p", "div"])):
            if el.find(["p", "div"]) is not None:
                continue  # wrapper: its leaf children are handled instead
            el_text = el.get_text(" ", strip=True)
            if len(el_text) <= 80 and (_NAV_RE.fullmatch(el_text) or _CREDIT_RE.fullmatch(el_text)):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
