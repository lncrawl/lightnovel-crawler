"""oniichanyamete.moe (Oniichanyamete, also oniichanyamete.wordpress.com) — a
WordPress.com blog of fan translations of Japanese web novels, read through
the public API (``WordPressComBlogTemplate``). The mapped domain is the
canonical host (the API serves the same posts under either host and every
post URL is on the mapped domain), so it comes first in ``base_url``.

Each novel is a WordPress category of dated posts, listed at its category
URL. Non-novel buckets (the language label ``english-original`` dual-tagged
on two novels, the subtitle/lyrics buckets) are dropped by slug pattern and
a chapter post is told from announcement stubs by its title marker or, when
the post body is at hand, by its length: a real chapter carries at least
250 words, which drops the short announcements filed under novel
categories. Two categories are manga (every post image pages with a few
dozen words, tagged ``manga``), dropped generically — per post by its
``manga`` tag or "(Manga)" title, and as a category when at least half its
posts are manga-marked — so the untagged last manga chapter of one of them
never forms a novel either.

Posts filed only under ``Uncategorized`` (224 of them, mostly
announcements) are read by title: ``"<Novel> – <Chapter descriptor>"``
splits into a novel prefix and a chapter descriptor. A prefix that the
categorized posts of one novel use themselves ("Reika-sama" under Kenkyo
Kenjitsu, the full title under Vampire Nap, "Debt Girl") is learned from
the posts and those orphan chapters join that novel's list in date order;
a prefix no category uses stands alone as its own novel under a
synthesized ``novel/<slug>/`` URL, listed only with at least two chapters
(singletons are one-off posts, not novels). The same learned mapping keeps
the manga orphan posts (prefix of a manga category) out.

Each novel's index page (matched generically by slug/title tokens, never
by a stored list) supplies the real title, author, translators, editors,
synopsis, status where stated, and cover, over the category-name defaults.

MTL: no post, category or tag on the site labels any novel machine
translated, the index pages credit named human translators and
proofreaders, and a full scan of every post body at implementation time
found no ``DISCLOSURE_RE`` declaration; the translator's own posts argue
against MTL continuations by others. A chapter body declaring MTL would
still set ``is_mtl`` generically. No post is password-protected or
paywalled. The leading FAQ/Discord/wiki boilerplate injected into many
posts and the trailing Previous/Next navigation lines are cut from
bodies; translator and author notes stay.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.templates.wordpress_com import DISCLOSURE_RE, WordPressComBlogTemplate
from lncrawl.utils.source_tools import html_to_lines


def _squash_html_text(text: Any) -> str:
    """Decode HTML entities, then collapse every whitespace run to one space."""
    return " ".join(unescape(str(text or "")).split())


logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_LIGHT_FIELDS = "ID,title,URL,slug,date,categories,tags"
_PAGE_FIELDS = "ID,title,URL,slug,date"
_POST_FIELDS = "ID,title,URL,slug,date,content,categories,tags"
_MAX_LIGHT_PAGES = 20
_MAX_PAGE_PAGES = 5
_MIN_CHAPTER_WORDS = 250
_MIN_FALLBACK_CHAPTERS = 2
# Buckets that are not novels: the default bucket, a language label
# dual-tagged on real novels, and media buckets (subs, lyrics).
_NON_NOVEL_RE = re.compile(
    r"^(?:uncategorized|no-category|english-original|apparently|subs"
    r"|lyric-translations|short-stories)$",
    re.IGNORECASE,
)
# Announcement-shaped titles: never chapters, unless they also carry a
# chapter marker ("Chapter 5 status" style posts are tested by length).
_GENERIC_TITLE_RE = re.compile(
    r"^(?:announcements?|status|reviews?|polls?|important|read me)\b"
    r"|–\s*read me$|author[’']?s memo|character appearance"
    r"|cover illustration|interviews?\b|\bpaywall\b",
    re.IGNORECASE,
)
_MANGA_TITLE_RE = re.compile(r"\(manga\)", re.IGNORECASE)
# Chapter markers across the site's title styles: "Chapter 12", "<Novel> – 001",
# "01 – <title>", "Debt Girl 01", "... Chronicles 240", "Idle Talk (19.5)",
# "<Novel> 01 – <title>" / "<Novel> 01: <title>", "<Novel> 1-1", "... SS: ...",
# "... Teaser – ...", "... (Part 4)".
_CHAPTER_MARKER_RE = re.compile(
    r"\bChapter\s*\d|\bCh\.?\s*\d|\bPrologue\b|\bEpilogue\b|\bInterlude\b"
    r"|\bAfterstory\b|\bSide\s+Story\b|\bShort\s+Story\b|\bIdle\s+Talk\b"
    r"|[–—]\s*\d{1,4}\b|^\d{1,4}\s*[–—-]|\d+\.\d+\)\s*$"
    r"|\b\d{1,4}\s*[–—:\-]\s|\bSS\s*:|\bTeaser\s*[–—-]|\bPart\s*\d+"
    r"|(?:\s[A-Za-z]?\d{1,4}|[A-Za-z]\d{1,4})\s*$|\s\d+-\d+\s*$",
    re.IGNORECASE,
)
_SPLIT_RE = re.compile(r"\s+[–—-]\s+")
_DESC_RE = re.compile(
    r"^(?:Chapter\s*\d|Ch\.?\s*\d|Prologue\b|Epilogue\b|Interlude\b"
    r"|Afterstory\b|Side\s+Story\b|\d{1,4}\b)",
    re.IGNORECASE,
)
# Title cleaning: drop a novel/arc prefix before a chapter marker, and a
# bare "Chapter N" tail's version suffix.
_DASH_PREFIX_RE = re.compile(
    r"^(?!\d).*?\s*[–—-]\s*"
    r"(?=(?:Chapter\s*\d|Ch\.?\s*\d|Prologue\b|Epilogue\b|Interlude\b"
    r"|Afterstory\b|Side\s+Story\b|\d{1,4}\b))",
    re.IGNORECASE,
)
_CHAPTER_TAIL_RE = re.compile(r"^[A-Za-z][^–—-]{0,60}?\s+(Chapter\s*\d.*)$")
_VERSION_RE = re.compile(r"\s+(?:ver\.?|v)\s*\d+(?:\.\d+)?\s*$", re.IGNORECASE)
_KIND_RES = (
    ("prologue", re.compile(r"\bPrologue\b", re.IGNORECASE)),
    ("epilogue", re.compile(r"\bEpilogue\b", re.IGNORECASE)),
    (
        "side",
        re.compile(
            r"\b(?:Side\s+Story|Afterstory|Interlude|Idle\s+Talk|Side\s+Chapter)\b",
            re.IGNORECASE,
        ),
    ),
)
# Index-page header/synopsis parsing.
_BYLINE_RE = re.compile(r"^(?:by|written by|author)\b\s*[:：]?\s*(.+)$", re.IGNORECASE)
_TRANS_RE = re.compile(r"^Translat(?:or|ions?)\s*[:：]\s*(.+)$", re.IGNORECASE)
_EDIT_RE = re.compile(r"^(?:Editing|Editor|TL Checker)\s*[:：]\s*(.+)$", re.IGNORECASE)
_HEADER_RE = re.compile(
    r"^(?:by|written by|author)\b|^Translat(?:or|ions?)\s*[:：]"
    r"|^Proofreading\s*[:：]|^Editing\s*[:：]|^Editor\s*[:：]|^TL Checker\s*[:：]"
    r"|^Raw\s*[:：]|^Amazon Description\s*:?\s*$|^<",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:Novel Adaptation|Character Profile|Character Data|Translator[’']s Note"
    r"|Contents?$|Chapter list:|We want you!|Enlist in|Join us|Join your"
    r"|Think of it as|E-Book here|Support \S+-sensei|Bold comes with"
    r"|\(Warning|Warning:)"
    r"|^(?:Chapter\s+\d+|\d+\s*[–—-]|\d{1,4}$|Part\s+\d+$"
    r"|Year\s+(?:One|Two|Three|Four)\b|Arc\s+.{1,40}:$|【|Prologue$|Epilogue$)"
    r"|translation here\.?\s*$",
    re.IGNORECASE,
)
_STATUS_LINE_RE = re.compile(
    r"^This project is (completed|ongoing|hiatus|dropped)\b", re.IGNORECASE
)
_STATUS_WORD_RE = re.compile(
    r"^Status\s*[:：]\s*(Completed|Ongoing|Hiatus|Cancelled|Dropped)\b", re.IGNORECASE
)
_CJK_RE = re.compile(r"[⺀-䶿一-鿿豈-﫿＀-￯　-〿]")
# Boilerplate injected at the head of many posts (FAQ pointer, Discord
# invite, wiki contribution links), matched on leading paragraphs only.
# Unanchored: invites also appear mid-paragraph, after a short note, or
# with extra sentences after the invite (links alone leave "join us here").
_LEADING_BOILER_RE = re.compile(
    r"check the FAQ first|If it[’']s not on there, please feel free and ask"
    r"|Join the .+ on discord|join (?:my|the) discord|join us here"
    r"|discord\.gg/\S+|Please contribute:.*(?:wikia|wiki)"
    r"|thank you to .+editing the wiki",
    re.IGNORECASE,
)
_NAV_WORDS = {
    "previous",
    "next",
    "prev",
    "toc",
    "index",
    "chapter",
    "home",
    "imouto",
    "extra",
    "end",
}
_STOP_TOKENS = {
    "the",
    "a",
    "an",
    "of",
    "in",
    "to",
    "and",
    "was",
    "with",
    "from",
    "for",
    "on",
}


def _title(post: dict[str, Any]) -> str:
    return _squash_html_text(str(post.get("title") or ""))


def _tag_slugs(post: dict[str, Any]) -> set[str]:
    return {
        str(t.get("slug") or "") for t in (post.get("tags") or {}).values() if isinstance(t, dict)
    }


def _words(content: str | None) -> int | None:
    if content is None:
        return None
    return len(re.sub(r"<[^>]+>", " ", content).split())


def _latin(value: str) -> str:
    value = _CJK_RE.sub(" ", value)
    value = re.sub(r"\([^()]*\)", " ", value)
    return " ".join(value.split()).strip(" /-–—:").strip()


def _names(value: str) -> list[str]:
    out = []
    for part in value.split(","):
        part = part.strip()
        part = re.sub(r"^\d+(?:~\d*)?\s*(?:onwards\s+)?", "", part, flags=re.IGNORECASE)
        part = re.sub(r"\s+onwards\s*$", "", part, flags=re.IGNORECASE).strip(" .")
        if part and re.search(r"[A-Za-z]{2}", part):
            out.append(part)
    return out


def _norm_slug(value: str) -> str:
    return slugify(value or "").replace("-", "").replace("_", "")


def _tokens(value: str) -> set[str]:
    return {t for t in slugify(value or "").split("-") if t and t not in _STOP_TOKENS}


def _suffix_token(value: str) -> str:
    toks = [t for t in slugify(value or "").split("-") if t and t not in _STOP_TOKENS]
    return toks[-1] if toks else ""


def _page_suffixes(page: dict[str, Any]) -> set[str]:
    return {
        tok
        for tok in (
            _suffix_token(str(page.get("slug") or "")),
            _suffix_token(_title(page)),
        )
        if tok
    }


def _page_score(
    cn: str,
    nm: str,
    ctoks: set[str],
    novel_suffix: str,
    page: dict[str, Any],
    suffix_counts: Counter[str],
) -> tuple[int, int, str]:
    """Token score of one index page for a novel (ident slug + name)."""
    ps = _norm_slug(str(page.get("slug") or ""))
    pt = _norm_slug(_title(page))
    score = 0
    if ps in (cn, nm) or pt in (cn, nm):
        score = 10
    elif len(cn) >= 4 and (ps.startswith(cn) or cn.startswith(ps)):
        score = 6
    ptoks = _tokens(f"{page.get('slug') or ''} {_title(page)}")
    overlap = len(ctoks & ptoks)
    score += overlap
    # Containment ("Kunoichi" inside "The Pseudo-Kunoichi from Another
    # World") and a shared distinctive suffix token ("... Oniisama" /
    # "Sorry, Oniisama") each count as a match on their own; boosting to
    # 6+overlap keeps an exact slug/title hit (10+overlap) ahead of them.
    if ctoks and ctoks.issubset(ptoks):
        score = max(score, 6 + overlap)
    if (
        len(novel_suffix) >= 4
        and suffix_counts.get(novel_suffix, 0) == 1
        and novel_suffix in _page_suffixes(page)
    ):
        score = max(score, 6 + overlap)
    return score, overlap, ps


def _split_title(title: str) -> tuple[str, str | None]:
    """("<Novel>", "<descriptor>") split at the first spaced dash."""
    m = _SPLIT_RE.search(title or "")
    if not m:
        return title or "", None
    return title[: m.start()].strip(), title[m.end() :].strip()


def _clean_chapter_title(raw: str) -> str:
    text = _squash_html_text(raw)
    m = _DASH_PREFIX_RE.match(text)
    if m and not re.search(r"\d\s*$", text[: m.end()]):
        text = text[m.end() :].strip()
    else:
        m = _CHAPTER_TAIL_RE.match(text)
        if m:
            text = m.group(1).strip()
    return _VERSION_RE.sub("", text).strip()


def _is_nav_only(text: str) -> bool:
    low = text.lower()
    if len(low) > 140:
        return False
    if (
        re.search(r"previous\s+chapter", low)
        and re.search(r"next\s+chapter", low)
        and re.fullmatch(r"[\[\]<>|/\s\w!*.-]*", low)
    ):
        return True
    toks = re.findall(r"[a-z]+", low)
    return bool(toks) and all(t in _NAV_WORDS for t in toks)


class OniichanYameteCrawler(WordPressComBlogTemplate):
    base_url = [
        "https://oniichanyamete.moe/",
        "https://oniichanyamete.wordpress.com/",
    ]
    language = "en"
    can_search = True

    _light: list[dict[str, Any]] | None
    _pages: list[dict[str, Any]] | None
    _post_cache: dict[str, dict[str, Any]]
    _cat_names: dict[str, str]
    _manga_cats: set[str]
    _learned: dict[str, str]
    _direct: dict[str, str]
    _extras: dict[str, list[dict[str, Any]]]
    _fallback: dict[str, dict[str, Any]]
    _catalog_cache: list[SearchResult] | None

    def initialize(self) -> None:
        super().initialize()
        self._light = None
        self._pages = None
        self._post_cache = {}
        self._cat_names = {}
        self._manga_cats = set()
        self._learned = {}
        self._direct = {}
        self._extras = {}
        self._fallback = {}
        self._catalog_cache = None

    # -- enumeration -------------------------------------------------------- #

    def _enumerate(self, *, type_page: bool, fields: str, max_pages: int) -> list[dict[str, Any]]:
        host = urlparse(self.home_url).netloc
        kind = "type=page&" if type_page else ""
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(max_pages):
            url = f"{_API}{host}/posts/?{kind}number=100&order=ASC&fields={fields}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped listing after %d pages of %s (type_page=%s)",
                max_pages,
                host,
                type_page,
            )
        return out

    def _light_posts(self) -> list[dict[str, Any]]:
        """Every post's titles/categories/tags (no bodies), oldest first."""
        if self._light is None:
            self._light = self._enumerate(
                type_page=False, fields=_LIGHT_FIELDS, max_pages=_MAX_LIGHT_PAGES
            )
        return self._light

    def _pages_light(self) -> list[dict[str, Any]]:
        if self._pages is None:
            self._pages = self._enumerate(
                type_page=True, fields=_PAGE_FIELDS, max_pages=_MAX_PAGE_PAGES
            )
        return self._pages

    def _post_by_slug(self, slug: str) -> dict[str, Any]:
        if slug in self._post_cache:
            return self._post_cache[slug]
        host = urlparse(self.home_url).netloc
        data = self.get_json(
            f"{_API}{host}/posts/slug:{quote(slug, safe='')}?fields={_POST_FIELDS}"
        )
        item = data if isinstance(data, dict) else {}
        self._post_cache[slug] = item
        return item

    # -- classification ----------------------------------------------------- #

    @staticmethod
    def _is_manga_post(post: dict[str, Any]) -> bool:
        return "manga" in _tag_slugs(post) or bool(_MANGA_TITLE_RE.search(_title(post)))

    @staticmethod
    def _is_chapter_title(post: dict[str, Any]) -> bool:
        title = _title(post)
        if not title or OniichanYameteCrawler._is_manga_post(post):
            return False
        if _GENERIC_TITLE_RE.search(title) and not re.search(
            r"\bChapter\s*\d", title, re.IGNORECASE
        ):
            return False
        return bool(_CHAPTER_MARKER_RE.search(title))

    @staticmethod
    def _candidate_cats(post: dict[str, Any]) -> list[tuple[str, str]]:
        out = []
        for t in (post.get("categories") or {}).values():
            if not isinstance(t, dict):
                continue
            slug = str(t.get("slug") or "")
            if slug and not _NON_NOVEL_RE.match(slug):
                out.append((slug, _squash_html_text(str(t.get("name") or ""))))
        return out

    def _is_chapter_full(self, post: dict[str, Any]) -> bool:
        """Chapter test with the body at hand: length drops stubs/manga."""
        if self._is_manga_post(post):
            return False
        title = _title(post)
        if _GENERIC_TITLE_RE.search(title) and not re.search(
            r"\bChapter\s*\d", title, re.IGNORECASE
        ):
            return False
        words = _words(post.get("content"))
        return words is None or words >= _MIN_CHAPTER_WORDS

    def _ensure_index(self) -> None:
        """Category names, manga categories, prefix map and fallback groups."""
        if self._cat_names:
            return
        light = self._light_posts()
        totals: Counter[str] = Counter()
        manga: Counter[str] = Counter()
        for post in light:
            for slug, name in self._candidate_cats(post):
                self._cat_names.setdefault(slug, name)
                totals[slug] += 1
                if self._is_manga_post(post):
                    manga[slug] += 1
            for t in (post.get("categories") or {}).values():
                if isinstance(t, dict) and t.get("slug"):
                    self._cat_names.setdefault(
                        str(t["slug"]), _squash_html_text(str(t.get("name") or ""))
                    )
        self._manga_cats = {slug for slug, n in totals.items() if n and manga[slug] * 2 >= n}
        # Direct prefix->category by slug/name equality.
        for slug, name in self._cat_names.items():
            if _NON_NOVEL_RE.match(slug) or slug in self._manga_cats:
                continue
            self._direct.setdefault(slugify(slug), slug)
            self._direct.setdefault(slugify(name), slug)
        # Learned prefix->category: the prefix categorized posts themselves
        # use. Prefixes their manga-category posts use are collected too, so
        # that manga's orphan posts join nothing below.
        votes: dict[str, Counter[str]] = defaultdict(Counter)
        manga_votes: dict[str, Counter[str]] = defaultdict(Counter)
        for post in light:
            if not self._is_chapter_title(post):
                continue
            prefix, desc = _split_title(_title(post))
            if desc is None or not _DESC_RE.match(desc):
                continue
            if not re.search(r"[A-Za-z]", prefix):
                continue
            for slug, _n in self._candidate_cats(post):
                target = manga_votes if slug in self._manga_cats else votes
                target[slugify(prefix)][slug] += 1
        for pslug, counter in votes.items():
            top, n = counter.most_common(1)[0]
            if sum(counter.values()) >= 2 and n * 2 > sum(counter.values()):
                self._learned[pslug] = top
        manga_prefixes = set(manga_votes)
        # Fallbacks: uncategorized chapter posts join their mapped category
        # or stand alone.
        for post in light:
            if self._candidate_cats(post) or not self._is_chapter_title(post):
                continue
            prefix, desc = _split_title(_title(post))
            if desc is None or not _DESC_RE.match(desc):
                continue
            if not re.search(r"[A-Za-z]", prefix):
                continue
            pslug = slugify(prefix)
            if pslug in manga_prefixes:
                continue
            mapped = self._learned.get(pslug) or self._direct.get(pslug)
            if mapped:
                self._extras.setdefault(mapped, []).append(post)
            else:
                group = self._fallback.setdefault(pslug, {"name": prefix, "posts": []})
                group["posts"].append(post)

    # -- catalog ------------------------------------------------------------ #

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        self._ensure_index()
        counts: Counter[str] = Counter()
        for post in self._light_posts():
            if not self._is_chapter_title(post):
                continue
            cats = [s for s, _n in self._candidate_cats(post) if s not in self._manga_cats]
            if cats:
                for slug in cats:
                    counts[slug] += 1
                continue
            prefix, desc = _split_title(_title(post))
            if desc is None or not _DESC_RE.match(desc):
                continue
            if not re.search(r"[A-Za-z]", prefix):
                continue
            pslug = slugify(prefix)
            mapped = self._learned.get(pslug) or self._direct.get(pslug)
            if mapped and mapped not in self._manga_cats:
                counts[mapped] += 1
        out = [
            SearchResult(
                title=self._cat_names.get(slug, slug),
                url=f"{self.home_url}category/{quote(slug, safe='')}/",
                info=f"{counts[slug]} chapters",
            )
            for slug in counts
        ]
        for pslug, group in self._fallback.items():
            if len(group["posts"]) >= _MIN_FALLBACK_CHAPTERS:
                out.append(
                    SearchResult(
                        title=str(group["name"]),
                        url=f"{self.home_url}novel/{pslug}/",
                        info=f"{len(group['posts'])} chapters",
                    )
                )
        # Orphan chapters merged into a category count toward it above;
        # standalone groups with a single post are not listed.
        out.sort(key=lambda r: r.title.lower())
        self._catalog_cache = out
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel -------------------------------------------------------------- #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """Novel name of a chapter post, or None outside chapters.

        Categorized posts take their category name; uncategorized posts
        take their title prefix, mapped to the category that uses that
        prefix when one is learned.
        """
        self._ensure_index()
        title = _title(post)
        if not title or self._is_manga_post(post):
            return None
        all_cats = self._candidate_cats(post)
        cats = [(s, n) for s, n in all_cats if s not in self._manga_cats]
        if all_cats and not cats:
            return None  # only manga categories: not a novel chapter
        if cats:
            if not self._is_chapter_full(post):
                return None
            segs = [unquote(s) for s in urlparse(self.novel_url or "").path.split("/") if s]
            want = segs[-1] if len(segs) >= 2 and segs[-2] == "category" else ""
            for slug, name in cats:
                if want and slug == want:
                    return name
            return cats[0][1]
        prefix, desc = _split_title(title)
        if desc is None or not _DESC_RE.match(desc):
            return None
        if not re.search(r"[A-Za-z]", prefix):
            return None
        if not self._is_chapter_full(post):
            return None
        pslug = slugify(prefix)
        mapped = self._learned.get(pslug) or self._direct.get(pslug)
        if mapped:
            name = self._cat_names.get(mapped, mapped)
            if slugify(name) == slugify(mapped):
                return name
            # WordPress slugs a straight-apostrophe name by joining it
            # ("I'm ..." -> "im-..."), slugify() by splitting it
            # ("i-m-..."); the template then cannot match this orphan to
            # the category URL. The curly apostrophe slugifies joined.
            curly = name.replace("'", "’")
            if slugify(curly) == slugify(mapped):
                return curly
            return mapped.replace("-", " ")
        return prefix

    def _url_kind(self) -> tuple[str, str]:
        segs = [unquote(s) for s in urlparse(self.novel_url or "").path.split("/") if s]
        if len(segs) >= 2 and segs[-2] in ("category", "tag"):
            return segs[-2], segs[-1]
        if len(segs) >= 2 and segs[-2] == "novel":
            return "novel", segs[-1]
        return "", segs[-1] if segs else ""

    def _resolve_novel_url(self) -> None:
        """A pasted chapter or index-page URL resolves to its novel URL."""
        kind, _last = self._url_kind()
        if kind:
            return
        self._ensure_index()
        path = urlparse(self.novel_url or "").path.rstrip("/")
        segs = [unquote(s) for s in path.split("/") if s]
        last = segs[-1] if segs else ""
        if last in self._cat_names and last not in self._manga_cats:
            self.novel_url = f"{self.home_url}category/{quote(last, safe='')}/"
            return
        if last in self._fallback:
            self.novel_url = f"{self.home_url}novel/{last}/"
            return
        for post in self._light_posts():
            if urlparse(str(post.get("URL") or "")).path.rstrip("/") != path:
                continue
            cats = [s for s, _n in self._candidate_cats(post) if s not in self._manga_cats]
            if cats:
                self.novel_url = f"{self.home_url}category/{quote(cats[0], safe='')}/"
                return
            prefix, desc = _split_title(_title(post))
            if desc and _DESC_RE.match(desc) and re.search(r"[A-Za-z]", prefix):
                pslug = slugify(prefix)
                mapped = self._learned.get(pslug) or self._direct.get(pslug)
                if mapped:
                    self.novel_url = f"{self.home_url}category/{quote(mapped, safe='')}/"
                else:
                    self.novel_url = f"{self.home_url}novel/{pslug}/"
            return
        # Pasted index-page URL: the page slug often differs from the
        # category slug ("bunnygirl", "im-back-in-other-world"), so map
        # the page back to its novel by token scoring, in memory only.
        page = next(
            (
                p
                for p in self._pages_light()
                if unquote(urlparse(str(p.get("URL") or "")).path).rstrip("/") == path
            ),
            None,
        )
        if page is None:
            page = next(
                (p for p in self._pages_light() if unquote(str(p.get("slug") or "")) == last),
                None,
            )
        if page is not None:
            resolved = self._page_novel_url(page)
            if resolved:
                self.novel_url = resolved

    def _page_novel_url(self, page: dict[str, Any]) -> str | None:
        """Novel URL of an index page, by mutual-best token scoring."""
        pages = self._pages_light()
        suffix_counts: Counter[str] = Counter()
        for p in pages:
            for tok in _page_suffixes(p):
                suffix_counts[tok] += 1
        scored: list[tuple[tuple[int, int], str]] = []
        for result in self._catalog():
            ident = unquote(result.url.rstrip("/").rsplit("/", 1)[-1])
            cn = _norm_slug(ident)
            nm = _norm_slug(result.title)
            ctoks = _tokens(f"{ident} {result.title}")
            suffix = _suffix_token(ident)
            score, overlap, ps = _page_score(cn, nm, ctoks, suffix, page, suffix_counts)
            if score < 6 and overlap < 2:
                continue
            # Mutual best: this page must also be the novel's best page,
            # strictly ahead of every other page for that novel.
            own_key = (score, -len(ps))
            mutual = True
            for other in pages:
                if other is page or (
                    page.get("slug") and str(other.get("slug") or "") == str(page.get("slug") or "")
                ):
                    continue
                o_score, _o_overlap, o_ps = _page_score(cn, nm, ctoks, suffix, other, suffix_counts)
                if (o_score, -len(o_ps)) >= own_key:
                    mutual = False
                    break
            if mutual:
                scored.append((own_key, result.url))
        scored.sort(reverse=True)
        if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            return scored[0][1]
        return None

    def _posts(self) -> list[dict[str, Any]]:
        self._ensure_index()
        kind, slug = self._url_kind()
        if kind == "novel":
            group = self._fallback.get(slug) or {}
            seen: set[str] = set()
            out: list[dict[str, Any]] = []
            for light_post in group.get("posts") or []:
                pslug = str(light_post.get("slug") or "")
                if not pslug or pslug in seen:
                    continue
                seen.add(pslug)
                item = self._post_by_slug(pslug)
                if item:
                    out.append(item)
            out.sort(key=lambda p: (str(p.get("date") or ""), str(p.get("slug") or "")))
            return out
        posts = super()._posts()
        if kind == "category" and slug in self._extras:
            extra_slugs = {str(p.get("slug") or "") for p in self._extras[slug]}
            have = {str(p.get("slug") or "") for p in posts}
            for pslug in sorted(extra_slugs - have):
                item = self._post_by_slug(pslug)
                if item:
                    posts.append(item)
            posts.sort(key=lambda p: (str(p.get("date") or ""), str(p.get("slug") or "")))
        return posts

    def _read_novel(self, novel: Novel) -> None:
        self._resolve_novel_url()
        super()._read_novel(novel)
        for ch in novel.chapters:
            ch.title = _clean_chapter_title(ch.title or "")
            for kind_name, pattern in _KIND_RES:
                if pattern.search(ch.title or ""):
                    ch.update(kind=kind_name)
                    break
        bodies = getattr(self, "_bodies", {})
        if any(
            body
            and DISCLOSURE_RE.search(
                " ".join(html_to_lines(body, block_tags=r"p|h\d|li|div|figure|figcaption|tr"))
            )
            for body in bodies.values()
        ):
            novel.is_mtl = True
        self._apply_index_page(novel)

    # -- index page metadata -------------------------------------------------- #

    def _match_page(self, ident_slug: str, name: str) -> dict[str, Any] | None:
        """Best index page for a novel, matched by slug/title tokens."""
        cn = _norm_slug(ident_slug)
        nm = _norm_slug(name)
        ctoks = _tokens(f"{ident_slug} {name}")
        suffix = _suffix_token(ident_slug)
        suffix_counts: Counter[str] = Counter()
        for p in self._pages_light():
            for tok in _page_suffixes(p):
                suffix_counts[tok] += 1
        scored: list[tuple[tuple[int, int], str]] = []
        for page in self._pages_light():
            score, overlap, ps = _page_score(cn, nm, ctoks, suffix, page, suffix_counts)
            if score >= 6 or overlap >= 2:
                scored.append(((score, -len(ps)), str(page.get("slug") or "")))
        scored.sort(reverse=True)
        best: dict[str, Any] | None = None
        best_key: tuple[int, int, int] | None = None
        for _score_key, pslug in scored[:2]:
            item = self._post_by_slug(pslug)
            if not item:
                continue
            lines = html_to_lines(
                str(item.get("content") or ""),
                block_tags=r"p|h\d|li|div|figure|figcaption|tr",
            )[:8]
            has_byline = any(_BYLINE_RE.match(line) for line in lines)
            key = (1 if has_byline else 0, _score_key[0], _score_key[1])
            if best_key is None or key > best_key:
                best_key = key
                best = item
        return best

    def _apply_index_page(self, novel: Novel) -> None:
        kind, slug = self._url_kind()
        if kind == "category":
            ident, name = slug, self._cat_names.get(slug, novel.title or "")
        else:
            ident, name = slug, novel.title or slug
        page = self._match_page(ident, name)
        if page is None:
            return
        page_title = _title(page)
        if page_title and page_title != novel.title:
            if novel.title and novel.title not in novel.alternative_titles:
                novel.alternative_titles.append(novel.title)
            novel.title = page_title
        lines = html_to_lines(
            str(page.get("content") or ""),
            block_tags=r"p|h\d|li|div|figure|figcaption|tr",
        )
        for line in lines[:8]:
            m = _BYLINE_RE.match(line)
            if m:
                author = _latin(m.group(1))
                if author and re.search(r"[A-Za-z]{2}", author):
                    novel.author = author
                break
        for line in lines[:10]:
            m = _TRANS_RE.match(line)
            if m:
                names = _names(m.group(1))
                if names:
                    novel.translators = names
                break
        for line in lines[:10]:
            m = _EDIT_RE.match(line)
            if m:
                names = _names(m.group(1))
                if names:
                    novel.editors = names
                break
        status = self._page_status(lines)
        if status is not None:
            novel.status = status.value
        synopsis = self._page_synopsis(lines, page_title)
        if synopsis:
            novel.synopsis = synopsis
        soup = self.make_soup(str(page.get("content") or ""))
        img = soup.select_one("img")
        url = self.image_url(img) if img else ""
        if url:
            novel.cover_url = _photon(url)

    @staticmethod
    def _page_status(lines: list[str]) -> NovelStatus | None:
        mapping = {
            "completed": NovelStatus.completed,
            "ongoing": NovelStatus.ongoing,
            "hiatus": NovelStatus.hiatus,
            "cancelled": NovelStatus.cancelled,
            "dropped": NovelStatus.cancelled,
        }
        for line in lines[:12]:
            m = _STATUS_LINE_RE.match(line) or _STATUS_WORD_RE.match(line)
            if m:
                return mapping[m.group(1).lower()]
        return None

    @staticmethod
    def _page_synopsis(lines: list[str], page_title: str) -> str:
        # Start after the header block (title/byline/credit lines): find the
        # byline, then skip consecutive header-ish lines from there. Pages
        # without a byline start at their first prose line.
        byline_at = next(
            (i for i, line in enumerate(lines[:8]) if _BYLINE_RE.match(line)),
            None,
        )
        i = byline_at if byline_at is not None else 0
        while i < len(lines):
            line = lines[i]
            if (
                _HEADER_RE.match(line)
                or line == page_title
                or re.match(r"^\(.*\)\s*$", line)
                or (not re.search(r"[A-Za-z]", line) and _CJK_RE.search(line))
            ):
                i += 1
                continue
            break
        out: list[str] = []
        for line in lines[i:]:
            if _STATUS_LINE_RE.match(line) or _SYN_STOP_RE.search(line):
                break
            if re.match(r"^\(.*\)\s*$", line) or "(illust_id" in line:
                continue
            if not re.search(r"[A-Za-z0-9]", line):
                break
            out.append(re.sub(r"^妹\s*", "", line))
        return "\n".join(out).strip()

    # -- chapter -------------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        root = soup.body
        for hr in root.find_all("hr"):
            hr.decompose()
        # Leading injected boilerplate (FAQ / Discord / wiki links): it
        # interleaves with short translator notes, so scan the first ten
        # paragraphs and stop only at the first substantial prose one.
        for p in list(root.find_all("p"))[:10]:
            if not p.parent:
                continue
            text = " ".join(p.get_text(" ", strip=True).split())
            if _LEADING_BOILER_RE.search(text):
                p.decompose()
            elif len(text.split()) >= 40:
                break
        for p in list(root.find_all("p")):
            if not p.parent:
                continue
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and _is_nav_only(text):
                p.decompose()
        # Trailing ornament lines ("*imouto*" end marks).
        for _ in range(6):
            kids = list(root.find_all(recursive=False))
            if not kids:
                break
            last = kids[-1]
            text = " ".join(last.get_text(" ", strip=True).split())
            if last.name == "p" and re.fullmatch(r"\*[^*\n]+\*", text) and len(text) < 30:
                last.decompose()
            else:
                break
        return "".join(str(c) for c in root.contents)


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = (url or "").split("?")[0]
    m = re.match(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$", clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"
