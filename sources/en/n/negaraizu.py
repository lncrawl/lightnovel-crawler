"""negaraizu.wordpress.com: Nega Translations, a WordPress.com blog of human translations.

Route: WordPress.com public API (wordpress_com). Each novel is a category; the novel list is
the blog's categories with posts, minus its non-novel buckets. Browse lists every novel
at its category URL. Chapters are posts of that category, oldest first.

Not read: posts whose text is a pointer to another site ("read it on Story Seedling /
Travis / Raising the Dead / Patreon": an off-site link with little text beside it), short
posts with no link that are notices, and posts whose title marks an announcement,
illustration, preview or info post. Chapters the site hosts only off-site are not read.
The blog's "Patreon Chapter" posts carry their full text on the blog and are read.

Parts ('-1', '(A)', 'EXTRA') and side works ('Side Story', 'Epilogue 1') are all kept. A repost
(same number, same kind) keeps the post whose text names that number, else the newest one.

Translator and editor credits in the chapter text are stripped from the body and
recorded as translators and editors, names as the site writes them. Patreon begging
paragraphs are dropped. The synopsis is only the series page's blurb, never a chapter note.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import re
from typing import Any, cast
from urllib.parse import urlparse

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

# A post with an off-site link and fewer words than this (outside the links) is a pointer.
_POINTER_WORDS = 120
# A post with no link and fewer words than this is a notice.
_NOTICE_WORDS = 20
# Hosts that are share or social buttons, not chapter sources.
_SOCIAL_SUFFIXES = (
    "facebook.com",
    "twitter.com",
    "x.com",
    "t.co",
    "t.me",
    "wa.me",
    "wp.me",
    "gravatar.com",
    "linkedin.com",
    "pinterest.com",
    "reddit.com",
    "whatsapp.com",
)
# Blog buckets that are not novels (announcements, games, other posts, patron posts).
_NON_NOVEL_RE = re.compile(r"^(?:announcement|games|others|patron-post|no-category|uncategorized)$")
# Credit inside a body paragraph: 'Translator: Raizu Editor: Mirp', 'TLC: Ascending_'. A name is
# a few plain words; it ends before the next credit or the first greeting or chapter word.
_CREDIT_RE = re.compile(
    r"\b(Translat(?:or|ors)|Editor|TLC|Proofreader|Cleaner)\s*:\s*"
    r"([A-Za-z0-9’'_&.\- ]{1,30}?)"
    r"(?=\s*(?:/|$|[~!.]\s|\s(?:Translat|Editor|TLC|Proofread|Cleaner|Enjoy|Chapter|Thank|Happy|Merry|Weekly|Patreon|Vol|Volume|Sorry|Arigatou|Ch)\b))",
    re.IGNORECASE,
)
# Posts that are not chapters even when long: announcements, illustrations, previews, info posts.
_NOTICE_TITLE_RE = re.compile(r"announce|illustration|preview|\binfo\b|\bPV\b", re.IGNORECASE)
# Chapter number in a title: 'ch.97', 'Chapter 58.5', 'ch.96-5(A)'; the rest of the title follows it.
_CHAPTER_RE = re.compile(r"\bch(?:apter)?\.?\s*(\d+(?:\.\d+)?)(.*)$", re.IGNORECASE)
# A rest-of-title naming another work (a side story or epilogue), not the main text of the chapter.
_SIDE_RE = re.compile(
    r"side\s*story|interlude|intermission|epilogue|prologue|bonus|special|glossary",
    re.IGNORECASE,
)
# The chapter number a post's text names: 'Chapter 97' in the body.
_BODY_NUM_RE = re.compile(r"\bchapter\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
# An unnumbered first entry of a series.
_PROLOGUE_RE = re.compile(r"\bprologue\b", re.IGNORECASE)
# A rest-of-title that marks a part of a chapter rather than a repost.
_PART_RE = re.compile(
    r"^\s*(?:[-–—]\s*\d+|\(\s*[A-Za-z0-9]{1,3}\s*\)|EXTRA\b|Part\b)", re.IGNORECASE
)
# Where the series name ends in a chapter title ('<Series> Vol.4 ch.5', '<Series> ch.5').
_SERIES_CUT_RE = re.compile(
    r"\s*(?:\bvol(?:ume)?\.?\s*\d|\bch(?:apter)?\.?\s*\d|\(|[-–—]\s*\d)", re.IGNORECASE
)
# Words dropped when comparing a title with a series name.
_STOP_WORDS = {"the", "a", "an", "of", "and"}
# Blog navigation lines left in the body ('[ Previous Chapter ] – [ Table Of Contents ] – [Next Chapter]').
_NAV_RE = re.compile(r"Previous Chapter|Table Of Contents|Next Chapter", re.IGNORECASE)
# Volume marker in a chapter title: 'Vol.4 Ch.1', 'Volume 2 - ...'.
_VOL_RE = re.compile(r"\bVol(?:ume)?\.?\s*(\d+)\s*[:\-–—]?\s*", re.IGNORECASE)
# Begging or support paragraphs added by the blog (kept short so translator notes stay).
_PATRON_RE = re.compile(r"\b(?:patreon|patrons)\b", re.IGNORECASE)
_PATRON_MAX_CHARS = 400
# Series-page labels, read as 'Label: value' pairs (the page's text runs them together).
_LABELS = r"Full Title|Original|Author|Artist|Translators?|Editors?|Sypnosis|Synopsis|Summary|Description|Status|Genres?|Tags?|Alternative(?:\s+titles?|\s+names?)?"
_PAIR = re.compile(rf"\b({_LABELS})\s*:\s*(.*?)(?=\s+(?:{_LABELS})\s*:|$)", re.IGNORECASE)
_DATED_RE = re.compile(r"/\d{4}/\d{2}/")
_FULL_TITLE_RE = re.compile(rf"\bFull Title\s*:\s*(.*?)(?=\s+(?:{_LABELS})\s*:|$)", re.IGNORECASE)


def _status(text: str) -> NovelStatus:
    t = text.lower()
    for word, status in (
        ("complet", NovelStatus.completed),
        ("ongoing", NovelStatus.ongoing),
        ("hiatus", NovelStatus.hiatus),
        ("drop", NovelStatus.cancelled),
        ("cancel", NovelStatus.cancelled),
    ):
        if word in t:
            return status
    return NovelStatus.unknown


def _key(text: str) -> tuple[Any, ...]:
    """Words of a title, lower case, without articles: 'The Return of Former Hero' -> (return, former, hero)."""
    return tuple(
        w for w in re.findall(r"[a-z0-9]+", unescape(text).lower()) if w not in _STOP_WORDS
    )


def _kind(rest: str) -> tuple[str, ...]:
    """'' or '(Edited vers.)' is the main text of a chapter; '– Side Story' or 'Epilogue 1' is another work."""
    if _SIDE_RE.search(rest):
        return ("side", " ".join(re.findall(r"[a-z0-9]+", rest.lower())))
    return ("main",)


def _is_offsite(href: str) -> bool:
    parts = urlparse(href)
    host = parts.netloc.lower()
    if not host or "share=" in href or host.endswith("negaraizu.wordpress.com"):
        return False
    return not any(host == s or host.endswith("." + s) for s in _SOCIAL_SUFFIXES)


_NAME_CUT_RE = re.compile(
    r"\s+(?:episode|ep|vol|volume|ch|chapter|prologue|epilogue|interlude|extra|proofread\w*|cleaner|tlc|and)\b.*$",
    re.IGNORECASE,
)


def _split_names(raw: str) -> list[Any]:
    """'Ashenwind & Raizu' -> ['Ashenwind', 'Raizu']; 'Mirp Episode 11' -> ['Mirp']."""
    out: list[Any] = []
    for part in re.split(r"\s*(?:&|/|\band\b)\s*", raw):
        name = _NAME_CUT_RE.sub("", part).strip(" ,.:;-_")
        key = re.sub(r"\s+", "", name).lower()
        if name and len(name) <= 30 and key not in [re.sub(r"\s+", "", n).lower() for n in out]:
            out.append(name)
    return out


class NegaraizuCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://negaraizu.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE
    # Category names do not match the series-page slugs, so every category is listed at its own URL.
    category_fallback = True

    def initialize(self) -> None:
        super().initialize()
        self._translators: dict[str, None] = {}
        self._editors: dict[str, None] = {}
        self._labels: dict[str, str] = {}

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c["slug"]):
                return unescape(c["name"]).strip()
        return None

    def _is_locked(self, post: dict[str, Any]) -> bool:
        """Password-protected, notices, off-site pointers and non-chapter posts are not read."""
        content = post.get("content") or ""
        if "post-password-form" in content:
            return True
        if _NOTICE_TITLE_RE.search(unescape(post.get("title") or "")):
            return True
        soup = self.make_soup(content)
        offsite = any(_is_offsite(str(a.get("href", ""))) for a in soup.select("a[href]"))
        for a in soup.select("a"):
            a.decompose()
        words = len(soup.get_text(" ", strip=True).split())
        return words < (_POINTER_WORDS if offsite else _NOTICE_WORDS)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        self.novel_title = unescape(self.novel_title).strip()
        self._drop_repeats()
        self._split_volumes()
        self._collect_credits()
        page = self._series_page()
        info, blurb = self._parse_page(page) if page else ({}, "")
        self.novel_synopsis = blurb
        self.novel_author = info.get("author") or info.get("artist") or ""
        tags = info.get("tags") or info.get("genres") or info.get("genre") or ""
        self.novel_tags = [t.strip() for t in re.split(r"[;,]", tags) if t.strip()]
        alt = (
            info.get("alternative titles")
            or info.get("alternative names")
            or info.get("alternative")
            or ""
        )
        if alt:
            self.alternative_titles = [alt]
        self.status = _status(info.get("status", ""))
        if page:
            og = self.get_soup(page).select_one("meta[property='og:image']")
            self.novel_cover = str(og["content"] if og and og.get("content") else None or "")
        self.translators = list(self._translators)
        self.editors = list(self._editors)
        # The core falls back to the og:description of the last page when the synopsis is empty;
        # that page can be a chapter with a translator note, so the fallback is switched off here.
        self.last_soup = None

    def _body_number(self, i: int) -> Any:
        """The chapter number named in the body of chapter i, or None."""
        html = self._bodies.get(self.chapters[i].url, "")
        text = " ".join(self.make_soup(html).get_text(" ", strip=True).split())
        m = _BODY_NUM_RE.search(text)
        return m.group(1) if m else None

    def _drop_repeats(self) -> None:
        """Parts and side works are all kept. A repost (same number and kind) keeps the post whose body
        names that number, else the newest."""
        groups: dict[tuple[str, tuple[str, ...]], list[int]] = {}
        for i, ch in enumerate(self.chapters):
            m = _CHAPTER_RE.search(ch.title)
            if m and not _PART_RE.match(m.group(2)):
                key: tuple[str, tuple[str, ...]] = (m.group(1), _kind(m.group(2)))
                groups.setdefault(key, []).append(i)
        drop: set[int] = set()
        for (number, _), idxs in groups.items():
            if len(idxs) < 2:
                continue
            named = [i for i in idxs if self._body_number(i) == number]
            keep = (named or idxs)[-1]
            drop.update(i for i in idxs if i != keep)
        for i in drop:
            self._bodies.pop(self.chapters[i].url, None)
        self.chapters = [ch for i, ch in enumerate(self.chapters) if i not in drop]
        # Numbered chapters are sorted by number into the slots they hold (parts of one number keep
        # posting order). Unnumbered entries keep their slot, except a prologue, which goes first.
        numbers: dict[int, re.Match[str]] = {
            i: m
            for i, ch in enumerate(self.chapters)
            if (m := _CHAPTER_RE.search(ch.title)) is not None
        }
        slots = list(numbers)
        chapters = list(self.chapters)
        for slot, i in zip(slots, sorted(slots, key=lambda i: (float(numbers[i].group(1)), i))):
            chapters[slot] = self.chapters[i]
        heads = [
            ch
            for ch in chapters
            if not _CHAPTER_RE.search(ch.title) and _PROLOGUE_RE.search(ch.title)
        ]
        self.chapters = heads + [ch for ch in chapters if all(ch is not h for h in heads)]
        for n, ch in enumerate(self.chapters, 1):
            ch.id = n

    def _split_volumes(self) -> None:
        """Volume from a 'Vol.N' title prefix (dropped from the title); no prefix keeps the previous one."""
        current = 1
        volume_ids: set[int] = set()
        for ch in self.chapters:
            m = _VOL_RE.search(ch.title)
            if m:
                current = int(m.group(1))
                ch.title = (ch.title[: m.start()] + ch.title[m.end() :]).strip()
            ch.volume = current
            volume_ids.add(current)
        self.volumes = [Volume(id=i) for i in sorted(volume_ids)]

    def _series_name(self) -> tuple[Any, ...]:
        """The series name most chapter titles start with ('The Return of the former hero ch.5' -> ...)."""
        counts: Counter[Any] = Counter()
        for ch in self.chapters:
            m = _SERIES_CUT_RE.search(ch.title)
            counts[_key(ch.title[: m.start()] if m else ch.title)] += 1
        counts.pop((), None)
        return counts.most_common(1)[0][0] if counts else ()

    def _menu_label(self, url: str) -> str:
        """The page's 'Full Title' label (its series title), cached per page."""
        if url not in self._labels:
            self._labels[url] = ""
            try:
                body = self.get_soup(url).select_one("div.entry-content")
            except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                # A menu page the site refuses is not a series page; it is skipped, not fatal.
                body = None
            text = " ".join(body.get_text(" ", strip=True).split()) if body else ""
            m = _FULL_TITLE_RE.search(text)
            self._labels[url] = re.split(r"~|―|–|\bDescription\b", m.group(1))[0] if m else ""
        return self._labels[url]

    def _series_page(self) -> Any:
        """The series page (menu link) of this novel: its slug, then its title or Full Title label
        matching the category name or the series name in the chapter titles."""
        slug = self.novel_url.rstrip("/").split("/")[-1]
        pages = self._menu_pages()
        if pages.get(slug):
            return pages[slug]
        names = {n for n in (_key(self.novel_title), self._series_name()) if n}

        def matches(page_key: tuple[Any, ...]) -> bool:
            return bool(page_key) and any(
                page_key == n or (len(n) >= 2 and page_key[: len(n)] == n) for n in names
            )

        # Dated URLs (/YYYY/MM/...) are posts, not series pages.
        pages = {s: u for s, u in pages.items() if not _DATED_RE.search(u)}
        for page_slug, url in pages.items():
            if matches(_key(page_slug.replace("-", " "))):
                return url
        for page_slug, url in pages.items():
            if matches(_key(self._menu_label(url))):
                return url
        return None

    def _parse_page(self, url: str) -> tuple[Any, ...]:
        """Labelled values and the blurb (the text after 'Synopsis' or 'Description')."""
        soup = self.get_soup(url)
        body = soup.select_one("div.entry-content")
        if not body:
            return {}, ""
        text = " ".join(body.get_text(" ", strip=True).split())
        info: dict[str, Any] = {}
        for key, value in _PAIR.findall(text):
            info.setdefault(key.lower(), value.strip())
        blurb = (
            info.get("sypnosis")
            or info.get("synopsis")
            or info.get("summary")
            or info.get("description")
            or ""
        )
        return info, blurb

    def _collect_credits(self) -> None:
        """Translator and editor names from the chapter credits, first appearance first."""
        for body in self._bodies.values():
            for m in _CREDIT_RE.finditer(
                " ".join(self.make_soup(body).get_text(" ", strip=True).split())
            ):
                role = m.group(1).lower()
                for name in _split_names(m.group(2)):
                    if role.startswith("translat"):
                        self._add_name(self._translators, name)
                    elif role.startswith("editor") or role in (
                        "tlc",
                        "proofreader",
                        "cleaner",
                    ):
                        self._add_name(self._editors, name)

    @staticmethod
    def _add_name(names: dict[str, None], name: str) -> None:
        """Keeps the first spelling; 'Saint Devil' and 'SaintDevil' are one person."""
        key = re.sub(r"\s+", "", name).lower()
        if key not in {re.sub(r"\s+", "", n).lower() for n in names}:
            names[name] = None

    def _download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.make_soup(super()._download_chapter_body(chapter) or "")
        for el in list(soup.find_all(["p", "div"])):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if _PATRON_RE.search(text) and len(text) < _PATRON_MAX_CHARS:
                el.decompose()
                continue
            # Only a paragraph that is nothing but nav links goes; a sentence naming 'next chapter' stays.
            if (
                _NAV_RE.search(text)
                and len(text) < 200
                and not re.sub(r"[\W_]+", "", _NAV_RE.sub("", text))
            ):
                el.decompose()
                continue
            # Credit runs inside an otherwise normal paragraph are removed from the text.
            for node in cast(Tag, el.tag).find_all(string=_CREDIT_RE):
                node.replace_with(_CREDIT_RE.sub("", str(node)))
        return self.cleaner.extract_contents(soup.body or soup)
