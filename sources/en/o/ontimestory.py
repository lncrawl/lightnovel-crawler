"""ontimestory.eu (OnTimeStory) - English BL fan translations, self-hosted WordPress.

One post category = one novel, posts = chapters, read through the REST API
(``WpCategoryTemplate``), but every URL carries an ``/index.php/`` prefix:
the API lives at ``/index.php/wp-json/wp/v2/`` (the template's ``api``
property is overridden to add the prefix; ``base_url`` stays the bare host so
the source key and host routing are unaffected).

Novel pages are WordPress pages under a status page
(``/index.php/<status>/<slug>/``); each lists its chapter links. Category
slugs do not always match the page slug (acronym categories, renamed novels),
so a page URL is resolved to its category through the first chapter link on
the page. The page gives the title, synopsis (the paragraphs before the
chapter list), cover (its featured media) and status (its parent page).
Translator/editor/proofreader credits are sampled from chapter tails, falling
back to the WordPress author of the chapter posts. Credit lines, the
comment-notice paragraph and the Patreon/Ko-fi support figures are stripped
from chapter bodies.
"""

from __future__ import annotations

import difflib
from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_MAX_PAGES = 50
_DATED_POST_RE = re.compile(r"/\d{4}/\d{2}/\d{2}/")
_DATE_RE = re.compile(r"/(\d{4}/\d{2}/\d{2})/")
_NUM_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?)\s*(\d+)(?:\.(\d+))?"
    r"(?:\s*(?:part|pt\.?)\s*(\d+))?",
    re.IGNORECASE,
)
_CREDIT_LABEL_RE = re.compile(
    r"\b(Translator|Translated by|Editor|Edited by|Proofread(?:er)?|Proofreader)"
    r"\s*:?\s*([^.;]+?)(?=\s*\b(?:Translator|Translated by|Editor|Edited by|"
    r"Proofread\w*|Support translation)\b|\s*$)",
    re.IGNORECASE,
)
_CREDIT_PARA_RE = re.compile(
    r"^\s*(?:edited by|edited|proofread\w*|translator|support translation)\b\s*:?",
    re.IGNORECASE,
)
_COMMENT_RE = re.compile(r"when you write your first comment", re.IGNORECASE)
_SECTION_LABEL_RE = re.compile(r"^\s*(?:world|arc|volume|book|part)\s*\d+\s*$", re.IGNORECASE)
_FOLD = {"‘": "'", "’": "'", "“": '"', "”": '"', " ": " "}
_STATUS_BY_SLUG = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hitus-dropped": NovelStatus.hiatus,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.hiatus,
}


def _fold(text: str) -> str:
    return "".join(_FOLD.get(ch, ch) for ch in text)


def _norm_words(text: str) -> str:
    return " ".join(re.findall(r"[\w]+", unescape(text or "").lower()))


def _clean_chapter_title(title: str, novel: str) -> str:
    """Drop a novel-name (or its acronym) prefix from a chapter title."""
    t = title.strip()
    if not novel.strip() or not t:
        return t
    folded_t, folded_n = _fold(t), _fold(novel.strip())
    rest = re.sub(rf"^\s*{re.escape(folded_n)}\s*[-–—:|]*\s*", "", folded_t, flags=re.IGNORECASE)
    if rest == folded_t or not rest.strip():
        words = re.findall(r"[A-Za-z0-9]+", folded_n)
        acronym = "".join(w[0] for w in words).upper()
        if len(acronym) >= 2:
            m = re.match(rf"^\s*{re.escape(acronym)}(?=[\s\-–—:|])", folded_t, re.IGNORECASE)
            if m:
                rest = folded_t[m.end() :]
        if rest == folded_t or not rest.strip():
            return t
    return rest.strip(" \t-–—:|()[]") or t


def _num_key(title: str) -> tuple[int, int] | None:
    m = _NUM_RE.search(title or "")
    if not m:
        return None
    minor = m.group(2) or m.group(3) or 0
    return int(m.group(1)), int(minor)


def _sort_within_day(chapters: list[Chapter]) -> None:
    """Order same-day bulk uploads by chapter number; other slots keep their place."""
    groups: dict[str, list[int]] = {}
    for i, ch in enumerate(chapters):
        m = _DATE_RE.search(ch.url or "")
        if m:
            groups.setdefault(m.group(1), []).append(i)
    if not groups:
        return
    ordered = list(chapters)
    for idxs in groups.values():
        parsed = [(i, k) for i in idxs if (k := _num_key(ordered[i].title or ""))]
        if len(parsed) < 2:
            continue
        ranked = [ordered[i] for i, _ in sorted(parsed, key=lambda p: p[1])]
        for slot, item in zip([i for i, _ in parsed], ranked):
            ordered[slot] = item
    chapters[:] = ordered


def _split_names(value: str) -> list[str]:
    parts = re.split(r"\s*(?:,|&|\band\b)\s*", value)
    out: list[str] = []
    for part in parts:
        name = part.strip(" \t-–—:|()[]")
        if name and len(name) <= 40 and name.lower() not in out:
            out.append(name)
    return out


class OnTimeStoryCrawler(WpCategoryTemplate):
    base_url = ["https://ontimestory.eu/"]
    language = "en"
    can_search = True
    chapter_body_selector = ".entry-content"
    landing_link_selector = ""
    excluded_categories = WpCategoryTemplate.excluded_categories | {"bez-kategorii"}
    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    _pages_cache: list[dict[str, Any]] | None = None
    _matched_page: dict[str, Any] | None = None

    def initialize(self) -> None:
        super().initialize()
        self._pages_cache = None
        self._matched_page = None

    @property
    def api(self) -> str:
        return f"{self.home_url}index.php/wp-json/wp/v2/"

    def _cat_result(self, c: dict[str, Any]) -> SearchResult:
        title = unescape(c.get("description") or c.get("name", "")).strip() or c.get("name", "")
        return SearchResult(
            title=title,
            url=c.get("link") or f"{self.home_url}category/{c['slug']}/",
            info=f"{c.get('count', 0)} chapters",
        )

    # -- pages ---------------------------------------------------------- #

    def _pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            out: list[dict[str, Any]] = []
            for page in range(1, 4):
                data = self._api(
                    f"pages?per_page=100&page={page}"
                    "&_fields=id,slug,link,title,parent,content,featured_media"
                )
                if not isinstance(data, list) or not data:
                    break
                out += [p for p in data if isinstance(p, dict)]
                if len(data) < 100:
                    break
            self._pages_cache = out
        return self._pages_cache

    def _page_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = unquote(slug).lower()
        for page in self._pages():
            if unquote(str(page.get("slug", ""))).lower() == want:
                return page
        return None

    def _chapter_links(self, page: dict[str, Any]) -> list[str]:
        html = (page.get("content") or {}).get("rendered", "")
        soup = self.scraper.make_soup(html)
        links: list[str] = []
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            if _DATED_POST_RE.search(unquote(urlparse(href).path)):
                links.append(href)
        return links

    def _cat_id_from_page(self, page: dict[str, Any]) -> int | None:
        links = self._chapter_links(page)
        if not links:
            return None
        post_slug = links[0].rstrip("/").split("/")[-1]
        data = self._api(f"posts?slug={quote_plus(post_slug)}&_fields=categories")
        if not isinstance(data, list) or not data:
            return None
        post_cats = (data[0].get("categories") or []) if isinstance(data[0], dict) else []
        novel_ids = {c["id"] for c in self._categories("", 1)}
        for cid in post_cats:
            if cid in novel_ids:
                return cast(int, cid)
        return cast(int, post_cats[0]) if post_cats else None

    # -- novel ---------------------------------------------------------- #

    def novel_category(self, novel: Novel) -> dict[str, Any]:
        self._matched_page = None
        url = self.absolute_url(novel.url)
        slug = unquote(url.rstrip("/").split("/")[-1])
        data = self._api(
            f"categories?slug={quote_plus(slug)}&_fields=id,name,slug,link,count,description"
        )
        if isinstance(data, list) and data and self._is_novel_cat(data[0]):
            return cast(dict[str, Any], data[0])

        page = self._page_by_slug(slug)
        if page is not None:
            self._matched_page = page
            cat_id = self._cat_id_from_page(page)
            if cat_id is not None:
                cat = self._api(f"categories/{cat_id}?_fields=id,name,slug,link,count,description")
                if isinstance(cat, dict) and cat.get("id") is not None:
                    return cat

        # Fallbacks: slug containment, then a fuzzy title match on name/description.
        cats = self._categories("", 1)
        contain = [
            c
            for c in cats
            if str(c.get("slug", "")).lower() in slug.lower()
            or slug.lower() in str(c.get("slug", "")).lower()
        ]
        if contain:
            return max(contain, key=lambda c: len(str(c.get("slug", ""))))
        target = _norm_words(
            unescape((page.get("title") or {}).get("rendered", "")) if page else slug
        )
        best: dict[str, Any] | None = None
        best_ratio = 0.0
        for c in cats:
            for cand in (c.get("name", ""), c.get("description", "")):
                ratio = difflib.SequenceMatcher(None, target, _norm_words(str(cand))).ratio()
                if ratio > best_ratio:
                    best, best_ratio = c, ratio
        if best is not None and best_ratio >= 0.8:
            return best
        raise LNException(f"No category for {self.novel_url}")

    def _is_novel_cat(self, cat: dict[str, Any]) -> bool:
        return str(cat.get("slug", "")).lower() not in self.excluded_categories and bool(
            cat.get("count")
        )

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        """Deferred: extra metadata samples the chapter posts parsed with the TOC."""

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        self.parse_novel_extras(self._category, PageSoup(), novel)
        _sort_within_day(novel.chapters)
        for idx, ch in enumerate(novel.chapters, 1):
            ch.title = _clean_chapter_title(ch.title or "", novel.title)
            ch.id = idx

    def _match_page(self, cat: dict[str, Any], novel: Novel) -> dict[str, Any] | None:
        if self._matched_page is not None:
            return self._matched_page
        pages = self._pages()
        if not pages:
            return None
        first_path = ""
        if novel.chapters:
            first_path = unquote(urlparse(novel.chapters[0].url).path).rstrip("/")
        best: dict[str, Any] | None = None
        best_key: tuple[int, int, int] = (-1, -1, -1)
        cat_slug = str(cat.get("slug", "")).lower()
        for page in pages:
            links = self._chapter_links(page)
            has_first = int(
                bool(first_path)
                and any(unquote(urlparse(h).path).rstrip("/") == first_path for h in links)
            )
            slug_exact = int(str(page.get("slug", "")).lower() == cat_slug)
            key = (has_first, len(links), slug_exact)
            if key > best_key and (has_first or slug_exact):
                best, best_key = page, key
        if best is not None:
            return best
        for page in pages:
            pslug = str(page.get("slug", "")).lower()
            title = _norm_words((page.get("title") or {}).get("rendered", ""))
            if (cat_slug and (cat_slug in pslug or pslug in cat_slug)) or title in {
                _norm_words(str(cat.get("name", ""))),
                _norm_words(str(cat.get("description", ""))),
            }:
                return page
        return None

    def _page_status(self, page: dict[str, Any]) -> NovelStatus | None:
        by_id = {p.get("id"): p for p in self._pages()}
        parent = by_id.get(page.get("parent")) or {}
        slug = str(parent.get("slug", "")).lower()
        if slug in _STATUS_BY_SLUG:
            return _STATUS_BY_SLUG[slug]
        title = unescape((parent.get("title") or {}).get("rendered", "")).lower()
        if "ongoing" in title:
            return NovelStatus.ongoing
        if "complet" in title:
            return NovelStatus.completed
        if "hitus" in title or "dropped" in title:
            return NovelStatus.hiatus
        return None

    def _page_synopsis(self, page: dict[str, Any], title: str = "") -> str:
        soup = self.scraper.make_soup((page.get("content") or {}).get("rendered", ""))
        body = soup.body or soup
        paras: list[str] = []
        for el in body.find_all(["p", "li", "blockquote", "h1", "h2", "h3", "h4"]):
            if el.name not in ("p", "li", "blockquote"):
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                # Empty cover-image-link paragraphs carry a dated link but no
                # text; they precede the blurb and must not end the scan.
                continue
            if any(
                _DATED_POST_RE.search(unquote(urlparse(str(a.get("href", ""))).path))
                for a in el.find_all("a", href=True)
            ):
                break
            if _SECTION_LABEL_RE.match(text):
                continue
            if _norm_words(text) == _norm_words(title):
                continue
            paras.append(text)
        return "\n".join(paras)

    def _synopsis_fallback_page(
        self, matched: dict[str, Any], title_text: str
    ) -> dict[str, Any] | None:
        """Another page for the same novel carrying a blurb, or None.

        A novel can have two pages with the same slug under different status
        parents (ongoing / hiatus): the matched one may be a bare chapter
        list while the other carries the blurb. Same slug, or same title
        with a shared chapter link, counts as the same novel.
        """
        slug = unquote(str(matched.get("slug", ""))).lower()
        title = _norm_words((matched.get("title") or {}).get("rendered", ""))
        if not slug and not title:
            return None
        matched_links = {
            unquote(urlparse(h).path).rstrip("/") for h in self._chapter_links(matched)
        }
        for page in self._pages():
            if page is matched:
                continue
            if matched.get("id") is not None and page.get("id") == matched.get("id"):
                continue
            pslug = unquote(str(page.get("slug", ""))).lower()
            ptitle = _norm_words((page.get("title") or {}).get("rendered", ""))
            same_slug = bool(slug) and pslug == slug
            same_title = bool(title) and ptitle == title
            if not same_slug and not same_title:
                continue
            if same_title and not same_slug:
                links = {unquote(urlparse(h).path).rstrip("/") for h in self._chapter_links(page)}
                if not links & matched_links:
                    continue
            if self._page_synopsis(page, title_text):
                return page
        return None

    def _media_url(self, media_id: Any) -> str | None:
        if not media_id:
            return None
        data = self._api(f"media/{media_id}?_fields=source_url")
        if isinstance(data, dict) and data.get("source_url"):
            return self.absolute_url(str(data["source_url"]))
        return None

    def _sampled_posts(self, novel: Novel) -> list[dict[str, Any]]:
        if not novel.chapters:
            return []
        picks = sorted({0, len(novel.chapters) // 2, len(novel.chapters) - 1})
        out: list[dict[str, Any]] = []
        for i in picks:
            pid = self.chapter_post_id(novel.chapters[i])
            if not pid:
                continue
            data = self._api(f"posts/{pid}?_fields=content,author")
            if isinstance(data, dict):
                out.append(data)
        return out

    def parse_novel_extras(self, cat: dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page = self._match_page(cat, novel)
        if page is not None:
            title = unescape((page.get("title") or {}).get("rendered", "")).strip()
            if title:
                novel.title = title
            synopsis = self._page_synopsis(page, novel.title or title)
            # The page is authoritative: no blurb paragraphs means no synopsis
            # (a category description on this site is a title, not a blurb).
            novel.synopsis = synopsis
            status = self._page_status(page)
            if status is not None:
                novel.status = status.value
            cover = self._media_url(page.get("featured_media"))
            if cover:
                novel.cover_url = cover
            if not synopsis:
                # Status/title stay with the matched page; a duplicate page
                # for the same novel may still carry the blurb (and cover).
                other = self._synopsis_fallback_page(page, novel.title or title)
                if other is not None:
                    novel.synopsis = self._page_synopsis(other, novel.title or title)
                    other_cover = self._media_url(other.get("featured_media"))
                    if other_cover:
                        novel.cover_url = other_cover
        elif cat.get("description"):
            novel.title = unescape(str(cat["description"])).strip() or novel.title
            if _norm_words(novel.synopsis) == _norm_words(novel.title):
                novel.synopsis = ""

        translators: list[str] = []
        editors: list[str] = []
        author_id: Any = None
        for post in self._sampled_posts(novel):
            if author_id is None:
                author_id = post.get("author")
            html = (post.get("content") or {}).get("rendered", "")
            text = " ".join(self.scraper.make_soup(html).get_text(" ", strip=True).split())
            for m in _CREDIT_LABEL_RE.finditer(text):
                label = m.group(1).lower()
                names = _split_names(m.group(2))
                bucket = (
                    translators
                    if label.startswith("translator") or label == "translated by"
                    else editors
                )
                for name in names:
                    if name not in bucket:
                        bucket.append(name)
        if not translators and author_id is not None:
            user = self._api(f"users/{author_id}?_fields=name")
            if isinstance(user, dict) and user.get("name"):
                translators = [str(user["name"]).strip()]
        novel.translators = translators
        novel.editors = editors

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.body = self.cleaner.extract_contents(soup)
        parsed = self.scraper.make_soup(chapter.body or "")
        body = parsed.body or parsed
        for fig in list(body.find_all("figure")):
            hrefs = " ".join(str(a.get("href", "")) for a in fig.find_all("a", href=True))
            srcs = " ".join(
                str(img.get(src) or "")
                for img in fig.find_all("img")
                for src in ("src", "data-src")
            )
            joined = (hrefs + " " + srcs).lower()
            if "patreon" in joined or "ko-fi" in joined or "kofi" in joined:
                parent = fig.parent
                fig.decompose()
                if (
                    parent
                    and parent.name == "p"
                    and not parent.get_text(strip=True)
                    and not parent.find("img")
                ):
                    parent.decompose()
        paras = list(body.find_all("p"))
        for i, p in enumerate(paras):
            if getattr(p, "decomposed", False):
                continue
            text = " ".join(p.get_text(" ", strip=True).split())
            nxt = ""
            if i + 1 < len(paras):
                nxt = " ".join(paras[i + 1].get_text(" ", strip=True).split())
            if (
                _CREDIT_PARA_RE.match(text)
                or _COMMENT_RE.search(text)
                or (text == "Hi," and bool(_COMMENT_RE.search(nxt)))
            ):
                p.decompose()
        chapter.body = body.inner_html
