"""sugarxwater.wordpress.com (Sugar Water) — a WordPress.com blog of fan
translations of Chinese web novels (danmei), read through the public API
(``WordPressComBlogTemplate``). Each novel is a WordPress category of
dated posts; the chapter text is the post body (no per-chapter request).

Post titles are generic ("Chapter 117" on several novels), so a
chapter's novel comes only from its category — chapter URLs are taken
from the API's own ``URL`` field, never constructed (the same slug
exists on several novels). Novels are discovered from the posts
themselves: a category is a novel when chapter-titled posts carry it,
which leaves the Uncategorized and updates/announcements buckets out
without a fixed list (the categories endpoint's counts are not
trusted). Category names are the (lowercase) titles, with slug
hyphens opened up. The chapter marker word varies by novel —
"Chapter 117", "Chapter XIV", "Act 68: …", "Extra II: …", a bare
"Prologue" — so detection accepts any of them (arabic or roman
numbers); the blog's interactive choice posts ("Reject It", "Believe
It", …) carry no marker and are not chapters.

Some novels open with a cover/metadata post (tagged "cover page"):
author, translator, genre, tags, synopsis and cover come from it, and
it is not a chapter; a folklore/glossary appendix post is likewise not
a chapter. Chapter titles carrying a "Volume <n>: <name>" prefix
become real volumes, the other unprefixed chapters joining the volume
in progress; an unprefixed chapter whose number duplicates a prefixed
chapter's is a foreign post filed under this novel and is dropped;
novels with no prefixed titles are one volume.

The longest novel's sampled bodies are fluent human translation with
translator credits and no MTL declaration; no novel declares MTL in
its titles or tags, and the narrow shared disclosure regex is still
tested on each novel's bodies — a hit would set ``has_mtl``. Chapters
are bulk-posted, some continuing earlier translators (credited on
the cover post); the posts as served are read.

Ornament divider lines and empty paragraphs are cut from bodies; the
translator's footnotes at a chapter's end stay.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.templates.wordpress_com import DISCLOSURE_RE, WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_LIGHT_FIELDS = "ID,title,URL,slug,date,categories,tags"
_MAX_LIGHT_PAGES = 10
# Categories that are not novels (site buckets, announcements).
_NON_NOVEL_RE = re.compile(
    r"^(?:uncategorized|no-category|announcements?|updates?.*|news|misc|random)$",
    re.IGNORECASE,
)
# Chapter markers, by novel: "Chapter 117", "Chapter XIV", "Act 68",
# "Extra II", a bare "Prologue". Roman numerals are uppercase-only so a
# lowercase word after "Chapter" never counts.
_CHAPTER_RE = re.compile(r"\bChapter\s*\d+(?:\.\d+)?\b", re.IGNORECASE)
_CHAPTER_ROMAN_RE = re.compile(r"\bChapter\s+[IVXLCDM]+\b")
_ACT_RE = re.compile(r"\bAct\s*\d+(?:\.\d+)?\b")
_EXTRA_RE = re.compile(r"\bExtra\s*(?:\d+|[IVXLCDM]+)\b", re.IGNORECASE)
_PROLOGUE_RE = re.compile(r"^Prologue\b", re.IGNORECASE)
_VOLUME_TITLE_RE = re.compile(
    r"^Volume\s+(\d+)\s*:+\s*(.+?)\s*\(Chapter\s*\d+.*\)\s*$", re.IGNORECASE
)
_CHAPTER_NUM_RE = re.compile(r"\bChapter\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)


def _chapter_num(title: str) -> float | None:
    m = _CHAPTER_NUM_RE.search(title or "")
    return float(m.group(1)) if m else None


def _foreign_plain_indexes(titles: list[str]) -> set[int]:
    """Indexes of unprefixed chapters duplicating a volume-prefixed number.

    A prefixed chapter is canonical; an unprefixed chapter with the same
    parsed chapter number is a foreign post filed under this novel (the
    same plain title exists on another novel). With no prefixed chapter
    at all, nothing is dropped.
    """
    prefixed: set[float] = set()
    for title in titles:
        if _VOLUME_TITLE_RE.match(title or ""):
            num = _chapter_num(title)
            if num is not None:
                prefixed.add(num)
    if not prefixed:
        return set()
    out: set[int] = set()
    for i, title in enumerate(titles):
        if _VOLUME_TITLE_RE.match(title or ""):
            continue
        num = _chapter_num(title)
        if num is not None and num in prefixed:
            out.add(i)
    return out


_AUTHOR_RE = re.compile(r"^Author\s*[–—\-:]\s*(.+)$")
_TRANSLATOR_RE = re.compile(r"^Translator\s*[–—\-:]\s*(.+)$")
_STATUS_RE = re.compile(
    r"^Status\s*[–—\-:]\s*(Completed|Ongoing|Hiatus|Cancelled|Dropped)\b", re.IGNORECASE
)
_CJK_RE = re.compile(r"[⺀-䶿一-鿿豈-﫿＀-￯　-〿]")
_CJK_PAREN_RE = re.compile(r"\s*\([^()]*[^\x00-\x7f][^()]*\)\s*$")
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = (url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|tr|summary)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def _flat(html: str) -> str:
    return " ".join(_lines(html))


def _cat_title(name: str, slug: str) -> str:
    text = " ".join(unescape(name or "").split())
    if text == slug:
        text = text.replace("-", " ")
    return text


def _latin(value: str) -> str:
    value = _CJK_RE.sub(" ", value)
    return " ".join(value.split()).strip(" /-–—:").strip()


def _tag_slugs(post: dict[str, Any]) -> set[str]:
    return {
        str(t.get("slug") or "") for t in (post.get("tags") or {}).values() if isinstance(t, dict)
    }


def _split_list(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


class SugarxwaterCrawler(WordPressComBlogTemplate):
    base_url = ["https://sugarxwater.wordpress.com/"]
    language = "en"

    _light_cache: list[dict[str, Any]] | None
    _meta_by_slug: dict[str, dict[str, Any]]
    _catalog_cache: list[SearchResult] | None
    _cat_titles: dict[str, str] | None

    def initialize(self) -> None:
        super().initialize()
        self._light_cache = None
        self._meta_by_slug = {}
        self._catalog_cache = None
        self._cat_titles = None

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
        title = unescape(str(post.get("title") or "")).strip()
        return bool(
            _CHAPTER_RE.search(title)
            or _CHAPTER_ROMAN_RE.search(title)
            or _ACT_RE.search(title)
            or _EXTRA_RE.search(title)
            or _PROLOGUE_RE.match(title)
        )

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

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        names: dict[str, str] = {}
        titles: dict[str, list[str]] = {}
        for post in self._light_posts():
            if not self._is_chapter(post):
                continue
            title = unescape(str(post.get("title") or "")).strip()
            for term in self._candidate_cats(post):
                slug = str(term.get("slug") or "")
                names.setdefault(slug, _cat_title(str(term.get("name") or ""), slug))
                titles.setdefault(slug, []).append(title)
        out = [
            SearchResult(
                title=names[slug],
                url=f"{self.home_url}category/{quote(slug, safe='')}/",
                info=f"{len(ts) - len(_foreign_plain_indexes(ts))} chapters",
            )
            for slug, ts in sorted(titles.items(), key=lambda kv: names[kv[0]].lower())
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

        The cover/metadata post is stashed for metadata and is not a chapter.
        """
        cats = self._candidate_cats(post)
        if not cats:
            return None
        if not self._is_chapter(post):
            if "cover-page" in _tag_slugs(post):
                self._meta_by_slug.setdefault(str(cats[0].get("slug") or ""), post)
            return None
        want = self._url_slug()
        for term in cats:
            if want and unquote(str(term.get("slug"))) == want:
                return unescape(str(term.get("name") or "")).strip()
        return unescape(str(cats[0].get("name") or "")).strip()

    def _resolve_novel_url(self) -> None:
        """A pasted chapter URL resolves to its post's novel category.

        Lookup is by the API URL (unique: dated path), never by slug,
        which collides across novels.
        """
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
        # Drop foreign plain duplicates (and their bodies) before any
        # body scan, so another novel's text cannot flag this one.
        self._apply_volumes()
        slug = self._url_slug() or slugify(self.novel_title or "")
        bodies = getattr(self, "_bodies", {})
        if any(DISCLOSURE_RE.search(_flat(b)) for b in bodies.values() if b):
            novel.has_mtl = True
        meta = self._meta_by_slug.get(slug)
        if meta is not None:
            self._apply_meta(meta)
        elif slug in self._category_titles():
            self.novel_title = self._category_titles()[slug]

    def _category_titles(self) -> dict[str, str]:
        """Category slug -> display title, from the categories endpoint.

        Only names are read here; which categories are novels is decided
        by the chapter-post enumeration in ``_catalog``.
        """
        if self._cat_titles is not None:
            return self._cat_titles
        host = urlparse(self.home_url).netloc
        data = self.get_json(f"{_API}{host}/categories?number=100") or {}
        out: dict[str, str] = {}
        for c in data.get("categories") or []:
            if isinstance(c, dict) and c.get("slug"):
                slug = str(c["slug"])
                out[slug] = _cat_title(str(c.get("name") or ""), slug)
        self._cat_titles = out
        return out

    def _apply_volumes(self) -> None:
        """Volumes from explicit "Volume <n>: <name>" title prefixes.

        An unprefixed chapter whose number duplicates a prefixed
        chapter's is dropped first (see ``_foreign_plain_indexes``);
        a remaining chapter without a prefix belongs to the volume in
        progress; a novel with no prefixed title at all stays a single
        volume.
        """
        drop = _foreign_plain_indexes([ch.title or "" for ch in self.chapters])
        if drop:
            dropped = {self.chapters[i].url for i in drop}
            self.chapters = [ch for i, ch in enumerate(self.chapters) if i not in drop]
            for i, ch in enumerate(self.chapters, start=1):
                ch.id = i
            bodies = getattr(self, "_bodies", {})
            if isinstance(bodies, dict):
                for url in dropped:
                    bodies.pop(url, None)
        vol_ids: dict[int, int] = {}
        titles: dict[int, str] = {}
        current: int | None = None
        for ch in self.chapters:
            m = _VOLUME_TITLE_RE.match(ch.title or "")
            if m:
                current = int(m.group(1))
                if current not in vol_ids:
                    vol_ids[current] = len(vol_ids) + 1
                    titles[current] = f"Volume {current}: {m.group(2).strip()}"
                inner = re.search(r"\(?(Chapter\s*\d+(?:\.\d+)?\b.*?)\)?\s*$", ch.title or "")
                if inner:
                    ch.title = inner.group(1).strip()
            if current is not None:
                ch.volume = vol_ids[current]
        if not vol_ids:
            return
        self.volumes = [
            Volume(id=vol_ids[n], title=titles[n])
            for n in sorted(vol_ids, key=lambda n: vol_ids[n])
        ]

    def _apply_meta(self, post: dict[str, Any]) -> None:
        title = " ".join(unescape(str(post.get("title") or "")).split())
        title = _CJK_PAREN_RE.sub("", title).strip()
        if title:
            self.novel_title = title
        lines = _lines(str(post.get("content") or ""))
        for line in lines:
            m = _AUTHOR_RE.match(line)
            if m:
                author = _latin(m.group(1))
                if re.search(r"[A-Za-z]{2}", author):
                    self.novel_author = author
                break
        for line in lines:
            m = _TRANSLATOR_RE.match(line)
            if m:
                names = [x.strip() for x in m.group(1).split(",") if x.strip()]
                if names:
                    self.translators = names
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
        for i, line in enumerate(lines):
            if line.lower() == "genre" and i + 1 < len(lines):
                self.genres = _split_list(lines[i + 1])
                break
        for i, line in enumerate(lines):
            if line.lower() == "tags" and i + 1 < len(lines):
                self.tags = _split_list(lines[i + 1])
                break
        synopsis = self._synopsis(lines)
        if synopsis:
            self.novel_synopsis = synopsis
        soup = self.make_soup(str(post.get("content") or ""))
        img = soup.select_one("img")
        url = self.image_url(img) if img else None
        if url:
            self.novel_cover = _photon(url)

    def _synopsis(self, lines: list[str]) -> str:
        # Prose between the two ornament divider lines, before "Chapters".
        out: list[str] = []
        seen_divider = False
        for line in lines:
            if not re.search(r"[A-Za-z0-9]", line):
                if out:
                    break
                seen_divider = True
                continue
            if line.lower().startswith("chapters"):
                break
            if seen_divider:
                out.append(line)
        if out:
            return "\n".join(out)
        # Fallback: prose after the Genre/Tags lists, before "Chapters".
        start = 0
        for i, line in enumerate(lines):
            if line.lower() in ("genre", "tags"):
                start = i + 2
        out = []
        for line in lines[start:]:
            if line.lower().startswith("chapters"):
                break
            if re.search(r"[A-Za-z0-9]", line):
                out.append(line)
        return "\n".join(out)

    # -- chapter ---------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        root = soup.body
        for p in list(root.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if not p.find("img") and len(text) < 60 and not re.search(r"[A-Za-z0-9]", text):
                p.decompose()
        return "".join(str(c) for c in root.contents)
