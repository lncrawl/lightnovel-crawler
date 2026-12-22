"""nyxtranslation.home.blog (mapped domain nyx-translation.com) — English translations.

Route: WordPress.com public API (``WordPressComBlogTemplate``). The blog has a
single category (``uncategorized``, every post), so there is no per-novel
category and no per-novel page on the site. Novels are grouped dynamically from
the post titles: every chapter title is ``"<Novel> – <descriptor>"`` where the
descriptor is ``Vol N Chapter M Part P``, ``Chapter N``, a prologue/side-story
marker or a named extra ending in a number ("Loki's Notebook 8"). The prefix is
the novel name (``novel_key``); the descriptor becomes the chapter title.
A leading ``Vol N`` in the descriptor is parsed into the chapter's volume
and stripped from the title (a chapter without one keeps the previous
chapter's volume); prefixes that slugify alike (quote variants) are one
novel.

Novel identity is synthesized from the prefix: ``<home>novel/<prefix slug>/``
(the slug is ``slugify`` of the prefix, which is what the template matches a
novel URL by). A bare chapter-post URL does not name a novel and is not a
novel URL for this source.

Listing limits (politeness): ``read_novel`` fetches the novel's posts with
the API ``search`` parameter (title words as search terms, oldest first) and
keeps the ones whose prefix slug matches, up to 15 search pages — a novel
behind more search hits than that may lose its newest chapters (logged). The
API search returns nothing for long queries (a 19-word title query found 0
posts where its 9-word prefix found 607), so the search terms are capped at
the first 8 words; the prefix match afterwards is exact, so recall only needs
the capped terms to appear in the novel's titles.
``search`` reads at most 2 search pages and keeps prefixes containing all
query terms (the API search also matches bodies, so unfiltered groups would
return novels that only mention the words). No enumeration of all posts per
call.

The posts carry no author, synopsis or status, and tags are site/title variants
("NyX Translation", "... English Translation"), so none are set. The cover is
the novel posts' dominant ``featured_image`` unless its file name is a
placeholder/screenshot name (``screenshot_*.png``, ``000000.jpeg``), in which
case there is no cover. Bodies drop the leading TN support appeal, sponsored /
credit lines, separator rules, spacer divs and the trailing nav line.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core import Chapter, Novel, SearchResult, Volume
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_FIELDS = "ID,title,URL,content,categories,tags,date,featured_image"
_MAX_SEARCH_PAGES = 15  # read_novel: search pages for one novel's posts
_MAX_QUERY_PAGES = 2  # search: search pages per query
_MAX_QUERY_WORDS = 8  # API search returns nothing for long multi-word queries
_DEFAULT_HOST = "nyx-translation.com"
_SPLIT_RE = re.compile(r"\s+[–—-]\s+")
_SUFFIX_RE = re.compile(
    r"^(?:vol(?:ume)?\.?\s+\d+\b|chapter\s+\d+\b|prologue\b|epilogue\b|interlude\b"
    r"|side\s+stor(?:y|ies)\b|side\s+chapter\b|afterword\b|illustration\b)",
    re.IGNORECASE,
)
_VOL_RE = re.compile(r"^(?:vol\.?|volume)\s+(\d+)\b", re.IGNORECASE)
_BOILER_RE = re.compile(
    r"please read my translations only on"
    r"|if you like my translations,?\s+please support"
    r"|sponsored chapter by\b"
    r"|^(?:TN|TL|ED|PR)\s*:",
    re.IGNORECASE,
)
_NAV_RE = re.compile(
    r"^(?:[←→«»<>\s|]|previous|prev|next|table of contents?|toc|home|back)+$",
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(
    r"^(?:screenshot|000\d|blank|placeholder|no[-_]image|default)", re.IGNORECASE
)


def _clean_text(text: str) -> str:
    return " ".join(unescape(text or "").replace("\xa0", " ").split())


def _split_title(title: str) -> tuple[str, str | None]:
    """("<Novel>", "<descriptor>") split at the last spaced dash, or (title, None)."""
    text = _clean_text(title)
    matches = list(_SPLIT_RE.finditer(text))
    if not matches:
        return text, None
    m = matches[-1]
    return text[: m.start()].strip(), text[m.end() :].strip()


def _is_chapter_suffix(suffix: str) -> bool:
    """A chapter descriptor: Vol/Chapter/prologue-style, or a short named extra
    ending in a number ("Loki's Notebook 8", "Side Chapter 4")."""
    if _SUFFIX_RE.match(suffix):
        return True
    return bool(re.search(r"\b\d+\s*$", suffix)) and len(suffix.split()) <= 6


def _kind_of(suffix: str) -> str | None:
    """Chapter kind the site itself marks in the descriptor, or None for main."""
    if re.search(r"\bPrologue\b", suffix, re.IGNORECASE):
        return "prologue"
    if re.search(r"\bEpilogue\b", suffix, re.IGNORECASE):
        return "epilogue"
    if re.search(r"\bIllustration", suffix, re.IGNORECASE):
        return "illustration"
    if re.search(r"\bAfterword\b", suffix, re.IGNORECASE):
        return "side"
    if re.search(r"side\s+stor|side\s+chapter", suffix, re.IGNORECASE):
        return "side"
    # A named extra that is neither a Vol nor a Chapter ("Loki's Notebook 8").
    if not _SUFFIX_RE.match(suffix) and re.search(r"\b\d+\s*$", suffix):
        return "side"
    return None


def _novel_url(home: str, prefix: str) -> str:
    return f"{home if home.endswith('/') else home + '/'}novel/{slugify(prefix)}/"


class NYXTranslation(WordPressComBlogTemplate):
    base_url = [
        "https://nyx-translation.com/",
        "https://nyxtranslation.home.blog/",
    ]
    language = "en"
    has_manga = False
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    _fetched: list[dict[str, Any]]

    def initialize(self) -> None:
        super().initialize()
        self._fetched = []

    # -- transport -------------------------------------------------------- #

    def _fetch_posts(
        self, *, search: str | None, order: str, max_pages: int
    ) -> list[dict[str, Any]]:
        """One pass over the posts API (``search`` term or newest/oldest), capped."""
        host = urlparse(self.home_url).netloc or _DEFAULT_HOST
        posts: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(max_pages):
            url = f"{_API}{host}/posts/?number=100&fields={_FIELDS}&order={order}"
            if search:
                url += "&search=" + quote(search, safe="")
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d pages of %s posts (search=%r): later posts not read",
                max_pages,
                host,
                search,
            )
        return posts

    def _posts(self) -> list[dict[str, Any]]:
        """Posts matching the novel in the URL, via API search on its title words.

        The template keeps the ones whose prefix slugifies to the URL slug.
        """
        if not self.novel_url:
            return []
        slug = unquote(self.novel_url.rstrip("/").rsplit("/", 1)[-1])
        words = " ".join(slugify(slug).split("-")[:_MAX_QUERY_WORDS]).strip()
        if not words:
            return []
        self._fetched = self._fetch_posts(search=words, order="ASC", max_pages=_MAX_SEARCH_PAGES)
        return self._fetched

    # -- grouping --------------------------------------------------------- #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        prefix, suffix = _split_title(post.get("title") or "")
        if not prefix or suffix is None or not _is_chapter_suffix(suffix):
            return None
        return prefix

    def _grouped(self, posts: list[dict[str, Any]]) -> list[tuple[str, int]]:
        """(prefix, post count) in first-appearance order.

        Prefixes that slugify alike (a quote-spacing variant) are one novel:
        group by slug, keeping the most frequent title spelling.
        """
        counts: Counter[str] = Counter()
        titles: dict[str, Counter[str]] = {}
        order: list[str] = []
        for post in posts:
            prefix = self.novel_key(post)
            if prefix is None:
                continue
            slug = slugify(prefix)
            if slug not in titles:
                order.append(slug)
                titles[slug] = Counter()
            titles[slug][prefix] += 1
            counts[slug] += 1
        return [(titles[slug].most_common(1)[0][0], counts[slug]) for slug in order]

    # -- search ------------------------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        api_query = " ".join(query.split()[:_MAX_QUERY_WORDS])
        posts = self._fetch_posts(search=api_query, order="ASC", max_pages=_MAX_QUERY_PAGES)
        tokens = [t for t in re.findall(r"\w+", query.lower()) if t]
        groups = self._grouped(posts)
        # Most posts in the sample first: the novel itself beats body mentions.
        groups.sort(key=lambda kv: -kv[1])
        return [
            SearchResult(title=prefix, url=_novel_url(self.home_url, prefix))
            for prefix, _n in groups
            if all(t in prefix.lower() for t in tokens)
        ][:50]

    # -- novel -------------------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        # Volume from a leading "Vol N" in the descriptor; a chapter without
        # one keeps the previous chapter's volume. Numbering restarts per
        # volume, so volumes are renumbered in first-appearance order.
        vol = 1
        seen_vols: list[int] = []
        has_vol_marker = False
        for ch in novel.chapters:
            _prefix, suffix = _split_title(ch.title)
            if suffix:
                ch.title = suffix
                m = _VOL_RE.match(suffix)
                if m:
                    has_vol_marker = True
                    vol = int(m.group(1))
                    rest = suffix[m.end() :].strip()
                    if rest:
                        ch.title = rest
            ch.volume = vol
            if vol not in seen_vols:
                seen_vols.append(vol)
            kind = _kind_of(ch.title)
            if kind:
                ch["kind"] = kind
        renumbered = {site_vol: i + 1 for i, site_vol in enumerate(seen_vols)}
        for ch in novel.chapters:
            if ch.volume is not None:
                ch.volume = renumbered[ch.volume]
        novel.volumes = [
            Volume(id=i + 1, title=f"Volume {site_vol}" if has_vol_marker else "")
            for i, site_vol in enumerate(seen_vols)
        ] or [Volume(id=1)]
        self._parse_cover(novel)

    def _parse_cover(self, novel: Novel) -> None:
        """The novel's dominant featured image, unless it is a placeholder name."""
        slug = slugify(unquote(self.novel_url.rstrip("/").rsplit("/", 1)[-1]))
        posts = [
            p
            for p in getattr(self, "_fetched", [])
            if (name := self.novel_key(p)) is not None and slugify(name) == slug
        ]
        images = Counter(
            str(p["featured_image"]).split("?")[0] for p in posts if p.get("featured_image")
        )
        if not images:
            return
        url, count = images.most_common(1)[0]
        if count * 2 < len(posts):
            return
        filename = urlparse(url).path.rsplit("/", 1)[-1]
        if _PLACEHOLDER_RE.match(filename):
            logger.info(
                "No cover for %s: featured image %s is a placeholder name",
                slug,
                filename,
            )
            return
        novel.cover_url = url

    # -- chapter body --------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if soup.body is None:
            return html
        for hr in soup.body.find_all("hr"):
            hr.decompose()
        for el in list(soup.body.find_all(["p", "div", "li", "h1", "h2", "h3", "h4"])):
            if el.parent is None:
                continue
            if el.name == "div" and not el.get_text(strip=True) and not el.find("img"):
                el.decompose()
                continue
            text = _clean_text(el.get_text(" ", strip=True))
            if not text:
                if el.name in ("p", "li"):
                    el.decompose()
                continue
            if len(text) > 500:
                continue
            if _BOILER_RE.search(text) or _NAV_RE.match(text):
                el.decompose()
        return "".join(str(c) for c in soup.body.contents)
