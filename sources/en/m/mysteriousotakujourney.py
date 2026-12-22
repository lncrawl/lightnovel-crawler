"""mysteriousotakujourney.blogspot.com (Mysterious Otaku Journey): English
translations of Korean/Japanese web novels, Blogger.

One label = one novel; the label list also holds umbrella labels (Project,
Web Novel, Chapter), news/list labels (Anime news, Top Anime, manga-manhua),
a rating label (8.8) and stray co-labels, so the catalog drops the generic
non-novel words, pointer/stub-only labels (every sampled post short and
unnumbered) and duplicate titles (the label matching the title wins).

Post pages come back empty through the scraper, so chapters are read from
the full-content label feed instead of the HTML: ``parse_toc`` walks
it once and caches each post's content by URL for
``download_chapter``. A post titled exactly like the novel is the
landing stub (empty here): it is dropped from the chapters and read for
cover/synopsis/author when it carries any. Novel-name prefixes are cut
from chapter titles (leaving "Chapter 62", "V2 Chapter 1"), and
"V<n> Chapter" markers group chapters into volumes when a novel uses
several. A numbered post whose pre-chapter prefix is neither the walk's
dominant prefix nor the novel title/label is a stray co-labelled
foreign chapter and is dropped (logged). The Patreon/Novel Updates
promo blocks at the head or foot of a post body are stripped, as are
nav/button images; chapters hosted off-site (Patreon) are not read.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
import threading
from typing import Any
from urllib.parse import quote

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _alt_link, _publish_order

logger = logging.getLogger(__name__)

_MAX_FEED_PAGES = 40
#: a numbered chapter title ("Chapter 4", "V2 Chapter 1")
_NUMBERED_TITLE_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?)\s*\d+|\bv\s*\d+\s+chapter\b|\bprologue\b",
    re.IGNORECASE,
)
_VOLUME_MARKER_RE = re.compile(
    r"\bvolume\s*(\d+)|\bv\s*(\d+)\s+(?=chapter|prologue|epilogue)", re.IGNORECASE
)
#: trailing volume/group marker of a polluted title/prefix ("Youjo Senki: V2",
#: "Novel Arc 2", "Novel: Season 2."), possibly repeated ("Novel Arc 2 Part 1")
_VOLUME_TAIL_RE = re.compile(
    r"(?:[\s:\-–—.]*\b(?:vol(?:ume)?|v|arc|part|season|book)\.?\s*\d+)"
    r"+[\s:\-–—.]*$",
    re.IGNORECASE,
)
#: nav/button image file names, anchored at the start of the src basename.
#: A '-' right after the keyword is not a separator, so story art named
#: "next-scene-art.jpg" or "preview-illustration.jpg" is not a nav button.
_NAV_IMG_RE = re.compile(r"^(?:next|previous|prev|patreon)(?:[^a-z0-9-]|$)", re.IGNORECASE)
#: a chapter marker right after a novel-title prefix was cut
_CHAPTER_START = (
    r"(?:chapter|chap\.?|ch\.?|prologue|epilogue|volume|vol\.?|v\d+\s|part|extra"
    r"|special|afterword|side story)\b"
)
#: short leaf blocks that are site promo/nav, never story text. Phrase
#: specific on purpose: a story paragraph mentioning Patreon in dialogue
#: is content, these boilerplate lines are not.
_PROMO_RE = re.compile(
    r"enjoyed the chapter|dive deeper into the story"
    r"|exclusive chapters by joining|read more chapters on patreon"
    r"|joining my patreon|join my patreon|support us on patreon|support on patreon"
    r"|5-star rating on novel updates|rate (?:this novel )?5 stars"
    r"|don'?t forget to rate 5 stars"
    r"|^leave a review$",
    re.IGNORECASE,
)
_BARE_PROMO_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:patreon\.com|novelupdates\.com)/\S+", re.IGNORECASE
)
_NAV_RE = re.compile(
    r"(?:(?:previous|prev|next)\s+chapter|main page|table of contents|toc)"
    r"(?:\s*\|?\s*(?:(?:previous|prev|next)\s+chapter|main page"
    r"|table of contents|toc))*\s*",
    re.IGNORECASE,
)
_AUTHOR_LINE_RE = re.compile(r"^author\s*[:：]\s*(.+)$", re.IGNORECASE)
_META_LINE_RE = re.compile(
    r"^(?:author|artist|genre|genres|status|year|type)\s*[:：]", re.IGNORECASE
)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _feed_words(content: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", content or "").split())


def _strip_volume_tail(text: str) -> str:
    """Cut trailing volume/group markers: 'Youjo Senki: V2' -> 'Youjo Senki',
    'Youjo Senki V2.' -> 'Youjo Senki', 'Novel Arc 2 Part 1' -> 'Novel'."""
    return _VOLUME_TAIL_RE.sub("", text or "").strip()


def _prefix_key(title: str, chapter_re: re.Pattern[str]) -> str:
    """Word key of a post title's pre-chapter prefix, group tail cut.

    'Yankee wa Isekai de Seirei ni Aisaremasu. V2 Chapter 2' and its V1
    siblings share the novel's key once the volume tail is stripped, as
    do 'Novel Arc 1 Chapter 1' and 'Novel Arc 2 Chapter 1'.
    """
    prefix = _strip_volume_tail(chapter_re.sub("", title or ""))
    return " ".join(_words(prefix))


def _prefix_allowed(p_key: str, allowed_keys: set[str]) -> bool:
    """True when p_key equals an allowed key or one is a word-prefix of
    the other ('novel x' vs 'novel x kai'): variant prefixes that extend
    or shorten the novel's name stay, disjoint prefixes do not."""
    return any(
        key == p_key or p_key.startswith(key + " ") or key.startswith(p_key + " ")
        for key in allowed_keys
    )


def _is_nav_img(img: Tag) -> bool:
    """True for a next/prev/patreon button image, by src basename."""
    src = ""
    for attr in ("data-lazy-src", "data-src", "data-original", "_src", "src"):
        value = img.get(attr)
        if value:
            src = str(value).strip()
            break
    if not src or src.startswith("data:"):
        return False
    basename = src.rsplit("/", 1)[-1].split("?", 1)[0].split("#", 1)[0]
    return bool(_NAV_IMG_RE.search(basename))


def _clean_head(title: str, novel_title: str, label: str) -> str:
    """Chapter title only: cut a leading "<Novel> -/separator" prefix when
    what follows starts a chapter ("Chapter 62", "V2 Chapter 1")."""
    for prefix in (novel_title, label):
        if not prefix:
            continue
        m = re.match(
            rf"^\s*{re.escape(prefix)}(?:\s*[-–—:,.]\s*|\s+)(?={_CHAPTER_START})",
            title,
            re.IGNORECASE,
        )
        if m:
            return title[m.end() :].strip()
    return title.strip()


class MysteriousOtakuJourneyCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://mysteriousotakujourney.blogspot.com/"]
    language = "en"
    excluded_labels = BloggerLabelTemplate.excluded_labels | {
        "project",
        "anime news",
        "top anime",
        "manga-manhua",
        "cover",
    }
    #: a rating/number label ("8.8") is never a novel title
    excluded_label_re = re.compile(r"^\d[\d.\s-]*$")
    locked_re = re.compile(
        r"this chapter is locked|get instant access to all chapters"
        r"|login to buy access|buy access to this (?:chapter|content)"
        r"|insufficient coins?",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        super().initialize()
        # post URL -> full-content feed HTML, filled by _label_entries
        self._contents: dict[str, str] = {}
        # serialises the cache-miss walk in download_chapter
        self._contents_lock = threading.RLock()

    def label_title(self, label: str) -> str:
        """Novel title without a trailing volume/group marker, so a title taken
        from the newest posts ('Youjo Senki: V2') does not pollute the
        novel name or swallow the volume marker of its chapters. The
        template's search/browse call this too."""
        title = super().label_title(label)
        return _strip_volume_tail(title) or title

    # -- catalog ------------------------------------------------------- #

    def _is_pointer_only(self, label: str) -> bool:
        """Every sampled post is a short stub (<200 words in the feed) and
        none carries a numbered chapter title: an announcement/info label,
        not a novel."""
        entries = self.label_posts(label)
        if not entries:
            return False
        if any(_NUMBERED_TITLE_RE.search(e.get("title", {}).get("$t", "") or "") for e in entries):
            return False
        return all(_feed_words(e.get("content", {}).get("$t", "") or "") < 200 for e in entries)

    def list_labels(self) -> list[str]:
        """Novel labels from the template list, minus pointer-only labels
        and duplicate titles: several labels (stray co-labels, a rating, a
        character name) can resolve to the same novel title; the label
        whose own words match the title wins, first seen otherwise."""
        by_title: dict[str, str] = {}
        order: list[str] = []
        for label in super().list_labels():
            if self._is_pointer_only(label):
                continue
            title = self.label_title(label)
            title_key = " ".join(_words(title))
            if title_key not in by_title:
                by_title[title_key] = label
                order.append(title_key)
            elif _words(label) == _words(title):
                by_title[title_key] = label
        return [by_title[key] for key in order]

    # -- novel --------------------------------------------------------- #

    def _label_entries(self, label: str) -> list[dict[str, Any]]:
        """Full-content feed walk for the label (50 per page). Every
        entry's content is cached by its alternate link so
        ``download_chapter`` needs no second request."""
        if getattr(self, "_contents", None) is None:
            self._contents = {}
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        start = 1
        for _ in range(_MAX_FEED_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&max-results=50&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(e)
                    self._contents[link] = e.get("content", {}).get("$t", "") or ""
                    new += 1
            if not batch or new == 0 or (total and len(seen) >= total):
                break
            start += len(batch)
        else:
            logger.warning(
                "Stopped after %d feed pages of label %s: later posts not read",
                _MAX_FEED_PAGES,
                label,
            )
        return entries

    def _intro_extras(self, novel: Novel, content: str) -> None:
        """Cover, author and synopsis from a landing post's content, when
        it carries any (the sampled landing posts are empty stubs)."""
        soup = self.raw_make_soup(content)
        scope = soup.body or soup
        for img in scope.find_all("img"):
            cover = self.image_url(img)
            if cover and "googleusercontent.com" in cover:
                novel.cover_url = cover
                break
        lines: list[str] = []
        for el in scope.find_all(["p", "div", "li"]):
            if el.find(["p", "div", "li"]):
                continue
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if not text or text in lines or _PROMO_RE.search(text):
                continue
            m = _AUTHOR_LINE_RE.match(text)
            if m and not novel.author:
                novel.author = m.group(1).strip().rstrip(" (").strip()
                continue
            if _META_LINE_RE.match(text) or len(text) < 30:
                continue
            lines.append(text)
        if lines and not novel.synopsis:
            novel.synopsis = "\n\n".join(lines)[:2000]

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        novel.title = self.label_title(label)
        novel.status = NovelStatus.unknown.value  # the site states no status
        entries = self._label_entries(label)
        entries.sort(key=_publish_order)
        title_words = _words(novel.title)
        # A stray co-label can file another novel's chapters under this
        # label: a numbered post whose pre-chapter prefix (group tail
        # cut) is neither the walk's dominant prefix nor this novel's
        # title/label words is foreign. Bare 'Chapter N' titles carry no
        # prefix and are never judged.
        prefix_counts: Counter[str] = Counter()
        prefixed_seen: set[str] = set()
        for e in entries:
            p_title = (e.get("title", {}).get("$t", "") or "").strip()
            p_link = _alt_link(e)
            if (
                not p_link
                or p_link in prefixed_seen
                or self.skip_title_re.search(p_title)
                or not _NUMBERED_TITLE_RE.search(p_title)
            ):
                continue
            prefixed_seen.add(p_link)
            p_key = _prefix_key(p_title, self.post_title_chapter_re)
            if p_key:
                prefix_counts[p_key] += 1
        dominant_key = prefix_counts.most_common(1)[0][0] if prefix_counts else ""
        allowed_keys = {
            dominant_key,
            " ".join(_words(_strip_volume_tail(novel.title))),
            " ".join(_words(label)),
        } - {""}
        seen: set[str] = set()
        stub_count = 0
        intro_content = ""
        for e in entries:
            title = (e.get("title", {}).get("$t", "") or "").strip()
            link = _alt_link(e)
            if not link or link in seen or self.skip_title_re.search(title):
                continue
            seen.add(link)
            content = e.get("content", {}).get("$t", "") or ""
            if _NUMBERED_TITLE_RE.search(title):
                p_key = _prefix_key(title, self.post_title_chapter_re)
                if p_key and not _prefix_allowed(p_key, allowed_keys):
                    logger.info("Skipped foreign chapter %r under label %s", title, label)
                    continue
            if _words(title) == title_words:
                # landing/info post titled like the novel: extras only
                if _feed_words(content) >= 10 and not intro_content:
                    intro_content = content
                continue
            if _feed_words(content) < 10:
                stub_count += 1
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=_clean_head(title, novel.title, label),
                    url=link,
                    volume=1,
                )
            )
        if stub_count:
            logger.info("Skipped %d empty stub post(s) of %s", stub_count, label)
        if intro_content:
            self._intro_extras(novel, intro_content)
        if not novel.chapters:
            raise LNException(f"No chapter posts under label {label}")
        novel.volumes = [Volume(id=1)]
        self._group_volumes(novel)

    def _group_volumes(self, novel: Novel) -> None:
        """Group chapters into volumes when their titles carry several
        distinct volume markers ("V1 Chapter 4", "Volume 2 ..."); chapters
        without a marker keep the previous chapter's volume."""
        current: int | None = None
        nums: list[int] = []
        for chapter in novel.chapters:
            m = _VOLUME_MARKER_RE.search(chapter.title or "")
            if m:
                current = int(m.group(1) or m.group(2))
            nums.append(current if current is not None else 1)
        if len(set(nums)) < 2:
            return
        volumes: list[Volume] = []
        by_number: dict[int, Volume] = {}
        for chapter, num in zip(novel.chapters, nums):
            if num not in by_number:
                by_number[num] = Volume(id=len(by_number) + 1, title=f"Volume {num}")
                volumes.append(by_number[num])
            chapter.volume = by_number[num].id
        novel.volumes = volumes

    # -- chapter ------------------------------------------------------- #

    def _strip_promo(self, scope: Tag) -> None:
        """Drop promo/nav leaf blocks (Patreon/Novel Updates boilerplate
        at a post's head or foot), innermost first so a wrapper emptied
        by a drop is re-checked as a leaf. A leaf whose only content is
        nav/button images (next/prev/patreon) is dropped too: it has no
        text for the checks below to catch."""
        for el in reversed(scope.find_all(["p", "div", "span", "li", "h1", "h2", "h3", "h4"])):
            if el.find(["p", "div", "li"]):
                continue
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            imgs = el.find_all("img")
            if (
                imgs
                and not text
                and all(tag.name in {"a", "br", "img", "span"} for tag in el.find_all(True))
                and all(_is_nav_img(img) for img in imgs)
            ):
                el.decompose()
                continue
            if not text or len(text) > 300:
                continue
            if (
                _PROMO_RE.search(text)
                or _BARE_PROMO_URL_RE.fullmatch(text)
                or _NAV_RE.fullmatch(text)
            ):
                el.decompose()
        # bare top-level button images (no leaf wrapper to drop)
        for img in scope.find_all("img"):
            parent = img.parent
            if (
                parent is scope
                or (
                    getattr(parent, "name", None) == "a"
                    and getattr(parent, "parent", None) is scope
                )
            ) and _is_nav_img(img):
                img.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        cache = getattr(self, "_contents", None)
        if cache is None:
            cache = self._contents = {}
        content = cache.get(chapter.url)
        if content is None:
            # Fresh instance (or a chapter outside the cached walk):
            # populate the cache from this novel's label feed once.
            # Parallel threads on this instance re-check under the lock,
            # so only the first one walks the feed.
            lock = getattr(self, "_contents_lock", None)
            if lock is None:
                lock = self._contents_lock = threading.RLock()
            with lock:
                content = self._contents.get(chapter.url)
                if content is None:
                    self._label_entries(self.novel_label())
                    content = self._contents.get(chapter.url)
        if not content:
            raise LNException(f"No feed content for chapter {chapter.url}")
        soup = self.raw_make_soup(content)
        scope = soup.body or soup
        if self.locked_re and self.locked_re.search(scope.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for bad in scope.find_all(["script", "style", "meta", "link", "title"]):
            bad.decompose()
        self._strip_promo(scope)
        body = self.cleaner.extract_contents(scope)
        if not re.sub(r"<[^>]+>", " ", body).strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        chapter.body = body
        return
