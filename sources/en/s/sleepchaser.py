"""sleepchaser.wordpress.com (Sleepchaser) — a WordPress.com blog of fan
translations of Japanese and Chinese web novels, read through the public
API (``WordPressComBlogTemplate``). Each novel is a WordPress category of
dated posts; the chapter text is the post body (no per-chapter request).

Novels are not taken from the categories endpoint: its ``post_count``
values are inflated (a category counts posts the blog later filed
elsewhere) and month/year categories are dual-tagged on every chapter.
Instead the catalog is enumerated from the posts themselves: a category
is a novel when chapter-titled posts carry it. Chapter posts are told
from the blog's stubs by title — a chapter marker ("Ch 12", "<ABBR> 12")
or a prologue — so dual-tagged announcement/apology posts (which carry
no chapter marker) never leak in as chapters; the site's
``announcement`` tag is not trusted, as two real chapters carry it. A category whose
posts are only a teaser, a character page and a TOC (no chapter posts)
is left out of the catalog. The summary/TOC post of each novel carries
its author, genre, tags, synopsis and cover, and is stashed as metadata,
not read as a chapter (a summary post that also carries chapter 1's text
stays a chapter).

One novel (Villain Days) declares itself machine-translated — its posts
are tagged "machine translation" and its notes say so ("pure machine
translation", "I don't speak Japanese"). That novel is flagged
``has_mtl`` and kept out of search, while staying readable by
direct URL; the detection is the site's own tag/disclosure, never a
novel name. The other novels are tagged "English translation"; in the
enumeration of their chapter posts' titles and tags no MTL declaration
appears.

Chapters that moved off the blog (a later translator elsewhere, an
off-site Discord continuation) are not read; say so generically in the
docstring sense — only posts carrying the novel's category are read.
The "[Prev] [ToC] [Next]" navigation lines, the "via Paypal" support
line and the head banner redirecting to the current translator are cut
from bodies; translator notes and footnotes stay.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.templates.wordpress_com import DISCLOSURE_RE, WordPressComBlogTemplate
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_LIGHT_FIELDS = "ID,title,URL,slug,date,categories,tags"
_MAX_LIGHT_PAGES = 10
# Categories that are not novels: the blog's default buckets, teasers and
# reading-list posts, and the month/year buckets dual-tagged on chapters.
_NON_NOVEL_RE = re.compile(
    r"^(?:\d{4}|january|february|march|april|may|june|july|august|september"
    r"|october|november|december|uncategorized|no-category|teaser"
    r"|announcements?|updates?|news|recommendations?|misc|random)$",
    re.IGNORECASE,
)
# A chapter-titled post: "Ch 12", "Chapter 12", "<ABBR> 12" (SYP 12,
# TJOAIC 3, TSP 1, NHAD 9.5) or a prologue post.
_CHAPTER_RE = re.compile(r"\bCh\.?\s*\d+|\bChapter\s*\d+|\(Prologue\b|\bPrologue\s*$")
_ABBR_CHAPTER_RE = re.compile(r"^[A-Z]{2,}\s+\d+(?:\.\d+)?\b")
_SUMMARY_RE = re.compile(r"summary|table of contents|\btoc\b", re.IGNORECASE)
# The translator's own declaration that the text is machine translation.
# Negation/comparison words cannot fill the modifier slots before MTL
# ("this is not MTL" is no declaration), mirroring DISCLOSURE_RE's guards;
# a bare "machine translated" mention in prose is not a declaration.
_MTL_DECL_RE = re.compile(
    r"\bthis is (?:a |an )?(?:pure |edited[- ])?machine translation\b"
    r"|\bthis is (?:a |an )?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    r"(?!\s+(?:fans?|readers?|lovers?)\b)",
    re.IGNORECASE,
)
_MTL_TAG = "machine-translation"
_NAV_WORDS = {
    "prev",
    "previous",
    "next",
    "toc",
    "index",
    "chapter",
}
_BANNER_RE = re.compile(
    r"^STOP!!?\s*$|^Read this (?:novel|from the beginning) at\b"
    r"|^\(?where it'?s translated by\b",
    re.IGNORECASE,
)
_AUTHOR_RE = re.compile(r"^Author\s*[:：]\s*(.+)$")
_ARTIST_RE = re.compile(r"^Artist\s*[:：]")
_BYLINE_RE = re.compile(r"\bby\s+([A-Z][A-Za-z'’.-]+(?:\s+[A-Z][A-Za-z'’.-]+){0,3})\s*(?:\(|$)")
_GENRE_RE = re.compile(r"^Genre\s*[:：]\s*(.+)$")
_TAGS_RE = re.compile(r"^Tags?\s*[:：]\s*(.+)$")
_STATUS_RE = re.compile(
    r"^Status\s*[:：]\s*(Completed|Ongoing|Hiatus|Cancelled|Dropped)\b", re.IGNORECASE
)
_SUMMARY_LABEL_RE = re.compile(r"^Summary\s*[:：]\s*(.*)$")
_MY_SUMMARY_RE = re.compile(r"^My summary\s*[:：]\s*(.*)$")
_TOC_HEAD_RE = re.compile(r"^(?:CHAPTERS|〈|Chapter\s+\d+\s*[:–—-])")
_COVER_SKIP_RE = re.compile(r"raws|novel[-_ ]?updates|support|paypal", re.IGNORECASE)
_CJK_RE = re.compile(r"[⺀-䶿一-鿿豈-﫿＀-￯　-〿]")
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = (url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _flat(html: str) -> str:
    return " ".join(html_to_lines(html, block_tags=r"p|h\d|li|div|figure|figcaption|tr"))


_ABBR_NUM_RE = re.compile(r"^[A-Z]{2,}\s+(?=\d)")


def _clean_title(title: str) -> str:
    """Chapter title only: drop the novel-name/abbreviation prefix."""
    text = " ".join(unescape(title or "").split())
    m = re.search(r"\((Prologue\b[^)]*)\)\s*$", text)
    if m:
        return m.group(1).strip()
    if re.search(r"\bPrologue\s*$", text):
        return "Prologue"
    if _ABBR_CHAPTER_RE.match(text):
        return _ABBR_NUM_RE.sub("", text, count=1).strip()
    m = re.search(r"\b(Ch\.?\s*\d+.*)$", text)
    if m:
        return m.group(1).strip()
    return text


def _latin(value: str) -> str:
    value = _CJK_RE.sub(" ", value)
    value = re.sub(r"\([^()]*\)\s*$", "", value).strip()
    return " ".join(value.split()).strip(" /-–—:").strip()


def _is_nav_only(text: str) -> bool:
    if len(text) > 160:
        return False
    toks = re.findall(r"[a-z]+", text.lower())
    return bool(toks) and all(t in _NAV_WORDS for t in toks)


def _tag_slugs(post: dict[str, Any]) -> set[str]:
    return {
        str(t.get("slug") or "") for t in (post.get("tags") or {}).values() if isinstance(t, dict)
    }


def _split_list(value: str) -> list[str]:
    out = []
    for x in value.split(","):
        item = re.sub(r"^and\s+", "", x.strip().strip("."), flags=re.IGNORECASE).strip()
        if item:
            out.append(item)
    return out


class SleepchaserCrawler(WordPressComBlogTemplate):
    base_url = ["https://sleepchaser.wordpress.com/"]
    language = "en"
    adult_re = re.compile(r"^R18$", re.IGNORECASE)

    _light_cache: list[dict[str, Any]] | None
    _summary_by_slug: dict[str, dict[str, Any]]
    _catalog_cache: list[SearchResult] | None

    def initialize(self) -> None:
        super().initialize()
        self._light_cache = None
        self._summary_by_slug = {}
        self._catalog_cache = None

    # -- posts ------------------------------------------------------------ #

    def _light_posts(self) -> list[dict[str, Any]]:
        """Every post's titles/categories/tags (no bodies), oldest first."""
        if self._light_cache is not None:
            return self._light_cache
        host = urlparse(self.home_url).netloc
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_LIGHT_PAGES):
            url = f"{_API}{host}/posts/?number=100&order=ASC&fields={_LIGHT_FIELDS}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        self._light_cache = out
        return out

    @staticmethod
    def _is_chapter(post: dict[str, Any]) -> bool:
        # Title only: the site misc-tags two real chapters "announcement",
        # while its true announcement stubs carry no chapter marker.
        title = unescape(str(post.get("title") or "")).strip()
        return bool(_CHAPTER_RE.search(title) or _ABBR_CHAPTER_RE.match(title))

    @staticmethod
    def _candidate_cats(post: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            t
            for t in (post.get("categories") or {}).values()
            if isinstance(t, dict)
            and t.get("slug")
            and not _NON_NOVEL_RE.match(str(t.get("slug") or ""))
        ]

    def _url_slug(self) -> str | None:
        segs = [s for s in urlparse(self.novel_url or "").path.split("/") if s]
        if len(segs) >= 2 and segs[-2] in ("category", "tag"):
            return unquote(segs[-1])
        return None

    # -- catalog ---------------------------------------------------------- #

    def _mtl_cat_slugs(self) -> set[str]:
        """Novel categories whose chapter posts carry the site's MTL tag."""
        tagged: dict[str, int] = {}
        total: dict[str, int] = {}
        for post in self._light_posts():
            if not self._is_chapter(post):
                continue
            for term in self._candidate_cats(post):
                slug = str(term.get("slug") or "")
                total[slug] = total.get(slug, 0) + 1
                if _MTL_TAG in _tag_slugs(post):
                    tagged[slug] = tagged.get(slug, 0) + 1
        return {slug for slug, n in tagged.items() if total.get(slug) and n * 2 >= total[slug]}

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        mtl = self._mtl_cat_slugs()
        groups: dict[str, dict[str, Any]] = {}
        for post in self._light_posts():
            if not self._is_chapter(post):
                continue
            for term in self._candidate_cats(post):
                slug = str(term.get("slug") or "")
                if slug in mtl:
                    continue
                group = groups.setdefault(
                    slug,
                    {
                        "name": unescape(str(term.get("name") or "")).strip(),
                        "n": 0,
                    },
                )
                group["n"] += 1
        out = [
            SearchResult(
                title=str(g["name"]),
                url=f"{self.home_url}category/{quote(slug, safe='')}/",
                info=f"{g['n']} chapters",
            )
            for slug, g in sorted(groups.items(), key=lambda kv: str(kv[1]["name"]).lower())
        ]
        self._catalog_cache = out
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel ------------------------------------------------------------ #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """The novel category name of a chapter post, or None outside chapters.

        Summary/TOC posts are stashed for metadata and are not chapters.
        """
        cats = self._candidate_cats(post)
        if not cats:
            return None
        title = unescape(str(post.get("title") or "")).strip()
        if not self._is_chapter(post):
            if _SUMMARY_RE.search(title):
                self._summary_by_slug.setdefault(str(cats[0].get("slug") or ""), post)
            return None
        want = self._url_slug()
        for term in cats:
            if want and unquote(str(term.get("slug"))) == want:
                return unescape(str(term.get("name") or "")).strip()
        return unescape(str(cats[0].get("name") or "")).strip()

    def _resolve_novel_url(self) -> None:
        """A pasted chapter URL resolves to its post's novel category."""
        if self._url_slug():
            return
        target = (self.novel_url or "").split("?")[0].rstrip("/")
        for post in self._light_posts():
            if str(post.get("URL") or "").split("?")[0].rstrip("/") != target:
                continue
            for term in self._candidate_cats(post):
                self.novel_url = f"{self.home_url}category/{term.get('slug')}/"
                return
            break

    def _read_novel(self, novel: Novel) -> None:
        self._resolve_novel_url()
        super()._read_novel(novel)
        for ch in self.chapters:
            ch.title = _clean_title(ch.title or "")
        slug = self._url_slug() or slugify(self.novel_title or "")
        # MTL: the site's own tag on this novel's chapters, or a chapter
        # body declaring machine translation.
        chapter_urls = {c.url for c in self.chapters}
        if slug in self._mtl_cat_slugs():
            novel.has_mtl = True
        else:
            bodies = getattr(self, "_bodies", {})
            for url in chapter_urls:
                text = _flat(bodies.get(url, ""))
                if text and (_MTL_DECL_RE.search(text) or DISCLOSURE_RE.search(text)):
                    novel.has_mtl = True
                    break
        summary = self._summary_by_slug.get(slug)
        if summary is not None:
            self._apply_summary(summary)

    def _apply_summary(self, post: dict[str, Any]) -> None:
        lines = html_to_lines(
            str(post.get("content") or ""),
            block_tags=r"p|h\d|li|div|figure|figcaption|tr",
        )
        for line in lines:
            m = _AUTHOR_RE.match(line)
            if m:
                value = m.group(1)
                if "/" in value:
                    value = value.rsplit("/", 1)[-1]
                author = _latin(value)
                if author and re.search(r"[A-Za-z]{2}", author):
                    self.novel_author = author
                break
        if not getattr(self, "novel_author", ""):
            for line in lines[:8]:
                if _GENRE_RE.match(line) or _SUMMARY_LABEL_RE.match(line):
                    break
                m = _BYLINE_RE.search(line)
                if m:
                    author = _latin(m.group(1))
                    if author and len(author.split()) >= 2:
                        self.novel_author = author
                    break
        for line in lines:
            m = _GENRE_RE.match(line)
            if m:
                self.genres = _split_list(m.group(1))
                break
        for line in lines:
            m = _TAGS_RE.match(line)
            if m:
                self.tags = _split_list(m.group(1))
                break
        for line in lines:
            m = _STATUS_RE.match(line)
            if m:
                self.status = {
                    "completed": NovelStatus.completed,
                    "ongoing": NovelStatus.ongoing,
                    "hiatus": NovelStatus.hiatus,
                    "cancelled": NovelStatus.cancelled,
                    "dropped": NovelStatus.cancelled,
                }[m.group(1).lower()]
                break
        synopsis = self._synopsis(lines)
        if synopsis:
            self.novel_synopsis = synopsis
        soup = self.make_soup(str(post.get("content") or ""))
        for img in soup.select("img"):
            url = self.image_url(img)
            if url and not _COVER_SKIP_RE.search(url):
                self.novel_cover = _photon(url)
                break

    def _synopsis(self, lines: list[str]) -> str:
        for label_re in (_MY_SUMMARY_RE, _SUMMARY_LABEL_RE):
            for i, line in enumerate(lines):
                m = label_re.match(line)
                if not m:
                    continue
                out = [m.group(1).strip()] if m.group(1).strip() else []
                for following in lines[i + 1 :]:
                    if _TOC_HEAD_RE.match(following) or _MY_SUMMARY_RE.match(following):
                        break
                    out.append(following)
                if out:
                    return "\n".join(out).strip()
        for i, line in enumerate(lines):
            if line.startswith("Author's summary"):
                m = re.match(r"^Author's summary\s*[:：]\s*(.*)$", line)
                if m:
                    out = [m.group(1).strip()] if m.group(1).strip() else []
                    for following in lines[i + 1 :]:
                        if _MY_SUMMARY_RE.match(following) or following.startswith("〈"):
                            break
                        out.append(following)
                    if out:
                        return "\n".join(out).strip()
                break
        # Prose after the Title/Author/Artist header lines, up to the TOC.
        start = 0
        for i, line in enumerate(lines):
            if (
                line.startswith("Title in Country of Origin")
                or _AUTHOR_RE.match(line)
                or _ARTIST_RE.match(line)
            ):
                start = i + 1
        out = []
        for following in lines[start:]:
            if following.startswith("〈") or _TOC_HEAD_RE.match(following):
                break
            out.append(following)
        return "\n".join(out).strip()

    # -- chapter ---------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        root = soup.body
        kids = list(root.find_all(recursive=False))
        # Head banner redirecting to the current translator's site.
        for _ in range(8):
            kids = list(root.find_all(recursive=False))
            if not kids:
                break
            text = " ".join(kids[0].get_text(" ", strip=True).split())
            if not text or _BANNER_RE.match(text):
                kids[0].decompose()
            else:
                break
        # A summary post that also carries chapter 1: drop the preamble
        # up to its "Chapter 1:" heading block.
        kids = list(root.find_all(recursive=False))
        for i, el in enumerate(kids[:20]):
            if re.match(
                r"^Chapter\s+\d+\s*:\s*$",
                " ".join(el.get_text(" ", strip=True).split()),
            ):
                before = " ".join(" ".join(k.get_text(" ", strip=True).split()) for k in kids[:i])
                if "Summary:" in before:
                    for earlier in kids[: i + 1]:
                        earlier.decompose()
                break
        for p in list(root.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if not text:
                continue
            if _is_nav_only(text) or re.match(
                r"^via\s+(paypal|ko-fi|patreon)\s*$", text, re.IGNORECASE
            ):
                p.decompose()
        return "".join(str(c) for c in root.contents)
