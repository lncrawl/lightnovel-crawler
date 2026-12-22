"""suzurantranslations.wordpress.com (Suzuran Translations) - human translations of
Japanese BL light novels.

WordPress.com blog read through the public API (``WordPressComBlogTemplate``);
the blog host answers browsers with a checking challenge. A novel is the title
prefix of its posts ("<Title> - Chapter N", "<Title> Chapter N", "<Title>: ...
Extra", "<Title> Vol 1 Ch 1"); announcement posts carry no such prefix and are
not chapters. One novel's chapters sit in Uncategorized (the rest are filed by
category), and one novel is filed under two duplicate categories, so titles are
the only route that sees every novel exactly once. Extra posts whose titles
lead with a chapter-type label ("Epilogue: Katenai Aite Chapter 1") belong to
the novel whose posts precede them.

Each novel page (slugified title) carries a cover, the original and romaji
titles as headings, a Summary synopsis, an Author line and a warnings & tags
line; those are read for the novel metadata.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, quote_plus

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, SearchResult
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import tag_text

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/suzurantranslations.wordpress.com/"
_API_V2 = "https://public-api.wordpress.com/wp/v2/sites/suzurantranslations.wordpress.com/"
_MAX_PAGES = 20
_TITLE_RE = re.compile(
    r"^(.+?)\s*(?:[–—\-:]\s*)?(?:Chapter|Ch\.?|Extras?|Epilogue|Prologue|Vol\.?\s*\d)\b",
    re.IGNORECASE,
)
_AUTHOR_RE = re.compile(r"^Author\s*[:\-–—]\s*(.+)$", re.IGNORECASE)
_ILLUSTRATOR_TAIL_RE = re.compile(r"\s+(?:Cover\s+)?Illustrator\b.*$", re.IGNORECASE)
_ADULT_TAG_RE = re.compile(r"(?:r18|nsfw|18\+)|^explicit content", re.IGNORECASE)
_TAGS_RE = re.compile(r"^warnings\s*&\s*tags\s*:\s*(.+)$", re.IGNORECASE)
_DECOR_RE = re.compile(r"[♡✦•·—–\-]{2,}")
_LEAD_RE = re.compile(r"^\s*(?:chapter|ch\.?|extras?|epilogue|prologue)\b", re.IGNORECASE)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return clean
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _clean(title: str) -> str:
    return " ".join(unescape(title).split())


def _novel_key(title: str) -> str | None:
    cleaned = _clean(title)
    if _LEAD_RE.match(cleaned):
        return None
    m = _TITLE_RE.match(cleaned)
    return m.group(1).strip() if m else None


class SuzuranTranslationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://suzurantranslations.wordpress.com/"]
    language = "en"

    def novel_key(self, post: dict[str, Any]) -> str | None:
        return _novel_key(str(post.get("title") or ""))

    # -- search / browse (titles only; the blog holds few posts) -------- #

    def _catalog(self) -> list[SearchResult]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(list[SearchResult], cached)
        counts: dict[str, int] = {}
        last_key: str | None = None
        handle: str | None = None
        seen_handles: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = f"{_API}posts/?number=100&fields=ID,title,URL,date&order=ASC"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = data.get("posts") or []
            for post in batch:
                key = self.novel_key(post)
                if key is None and _LEAD_RE.match(_clean(str(post.get("title") or ""))):
                    key = last_key
                if key:
                    counts[key] = counts.get(key, 0) + 1
                    last_key = key
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen_handles:
                break
            seen_handles.add(handle)
        catalog = [
            SearchResult(
                title=title,
                url=f"{self.home_url}{slugify(title)}/",
                info=f"{count} chapters",
            )
            for title, count in sorted(counts.items(), key=lambda kv: -kv[1])
        ]
        self._catalog_cache = catalog
        return catalog

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel ---------------------------------------------------------- #

    def _posts(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_posts_cache", None)
        if cached is None:
            cached = super()._posts()
            self._posts_cache = cached
        return cast(list[dict[str, Any]], cached)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        self._append_lead_posts()
        name = r"\s+".join(re.escape(w) for w in self.novel_title.split())
        prefix = re.compile(rf"^{name}\s*(?:[–—\-:]\s*)?", re.IGNORECASE)
        for ch in self.chapters:
            ch.title = prefix.sub("", _clean(ch.title)).strip()
        self._parse_series_page()
        if self.novel_cover:
            self.novel_cover = _photon(self.novel_cover)

    def _append_lead_posts(self) -> None:
        """Marker-leading extra posts belong to the preceding novel (docstring)."""
        posts = self._posts()
        have = {ch.url for ch in self.chapters}
        dates = {str(p.get("URL") or ""): str(p.get("date") or "") for p in posts}
        additions: list[tuple[str, Chapter]] = []
        last_key: str | None = None
        for post in posts:
            title = _clean(str(post.get("title") or ""))
            key = _novel_key(title)
            if key is None and _LEAD_RE.match(title):
                key = last_key
            if key:
                last_key = key
            url = str(post.get("URL") or "")
            if key == self.novel_title and url and url not in have:
                if self._is_locked(post):
                    continue
                self._bodies[url] = (post.get("content") or "").strip()
                additions.append(
                    (
                        str(post.get("date") or ""),
                        Chapter(id=0, url=url, title=title, volume=1),
                    )
                )
        if not additions:
            return
        logger.info(
            "Reattributed %d marker-leading post(s) to %s",
            len(additions),
            self.novel_title,
        )
        merged = [(dates.get(ch.url, ""), ch) for ch in self.chapters] + additions
        merged.sort(key=lambda dc: dc[0])
        self.chapters = [ch for _, ch in merged]
        for n, ch in enumerate(self.chapters, 1):
            ch.id = n

    def _parse_series_page(self) -> None:
        slug = quote_plus(slugify(self.novel_title))
        data = self.get_json(f"{_API_V2}pages?slug={slug}&_fields=content.rendered")
        if not isinstance(data, list) or not data:
            return
        soup = self.make_soup(str((data[0].get("content") or {}).get("rendered") or ""))
        img = soup.select_one("img")
        if img:
            orig = img.get("data-orig-file") or self.image_url(img)
            if orig:
                self.novel_cover = str(orig).split("?")[0] or None

        alt: list[str] = []
        synopsis: list[str] = []
        in_desc = False
        seen_summary = False
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5"]):
            text = tag_text(el)
            if not text:
                continue
            if el.name != "p" and not seen_summary:
                if text.lower() == "summary":
                    seen_summary = True
                    in_desc = True
                    continue
                cleaned = " ".join(_DECOR_RE.sub(" ", text).split()).strip(" ♡✦•·")
                if cleaned and cleaned.lower() != self.novel_title.lower() and len(cleaned) > 2:
                    alt.append(cleaned)
                continue
            if not in_desc:
                continue
            if el.name != "p":
                if text.lower() == "table of contents":
                    break
                continue
            m_author = _AUTHOR_RE.match(text)
            if m_author:
                author = _ILLUSTRATOR_TAIL_RE.sub("", m_author.group(1)).strip()
                author = author.strip(" -–—:")
                if author:
                    self.novel_author = author
                continue
            m_tags = _TAGS_RE.match(text)
            if m_tags:
                raw_tags = [t.strip() for t in m_tags.group(1).split(",") if t.strip()]
                if any(_ADULT_TAG_RE.search(t) for t in raw_tags):
                    self._n.is_adult = True
                tags: list[str] = []
                for raw in raw_tags:
                    # Drop a trailing bare footnote integer ("... adultery 1").
                    t = re.sub(r"\s+\d+\s*$", "", raw).strip()
                    if (
                        t
                        and t.lower() != "explicit content"
                        and "(" not in t
                        and not t.lower().startswith("but ")
                    ):
                        tags.append(t)
                self.tags = tags
                continue
            if text.lower().startswith("word count"):
                continue
            synopsis.append(text)
        if synopsis:
            self.novel_synopsis = "\n\n".join(synopsis).strip()
        if alt:
            self.alternative_titles = alt
