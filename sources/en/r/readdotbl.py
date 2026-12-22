"""readdotbl.wordpress.com (skycat) — fan translations of Chinese BL novels,
read through the public WordPress.com API (``WordPressComBlogTemplate``).

Every post is filed under ``Uncategorized`` and titled with an opaque code
prefix ("LRRM Chapter 45", "AWFCFA Chapter 01: Disaster") or, for one novel,
with the novel name repeated on every post and no chapter number at all.
Each novel's own index page (``/blog/``, ``/blog-2/``, … — the site's page
slugs, not titles) carries the real title as its first heading, the synopsis,
the author, a cover and chapter links. A page is a novel index when it links
directly to known chapter posts, and those links teach the mapping: a linked
post belongs to that page, and the page a code prefix is linked from owns
every later post with that prefix, so chapters posted after the index page
was last updated still join their novel. Title prefixes are normalized
(lowercased, separator stripped), which merges the case variants of the
repeated-title novel; its brakeup/breakup spelling variants are both linked
from its index page and so learned like the two code spellings (AWFCFA /
WFDCFA) the wealthy-family novel's page links. A conservative edit-distance
fallback (distance <= 2, same token count, no shared chapter numbers) joins
a future misspelled prefix to the page that learned its nearest neighbour.
A prefix no index page links stands alone under a synthesized
``novel/<slug>/`` URL, listed only with at least two chapters, under its own
prefix text.

The canonical novel URL is the index page itself (or the synthesized URL for
a page-less group); a pasted chapter URL resolves to its group. Real titles
come from the index page heading, author/synopsis/status from the labelled
lines around it, and the cover from its first image — the wealthy-family
novel's is a ``noimg…`` placeholder, so it gets no cover. Where a post title
carries no chapter marker, the chapter heading inside the body ("Chapter 52:
…") supplies the chapter title. Chapters are reordered by that number when
every chapter of a novel carries a unique one (one novel's chapter 52 was
posted after chapter 59).

MTL: none. A scan of all 229 post bodies and all 7 pages at implementation
time found no ``DISCLOSURE_RE`` declaration, no bare "MTL" and no
machine-translation claim; every chapter but one is credited
"translator: skycat", carries the translator's own footnotes, and the about
page is a human translator introducing herself ("the translations may not be
100% accurate as i'm not fluent nor native"). A chapter body declaring MTL
would still set ``has_mtl`` generically.

Paywall: none — ``has_password`` was false for all 229 posts (every novel
100% free), and no body holds a password form. Image-only posts carry no
story text and are dropped by the word-count floor (no post on the site has
any image). Chapter bodies carry a translator credit line at the head and a
Prev/ToC/Next button row plus support links at the tail; those are cut,
footnotes and translator/author notes stay.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from html import unescape
import logging
import re
from typing import Any
import unicodedata
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import DISCLOSURE_RE, WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_LIGHT_FIELDS = "ID,title,URL,slug,date,categories,tags"
_PAGE_FIELDS = "ID,title,URL,slug,date,content"
_MAX_LIGHT_PAGES = 20
_MAX_PAGE_PAGES = 5
_MIN_CHAPTER_WORDS = 250
_MIN_FALLBACK_CHAPTERS = 2
_CATALOG_KEY = "readdotbl_novels"
# "<prefix> Chapter N", "<prefix>: Chapter N", "<prefix> — Chapter N".
_CHAPTER_TITLE_RE = re.compile(
    r"^(?P<prefix>.+?)\s*(?:[:—–-]\s*)?(?P<chapter>Chapter\s+\d.*)$", re.IGNORECASE
)
_CHAPTER_HEAD_RE = re.compile(r"^Chapter\s+\d+(?:\.\d+)?\b")
_CHAPTER_NUM_RE = re.compile(r"^Chapter\s+(\d+)(?:\.(\d+))?\b", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_TRANSLATOR_RE = re.compile(r"^translator\s*:\s*(.+)$", re.IGNORECASE)
_CREDIT_RE = re.compile(r"^translator\s*:\s*\S.{0,40}$", re.IGNORECASE)
_SYNOPSIS_HEAD_RE = re.compile(r"^synopsis\s*:?\s*(.*)$", re.IGNORECASE)
_SYN_STOP_RE = re.compile(
    r"^(?:author|chapters?|translation|status)\s*:"
    r"|^read the complete\b|^chapters$|^support the translator$"
    r"|^chapter\s+\d",
    re.IGNORECASE,
)
_TRANSLATION_LINE_RE = re.compile(r"^(?:translation|status)\s*:\s*([A-Za-z ]+?)\s*$", re.IGNORECASE)
_NAV_TEXTS = {"toc", "table of contents", "support the translator", "<", ">", "≺", "≻"}
_NAV_COMBO_RE = re.compile(r"^[\s<≺>]*?(?:toc|table of contents)[\s<≺>]*$", re.IGNORECASE)
_READ_COMPLETE_RE = re.compile(
    r"^(?:(?:now you can )?read the complet\w*(?: translated)? novel here"
    r"|read the complete nove)\s*[!.]?\s*$",
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(r"no-?img|noimage|placeholder|default-cover", re.IGNORECASE)


def _clean(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", unescape(text or "")).split())


def _title(post: dict[str, Any]) -> str:
    return _clean(str(post.get("title") or ""))


def _post_slug(post: dict[str, Any]) -> str:
    """Slug of a post: its field, or the last URL segment.

    The template's post fields carry no ``slug``, so full posts are matched
    to the light enumeration by the last segment of their dated URL.
    """
    slug = str(post.get("slug") or "")
    if slug:
        return slug
    return unquote(urlparse(str(post.get("URL") or "")).path.rstrip("/").rsplit("/", 1)[-1])


def _words(content: str | None) -> int:
    if not content:
        return 0
    return len(re.sub(r"<[^>]+>", " ", content).split())


def _lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|h\d|li|div|figure|figcaption|tr)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := _clean(x))]


def _norm_prefix(raw: str) -> str:
    text = _clean(raw).lower()
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" :—–-").strip()


def _split_title(title: str) -> tuple[str, str | None]:
    """(raw prefix, "Chapter …" part) of a coded post title, else (title, None)."""
    m = _CHAPTER_TITLE_RE.match(title)
    if not m:
        return title, None
    return m.group("prefix").strip(" :—–-"), m.group("chapter").strip()


def _edit_distance(a: str, b: str) -> int:
    """Levenshtein distance, early-exiting above 2 (callers only care there)."""
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
        if min(prev) > 2:
            return 3
    return prev[len(b)]


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = (url or "").split("?")[0]
    m = re.match(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$", clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


class ReaddotblWordpressComCrawler(WordPressComBlogTemplate):
    base_url = ["https://readdotbl.wordpress.com/"]
    language = "en"

    _light: list[dict[str, Any]] | None
    _pages: list[dict[str, Any]] | None
    _groups: dict[str, dict[str, Any]]
    _by_page_slug: dict[str, str]
    _by_fallback_slug: dict[str, str]
    _post_group: dict[str, str]

    def initialize(self) -> None:
        super().initialize()
        self._light = None
        self._pages = None
        self._groups = {}
        self._by_page_slug = {}
        self._by_fallback_slug = {}
        self._post_group = {}

    # -- enumeration -------------------------------------------------------- #

    def _enumerate(self, *, type_page: bool, fields: str, max_pages: int) -> list[dict[str, Any]]:
        host = urlparse(self.home_url).netloc
        kind = "type=page&" if type_page else ""
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for page in range(max_pages):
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

    def _pages_all(self) -> list[dict[str, Any]]:
        if self._pages is None:
            self._pages = self._enumerate(
                type_page=True, fields=_PAGE_FIELDS, max_pages=_MAX_PAGE_PAGES
            )
        return self._pages

    # -- grouping ----------------------------------------------------------- #

    @staticmethod
    def _build_groups(
        light: list[dict[str, Any]], pages: list[dict[str, Any]]
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str], dict[str, str], dict[str, str]]:
        """Novel groups from light posts and index pages (pure, no network).

        Returns (groups, by_page_slug, by_fallback_slug, post_group) where
        groups is keyed by group id (page slug or "novel:<prefix-slug>").
        """
        post_by_slug: dict[str, dict[str, Any]] = {}
        prefix_of: dict[str, str] = {}
        numbers_of: defaultdict[str, set[tuple[int, int]]] = defaultdict(set)
        for post in light:
            slug = str(post.get("slug") or "")
            if not slug:
                continue
            post_by_slug[slug] = post
            raw_prefix, chapter_part = _split_title(_title(post))
            key = _norm_prefix(raw_prefix)
            if key:
                prefix_of[slug] = key
            if chapter_part:
                m = _CHAPTER_NUM_RE.match(chapter_part)
                if m:
                    numbers_of[key].add((int(m.group(1)), int(m.group(2) or 0)))
        # Learn from index pages: a page linking known chapter posts is a
        # novel index; direct links and their prefixes vote for it.
        direct: dict[str, str] = {}
        votes: dict[str, Counter[str]] = defaultdict(Counter)
        page_url: dict[str, str] = {}
        seen_links: set[tuple[str, str]] = set()
        for page in pages:
            pslug = str(page.get("slug") or "")
            if not pslug:
                continue
            page_url[pslug] = str(page.get("URL") or "")
            content = str(page.get("content") or "")
            hrefs = re.findall(r"""href=["']([^"']+)["']""", content, re.IGNORECASE)
            for href in hrefs:
                seg = unquote(urlparse(href).path.rstrip("/").rsplit("/", 1)[-1])
                if seg not in post_by_slug or (pslug, seg) in seen_links:
                    continue
                seen_links.add((pslug, seg))
                direct.setdefault(seg, pslug)
                pkey = prefix_of.get(seg)
                if pkey:
                    votes[pkey][pslug] += 1
        learned: dict[str, str] = {}
        for key, counter in votes.items():
            top, n = counter.most_common(1)[0]
            if n > sum(counter.values()) - n:
                learned[key] = top

        def fuzzy_page(key: str) -> str | None:
            if len(key) < 5 or len(key.split()) < 1:
                return None
            best: tuple[int, str] | None = None
            for cand, page_slug in learned.items():
                if len(cand.split()) != len(key.split()):
                    continue
                dist = _edit_distance(key, cand)
                if dist > 2 or dist == 0:
                    continue
                if numbers_of.get(key, set()) & numbers_of.get(cand, set()):
                    continue
                if best is None or dist < best[0]:
                    best = (dist, page_slug)
            return best[1] if best else None

        groups: dict[str, dict[str, Any]] = {}
        by_page_slug: dict[str, str] = {}
        by_fallback_slug: dict[str, str] = {}
        post_group: dict[str, str] = {}

        def group_for_page(page_slug: str) -> dict[str, Any]:
            if page_slug not in groups:
                groups[page_slug] = {
                    "id": page_slug,
                    "page_slug": page_slug,
                    "page_url": page_url.get(page_slug, ""),
                    "title": "",
                    "posts": [],
                    "prefix_keys": set(),
                }
                by_page_slug[page_slug] = page_slug
            return groups[page_slug]

        def group_for_prefix(key: str) -> dict[str, Any]:
            gid = f"novel:{slugify(key)}"
            if gid not in groups:
                groups[gid] = {
                    "id": gid,
                    "page_slug": None,
                    "page_url": "",
                    "title": "",
                    "posts": [],
                    "prefix_keys": set(),
                }
                by_fallback_slug[slugify(key)] = gid
            return groups[gid]

        for post in light:
            slug = str(post.get("slug") or "")
            if not slug or slug not in prefix_of:
                continue
            key = prefix_of[slug]
            page_slug = learned.get(key) or direct.get(slug) or fuzzy_page(key)
            group = group_for_page(page_slug) if page_slug else group_for_prefix(key)
            group["posts"].append(post)
            group["prefix_keys"].add(key)
            post_group[slug] = str(group["id"])
        # Page groups only exist when a post was assigned to them above, so
        # pages that link no known chapter (e.g. an about page) never appear.
        pages_by_slug = {str(p.get("slug") or ""): p for p in pages}
        for group in groups.values():
            page_slug = group["page_slug"]
            if page_slug:
                page = pages_by_slug.get(page_slug) or {}
                heading = _index_heading(str(page.get("content") or ""))
                if heading:
                    group["title"] = heading
                    continue
            raw_names = Counter(_split_title(_title(p))[0] for p in group["posts"])
            if raw_names:
                group["title"] = raw_names.most_common(1)[0][0]
            elif page_slug:
                group["title"] = page_slug
            if not group["page_url"] and page_slug:
                group["page_url"] = page_url.get(page_slug, "")
        return groups, by_page_slug, by_fallback_slug, post_group

    def _ensure_index(self) -> None:
        if self._groups:
            return
        light = self._light_posts()
        pages = self._pages_all()
        (
            self._groups,
            self._by_page_slug,
            self._by_fallback_slug,
            self._post_group,
        ) = self._build_groups(light, pages)

    def _group_url(self, group: dict[str, Any]) -> str:
        if group["page_url"]:
            return str(group["page_url"])
        slug = str(group["id"]).removeprefix("novel:")
        return f"{self.home_url}novel/{slug}/"

    # -- catalog (cache-first, guide 4b) ------------------------------------ #

    def _download_catalog(self) -> list[dict[str, Any]]:
        light = self._enumerate(type_page=False, fields=_LIGHT_FIELDS, max_pages=_MAX_LIGHT_PAGES)
        if not light:
            raise LNException(f"No posts listed for {self.home_url}")
        pages = self._enumerate(type_page=True, fields=_PAGE_FIELDS, max_pages=_MAX_PAGE_PAGES)
        groups, _bp, _bf, _pg = self._build_groups(light, pages)
        rows: list[dict[str, Any]] = []
        pages_by_slug = {str(p.get("slug") or ""): p for p in pages}
        for group in groups.values():
            if not group["page_slug"] and len(group["posts"]) < _MIN_FALLBACK_CHAPTERS:
                continue
            cover: str | None = None
            page_slug = group["page_slug"]
            if page_slug:
                page = pages_by_slug.get(str(page_slug)) or {}
                cover = _index_cover(self, str(page.get("content") or ""))
            rows.append(
                {
                    "title": str(group["title"]),
                    "url": self._group_url(group),
                    "info": f"{len(group['posts'])} chapters",
                    "cover": cover,
                }
            )
        rows.sort(key=lambda r: str(r["title"]).lower())
        if len(rows) < 5:
            raise LNException(f"Catalog for {self.home_url} implausibly small: {len(rows)} novels")
        return rows

    def _fetch_catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return self._download_catalog()

    def _catalog(self) -> list[SearchResult]:
        return [
            SearchResult(
                title=str(r.get("title") or ""),
                url=str(r.get("url") or ""),
                info=r.get("info") or "",
                cover=r.get("cover"),
            )
            for r in self._fetch_catalog()
        ]

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel -------------------------------------------------------------- #

    def _is_locked(self, post: dict[str, Any]) -> bool:
        if post.get("has_password"):
            return True
        return super()._is_locked(post)

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """Novel name of a chapter post (template hook), or None if unassigned."""
        self._ensure_index()
        gid = self._post_group.get(_post_slug(post))
        if gid is None:
            return None
        group = self._groups.get(gid)
        if group is None:
            return None
        if not group["page_slug"] and len(group["posts"]) < _MIN_FALLBACK_CHAPTERS:
            return None
        return str(group["title"])

    def _resolve_group(self) -> dict[str, Any]:
        self._ensure_index()
        segs = [unquote(s) for s in urlparse(self.novel_url or "").path.split("/") if s]
        group: dict[str, Any] | None = None
        if segs and segs[-1] in self._by_page_slug:
            group = self._groups[self._by_page_slug[segs[-1]]]
        elif len(segs) >= 2 and segs[-2] == "novel" and segs[-1] in self._by_fallback_slug:
            group = self._groups[self._by_fallback_slug[segs[-1]]]
        elif segs and segs[-1] in self._post_group:
            group = self._groups[self._post_group[segs[-1]]]
        if group is None:
            # A pasted slugified group title (e.g. a search-result URL form).
            for cand in self._groups.values():
                if segs and slugify(str(cand["title"])) == slugify(segs[-1]):
                    group = cand
                    break
        if group is None:
            raise LNException(f"No novel found for {self.novel_url}")
        if not group["page_slug"] and len(group["posts"]) < _MIN_FALLBACK_CHAPTERS:
            raise LNException(f"No novel found for {self.novel_url}")
        self.novel_url = self._group_url(group)
        return group

    @staticmethod
    def _body_chapter_title(content: str) -> str | None:
        for line in _lines(content)[:3]:
            if _CHAPTER_HEAD_RE.match(line):
                return line
        return None

    def _read_novel(self, novel: Novel) -> None:
        group = self._resolve_group()
        gid = str(group["id"])
        self._bodies: dict[str, str] = {}
        seen: set[str] = set()
        locked = 0
        skipped_short = 0
        matches: list[dict[str, Any]] = []
        for post in super()._posts():
            if self._post_group.get(_post_slug(post)) != gid:
                continue
            url = str(post.get("URL") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            if self._is_locked(post):
                locked += 1
                continue
            content = str(post.get("content") or "")
            if _words(content) < _MIN_CHAPTER_WORDS:
                skipped_short += 1
                continue
            matches.append(post)
            self._bodies[url] = content.strip()
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if skipped_short:
            logger.info(
                "Skipped %d short/image-only post(s) of %s",
                skipped_short,
                self.novel_url,
            )
        if not matches:
            raise LNException(f"No chapters for {self.novel_url}")
        self.novel_title = str(group["title"])
        for post in matches:
            title = _title(post)
            _prefix, chapter_part = _split_title(title)
            chapter_title = chapter_part or ""
            if not chapter_part:
                chapter_title = self._body_chapter_title(str(post.get("content") or "")) or ""
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=str(post["URL"]),
                    title=chapter_title,
                    volume=1,
                )
            )
        # Reading order is numeric when every chapter carries a unique one
        # (a split chapter can be posted out of order); otherwise date order.
        parsed: list[tuple[int, int]] = []
        all_parsed = True
        for ch in self.chapters:
            m = _CHAPTER_NUM_RE.match(ch.title or "")
            if m is None:
                all_parsed = False
                break
            parsed.append((int(m.group(1)), int(m.group(2) or 0)))
        if all_parsed and len(set(parsed)) == len(parsed):
            order = sorted(range(len(self.chapters)), key=lambda i: parsed[i])
            self.chapters = [self.chapters[i] for i in order]
            for n, ch in enumerate(self.chapters, 1):
                ch.id = n
        if any(
            body and DISCLOSURE_RE.search(" ".join(_lines(body))) for body in self._bodies.values()
        ):
            novel.has_mtl = True
        self.volumes = [Volume(id=1)]
        self._apply_index_page(group)

    def _apply_index_page(self, group: dict[str, Any]) -> None:
        page_slug = group["page_slug"]
        if not page_slug:
            # Page-less group: translator credit still comes from the bodies.
            self._apply_translator_credit()
            return
        page = next(
            (p for p in self._pages_all() if str(p.get("slug") or "") == page_slug),
            None,
        )
        if page is None:
            self._apply_translator_credit()
            return
        lines = _lines(str(page.get("content") or ""))
        for line in lines:
            m = _AUTHOR_RE.match(line)
            if m:
                author = m.group(1).strip(" .")
                if author and re.search(r"[^\W\d_]", author, re.UNICODE):
                    self.novel_author = author
                break
        for line in lines:
            m = _TRANSLATION_LINE_RE.match(line)
            if m:
                status = _parse_status(m.group(1))
                if status is not None:
                    self.status = status
                break
        synopsis = _index_synopsis(lines)
        if synopsis:
            self.novel_synopsis = synopsis
        cover = _index_cover(self, str(page.get("content") or ""))
        if cover:
            self.novel_cover = cover
        self._apply_translator_credit()

    def _apply_translator_credit(self) -> None:
        counts: Counter[str] = Counter()
        for body in self._bodies.values():
            for line in _lines(body)[:4]:
                m = _TRANSLATOR_RE.match(line)
                if m:
                    counts[m.group(1).strip()] += 1
                    break
        if counts:
            name, n = counts.most_common(1)[0]
            if name and n * 2 >= max(1, len(self._bodies)):
                self.translators = [name]

    # -- chapter ------------------------------------------------------------ #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        root = soup.body
        for hr in root.find_all("hr"):
            hr.decompose()
        for el in list(root.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "div", "li"])):
            if not el.parent:
                continue
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                if el.name == "p":
                    el.decompose()
                continue
            if len(text) >= 300:
                continue
            low = text.lower()
            if (
                _CREDIT_RE.match(text)
                or low in _NAV_TEXTS
                or _NAV_COMBO_RE.match(low)
                or _READ_COMPLETE_RE.match(low)
            ):
                el.decompose()
        return "".join(str(c) for c in root.contents)


def _parse_status(value: str) -> NovelStatus | None:
    low = value.strip().lower()
    if low in ("progressing", "ongoing", "in progress", "translating"):
        return NovelStatus.ongoing
    if low in ("completed", "complete", "finished"):
        return NovelStatus.completed
    if low in ("hiatus", "on hiatus"):
        return NovelStatus.hiatus
    if low in ("dropped", "cancelled", "canceled"):
        return NovelStatus.cancelled
    return None


def _index_heading(content: str) -> str:
    m = re.search(r"<h1[^>]*>(.*?)</h1>", content or "", re.IGNORECASE | re.DOTALL)
    if m:
        heading = _clean(re.sub(r"<[^>]+>", " ", m.group(1)))
        if heading:
            return heading
    lines = _lines(content)
    return lines[0] if lines else ""


def _index_synopsis(lines: list[str]) -> str:
    out: list[str] = []
    seen: set[str] = set()
    in_syn = False
    for line in lines:
        norm = _clean(line)
        if not in_syn:
            m = _SYNOPSIS_HEAD_RE.match(norm)
            if m and (norm.lower().startswith("synopsis")):
                in_syn = True
                rest = m.group(1).strip(" :")
                if rest and re.search(r"[A-Za-z0-9]", rest):
                    out.append(rest)
                    seen.add(rest)
                continue
            continue
        if _SYN_STOP_RE.match(norm):
            break
        if not re.search(r"[A-Za-z0-9]", norm):
            continue
        if norm in seen:
            break
        seen.add(norm)
        out.append(norm)
    return "\n".join(out).strip()


def _index_cover(crawler: ReaddotblWordpressComCrawler, content: str) -> str | None:
    soup = crawler.make_soup(content)
    img = soup.select_one("img")
    if not img:
        return None
    url = crawler.image_url(img)
    if not url or _PLACEHOLDER_RE.search(url):
        return None
    return _photon(url)
