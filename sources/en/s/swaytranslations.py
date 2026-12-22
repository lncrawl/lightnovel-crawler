"""swaytranslations.wordpress.com (Sway Translations) — human fan translations of
Japanese literature, mostly Nisio Isin and Maijo Otaro mystery fiction/short
stories, read through the public WordPress.com API (the blog host itself answers
the scraper with a 403 browser check; ``public-api.wordpress.com/rest/v1.1`` is
open).

Everything lives on flat *pages*, and only some pages are novels:

- **Novels (11 measured 2026-12-15)**: single pages carrying one complete
  short story/novella in full text on the site. Two of them (the Short Story
  Heptagram pair) are split by ``<h2>`` number headings (1/2/3), so their
  chapters share one URL and carry a synthetic fragment derived from the
  heading text (``#1``, ``#2`` …), split in ``download_chapter``. The rest are one chapter at the page URL. A
  story page opens with a byline paragraph (the author's name alone), which
  becomes ``novel.author`` and is dropped from the body, and may open with a
  translator's ``Context:`` paragraph, also dropped. The pages print no
  blurb, cover, tags or status line; the translator credit is the site's
  About-page line.
- **Drive-only landing pages** (Zaregoto/Sekai series pages and the Maijo
  book pages): a blurb plus PDF/EPUB links to Google Drive and no on-site
  text. Excluded — chapters hosted off-site are not read.
- **Manga pages**: adaptation notices linking out to MangaDex. Excluded.
- **Essays, an autobiography, a preface and an excerpt** (full text, but
  non-fiction or not a complete work), the About/credits page, the Nisio TL
  guide, index pages (Miscellaneous, Short Stories, Heptagram) linking the
  story pages, and empty menu pages. Excluded.

Classification is generic (no per-page lists): a novel page has at least
500 words of on-site text, no Drive/MangaDex-only content, no essay/preface/
credits marker in its opening lines, fewer than 15 links (the guide/index
pages are link lists), and — when the site's own home-page overview table
gives the page a Type other than a short story (Essay, Autobiography,
Preface, Excerpt, Stage Play) — it is not a novel. The catalog is that scan
of the pages list, cached per crawler instance: one list request returns
every page with its content, so the builder fetches pages in order with a
cap; search reads only that catalog. A novel read is a single slug fetch.

Measured 2026-12-15: 41 pages, 11 novels, 15 chapters; every novel page is
free full text (no password forms). No MTL disclosure anywhere (pages and
posts scanned): the About page credits a human translator and proofreaders
per work, and the stories carry human translator footnotes.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlparse, urlsplit

from slugify import slugify

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import tag_text

logger = logging.getLogger(__name__)

DISCLOSURE_RE = re.compile(
    r"\b(?:is|was|will be)\s+(?:an?\s+)?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    r"(?!\s+(?:fans?|readers?|lovers?)\b)"
    r"|(?<!\bnot )(?<!\bno )(?<!\bnot an )\bedited[- ]MTL\b",
    re.IGNORECASE,
)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_PAGE_FIELDS = "ID,title,URL,slug,date,content,featured_image"
_MAX_PAGES = 3
# Part of the catalog cache key: bump it when the classification rules change.
_CATALOG_VERSION = 1
_MIN_CATALOG = 5
_MIN_WORDS = 500
_MAX_LINKS = 15
# A Drive/MangaDex landing page carries only its synopsis (well under this).
_LANDING_WORDS = 800
# Home-page overview table Type labels that mark a page as non-novel.
# An unknown/future type is not rejected here; content heuristics decide.
_NON_NOVEL_HOME_TYPES = frozenset({"essay", "autobiography", "preface", "excerpt", "stage play"})
# Opening lines that mark a page as not a novel: an essay/preface
# announcement, or the site credits block.
_ESSAY_RE = re.compile(r"\bThis essay\b")
_PREFACE_RE = re.compile(r"^(?:an?\s+)?(?:unnecessary\s+)?preface\b", re.IGNORECASE)
_CREDITS_RE = re.compile(
    r"^(?:translator|proofreaders?|cleaner|redrawer)(?:/\w+)?(?:\s*\([^)]*\))?\s*:",
    re.IGNORECASE,
)
_MANGA_RE = re.compile(r"\bmanga adaptation\b", re.IGNORECASE)
# Translator's introduction paragraph before the byline/story.
_CONTEXT_RE = re.compile(r"^Context\s*:", re.IGNORECASE)
# A byline paragraph: the author's name alone (1-4 capitalised words, no
# sentence punctuation).
_NAME_RE = re.compile(r"^[A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){0,3}$")
# Section headings inside a story page: a bare number ("1", "2", …) or a
# Volume/Chapter-style heading.
_HEADING_RE = re.compile(
    r"^(?:\d+|(?:volume|chapter|prologue|epilogue|afterword|extra|interlude"
    r"|side story)\b.*)$",
    re.IGNORECASE,
)
_HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_KIND = (
    (re.compile(r"^prologue\b", re.IGNORECASE), "prologue"),
    (re.compile(r"^epilogue\b", re.IGNORECASE), "epilogue"),
    (re.compile(r"^afterword\b", re.IGNORECASE), "notice"),
    (re.compile(r"^side\s+story\b", re.IGNORECASE), "side"),
    (re.compile(r"^extra(?:\s+chapter)?\b", re.IGNORECASE), "side"),
)

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _title_of(rec: dict[str, Any]) -> str:
    return " ".join(unescape(str(rec.get("title") or "")).split())


def _slug_of(url: str) -> str:
    return unquote(urlparse(url or "").path.rstrip("/").rsplit("/", 1)[-1])


def _kind_of(title: str) -> str | None:
    for rx, kind in _KIND:
        if rx.match(title):
            return kind
    return None


def _is_denied_home_type(home_type: str) -> bool:
    return home_type.strip().lower() in _NON_NOVEL_HOME_TYPES


class SwayTranslationsCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://swaytranslations.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        self._catalog_cache: dict[str, Any] | None = None
        self._pages_by_slug: dict[str, dict[str, Any]] = {}
        self._sections_cache: dict[str, tuple[str, list[dict[str, str]]]] = {}

    # -- API ------------------------------------------------------------ #

    def _all_pages(self) -> list[dict[str, Any]]:
        """Every page with its content, oldest first. Raises rather than return
        part of the list: a catalog built on part of it would be incomplete."""
        host = urlparse(self.base_url[0]).netloc
        pages: list[dict[str, Any]] = []
        handle = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = f"{_API}{host}/posts/?type=page&number=100&order=ASC&fields={_PAGE_FIELDS}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.scraper.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            pages += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle:
                return pages
            if not batch or handle in seen:
                raise LNException(f"Page list of {host} ends early after {len(pages)} pages")
            seen.add(handle)
        raise LNException(f"More than {_MAX_PAGES} pages of pages on {host}")

    def _page_by_slug(self, slug: str) -> dict[str, Any]:
        """One page with its content, by slug (cached per instance)."""
        cached = self._pages_by_slug.get(slug)
        if cached is not None:
            return cached
        host = urlparse(self.base_url[0]).netloc
        data = (
            self.scraper.get_json(
                f"{_API}{host}/posts/slug:{quote(slug, safe='')}?fields={_PAGE_FIELDS}"
            )
            or {}
        )
        rec = data if isinstance(data, dict) else {}
        if rec:
            self._pages_by_slug[slug] = rec
        return rec

    # -- classification --------------------------------------------------- #

    def _home_types(self, pages: list[dict[str, Any]]) -> dict[str, str]:
        """Slug -> Type from the home page's overview tables (the site's own
        Essay/Autobiography/Excerpt/… labels); {} when the page is missing."""
        home = next((p for p in pages if str(p.get("slug") or "") == "home"), None)
        if home is None:
            logger.warning("Home page not in the pages list of %s", self.base_url[0])
            return {}
        soup = self.scraper.make_soup(str(home.get("content") or ""))
        typed: dict[str, str] = {}
        for table in soup.find_all("table"):
            rows = table.find_all("tr")
            if not rows:
                continue
            headers = [
                " ".join(c.get_text(" ", strip=True).split()).lower()
                for c in rows[0].find_all(["td", "th"])
            ]
            if "type" not in headers or "title" not in headers:
                continue
            title_i = headers.index("title")
            type_i = headers.index("type")
            for tr in rows[1:]:
                cells = tr.find_all(["td", "th"])
                if len(cells) <= max(title_i, type_i):
                    continue
                a = cells[title_i].find("a")
                slug = _slug_of(str(a.get("href") or "") if a else "")
                if slug:
                    typed[slug] = " ".join(cells[type_i].get_text(" ", strip=True).split())
        return typed

    def _is_novel_page(self, rec: dict[str, Any], typed: dict[str, str]) -> bool:
        """A page carrying a complete story in full text on the site (see the
        module docstring for the excluded page kinds)."""
        html = str(rec.get("content") or "")
        if not html.strip():
            return False
        soup = self.scraper.make_soup(html)
        text = " ".join(soup.get_text(" ", strip=True).split())
        words = len(text.split())
        if words < _MIN_WORDS:
            return False
        hrefs = [str(a.get("href") or "") for a in soup.find_all("a", href=True)]
        if words < _LANDING_WORDS and any(
            "drive.google.com" in h or "docs.google.com" in h for h in hrefs
        ):
            return False
        if words < _LANDING_WORDS and any("mangadex.org" in h for h in hrefs):
            return False
        lines = [
            t for t in (tag_text(el) for el in soup.find_all(["p", *_HEADING_TAGS, "li"])) if t
        ]
        if _ESSAY_RE.search("\n".join(lines[:3])):
            return False
        first = lines[0] if lines else ""
        if _PREFACE_RE.match(first) or _CREDITS_RE.match(first):
            return False
        if len(hrefs) >= _MAX_LINKS:
            return False
        if _MANGA_RE.search(text[:2000]):
            return False
        slug = str(rec.get("slug") or _slug_of(str(rec.get("URL") or "")))
        home_type = typed.get(slug, "")
        return not _is_denied_home_type(home_type)

    # -- section splitting ------------------------------------------------ #

    def _split(self, html: str, page_title: str) -> tuple[str, list[dict[str, str]]]:
        """(author, sections) of a story page: split at its heading blocks,
        dropping the leading Context paragraph and byline. A fragment is the
        slugified heading text (stable across reads); a page without headings
        is one section titled after the page."""
        soup = self.scraper.make_soup(html)
        root = soup.body or soup
        author = ""
        intro = True
        sections: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for block in list(root.children):
            if not block:
                continue
            text = tag_text(block)
            if not text and not block.find("img"):
                continue
            if intro:
                if _CONTEXT_RE.match(text):
                    continue
                if not author and block.name == "p" and len(text) <= 40 and _NAME_RE.match(text):
                    author = text
                    continue
                intro = False
            if block.name in _HEADING_TAGS and text and len(text) <= 80 and _HEADING_RE.match(text):
                current = {"title": text, "blocks": []}
                sections.append(current)
                continue
            if current is None:
                current = {"title": "", "blocks": []}
                sections.append(current)
            current["blocks"].append(block)
        if len(sections) > 1 and sections[0]["title"] == "":
            first = sections.pop(0)
            sections[0]["blocks"] = first["blocks"] + sections[0]["blocks"]
        used: set[str] = set()
        done: list[dict[str, str]] = []
        for sec in sections:
            title = sec["title"] or page_title
            fragment = ""
            if sec["title"]:
                fragment = slugify(sec["title"]) or "section"
                base = fragment
                n = 2
                while fragment in used:
                    fragment = f"{base}-{n}"
                    n += 1
                used.add(fragment)
            done.append(
                {
                    "fragment": fragment,
                    "title": title,
                    "html": "".join(str(b) for b in sec["blocks"]),
                }
            )
        return author, done

    def _sections_for(self, rec: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
        slug = str(rec.get("slug") or _slug_of(str(rec.get("URL") or "")))
        if slug not in self._sections_cache:
            self._sections_cache[slug] = self._split(str(rec.get("content") or ""), _title_of(rec))
        return self._sections_cache[slug]

    # -- catalog ---------------------------------------------------------- #

    def _build_catalog(self) -> dict[str, Any]:
        pages = self._all_pages()
        typed = self._home_types(pages)
        rows: list[dict[str, Any]] = []
        for rec in pages:
            if not self._is_novel_page(rec, typed):
                continue
            title = _title_of(rec)
            url = str(rec.get("URL") or "")
            _author, sections = self._split(str(rec.get("content") or ""), title)
            rows.append(
                {
                    "title": title,
                    "url": url,
                    "slug": str(rec.get("slug") or _slug_of(url)),
                    "chapters": len(sections),
                }
            )
        rows.sort(key=lambda r: str(r["title"]).lower())
        if len(rows) < _MIN_CATALOG:
            raise LNException(f"Only {len(rows)} novels on {self.base_url[0]}")
        return {"rows": rows, "typed": typed}

    def _catalog(self) -> dict[str, Any]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _rows(self) -> list[dict[str, Any]]:
        return list(self._catalog().get("rows") or [])

    def _result(self, row: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=str(row["title"]),
            url=str(row["url"]),
            info=f"{row['chapters']} chapters",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [
            self._result(r)
            for r in self._rows()
            if all(t in str(r["title"]).lower() for t in terms)
        ][:50]

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        slug = _slug_of(self._novel_url or "")
        if not slug:
            raise LNException(f"No novel page in {self._novel_url}")
        rec = self._page_by_slug(slug)
        if not rec or not str(rec.get("content") or "").strip():
            raise LNException(f"Novel page not found: {self._novel_url}")
        try:
            typed = dict(self._catalog().get("typed") or {})
        except LNException:
            # Cold catalog: fetch the home page alone so the site's own type
            # labels (Excerpt/Essay/Autobiography/…) still reject non-novels.
            home = self._page_by_slug("home")
            typed = self._home_types([home]) if str(home.get("content") or "").strip() else {}
        if not self._is_novel_page(rec, typed):
            raise LNException(f"Not a novel page of this site: {self._novel_url}")

        self._novel.title = _title_of(rec) or slug
        author, sections = self._sections_for(rec)
        self._novel.author = author
        # The site's About-page translator credit (one translator for the site).
        self._novel.translators = ["Hikiken"]
        # Each novel page is a complete work published in full.
        self._novel.status = NovelStatus.completed
        featured = str(rec.get("featured_image") or "")
        if featured:
            self._novel.cover_url = wp_photon_url(featured)
        page_url = str(rec.get("URL") or self._novel_url).split("#")[0]
        for sec in sections:
            url = page_url
            if sec["fragment"]:
                url = f"{page_url}#{quote(sec['fragment'], safe='')}"
            chapter = Chapter(
                id=len(self._novel.chapters) + 1, url=url, title=sec["title"], volume=1
            )
            kind = _kind_of(sec["title"])
            if kind:
                chapter.update(kind=kind)
            self._novel.chapters.append(chapter)
        if not self._novel.chapters:
            raise LNException(f"No chapters for {self._novel_url}")
        self._novel.volumes = [Volume(id=1)]
        text = " ".join(
            self.scraper.make_soup(str(rec.get("content") or "")).get_text(" ", strip=True).split()
        )
        if DISCLOSURE_RE.search(text):
            self._novel.is_mtl = True

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        slug = _slug_of(chapter.url or "")
        rec = self._page_by_slug(slug)
        if not rec:
            raise LNException(f"Chapter page not found: {chapter.url}")
        content = str(rec.get("content") or "")
        if "post-password-form" in content:
            raise LNException(f"Password-protected chapter: {chapter.url}")
        _author, sections = self._sections_for(rec)
        fragment = unquote(urlsplit(chapter.url or "").fragment)
        section = None
        if fragment:
            section = next((s for s in sections if s["fragment"] == fragment), None)
        elif len(sections) == 1:
            section = sections[0]
        if section is None:
            raise LNException(f"Chapter section not found: {chapter.url}")
        soup = self.scraper.make_soup(f"<div>{section['html']}</div>")
        return self.cleaner.extract_contents(soup.body or soup)
