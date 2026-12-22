"""piperpickups.com (Piper's Pickups) - English translations of Chinese webnovels.

The site is served from ``piperpickups.wpcomstaging.com`` (WordPress.com); the
public domain redirects there. Read through the REST API (``WpCategoryTemplate``):
each novel is a post category (named by its abbreviation, e.g. ``ACS``), and
its chapters are the posts in that category.

Titles are not in the categories, so the real titles, novel-page paths and
completed flags come from a catalog built once from the home page, the
``/completed/`` page and each novel page's chapter links:

- The catalog is cached per process for a week. Lookups read the cached copy only.
  Without a cached copy the source still works: titles fall back to the category
  name, and search matches category names only.
- A novel page links to its chapter posts (``<prefix>-chapter-N`` or
  ``<prefix>_chapter_N``); the most-linked prefix identifies the novel. When the
  prefix is a category slug, the novel is read through that category. Novels whose
  posts sit in Uncategorized have no category: they are listed by their novel
  page, and their posts are found by prefix (``_read_uncategorized``).

Novel page: cover (first image in ``.entry-content``) and the synopsis (paragraphs
before the ``Chapters :`` line, minus the "Novelupdates" and support lines).
Translators: the ``Translator: <name>`` credit that the chapter bodies carry
(read from the first chapters that have one, then removed from the bodies).
Status is ``completed`` when the novel is on ``/completed/``, else unknown.

Excluded categories: ``originals`` (a parent of ``ss``), ``teasers``, and
``uncategorized`` (template default).
"""

from html import unescape
import logging
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_CATALOG_KEY = "piperpickups_novels_v2"
_CATALOG_TTL = 7 * 24 * 3600
_CATALOG_CACHE: Optional[Tuple[float, Dict[str, Dict[str, Any]]]] = None
_NOT_NOVEL = {
    "contact",
    "translations",
    "completed",
    "originals",
    "teasers",
    "wp-content",
}
_BOILERPLATE_RE = re.compile(r"novelupdate|support the author|^other languages", re.IGNORECASE)
_STOP_RE = re.compile(r"^chapters?\s*:|:\s*\d+\s*-\s*\d+\s*$")
_PREFIX_RE = re.compile(r"^([a-z0-9]+)[-_]ch(?:apter)?[-_]?\d", re.IGNORECASE)
_MIN_NOVELS = 5
_MIN_CHAPTERS = 2  # distinct chapter posts that must share a prefix
_MAX_PAGES = 20
_TRANSLATOR_RE = re.compile(r"^translators?\s*:\s*(.{1,60})$", re.IGNORECASE)
# Post titles start with the abbreviation: "MGCH Chapter 20".
_ABBR_RE = re.compile(r"^[A-Za-z0-9]{2,8}[\s\-]+(?=Chapter\b)", re.IGNORECASE)
_CREDIT_RE = re.compile(
    r"^(translator|proofreader|proof-reader|editor|typesetter)\b[^:]{0,40}:",
    re.IGNORECASE,
)
_NAV_RE = re.compile(r"^[\s<>|«»\-~]+$")


def _text(tag: Optional[PageSoup]) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag else ""


class PiperpickupsCrawler(WpCategoryTemplate):
    base_url = [
        "https://piperpickups.wpcomstaging.com/",
        "https://piperpickups.com/",
    ]
    language = "en"
    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "originals",
        "teasers",
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._novel_soup: PageSoup = PageSoup()

    # -- catalog ------------------------------------------------------- #

    def _catalog(self, build: bool = False) -> Dict[str, Dict[str, Any]]:
        global _CATALOG_CACHE
        now = time.monotonic()
        if not build and _CATALOG_CACHE is not None and now - _CATALOG_CACHE[0] < _CATALOG_TTL:
            return _CATALOG_CACHE[1]
        data = self._build_catalog()
        _CATALOG_CACHE = (now, data)
        return data

    def _lookup(self, cat_slug: str) -> Dict[str, Any]:
        try:
            return self._catalog().get(cat_slug, {})
        except LNException:
            return {}

    def _build_catalog(self) -> Dict[str, Dict[str, Any]]:
        home = self.home_url
        cats = self._api("categories?per_page=100&hide_empty=true&_fields=slug")
        slugs = {
            c["slug"]
            for c in (cats if isinstance(cats, list) else [])
            if isinstance(c, dict) and c.get("slug")
        }
        if len(slugs) < _MIN_NOVELS:
            raise LNException("Piper Pickups category list is implausibly small")

        home_soup = self.scraper.get_soup(home)
        pages: List[str] = []
        for a in home_soup.select("a[href]"):
            href = str(a["href"])
            if not href.startswith(home):
                continue
            path = href[len(home) - 1 :]
            m = re.fullmatch(r"/([a-z0-9\-]+)/", path)
            if m and (m.group(1) or "") not in _NOT_NOVEL and path not in pages:
                pages.append(path)
        if len(pages) < _MIN_NOVELS:
            raise LNException("Piper Pickups home page lists too few novel pages")

        completed_soup = self.scraper.get_soup(f"{home}completed/")
        completed = {
            str(a["href"]).replace(home, "/").rstrip("/") + "/"
            for a in completed_soup.select(".entry-content a[href]")
            if str(a["href"]).startswith(home)
        }

        catalog: Dict[str, Dict[str, Any]] = {}
        for path in pages:
            soup = self.scraper.get_soup(f"{home}{path.strip('/')}/")
            h1 = soup.select_one("h1")
            title = _text(h1)
            ec = soup.select_one(".entry-content")
            if not title or not ec:
                logger.warning("No title or content on novel page %s", path)
                continue
            posts: Dict[str, Set[Any]] = {}
            for a in ec.select("a[href]"):
                if "/20" not in a["href"]:
                    continue
                slug = str(a["href"]).rstrip("/").split("/")[-1]
                m = _PREFIX_RE.match(slug)
                if m:
                    posts.setdefault((m.group(1) or "").lower(), set()).add(slug)
            votes = {k: len(v) for k, v in posts.items() if len(v) >= _MIN_CHAPTERS}
            if not votes:
                logger.warning("No chapter links on novel page %s", path)
                continue
            key = max(votes, key=lambda k: votes[k])
            catalog[key] = {
                "title": title,
                "page": path,
                "completed": path in completed,
                "category": key in slugs,
            }

        if len(catalog) < _MIN_NOVELS:
            raise LNException("Piper Pickups catalog too small; not stored")
        return catalog

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self._novel_soup = soup

    def read_novel(self, novel: Novel) -> None:
        if "/category/" in novel.url:
            super().read_novel(novel)
            self.parse_novel_extras(self._category, self._novel_soup, novel)
        else:
            self._read_uncategorized(novel)
        for ch in novel.chapters:
            ch.title = _ABBR_RE.sub("", ch.title or "")

    def _read_uncategorized(self, novel: Novel) -> None:
        page = "/" + urlparse(novel.url).path.strip("/") + "/"
        found = [
            (k, r)
            for k, r in self._catalog().items()
            if r.get("page") == page and not r.get("category")
        ]
        if not found:
            raise LNException(f"Not a Piper Pickups novel: {novel.url}")
        key, rec = found[0]
        if not novel.language:
            novel.language = self.language
        posts: List[Any] = []
        for n in range(1, _MAX_PAGES + 1):
            data = self._api(
                f"posts?search={quote_plus(key)}&per_page=100&page={n}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break
        locked = 0
        seen = set()
        for p in posts:
            m = _PREFIX_RE.match(str(p.get("link", "")).rstrip("/").split("/")[-1])
            if not m or (m.group(1) or "").lower() != key:
                continue
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if (p.get("content") or {}).get("protected") or (
                self.locked_title_re and self.locked_title_re.search(title)
            ):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title,
                    url=p["link"],
                    volume=1,
                    post_id=p["id"],
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        novel.volumes = [Volume(id=1)]
        novel.title = rec["title"]
        self.parse_novel_extras({"slug": key, "name": rec["title"]}, PageSoup(), novel)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        # Leading translator / proofreader credit lines, and a trailing "<< | >>" nav row.
        for p in soup.find_all("p", recursive=False):
            t = _text(p)
            if not t:
                continue
            if len(t) < 120 and _CREDIT_RE.match(t):
                p.extract()
                continue
            break
        for p in reversed(soup.find_all("p", recursive=False)):
            t = _text(p)
            if not t:
                continue
            if _NAV_RE.match(t):
                p.extract()
                continue
            break
        super().parse_chapter_body(soup, chapter)

    # -- listings ------------------------------------------------------ #

    def _cat_result(self, c: Dict[str, Any]) -> SearchResult:
        rec = self._lookup(c.get("slug", ""))
        name = unescape(c.get("name", "")).strip()
        return SearchResult(
            title=rec.get("title") or name,
            url=c.get("link") or f"{self.home_url}category/{c['slug']}/",
            info=f"{c.get('count', 0)} chapters",
        )

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        hits: List[SearchResult] = []
        try:
            catalog = self._catalog()
        except LNException:
            catalog = {}
        for slug, rec in catalog.items():
            if q and q in rec.get("title", "").lower():
                hits.append(
                    SearchResult(
                        title=rec["title"],
                        url=self._novel_url(slug, rec),
                        info="completed" if rec.get("completed") else "",
                    )
                )
        if hits:
            return hits[:50]
        return [self._cat_result(c) for c in self._categories(f"&search={quote_plus(query)}", 1)][
            :50
        ]

    def _novel_url(self, key: str, rec: Dict[str, Any]) -> str:
        if rec.get("category"):
            return f"{self.home_url}category/{key}/"
        return f"{self.home_url}{rec['page'].strip('/')}/"

    # -- novel --------------------------------------------------------- #

    def _credit_translators(self, novel: Novel) -> List[str]:
        # The credit sits in the chapter body, not on the novel page.
        for ch in novel.chapters[:3]:
            try:
                html = self.fetch_chapter_html(ch)
            except Exception as e:
                logger.warning("Could not read the translator credit of %s: %s", ch.url, e)
                return []
            for p in self.scraper.make_soup(html).find_all("p"):
                t = _text(p)
                m = _TRANSLATOR_RE.match(t) if len(t) < 120 else None
                if m:
                    return [(m.group(1) or "").strip()]
        return []

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = ""  # the category description is empty here
        novel.translators = self._credit_translators(novel)
        rec = self._lookup(cat.get("slug", ""))
        if rec.get("title"):
            novel.title = rec["title"]
        novel.status = (
            NovelStatus.completed.value if rec.get("completed") else NovelStatus.unknown.value
        )
        if not rec.get("page"):
            return

        page = self.scraper.get_soup(f"{self.home_url}{rec['page'].strip('/')}/")
        ec = page.select_one(".entry-content")
        if not ec:
            logger.warning("No content on novel page %s", rec["page"])
            return

        img = ec.select_one("img")
        if img:
            novel.cover_url = self.image_url(img)

        paras: List[str] = []
        in_langs = False
        # Headings ("Other Languages:", "Chapters:") are read too, since they delimit the blocks.
        for p in ec.find_all(["p", "h2", "h3", "h4"]):
            t = _text(p)
            if not t:
                continue
            if _STOP_RE.search(t):
                break
            if re.match(r"^other languages", t, re.IGNORECASE):
                in_langs = True  # the translation-list block that follows is not synopsis
                continue
            if p.name != "p" or in_langs or _BOILERPLATE_RE.search(t):
                continue
            paras.append(t)
        if paras:
            novel.synopsis = "\n".join(paras)
