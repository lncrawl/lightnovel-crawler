"""qxbluish.wordpress.com ("Ca_ctus27" / Qxbluish Translation): a
WordPress.com blog of fan translations (Chinese and Japanese web novels),
read through the public API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``): the blog host itself
answers the scraper with a browser-check challenge.

Novels are the blog's categories and chapters their posts, oldest first.
Fourteen categories hold full chapters; three more (PA, RE, YLLYMOM) hold
only stub posts, and "annoncements" is an announcement bucket. Stub posts
(under 250 words: every full chapter here is 579+ words) only announce a
chapter and link off-site — to foxaholic.com (a blocked source), to
wordexcerpt.com, to a Patreon post, or to isotls.com — so they are dropped
and logged, never stored as chapters; the novels they belonged to keep
honest gaps where those chapters are missing. Full posts filed only under
"Uncategorized" whose title prefix matches a categorised novel's prefix
(the Returning to '90s chapters 264-280) join that novel.

Titles: most categories are acronym codes ("RSS", "TFIP") whose post titles
carry the code ("RSS: Chapter 1"). The full title comes, in order, from the
novel's index page (matched by chapter-link overlap, globally: each page
goes to the category linking it most), from a "Title:" line in the earliest
post, from an all-caps phrase in the category's posts whose initials spell
the category code, and finally from the category name itself.

The Returning to '90s category mixes an earlier run (chapters 267-302,
some filed under Uncategorized) with a 2026 restart from chapter 1, so its
chapters are sorted by chapter number; the numbers between the restart
and the earlier run were never posted here and stay gaps.

Bodies keep the translator's notes but drop editor/proofreader credit
lines, the first-post metadata block, everything from the first promo
element onward (Patreon/read-ahead blocks, vote-poll and "novel's library"
banners, other novels' chapter lists), terminal "To be continue" markers
and the site hashtag watermark. The translation is human work: chapters
carry editor credits and T/N notes, and the site's Disclaimer page states
the translations are the translator's own non-official English versions.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, unquote, urlparse

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

_HOST = "qxbluish.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_API_V2 = "https://public-api.wordpress.com/wp/v2/sites/"
_FIELDS = "ID,title,URL,content,categories,tags,date"
_MAX_PAGES = 10
_MIN_WORDS = 250
_NON_NOVEL = re.compile(
    r"^(?:no-category|uncategorized|announcements?|annoncements)$", re.IGNORECASE
)
_BOILERPLATE_TAG = re.compile(
    r"^(?:novels?|web novels?|translations?|fiction|writing|books?|"
    r"chinese[ -]novels?|chinese|english|japanese|original|noevls?)$",
    re.IGNORECASE,
)
_CAPS_RUN = re.compile(r"[A-Z][A-Z'’\-]*(?:[ \t]+[A-Z][A-Z'’\-]*){2,}")
_TAIL_FRAG = re.compile(
    r"(?:\s*>>?\s*more chapters?\s*>*>?|\s*more chapters?\s*:\s*)$", re.IGNORECASE
)
# "BHWATP: Chapter 1", "JN/Chapter 1: ...", "FS: Chapter 1 : Introduction",
# "RSS: Prologue – The Switch", "Returning to ’90s – Chapter 267",
# "IFL Chapter 1", "MBF Chpater 1" (site typo).
_CODED_TITLE = re.compile(
    r"^[^:：/]{1,80}?[:：/]\s*((?:Chapter|Chpater|Prologue|Epilogue)\b.*)$",
    re.IGNORECASE,
)
_DASH_TITLE = re.compile(r"^.{1,80}?\s+[–—-]\s*((?:Chapter|Chpater)\b.*)$", re.IGNORECASE)
_SPACE_TITLE = re.compile(r"^\S+\s+((?:Chapter|Chpater)\b.*)$", re.IGNORECASE)
_CHAPTER_NUM = re.compile(r"(?:Chapter|Chpater)\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_PREFIX_SPLIT = re.compile(r"\b(?:Chapter|Chpater|Prologue|Epilogue)\b", re.IGNORECASE)
_HEADING = re.compile(r"^Chapter\s+\d+(?:\.\d+)?\b.{0,80}$", re.IGNORECASE)
_META_START = re.compile(r"^(?:Title|Author|Words Per Chapter|Synopsis)\s*[:：]", re.IGNORECASE)
_CREDIT_LINE = re.compile(
    r"^(?:"
    r"(?:edit(?:ed|or)?\s*b\s*y|proof\s*read\s*by|translated\s*by)"
    r"(?!['’]s?\s+note)\b[\s:：\"”'.]*"
    r"|"
    r"(?:edit(?:ed|or)?|proof\s*read)(?!['’]s?\s+note)\b\s*[:：\"”]+\s*"
    r")",
    re.IGNORECASE,
)
_TERMINAL = re.compile(r"^(?:end of chapters?\.?|to be continues?\.?|next update\b)", re.IGNORECASE)
# Promo trailers: Patreon begging, read-ahead offers, vote polls, the
# "novel's library" banner and other novels' chapter lists that follow.
_PROMO = re.compile(
    r"support (?:my|our) work on patreon|join now for exclusive|early access"
    r"|read ahead|chapters ahead|access to read these|advanced chapters?"
    r"|subscribe to tier|patrons? only|novel'?s library|vote poll|join to access"
    r"|click (?:here|below|if you want)|link here|for \d+\s*\$|bookmarking"
    r"|new updates of advanced|hosted at\b|poll\s*<",
    re.IGNORECASE,
)
_WATERMARK = re.compile(r"#\S*@qxbluishtranslation")
_TITLE_LINE = re.compile(r"^Title\s*[:：]\s*(.+)$", re.IGNORECASE)
_AUTHOR_LINE = re.compile(r"^Authors?\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_LINE = re.compile(r"^(?:Alternative Name|Another Title)\s*[:：]\s*(.+)$", re.IGNORECASE)
_STATUS_LINE = re.compile(r"^Status\s*[:：]\s*(.+)$", re.IGNORECASE)
_SYN_START = re.compile(r"^(?:Synopsis|Description)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_SYN_STOP = re.compile(
    r"^(?:Table of Contents|Public Release|Total Chapters|Raw Link|"
    r"Author\s*[:：]|Status\s*[:：]|Alternative Name\s*[:：]|Another Title\s*[:：]|"
    r"GUIDE ON\b|Release Schedule|PATREON PAGE|Cover Photo|"
    r"(?:Chapter|Prologue|Epilogue)\b)",
    re.IGNORECASE,
)
_UPLOAD = re.compile(
    r"^https://([^/]+)/(wp-content/uploads/.+)\.((?:jpe?g|png|webp))$", re.IGNORECASE
)
_BAD_IMG = re.compile(r"logo|icon|avatar|gravatar", re.IGNORECASE)
_SMALL_WORDS = {"a", "an", "and", "at", "in", "of", "on", "the", "to"}
_SYN_MAX = 4000


def _text(html: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|h\d|li|div|figure|tr)>", "\n", text, flags=re.IGNORECASE)
    return unescape(re.sub(r"<[^>]+>", " ", text))


def _lines(html: str) -> list[str]:
    return [line for x in _text(html).split("\n") if (line := " ".join(x.split()))]


def _word_count(html: str) -> int:
    return len(_text(html).split())


def _post_title(post: dict[str, Any]) -> str:
    raw = post.get("title") or ""
    if isinstance(raw, dict):
        raw = raw.get("rendered", "")
    return " ".join(unescape(str(raw)).split())


def _path(url: str) -> str:
    return (urlparse(url or "").path or "").rstrip("/")


def _slug_of(url: str) -> str:
    return unquote((url or "").rstrip("/").split("/")[-1]).lower()


def _prefix_of(title: str) -> str:
    """Title segment before the chapter keyword, separators stripped."""
    head = _PREFIX_SPLIT.split(title, maxsplit=1)[0]
    return " ".join(head.strip(" :：/–—-").split()).casefold()


def _clean_chapter_title(title: str) -> tuple[str, str]:
    """Strip the novel code/prefix from a post title; also give the kind."""
    for rx in (_CODED_TITLE, _DASH_TITLE, _SPACE_TITLE):
        m = rx.match(title)
        if m:
            title = m.group(1).strip()
            break
    title = re.sub(r"\s+([:：])\s*", r"\1 ", title)
    title = re.sub(r"^Chpater\b", "Chapter", title, flags=re.IGNORECASE)
    title = " ".join(title.split())
    m = re.match(r"^(prologue|epilogue)\b", title, re.IGNORECASE)
    return title, (m.group(1).lower() if m else "main")


def _num_of(title: str) -> float | None:
    m = _CHAPTER_NUM.search(title)
    return float(m.group(1)) if m else None


def _cover_url(src: str) -> str | None:
    """Index page image -> cover URL, via the WordPress.com image CDN
    (direct upload URLs on this host answer the browser check)."""
    clean = (src or "").split("?")[0]
    if _BAD_IMG.search(clean):
        return None
    m = _UPLOAD.match(clean)
    if m:
        return f"https://i0.wp.com/{m.group(1)}/{m.group(2)}.{m.group(3).lower()}?ssl=1"
    if re.search(r"\.(?:jpe?g|png|webp)$", clean, re.IGNORECASE):
        return clean
    return None


def _titlecase_caps(phrase: str) -> str:
    words = phrase.lower().split()
    return " ".join(w if i and w in _SMALL_WORDS else w.capitalize() for i, w in enumerate(words))


def _status_of(text: str | None) -> NovelStatus | None:
    if not text:
        return None
    t = text.lower()
    if "complet" in t or "finish" in t:
        return NovelStatus.completed
    if "hiatus" in t:
        return NovelStatus.hiatus
    if "drop" in t or "cancel" in t:
        return NovelStatus.cancelled
    if "ongoing" in t or "in progress" in t:
        return NovelStatus.ongoing
    return None


class QxbluishCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://qxbluish.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL
    adult_re = re.compile(r"\b(?:adult|r18)\b", re.IGNORECASE)

    _posts_cache: list[dict[str, Any]] | None
    _full_cache: list[dict[str, Any]] | None
    _pages_cache: list[dict[str, Any]] | None
    _assign_cache: dict[str, dict[str, Any]] | None
    _titles_cache: dict[str, str] | None
    _codes: dict[str, str]

    def initialize(self) -> None:
        super().initialize()
        self._posts_cache = None
        self._full_cache = None
        self._pages_cache = None
        self._assign_cache = None
        self._titles_cache = None
        self._codes = {}

    # -- post enumeration ------------------------------------------------ #

    def _fetch_posts(self) -> list[dict[str, Any]]:
        """Every post of the blog, oldest first (10 pages x 100)."""
        host = urlparse(self.home_url).netloc
        out: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        seen_handles: set[str] = set()
        handle: str | None = None
        for _ in range(_MAX_PAGES):
            url = f"{_API}{host}/posts/?number=100&order=ASC&fields={_FIELDS}"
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
            raise LNException(f"Post enumeration exceeds {_MAX_PAGES} pages")
        if not out:
            raise LNException(f"No posts at {self.home_url}")
        return out

    @staticmethod
    def _cats_of(post: dict[str, Any]) -> list[str]:
        return [
            str(c.get("slug") or "")
            for c in (post.get("categories") or {}).values()
            if c.get("slug")
        ]

    @staticmethod
    def _is_full(post: dict[str, Any]) -> bool:
        content = str(post.get("content") or "")
        return "post-password-form" in content or _word_count(content) >= _MIN_WORDS

    def _all_posts(self) -> list[dict[str, Any]]:
        """All posts, with full posts filed under the novel their title
        prefix belongs to (majority home per prefix), so misfiled and
        uncategorised chapters land in the right category."""
        if self._posts_cache is not None:
            return self._posts_cache
        posts = self._fetch_posts()
        full = [p for p in posts if self._is_full(p)]
        full_ids = {id(p) for p in full}

        # Majority home category per title prefix, from categorised full posts.
        prefix_slug_counts: dict[str, Counter[str]] = {}
        slug_term: dict[str, dict[str, Any]] = {}
        for post in full:
            cats = self._cats_of(post)
            novel = [c for c in cats if not _NON_NOVEL.match(c)]
            if not novel:
                continue
            title = _post_title(post)
            if len(_PREFIX_SPLIT.split(title, maxsplit=1)) < 2:
                continue
            prefix = _prefix_of(title)
            if not prefix:
                continue
            slug = novel[0]
            prefix_slug_counts.setdefault(prefix, Counter())[slug] += 1
            for term in (post.get("categories") or {}).values():
                if term.get("slug") == slug:
                    slug_term.setdefault(slug, term)

        prefix_home: dict[str, dict[str, Any]] = {}
        for prefix, counts in prefix_slug_counts.items():
            ranked = counts.most_common()
            if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
                continue  # ambiguous prefix
            slug = ranked[0][0]
            term = slug_term.get(slug)
            if term is not None:
                prefix_home[prefix] = term

        out: list[dict[str, Any]] = []
        reassigned = 0
        for post in posts:
            cats = self._cats_of(post)
            if id(post) in full_ids:
                title = _post_title(post)
                if len(_PREFIX_SPLIT.split(title, maxsplit=1)) >= 2:
                    term = prefix_home.get(_prefix_of(title))
                    if term is not None:
                        home_slug = str(term.get("slug") or "")
                        novel = [c for c in cats if not _NON_NOVEL.match(c)]
                        if novel and novel[0] != home_slug:
                            cats_dict = {
                                k: v
                                for k, v in (post.get("categories") or {}).items()
                                if str(v.get("slug") or "") != novel[0]
                            }
                            cats_dict[home_slug] = term
                            post = {**post, "categories": cats_dict}
                            reassigned += 1
                        elif not novel and cats and all(_NON_NOVEL.match(c) for c in cats):
                            post = {
                                **post,
                                "categories": {
                                    **(post.get("categories") or {}),
                                    home_slug: term,
                                },
                            }
                            reassigned += 1
            out.append(post)
        if reassigned:
            logger.info(
                "Filed %d full post(s) under their title-prefix home category",
                reassigned,
            )
        self._posts_cache = out
        return out

    def _posts(self) -> list[dict[str, Any]]:
        """Full posts only: stub announcements (off-site chapter pointers)
        are dropped, never stored as chapters."""
        cached: list[dict[str, Any]] | None = getattr(self, "_full_cache", None)
        if cached is None:
            all_posts = self._all_posts()
            cached = [p for p in all_posts if self._is_full(p)]
            dropped = len(all_posts) - len(cached)
            if dropped:
                logger.info(
                    "Dropped %d stub post(s) (announcements linking off-site chapters) at %s",
                    dropped,
                    self.home_url,
                )
            self._full_cache = cached
        return cached

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for term in (post.get("categories") or {}).values():
            slug = str(term.get("slug") or "")
            if slug and not _NON_NOVEL.match(slug):
                return unescape(str(term.get("name") or "")).strip() or None
        return None

    def _posts_of(self, slug: str) -> list[dict[str, Any]]:
        return [p for p in self._posts() if slug in self._cats_of(p)]

    # -- index pages ----------------------------------------------------- #

    def _pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            try:
                data = self.get_json(
                    f"{_API_V2}{_HOST}/pages?per_page=100&_fields=slug,title,link,content"
                )
                self._pages_cache = data if isinstance(data, list) else []
            except Exception as e:  # noqa: BLE001 -- metadata falls back to posts
                logger.info("Index pages unavailable: %s", e)
                self._pages_cache = []
        return self._pages_cache

    def _page_assignment(self) -> dict[str, dict[str, Any]]:
        """Category slug -> its index page: the page linking most of the
        category's chapters (each page goes to its strongest category)."""
        if self._assign_cache is not None:
            return self._assign_cache
        by_path = {_path(str(p.get("URL") or "")): p for p in self._posts()}
        best: dict[str, tuple[int, dict[str, Any]]] = {}
        for page in self._pages():
            content = str((page.get("content") or {}).get("rendered", ""))
            votes: Counter[str] = Counter()
            for href in re.findall(r'href="([^"]+)"', content):
                post = by_path.get(_path(href))
                if post is None:
                    continue
                for slug in self._cats_of(post):
                    if not _NON_NOVEL.match(slug):
                        votes[slug] += 1
            if not votes:
                continue
            top = max(votes.values())
            winners = [s for s, v in votes.items() if v == top]
            if len(winners) != 1:
                continue
            slug = winners[0]
            if slug not in best or top > best[slug][0]:
                best[slug] = (top, page)
        self._assign_cache = {slug: page for slug, (_, page) in best.items()}
        return self._assign_cache

    @staticmethod
    def _page_title(page: dict[str, Any]) -> str:
        raw = (page.get("title") or {}).get("rendered", "")
        return " ".join(unescape(str(raw)).split()).rstrip(".").strip()

    def _first_post_lines(self, slug: str) -> list[str]:
        posts = self._posts_of(slug)
        if not posts:
            return []
        return _lines(str(posts[0].get("content") or ""))

    def _derived_title(self, slug: str, fallback: str) -> str:
        if self._titles_cache is None:
            self._titles_cache = {}
        if slug in self._titles_cache:
            return self._titles_cache[slug]
        title = ""
        page = self._page_assignment().get(slug)
        if page is not None:
            title = self._page_title(page)
        if not title:
            for line in self._first_post_lines(slug):
                m = _TITLE_LINE.match(line)
                if m:
                    title = m.group(1).strip().rstrip(".").strip()
                    break
        if not title and re.fullmatch(r"[a-z]+", slug or ""):
            code = slug.upper()
            for post in self._all_posts():
                if slug not in self._cats_of(post):
                    continue
                for line in _text(str(post.get("content") or "")).split("\n"):
                    for run in _CAPS_RUN.findall(line):
                        words = run.split()
                        if len(words) != len(code):
                            continue
                        if "".join(w[0] for w in words).upper() == code:
                            title = _titlecase_caps(run)
                            break
                    if title:
                        break
                if title:
                    break
            if not title:
                # second pass: drop exactly one small word (e.g. AND) from the
                # caps run; accept only a title that occurs uniquely across all posts
                candidates: list[str] = []
                for post in self._all_posts():
                    for line in _text(str(post.get("content") or "")).split("\n"):
                        for run in _CAPS_RUN.findall(line):
                            words = run.split()
                            for i, word in enumerate(words):
                                if word.lower() not in _SMALL_WORDS:
                                    continue
                                remaining = words[:i] + words[i + 1 :]
                                if len(remaining) != len(code):
                                    continue
                                if "".join(w[0] for w in remaining).upper() == code:
                                    candidates.append(run)
                unique = list(dict.fromkeys(candidates))
                if len(unique) == 1:
                    title = _titlecase_caps(unique[0])
        if not title:
            title = fallback
        self._titles_cache[slug] = title
        return title

    # -- catalog --------------------------------------------------------- #

    def _menu_pages(self) -> dict[str, str]:
        """Novels are listed at their category URLs (the blog host itself
        answers the scraper with a browser check, so no home-page walk)."""
        return {}

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str | None:
        return f"{self.home_url}category/{cat['slug']}/"

    def _chapter_count(self, slug: str) -> int:
        """Full-story posts of a category, duplicate chapter numbers once."""
        seen: set[tuple[str, float | None, str]] = set()
        n = 0
        for post in self._posts_of(slug):
            clean, kind = _clean_chapter_title(_post_title(post))
            num = _num_of(clean)
            key = (kind, num, " ".join(clean.casefold().split()))
            if num is not None and key in seen:
                continue
            seen.add(key)
            n += 1
        return n

    def _catalog(self) -> list[SearchResult]:
        results = super()._catalog()
        out: list[SearchResult] = []
        codes: dict[str, str] = {}
        for result in results:
            slug = _slug_of(result.url)
            n = self._chapter_count(slug)
            if not n:
                continue  # stub-only category: no full chapters to read
            result.title = self._derived_title(slug, result.title)
            result.info = f"{n} chapters"
            codes[result.url] = slug
            out.append(result)
        self._codes = codes
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [
            r
            for r in self._catalog()
            if all(t in r.title.lower() or t == self._codes.get(r.url, "").lower() for t in terms)
        ][:50]

    # -- novel info ------------------------------------------------------ #

    def _resolve_index_url(self) -> bool:
        """An index page URL (``.../<slug>/``) -> its category URL."""
        if self._novel_term():
            return False
        slug = _slug_of(self.novel_url)
        for cat_slug, page in self._page_assignment().items():
            if str(page.get("slug") or "").lower() == slug:
                self.novel_url = f"{self.home_url}category/{cat_slug}/"
                return True
        return False

    @staticmethod
    def _synopsis_of(lines: list[str], page_title: str) -> str:
        start: int | None = None
        inline = ""
        for i, line in enumerate(lines):
            m = _SYN_START.match(line)
            if m:
                start = i + 1
                inline = m.group(1).strip()
                break
        if start is None:
            start = 0
            for i, line in enumerate(lines):
                if _AUTHOR_LINE.match(line):
                    start = i + 1
                    break
            while start < len(lines) and _ALT_LINE.match(lines[start]):
                start += 1
            if start < len(lines) and lines[start].casefold() == page_title.casefold():
                start += 1
        syn: list[str] = [inline] if inline else []
        for line in lines[start:]:
            if _SYN_STOP.match(line):
                break
            syn.append(line)
        return "\n\n".join(syn).strip()[:_SYN_MAX]

    def _apply_page_meta(self, page: dict[str, Any]) -> None:
        lines = _lines(str((page.get("content") or {}).get("rendered", "")))
        for line in lines:
            m = _AUTHOR_LINE.match(line)
            if m:
                self.novel_author = m.group(1).strip()
                break
        for line in lines:
            m = _ALT_LINE.match(line)
            if m:
                alt = m.group(1).strip()
                if alt and alt.casefold() != self.novel_title.casefold():
                    self.alternative_titles.append(alt)
        for line in lines:
            m = _STATUS_LINE.match(line)
            if m:
                status = _status_of(m.group(1))
                if status is not None:
                    self.status = status
                break
        synopsis = self._synopsis_of(lines, self._page_title(page))
        if synopsis:
            self.novel_synopsis = synopsis
        content = str((page.get("content") or {}).get("rendered", ""))
        for src in re.findall(r'<img[^>]+src="([^"]+)"', content):
            cover = _cover_url(src)
            if cover:
                self.novel_cover = cover
                break

    def _apply_first_post_meta(self, slug: str) -> None:
        """Author/synopsis from the "Title:/Author:/Synopsis:" block some
        novels prefix to their first chapter (no index page)."""
        lines = self._first_post_lines(slug)
        if not lines:
            return
        for line in lines:
            m = _AUTHOR_LINE.match(line)
            if m:
                self.novel_author = m.group(1).strip()
                break
        syn: list[str] = []
        in_syn = False
        for line in lines:
            if not in_syn:
                m = re.match(r"^Synopsis\s*[:：]\s*(.*)$", line, re.IGNORECASE)
                if m:
                    in_syn = True
                    if m.group(1).strip():
                        syn.append(m.group(1).strip())
                continue
            if _HEADING.match(line) or _CREDIT_LINE.match(line):
                break
            syn.append(line)
        text = "\n\n".join(syn).strip()
        if text:
            self.novel_synopsis = text[:_SYN_MAX]

    def _read_novel(self, novel: Novel) -> None:
        self._resolve_index_url()
        super()._read_novel(novel)
        term = self._novel_term()
        slug = unquote(term.split("=", 1)[1]).lower() if term else _slug_of(self.novel_url)
        cat_name = self.novel_title

        seen: set[tuple[str, float | None, str]] = set()
        kept = []
        dupes = 0
        for chapter in self.chapters:
            title, kind = _clean_chapter_title(" ".join(chapter.title.split()))
            chapter.title = title
            chapter.update(kind=kind)
            num = _num_of(title)
            key = (kind, num, " ".join(title.casefold().split()))
            if num is not None and key in seen:
                dupes += 1
                continue
            seen.add(key)
            kept.append(chapter)
        if dupes:
            logger.info("Dropped %d duplicate chapter(s) of %s", dupes, self.novel_url)
        kept.sort(key=lambda c: n if (n := _num_of(c.title)) is not None else -1.0)
        self.chapters[:] = kept
        for i, chapter in enumerate(self.chapters, 1):
            chapter.id = i

        title = self._derived_title(slug, cat_name)
        if title:
            self.novel_title = title
        if (
            cat_name
            and len(cat_name.split()) >= 2
            and cat_name.casefold() != self.novel_title.casefold()
            and not cat_name.isupper()
        ):
            self.alternative_titles.append(cat_name)

        page = self._page_assignment().get(slug)
        if page is not None:
            self._apply_page_meta(page)
        else:
            self._apply_first_post_meta(slug)

        own = {self.novel_title.casefold(), cat_name.casefold(), slug.casefold()}
        tags: list[str] = []
        for post in self._posts_of(slug):
            for term_ in (post.get("tags") or {}).values():
                name = unescape(str(term_.get("name") or "")).strip()
                if (
                    not name
                    or "#" in name
                    or len(name.split()) > 4
                    or name.casefold() in own
                    or _BOILERPLATE_TAG.match(name)
                ):
                    continue
                if name not in tags:
                    tags.append(name)
        if tags:
            self.tags = tags
        logger.info("Found %d chapters for %s", len(self.chapters), self.novel_title)

    # -- chapter body ---------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        html = _WATERMARK.sub("", html)
        soup = self.make_soup(html)
        body = soup.body or soup
        for string in cast(Tag, body.tag).find_all(string=True):
            trimmed = _TAIL_FRAG.sub("", str(string))
            if trimmed != str(string):
                string.replace_with(trimmed)
        els = [
            el
            for el in body.find_all(
                ["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote"]
            )
            if el.parent
        ]
        seen_content = False
        cut = False
        in_meta = False
        for el in els:
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                el.decompose()
                continue
            if cut:
                el.decompose()
                continue
            if in_meta:
                if _HEADING.match(text) and len(text) <= 120:
                    el.decompose()
                    in_meta = False
                    seen_content = True
                    continue
                if len(text) > 400:
                    in_meta = False  # no heading found; keep the text
                else:
                    el.decompose()
                    continue
            if not seen_content and _META_START.match(text):
                in_meta = True
                el.decompose()
                continue
            if _PROMO.search(text):
                if seen_content:
                    cut = True
                el.decompose()
                continue
            if len(text) <= 90 and (_CREDIT_LINE.match(text) or _TERMINAL.match(text)):
                el.decompose()
                if _TERMINAL.match(text):
                    cut = True
                continue
            if not seen_content and len(text) <= 90 and _HEADING.match(text):
                el.decompose()
                seen_content = True
                continue
            seen_content = True
        return "".join(str(c) for c in body.contents)
