"""projecthydrogen.wordpress.com ("Sandwich Kingdom" / Project Hydrogen) — a
dormant (last post 2017-05-12) WordPress.com blog of one translator's R18 fan
translations of Japanese web novels, read through the public API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``): the blog host itself
answers the scraper with a browser-check challenge.

Novels are the blog's categories — contra a first triage guess, they are not
topic tags here: each novel category's posts are exactly one novel's
chapters, and each has a top-level index page (author, synopsis, table of
contents linking the chapters) matched to its category by link overlap.
Chapter titles carry the novel as a prefix ("Kininaru Chapter 12",
"Betrayed Hero 4", "Game World 0"); the prefix is stripped for the chapter
title. One novel's chapters have bare episode titles (no prefix, no
number), grouped by their category like the rest. A stub post that only
announces a chapter and links to its page (full text as a child page)
takes the linked page's body. Posts under the boilerplate categories
(Uncategorized, the parent "Translation" category) are announcements, not
chapters, and stubs under 50 words are dropped.

The index pages state each novel's author and synopsis; status is parsed
from the home page's series lists (Ongoing / Caught up with Author /
Completed / Hiatus headings, "[Dropped]" markers per item); novels the
home page does not list keep no status. Tags boilerplate ("web novel",
"Translation") is dropped, multi-word and title-like tags become
alternative titles, and an "r18" tag sets ``is_adult`` per novel (one
novel is explicitly not R18 and carries no such tag).

Machine translation: the translator's About page discloses a parser-assisted
human workflow (MeCab/JParser segmentation, his own grammar, TL notes on
unsure lines) — no MT-engine draft is involved, so the catalog is kept.
One novel's index page carries its own stronger label ("I'm doing Machine
Translation for this series"): that novel is excluded from search
and flagged ``has_mtl`` when read by direct URL. Chapter bodies keep the
translator's notes and drop navigation tables/lines. No locked or
password posts were found; every chapter is free.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any
import unicodedata
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_PAGES = 10
_POST_FIELDS = "ID,title,URL,date,categories,tags,content"
_PAGE_FIELDS = "ID,title,URL,date,content"
# Categories that hold no novel of their own: the default bucket, and the
# parent category under which this blog files its novel categories (posts
# in it also carry their novel category).
_NON_NOVEL_CAT_RE = re.compile(r"^(no-category|uncategorized|translation)$", re.IGNORECASE)
_BOILERPLATE_TAG_RE = re.compile(
    r"^(?:translation|web novels?|r18 novels?|original)$", re.IGNORECASE
)
_ADULT_RE = re.compile(r"\b(?:r18|adult)\b", re.IGNORECASE)
_LOCKED_RE = re.compile(
    r"this (?:chapter|content) is locked|enter (?:the )?password to"
    r"|insufficient coins?|not enough coins?",
    re.IGNORECASE,
)
# A per-novel MTL label on the novel's own index page.
_MTL_PAGE_RE = re.compile(r"\bmachine translation\b", re.IGNORECASE)
# "<Title> Chapter 12" / "<Title> Chapter 3: Motive" style tails.
_CHAPTER_TAIL_RE = re.compile(
    r"^(?P<prefix>.+?)\s+(?:Chapter|Ch\.?)\s*(?P<num>\d+(?:\.\d+)?)\b(?P<rest>.*)$",
    re.IGNORECASE,
)
_PROLOGUE_TAIL_RE = re.compile(r"^(?P<prefix>.+?)\s+(?P<word>Prologue|Epilogue)\s*$", re.IGNORECASE)
# "<Title> 4" bare-number tails ("Betrayed Hero 4", "Game World 0").
_BARE_NUM_RE = re.compile(r"^(?P<prefix>.+?)\s+(?P<num>\d+)\s*$")
_CH_NUM_RE = re.compile(r"(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_STANDALONE_KIND_RE = re.compile(r"^(prologue|epilogue)\b", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^Authors?\s*[:：]\s*(.+)$", re.IGNORECASE)
_SYNOPSIS_LABEL_RE = re.compile(r"Synopsis\s*[:：]\s*(.*)$", re.IGNORECASE)
_SYNOPSIS_STOP_RE = re.compile(r"^(?:Table of Contents\b|About\b)", re.IGNORECASE)
# A post under this many words that links to a full same-site text replaces
# itself with the linked text; a post still under _MIN_WORDS is a stub.
_LINK_STUB_WORDS = 250
_MIN_WORDS = 50
_MIN_PAGE_CHAPTER_WORDS = 250
_NAV_WORDS = {
    "a",
    "announcement",
    "c",
    "chapter",
    "contents",
    "home",
    "index",
    "next",
    "o",
    "of",
    "prev",
    "previous",
    "read",
    "t",
    "table",
    "the",
    "to",
    "toc",
}


def _path(url: str) -> str:
    return (urlparse(url or "").path or "").rstrip("/")


def _segs(url: str) -> list[str]:
    return [unquote(s) for s in urlparse(url or "").path.split("/") if s]


def _title_of(item: dict[str, Any]) -> str:
    return " ".join(unescape(str(item.get("title") or "")).split())


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html or "").split())


def _word_count(html: str) -> int:
    return len(_text(unescape(html or "")).split())


def _hrefs(html: str) -> list[str]:
    return re.findall(r'href="([^"]+)"', html or "")


def _norm_words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", (text or "").lower().replace("’", "'"))
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", folded)


def _parse_tail(title: str) -> tuple[str | None, float | None, str]:
    """(novel-title prefix, chapter number, clean chapter title) of a post
    title; a bare episode title has no prefix and keeps its full title."""
    m = _CHAPTER_TAIL_RE.match(title)
    if m:
        rest = m.group("rest") or ""
        suffix = rest if rest[:1] in ":-–—" else (f" {rest}" if rest else "")
        return (
            m.group("prefix").strip(" -–—:"),
            float(m.group("num")),
            f"Chapter {m.group('num')}{suffix}".strip(),
        )
    m = _PROLOGUE_TAIL_RE.match(title)
    if m:
        return (
            m.group("prefix").strip(" -–—:"),
            None,
            m.group("word").capitalize(),
        )
    m = _BARE_NUM_RE.match(title)
    if m:
        return (
            m.group("prefix").strip(" -–—:"),
            float(m.group("num")),
            f"Chapter {m.group('num')}",
        )
    return None, None, title


def _kind_of(title: str) -> str:
    # clean titles: a prologue/epilogue tail has already been reduced to
    # the bare word, and a standalone "Prologue" post keeps its title
    m = _STANDALONE_KIND_RE.match(title)
    return m.group(1).lower() if m else "main"


def _num_of(title: str) -> float | None:
    m = _CH_NUM_RE.search(title)
    if m:
        return float(m.group(1))
    m = _BARE_NUM_RE.match(title)
    return float(m.group("num")) if m else None


def _is_nav_only(text: str) -> bool:
    if len(text) > 120:
        return False
    toks = re.findall(r"[a-z]+", text.lower())
    return bool(toks) and all(t in _NAV_WORDS for t in toks)


def _strip_nav(body: Any) -> None:
    """Drop navigation paragraphs/tables ("<Prev | ToC | Next>",
    "Previous Chapter T.O.C Next Chapter", "Read The Announcement.")."""
    for el in list(body.find_all(["p", "table"])):
        if _is_nav_only(" ".join(el.get_text(" ", strip=True).split())):
            el.decompose()


class ProjectHydrogenCrawler(WordPressComBlogTemplate):
    base_url = ["https://projecthydrogen.wordpress.com/"]
    language = "en"
    locked_re = _LOCKED_RE
    adult_re = _ADULT_RE

    _posts_cache: list[dict[str, Any]] | None
    _pages_cache: list[dict[str, Any]] | None
    _groups_cache: dict[str, dict[str, Any]] | None

    def initialize(self) -> None:
        super().initialize()
        self._posts_cache = None
        self._pages_cache = None
        self._groups_cache = None

    # -- API enumeration ----------------------------------------------- #

    def _fetch_all(self, type_: str, fields: str) -> list[dict[str, Any]]:
        """Every post (``type_`` = post/page) of the blog, oldest first
        (up to _MAX_PAGES pages of 100); raises rather than returning a
        partial walk when the cap is hit."""
        host = urlparse(self.home_url).netloc
        out: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        seen_handles: set[str] = set()
        handle: str | None = None
        for _ in range(_MAX_PAGES):
            url = f"{_API}{host}/posts/?type={type_}&number=100&order=ASC&fields={fields}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            new = 0
            for post in batch:
                if post.get("ID") not in seen_ids:
                    seen_ids.add(post.get("ID"))
                    out.append(post)
                    new += 1
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or new == 0 or handle in seen_handles:
                break
            seen_handles.add(handle)
        else:
            raise LNException(f"{type_} enumeration exceeds {_MAX_PAGES} pages")
        if not out:
            raise LNException(f"No {type_}s at {self.home_url}")
        return out

    def _all_posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is None:
            self._posts_cache = self._fetch_all("post", _POST_FIELDS)
        return self._posts_cache

    def _all_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            self._pages_cache = self._fetch_all("page", _PAGE_FIELDS)
        return self._pages_cache

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """The post's novel category name, or None outside a novel category."""
        for term in (post.get("categories") or {}).values():
            if term.get("slug") and not _NON_NOVEL_CAT_RE.match(term["slug"]):
                return str(term.get("name") or "") or None
        return None

    # -- home page status ---------------------------------------------- #

    def _home_statuses(self, pages: list[dict[str, Any]]) -> dict[str, NovelStatus]:
        """Status per novel-page path, from the home page's series lists:
        the nearest preceding heading, with a "[Dropped]" marker in the
        list item overriding it to cancelled."""
        home_page = next((p for p in pages if _path(str(p.get("URL") or "")) in ("", "/")), None)
        if home_page is None:
            return {}
        host = urlparse(self.home_url).netloc
        soup = self.make_soup(str(home_page.get("content") or ""))
        out: dict[str, NovelStatus] = {}
        current: NovelStatus | None = None
        for el in soup.find_all(["h2", "h3", "h4", "li"]):
            if el.name in ("h2", "h3", "h4"):
                heading = el.get_text(" ", strip=True).lower()
                if "complet" in heading:
                    current = NovelStatus.completed
                elif "hiatus" in heading:
                    current = NovelStatus.hiatus
                elif "dropped" in heading:
                    current = NovelStatus.cancelled
                elif "ongoing" in heading or "caught up" in heading:
                    current = NovelStatus.ongoing
                else:
                    current = None
                continue
            if current is None:
                continue
            link = el.find("a", href=True)
            if not link:
                continue
            href = str(link["href"])
            if urlparse(href).netloc not in ("", host):
                continue
            item_text = el.get_text(" ", strip=True)
            link_text = link.get_text(" ", strip=True)
            before = item_text.replace(link_text, "", 1) if link_text else item_text
            status = NovelStatus.cancelled if "[dropped]" in before.lower() else current
            out.setdefault(_path(href), status)
        return out

    # -- grouping -------------------------------------------------------- #

    def _primary_category(self, post: dict[str, Any]) -> str | None:
        for term in (post.get("categories") or {}).values():
            slug = term.get("slug")
            if slug and not _NON_NOVEL_CAT_RE.match(str(slug)):
                return str(slug)
        return None

    @staticmethod
    def _term_names(item: dict[str, Any]) -> list[str]:
        return [
            str(t.get("name") or "")
            for field in ("categories", "tags")
            for t in (item.get(field) or {}).values()
            if t.get("name")
        ]

    def _resolve_link_target(
        self,
        href: str,
        by_path: dict[str, dict[str, Any]],
        by_slug: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        if _path(href) in by_path:
            return by_path[_path(href)]
        segs = _segs(href)
        if segs:
            return by_slug.get(segs[-1])
        return None

    def _groups(self) -> dict[str, dict[str, Any]]:
        """Novels by primary category. Each entry carries its chapter list
        (posts, with stub posts replaced by the page they link to, plus
        full-text child pages of the index page) and its metadata."""
        if self._groups_cache is not None:
            return self._groups_cache
        posts = self._all_posts()
        pages = self._all_pages()
        host = urlparse(self.home_url).netloc
        statuses = self._home_statuses(pages)

        page_by_path = {_path(str(p.get("URL") or "")): p for p in pages}
        post_by_path = {_path(str(p.get("URL") or "")): p for p in posts}
        page_by_slug: dict[str, dict[str, Any]] = {}
        for page in pages:
            segs = _segs(str(page.get("URL") or ""))
            if segs and segs[-1] not in page_by_slug:
                page_by_slug[segs[-1]] = page

        # stub posts pointing at their chapter's page take the page's body
        targets_by_path = {**post_by_path, **page_by_path}
        grouped: dict[str, list[dict[str, Any]]] = {}
        cat_names: dict[str, str] = {}
        locked = 0
        for post in posts:
            slug = self._primary_category(post)
            if slug is None:
                continue
            if self._is_locked(post):
                locked += 1
                continue
            for term in (post.get("categories") or {}).values():
                if term.get("slug") == slug and term.get("name"):
                    cat_names.setdefault(slug, str(term["name"]))
            content = str(post.get("content") or "")
            item: dict[str, Any] = post
            if _word_count(content) < _LINK_STUB_WORDS:
                for href in _hrefs(content):
                    if urlparse(href).netloc not in ("", host):
                        continue
                    target = self._resolve_link_target(href, targets_by_path, page_by_slug)
                    if target is None or target is post:
                        continue
                    if _word_count(str(target.get("content") or "")) < _MIN_PAGE_CHAPTER_WORDS:
                        continue
                    post_num = _num_of(_title_of(post))
                    target_num = _num_of(_title_of(target))
                    if post_num is not None and target_num is not None and post_num != target_num:
                        continue
                    item = {
                        **target,
                        "categories": post.get("categories"),
                        "tags": post.get("tags"),
                    }
                    break
            if _word_count(str(item.get("content") or "")) < _MIN_WORDS:
                continue  # announcement/caption stub, not a chapter
            grouped.setdefault(slug, []).append(item)
        if locked:
            logger.info("Skipped %d locked post(s)", locked)

        top_pages = [
            p
            for p in pages
            if _path(str(p.get("URL") or "")) not in ("", "/")
            and len(_segs(str(p.get("URL") or ""))) == 1
        ]
        child_pages = [p for p in pages if len(_segs(str(p.get("URL") or ""))) >= 2]
        page_paths = {_path(str(p.get("URL") or "")) for p in pages}

        entries: dict[str, dict[str, Any]] = {}
        for slug, items in grouped.items():
            items.sort(key=lambda p: str(p.get("date") or ""))
            item_paths = {_path(str(p.get("URL") or "")) for p in items}
            index_page = self._match_index_page(top_pages, item_paths, slug)

            chapters: list[dict[str, Any]] = []
            for item in items:
                title = _title_of(item)
                _, num, clean_title = _parse_tail(title)
                chapters.append(
                    {
                        "title": clean_title,
                        "url": str(item.get("URL") or ""),
                        "date": str(item.get("date") or ""),
                        "kind": _kind_of(clean_title),
                        "num": num,
                        "words": _word_count(str(item.get("content") or "")),
                        "content": str(item.get("content") or ""),
                    }
                )
            if index_page is not None:
                self._merge_child_pages(chapters, index_page, child_pages, page_paths)
            chapters.sort(
                key=lambda c: (
                    c["date"],
                    c["num"] if c["num"] is not None else 0.0,
                    c["url"],
                )
            )

            prefixes = Counter(pre for pre in (_parse_tail(_title_of(p))[0] for p in items) if pre)
            prefix = prefixes.most_common(1)[0][0] if prefixes else ""
            cat_name = cat_names.get(slug, slug)

            page_title = _title_of(index_page) if index_page else ""
            title = page_title or prefix or cat_name
            first_line = ""
            if index_page is not None:
                page_lines = html_to_lines(
                    str(index_page.get("content") or ""),
                    block_tags=r"p|h\d|li|div|figure|figcaption|tr",
                )
                if page_lines and len(page_lines[0]) <= 160 and len(page_lines[0].split()) <= 25:
                    first_line = page_lines[0]

            all_names: list[str] = []
            for item in items:
                for name in self._term_names(item):
                    if name not in all_names:
                        all_names.append(name)
            is_adult = any(_ADULT_RE.search(n) for n in all_names)
            title_words = (
                set(_norm_words(title)) | set(_norm_words(prefix)) | set(_norm_words(first_line))
            )
            # the novel's own name filed as a tag/category (title, post-title
            # prefix or category name) is not a tag
            own_names = {tuple(_norm_words(x)) for x in (title, prefix, cat_name) if x}
            tags: list[str] = []
            alt_candidates: list[str] = []
            for name in all_names:
                if _BOILERPLATE_TAG_RE.match(name):
                    continue
                words = _norm_words(name)
                if not words or tuple(words) in own_names:
                    continue
                # title-like tags (original-title variants filed as tags)
                # belong in alternative titles, not the tag list;
                # single-word tags stay tags even when they echo the title
                if len(words) >= 3 or (len(words) >= 2 and set(words) <= title_words):
                    if len(name) <= 160:
                        alt_candidates.append(name)
                    continue
                if name not in tags:
                    tags.append(name)
            alt_titles: list[str] = []
            title_norm = _norm_words(title)
            for cand in [prefix, first_line, *alt_candidates]:
                if not cand or _norm_words(cand) == title_norm:
                    continue
                if not re.search(r"\w", cand, re.UNICODE):
                    continue
                if cand not in alt_titles:
                    alt_titles.append(cand)

            status: NovelStatus | None = None
            if index_page is not None:
                status = statuses.get(_path(str(index_page.get("URL") or "")))
            if status is None:
                status = statuses.get(f"/{slug}")

            entries[slug] = {
                "title": title,
                "url": str(index_page.get("URL") or "")
                if index_page
                else f"{self.home_url}category/{slug}/",
                "page_path": _path(str(index_page.get("URL") or "")) if index_page else "",
                "author": self._author_of(index_page) if index_page else "",
                "synopsis": self._synopsis_of(index_page, title) if index_page else "",
                "status": status.value if status else "",
                "tags": tags,
                "edition": "Original" if any(n.lower() == "original" for n in all_names) else "",
                "is_adult": is_adult,
                "has_mtl": bool(
                    index_page
                    and _MTL_PAGE_RE.search(_text(unescape(str(index_page.get("content") or ""))))
                ),
                "alt_titles": alt_titles,
                "chapters": chapters,
            }
        if len(entries) < 5:
            raise LNException(
                f"Implausibly small catalog from {self.home_url}: {len(entries)} novels"
            )
        self._groups_cache = entries
        return entries

    @staticmethod
    def _match_index_page(
        top_pages: list[dict[str, Any]], item_paths: set[str], slug: str
    ) -> dict[str, Any] | None:
        """The top-level page linking to most of the group's chapters
        (ties and the no-link fallback go to the page with the category's
        slug)."""
        best: dict[str, Any] | None = None
        best_score: tuple[int, int] = (-1, -1)
        for page in sorted(top_pages, key=lambda p: str(p.get("URL") or "")):
            linked = {_path(h) for h in _hrefs(str(page.get("content") or ""))}
            segs = _segs(str(page.get("URL") or ""))
            score = (len(item_paths & linked), 1 if segs and segs[-1] == slug else 0)
            if score > best_score:
                best, best_score = page, score
        if best is not None and best_score[0] > 0:
            return best
        return best if best is not None and best_score[1] else None

    @staticmethod
    def _merge_child_pages(
        chapters: list[dict[str, Any]],
        index_page: dict[str, Any],
        child_pages: list[dict[str, Any]],
        page_paths: set[str],
    ) -> None:
        """Full-text pages below the index page are chapters too (a novel
        whose chapters live as pages under its index); a page chapter wins
        over a post chapter with the same number only when longer."""
        base = _path(str(index_page.get("URL") or ""))
        for page in child_pages:
            ppath = _path(str(page.get("URL") or ""))
            if not ppath.startswith(base + "/"):
                continue
            if any(other != ppath and other.startswith(ppath + "/") for other in page_paths):
                continue  # container page, not a chapter
            content = str(page.get("content") or "")
            words = _word_count(content)
            if words < _MIN_PAGE_CHAPTER_WORDS:
                continue
            title = _title_of(page)
            _, num, clean_title = _parse_tail(title)
            entry = {
                "title": clean_title,
                "url": str(page.get("URL") or ""),
                "date": str(page.get("date") or ""),
                "kind": _kind_of(clean_title),
                "num": num,
                "words": words,
                "content": content,
            }
            if any(c["url"] == entry["url"] for c in chapters):
                continue
            replaced = False
            if num is not None:
                for i, chap in enumerate(chapters):
                    if chap["num"] == num:
                        if words > chap["words"]:
                            chapters[i] = entry
                        replaced = True
                        break
            if not replaced:
                chapters.append(entry)

    @staticmethod
    def _author_of(page: dict[str, Any] | None) -> str:
        if page is None:
            return ""
        for line in html_to_lines(
            str(page.get("content") or ""),
            block_tags=r"p|h\d|li|div|figure|figcaption|tr",
        ):
            m = _AUTHOR_RE.match(line)
            if not m:
                continue
            value = re.split(r"\s+Synopsis\b", m.group(1))[0]
            value = value.strip().rstrip("。").strip()
            if 0 < len(value) <= 200 and re.search(r"\w", value, re.UNICODE):
                return value
        return ""

    @staticmethod
    def _synopsis_of(page: dict[str, Any] | None, title: str) -> str:
        if page is None:
            return ""
        lines = html_to_lines(
            str(page.get("content") or ""),
            block_tags=r"p|h\d|li|div|figure|figcaption|tr",
        )
        start = 0
        inline = ""
        for i, line in enumerate(lines):
            m = _SYNOPSIS_LABEL_RE.search(line)
            if m:
                start = i + 1
                inline = m.group(1).strip()
                break
        else:
            for i, line in enumerate(lines):
                if _AUTHOR_RE.match(line):
                    start = i + 1
                    break
        out: list[str] = [inline] if inline else []
        for line in lines[start:]:
            if _SYNOPSIS_STOP_RE.match(line):
                break
            out.append(line)
        title_norm = _norm_words(title)
        while out and _norm_words(out[-1]) == title_norm:
            out.pop()
        return "\n".join(out).strip()

    # -- catalog -------------------------------------------------------- #

    def _catalog(self) -> list[dict[str, Any]]:
        entries = [e for e in self._groups().values() if not e["has_mtl"]]
        entries.sort(key=lambda e: str(e["title"]).lower())
        return entries

    def search(self, query: str) -> list[SearchResult]:
        words = _norm_words(query)
        if not words:
            return []
        results: list[SearchResult] = []
        for entry in self._catalog():
            haystack = _norm_words(" ".join([str(entry["title"]), *entry["alt_titles"]]))
            if all(w in haystack for w in words):
                results.append(
                    SearchResult(
                        title=str(entry["title"]),
                        url=str(entry["url"]),
                        info=f"{len(entry['chapters'])} chapters",
                    )
                )
        return results[:50]

    # -- novel ---------------------------------------------------------- #

    def _entry_for_url(self, url: str) -> dict[str, Any]:
        groups = self._groups()
        segs = _segs(url or "")
        if len(segs) >= 2 and segs[0] in ("category", "tag"):
            slug = segs[-1]
            if slug in groups:
                return groups[slug]
        path = _path(url or "")
        for entry in groups.values():
            if entry["page_path"] == path or any(
                _path(str(c["url"])) == path for c in entry["chapters"]
            ):
                return entry
        if segs and slugify(segs[-1]) in groups:
            return groups[slugify(segs[-1])]
        raise LNException(f"No novel for {self.novel_url}")

    def _read_novel(self, novel: Novel) -> None:
        entry = self._entry_for_url(self.novel_url)
        self.novel_title = str(entry["title"])
        if entry["author"]:
            self.novel_author = str(entry["author"])
        if entry["synopsis"]:
            self.novel_synopsis = str(entry["synopsis"])
        if entry["status"]:
            self.status = NovelStatus(str(entry["status"]))
        self.tags = list(entry["tags"])
        if entry["edition"]:
            self.novel_edition = str(entry["edition"])
        if entry["is_adult"]:
            novel.is_adult = True
        if entry["has_mtl"]:
            novel.has_mtl = True
            logger.info(
                "'%s' is labelled machine-translated on its index page; has_mtl set",
                self.novel_title,
            )
        for alt in entry["alt_titles"]:
            if _norm_words(str(alt)) != _norm_words(self.novel_title):
                self.alternative_titles.append(str(alt))

        self._bodies = {}
        for chapter in entry["chapters"]:
            url = str(chapter["url"])
            self._bodies[url] = str(chapter["content"])
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=str(chapter["title"]),
                    url=url,
                    volume=1,
                    kind=str(chapter["kind"]),
                )
            )
        if not self.chapters:
            raise LNException(f"No chapters for {self.novel_title}")
        self.volumes = [Volume(id=1)]
        logger.info("Found %d chapters for %s", len(self.chapters), self.novel_title)

    # -- chapter -------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        cached = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if cached:
            soup_cached = self.make_soup(cached)
            html = self.cleaner.extract_contents(soup_cached.body or soup_cached)
        else:
            html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        body = soup.body or soup
        _strip_nav(body)
        text = body.get_text(" ", strip=True)
        if _LOCKED_RE.search(text[:2000]):
            raise LNException(f"Locked chapter: {chapter.url}")
        if len(text.split()) < _MIN_WORDS and not body.find("img"):
            raise LNException(f"Chapter without a text body (image-only or stub): {chapter.url}")
        return "".join(str(c) for c in body.contents)
