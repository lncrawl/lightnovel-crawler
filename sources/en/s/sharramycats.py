"""sharramycats.wordpress.com (SharramyCats) - translations of Filipino web novels
(and a few Chinese ones), read through the public WordPress.com API
(``public-api.wordpress.com/wp/v2/sites/<host>/``; the rest/v1.1 API is
disabled on this blog). The blog host answers browsers with a checking
challenge, and the API links point at the ``wpcomstaging.com`` alias.

Each novel is a post category. Its posts are a mix of full-text chapters and
short announcement stubs that link to the chapter page where the text lives;
a stub is resolved to the page(s) it links (own-host chapter pages only, never
a novel main page). Stubs whose first link leaves the site (the later
Peculiars' Tale chapters on Wattpad) are off-site and are skipped, as are the
announcement posts filed inside novel categories. The Titan Academy category
also holds the posts of two other series announced there; the dominant
title-prefix/link-parent group of a category is the novel, and stub posts
matching neither are dropped. Chapter pages of a novel main page that no stub
links (the bundled Peculiars' Tale posts link only their first chapter) are
added after their nearest linked sibling. She Died's first chapters were
hosted off-site and are not read. Announcement, recommendation, poem and
one-shot buckets are not novels.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any, Iterable, cast
import unicodedata
from urllib.parse import quote_plus, urlparse

from slugify import slugify

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/wp/v2/sites/sharramycats.wordpress.com/"
_MAX_PAGES = 50
_OWN_HOSTS = ("sharramycats.wordpress.com", "sharramycats.wpcomstaging.com")
_NON_NOVEL_CATS: set[str] = {
    "uncategorized",
    "announcement",
    "filipino-top",
    "one-shot-stories",
    "randomatic",
    "recommendations",
}
_NON_CHAPTER_RE = re.compile(
    r"announcement|new projects?\b|recruitment|author'?s note", re.IGNORECASE
)
_MARKER_RE = re.compile(
    r"\b(?:chapter|ch\.?|way|opus|interlude|prologue|epilogue|extra|part)\b",
    re.IGNORECASE,
)
_HEAD_SPLIT_RE = re.compile(
    r"\b(?:chapter|ch\.?|way|opus|prologue|epilogue|intro|interlude|extra|side\s+story|part)\b",
    re.IGNORECASE,
)
_NAV_WORDS_RE = re.compile(
    r"\b(?:previous|prev|next|toc|table|of|contents|index|home|chapter)\b",
    re.IGNORECASE,
)
_DONATE_RE = re.compile(r"donate|paypal|buy me a coffee|ko-?fi|discord", re.IGNORECASE)
_COMMENTS_RE = re.compile(r"^Leave a Reply\b", re.IGNORECASE)
_NUMKEY_RE = re.compile(
    r"\b(chapter|ch|way|opus|interlude|extra|epilogue|prologue)\b\.?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_CREDIT_RE = re.compile(
    r"^(?:(translated by|tl|ed|editor|translator)\s*:\s*[\w.\-]+"
    r"(?:\s+(?:edited by|tl|ed|editor|translator)\s*:\s*[\w.\-]+)?)$",
    re.IGNORECASE,
)
_BYLINE_RE = re.compile(r"^(?:by|written by|author)\s*:?\s+(\S+)", re.IGNORECASE)
_GENRES_RE = re.compile(r"^(?:genres?|category)\s*:\s*(.+)$", re.IGNORECASE)
_SYNOPSIS_RE = re.compile(r"synopsis\s*:\s*(.*)$", re.IGNORECASE)
_SKIP_LINE_RE = re.compile(
    r"^(raws?|novel updates|\(?author[\u2019']?s summary\)?)$", re.IGNORECASE
)
_TOC_RE = re.compile(r"table of contents", re.IGNORECASE)
_LOCKED_RE = re.compile(r"premium chapter locked|this chapter is locked", re.IGNORECASE)
_STATUS_RE = re.compile(r"^Status\s*:\s*(.+)$", re.IGNORECASE)
_COVER_PLACEHOLDER_RE = re.compile(
    r"no[-_]?image|no[-_]?cover|placeholder|default[-_]?(?:image|cover|avatar)",
    re.IGNORECASE,
)


def _clean(text: Any) -> str:
    return " ".join(unescape(str(text or "")).replace("’", "'").split())


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in decomposed if not unicodedata.combining(c)))


def _head(title: str) -> str:
    return _fold(_HEAD_SPLIT_RE.split(title, maxsplit=1)[0].strip(" -–—:®"))


def _numkey(title: str) -> tuple[str, float] | None:
    m = _NUMKEY_RE.search(title)
    if not m:
        return None
    marker = m.group(1).lower()
    if marker == "ch":
        marker = "chapter"
    return (marker, float(m.group(2)))


def _is_nav_only(text: str) -> bool:
    if len(text) > 200:
        return False
    rest = re.sub(r"[^a-z0-9]", "", _NAV_WORDS_RE.sub(" ", text.lower()))
    return not rest


def _sort_chapters(chapters: list[Chapter]) -> list[Chapter]:
    """Order by parsed chapter number when the list is numbered cleanly.

    Posting dates tie or invert (a chapter posted after the next one), so a
    list whose titles parse to mostly unique (marker, number) keys is sorted
    by them, marker groups in first-appearance order. Anything else (story
    titles, restarted numbering) keeps posting order.
    """
    keys = [_numkey(ch.title) for ch in chapters]
    parsed = [k for k in keys if k is not None]
    if not chapters or len(parsed) < 0.8 * len(chapters):
        return chapters
    if len(set(parsed)) != len(parsed):
        return chapters
    group_order: list[str] = []
    for key in parsed:
        if key[0] not in group_order:
            group_order.append(key[0])

    def sort_key(item: tuple[int, Chapter]) -> tuple[int, float, int]:
        pos, ch = item
        key = _numkey(ch.title)
        if key is not None:
            return (group_order.index(key[0]), key[1], pos)
        m = _MARKER_RE.search(ch.title)
        marker = m.group(0).lower() if m else ""
        if marker.startswith("ch"):
            marker = "chapter"
        group = group_order.index(marker) if marker in group_order else len(group_order)
        return (group, -1.0, pos)

    return [ch for _, ch in sorted(enumerate(chapters), key=sort_key)]


def _text_of(soup: Any, raw: str) -> str:
    s = soup(raw or "")
    return " ".join(s.body.get_text(" ", strip=True).split()) if s.body else ""


class SharramycatsCrawler(CrawlerTemplate):
    can_search = True
    base_url = [
        "https://sharramycats.wordpress.com/",
        "https://sharramycats.wpcomstaging.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self._pages_cache: dict[str, Any] | None = None
        self._cat_slugs_cache: set[str] | None = None

    # -- catalog -------------------------------------------------------- #

    def _cat_result(self, c: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=_clean(c.get("name", "")),
            url=str(c.get("link") or f"{self.base_url[0]}category/{c['slug']}/"),
            info=f"{c.get('count', 0)} chapters",
        )

    def _categories(self, query: str, pages: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, pages + 1):
            data = self.scraper.get_json(
                f"{_API}categories?per_page=100&page={page}&hide_empty=1"
                f"&_fields=id,name,slug,link,count{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += [c for c in data if str(c.get("slug", "")).lower() not in _NON_NOVEL_CATS]
            if len(data) < 100:
                break
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        cats = self._categories(f"&search={quote_plus(query)}", 1)
        return [self._cat_result(c) for c in cats][:50]

    def _all_category_slugs(self) -> set[str]:
        if self._cat_slugs_cache is None:
            slugs: set[str] = set()
            for page in range(1, _MAX_PAGES + 1):
                data = self.scraper.get_json(
                    f"{_API}categories?per_page=100&page={page}&_fields=slug"
                )
                if not isinstance(data, list) or not data:
                    break
                slugs.update(str(c.get("slug", "")) for c in data)
                if len(data) < 100:
                    break
            self._cat_slugs_cache = slugs
        return self._cat_slugs_cache

    # -- pages index ----------------------------------------------------- #

    def _pages_index(self) -> dict[str, Any]:
        if self._pages_cache is not None:
            return self._pages_cache
        by_path: dict[str, dict[str, Any]] = {}
        by_slug: dict[str, list[dict[str, Any]]] = {}
        by_id: dict[int, dict[str, Any]] = {}
        children: dict[int, list[dict[str, Any]]] = {}
        for page in range(1, 11):
            data = self.scraper.get_json(
                f"{_API}pages?per_page=100&page={page}&orderby=date&order=asc"
                "&_fields=id,date,slug,title,link,parent"
            )
            if not isinstance(data, list) or not data:
                break
            for pg in data:
                pid = int(pg["id"])
                by_id[pid] = pg
                by_slug.setdefault(str(pg.get("slug", "")), []).append(pg)
                path = urlparse(str(pg.get("link") or "")).path.rstrip("/")
                if path:
                    by_path[path] = pg
                par = pg.get("parent")
                if isinstance(par, int) and par:
                    children.setdefault(par, []).append(pg)
            if len(data) < 100:
                break
        self._pages_cache = {
            "by_path": by_path,
            "by_slug": by_slug,
            "by_id": by_id,
            "children": children,
        }
        return self._pages_cache

    def _page_for_path(self, path: str, index: dict[str, Any]) -> dict[str, Any] | None:
        pg = index["by_path"].get(path.rstrip("/"))
        if pg is not None:
            return cast(dict[str, Any], pg)
        segs = [s for s in path.split("/") if s]
        if not segs:
            return None
        by_id: dict[int, dict[str, Any]] = index["by_id"]
        cands: list[dict[str, Any]] = index["by_slug"].get(segs[-1], [])
        if len(cands) == 1:
            return cands[0]
        for cand in cands:
            par = cand.get("parent")
            par_pg = by_id.get(par) if isinstance(par, int) else None
            if par_pg is not None and str(par_pg.get("slug", "")) in segs:
                return cand
        return cands[0] if cands else None

    def _main_page(self, cat: dict[str, Any], index: dict[str, Any]) -> dict[str, Any] | None:
        slug = str(cat.get("slug", ""))
        children: dict[int, list[dict[str, Any]]] = index["children"]
        matches: list[dict[str, Any]] = []
        for pg in index["by_id"].values():
            title = _clean((pg.get("title") or {}).get("rendered", ""))
            pslug = str(pg.get("slug", ""))
            if (
                pslug == slug
                or slugify(title) == slug
                or _fold(title) == _fold(_clean(cat.get("name", "")))
            ):
                matches.append(pg)
        if not matches:
            return None
        return max(matches, key=lambda pg: len(children.get(int(pg["id"]), [])))

    # -- stub resolution -------------------------------------------------- #

    def _link_kinds(self, soup: Any) -> tuple[str | None, bool]:
        """(kind of the first http link, has external link)."""
        first: str | None = None
        has_external = False
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if not href.startswith("http"):
                continue
            own = urlparse(href).netloc in _OWN_HOSTS
            if first is None:
                first = "own" if own else "external"
            if not own:
                has_external = True
        return first, has_external

    def _stub_pages(
        self,
        soup: Any,
        index: dict[str, Any],
        main_id: int | None,
        cat_slugs: set[str],
    ) -> list[dict[str, Any]]:
        children: dict[int, list[dict[str, Any]]] = index["children"]
        out: list[dict[str, Any]] = []
        seen: set[int] = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if not href.startswith("http"):
                continue
            u = urlparse(href)
            if u.netloc not in _OWN_HOSTS:
                continue
            pg = self._page_for_path(u.path, index)
            if pg is None:
                continue
            pid = int(pg["id"])
            # Novel main pages (pages with children, or a page whose slug is
            # a novel category) are navigation, never a chapter target.
            if (
                pid == main_id
                or children.get(pid)
                or str(pg.get("slug", "")) in cat_slugs
                or pid in seen
            ):
                continue
            seen.add(pid)
            out.append(pg)
        # A stub links its chapter page(s) first; promo links to other
        # novels' pages follow. Keep only the first run of pages sharing
        # the first page's parent.
        if len(out) > 1:
            first_par = out[0].get("parent") if isinstance(out[0].get("parent"), int) else 0
            run = [out[0]]
            for pg in out[1:]:
                par = pg.get("parent") if isinstance(pg.get("parent"), int) else 0
                if par != first_par:
                    break
                run.append(pg)
            out = run
        return out

    def _page_parent_slug(self, pg: dict[str, Any], index: dict[str, Any]) -> str:
        par = pg.get("parent")
        by_id: dict[int, dict[str, Any]] = index["by_id"]
        if isinstance(par, int) and par in by_id:
            return str(by_id[par].get("slug", ""))
        return ""

    def _foreign_indexes(self, items: list[dict[str, Any]], index: dict[str, Any]) -> set[int]:
        """Stub posts of another series filed in this category (see docstring)."""
        heads = Counter(h for it in items if (h := _head(str(it["title"]))) and h)
        if not heads or not items:
            return set()
        dom_head, dom_head_n = heads.most_common(1)[0]
        if dom_head_n < len(items) / 2:
            return set()
        stubs = [it for it in items if it["pages"]]
        if not stubs:
            return set()
        parents = Counter(p for it in stubs if (p := self._page_parent_slug(it["pages"][0], index)))
        if not parents:
            return set()
        dom_parent, dom_parent_n = parents.most_common(1)[0]
        if dom_parent_n < sum(parents.values()) / 2:
            return set()
        return {
            i
            for i, it in enumerate(items)
            if it["pages"]
            and _head(str(it["title"])) != dom_head
            and self._page_parent_slug(it["pages"][0], index) not in ("", dom_parent)
        }

    # -- novel ------------------------------------------------------------ #

    def _category(self) -> dict[str, Any]:
        slug = self._novel_url.rstrip("/").split("/")[-1]
        data = self.scraper.get_json(
            f"{_API}categories?slug={quote_plus(slug)}&_fields=id,name,slug,link,count"
        )
        if not isinstance(data, list) or not data:
            raise LNException(f"No category for {self._novel_url}")
        return cast(dict[str, Any], data[0])

    def _category_posts(self, cat_id: int, count: int) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(
                f"{_API}posts?categories={cat_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,date,title,link,content.rendered"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100 or (count and len(posts) >= count):
                break
        return posts

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        cat = self._category()
        self._novel.title = _clean(cat.get("name", ""))
        index = self._pages_index()
        cat_slugs = self._all_category_slugs()
        main = self._main_page(cat, index)
        main_id = int(main["id"]) if main else None
        posts = self._category_posts(int(cat["id"]), int(cat.get("count") or 0))

        items: list[dict[str, Any]] = []
        index_raw: str | None = None
        for post in posts:
            title = _clean((post.get("title") or {}).get("rendered", ""))
            raw = str((post.get("content") or {}).get("rendered") or "")
            if _NON_CHAPTER_RE.search(title):
                continue
            soup = self.scraper.make_soup(raw)
            text = _text_of(self.scraper.make_soup, raw)
            pages = self._stub_pages(soup, index, main_id, cat_slugs)
            if _fold(title) == _fold(self._novel.title) and not pages:
                # The novel's own index/announcement post: metadata, no chapter.
                if index_raw is None:
                    index_raw = raw
                continue
            first_kind, has_external = self._link_kinds(soup)
            # A stub is little text with no substantial paragraph. A genuine
            # short chapter that merely links off-site first has a long <p>
            # and survives; a stub whose own-host pages are kept still has
            # its own stub text discarded below.
            max_para = max(
                (len(" ".join(p.get_text(" ", strip=True).split())) for p in soup.find_all("p")),
                default=0,
            )
            if first_kind == "external" and len(text) < 1200 and max_para <= 200:
                offsite = True
            elif pages and len(text) < 1500:
                offsite = False
            else:
                pages = []
                offsite = False
            items.append(
                {
                    "post": post,
                    "title": title,
                    "text_len": len(text),
                    "pages": pages,
                    "offsite": offsite,
                    "has_external": has_external,
                }
            )

        foreign = self._foreign_indexes(items, index)
        if foreign:
            logger.info(
                "Dropped %d foreign stub(s) of another series from %s",
                len(foreign),
                self._novel_url,
            )
        chapters: list[Chapter] = []
        dates: list[str] = []
        page_chapter: dict[int, int] = {}
        seen_urls: set[str] = set()
        offsite_count = 0
        for i, item in enumerate(items):
            if i in foreign:
                continue
            post = item["post"]
            if item["offsite"]:
                offsite_count += 1
                continue
            if item["pages"]:
                for pg in item["pages"]:
                    pid = int(pg["id"])
                    if pid in page_chapter or str(pg.get("link") or "") in seen_urls:
                        continue
                    page_chapter[pid] = len(chapters)
                    seen_urls.add(str(pg.get("link") or ""))
                    chapters.append(
                        Chapter(
                            id=0,
                            url=str(pg.get("link") or ""),
                            title=_clean((pg.get("title") or {}).get("rendered", "")),
                            volume=1,
                            extra={"page_ids": [pid]},
                        )
                    )
                    dates.append(str(pg.get("date") or ""))
            elif item["text_len"] < 350:
                # An empty announcement stub with nothing to resolve to.
                offsite_count += 1
                continue
            else:
                chapters.append(
                    Chapter(
                        id=0,
                        url=str(post.get("link") or ""),
                        title=str(item["title"]),
                        volume=1,
                        extra={"post_id": int(post["id"])},
                    )
                )
                dates.append(str(post.get("date") or ""))

        # Chapter pages of the novel main page that no stub links (bundled
        # posts link only their first chapter): insert after the nearest
        # preceding sibling already present.
        if main is not None:
            children: list[dict[str, Any]] = index["children"].get(main_id or -1, [])
            for pos, child in enumerate(children):
                pid = int(child["id"])
                if pid in page_chapter:
                    continue
                ctitle = _clean((child.get("title") or {}).get("rendered", ""))
                if not _MARKER_RE.search(ctitle):
                    continue
                if str(child.get("link") or "") in seen_urls:
                    continue
                ckey = _numkey(ctitle)
                if ckey is not None and any(_numkey(ch.title) == ckey for ch in chapters):
                    continue
                insert_at = None
                for sib in reversed(children[:pos]):
                    sidx = page_chapter.get(int(sib["id"]))
                    if sidx is not None:
                        insert_at = sidx + 1
                        break
                chapter = Chapter(
                    id=0,
                    url=str(child.get("link") or ""),
                    title=ctitle,
                    volume=1,
                    extra={"page_ids": [pid]},
                )
                if insert_at is None:
                    insert_at = next(
                        (j for j, d in enumerate(dates) if d >= str(child.get("date") or "")),
                        len(chapters),
                    )
                chapters.insert(insert_at, chapter)
                dates.insert(insert_at, str(child.get("date") or ""))
                page_chapter = {
                    int(ch.extra["page_ids"][0]): j
                    for j, ch in enumerate(chapters)
                    if ch.extra and ch.extra.get("page_ids")
                }

        if offsite_count:
            logger.info(
                "Skipped %d off-site/empty chapter stub(s) of %s",
                offsite_count,
                self._novel_url,
            )
        # Drop duplicate page entries (the site holds duplicate page records
        # for one URL) and page entries of another series linked as promo.
        seen_final: set[str] = set()
        uniq: list[Chapter] = []
        dup_count = 0
        for ch in chapters:
            if ch.url in seen_final and ch.extra and ch.extra.get("page_ids"):
                dup_count += 1
                continue
            seen_final.add(ch.url)
            uniq.append(ch)
        if dup_count:
            logger.info(
                "Dropped %d duplicate page chapter(s) of %s",
                dup_count,
                self._novel_url,
            )
        chapters = uniq
        page_heads = Counter(
            h for ch in chapters if ch.extra and ch.extra.get("page_ids") and (h := _head(ch.title))
        )
        if page_heads:
            dom_head, dom_n = page_heads.most_common(1)[0]
            if dom_n >= sum(page_heads.values()) / 2:
                kept = [
                    ch
                    for ch in chapters
                    if not (
                        ch.extra
                        and ch.extra.get("page_ids")
                        and _head(ch.title)
                        and _head(ch.title) != dom_head
                    )
                ]
                if len(kept) != len(chapters):
                    logger.info(
                        "Dropped %d page chapter(s) outside the dominant series of %s",
                        len(chapters) - len(kept),
                        self._novel_url,
                    )
                chapters = kept
        if not chapters:
            raise LNException(f"No chapters for {self._novel_url}")

        name = r"\s+".join(re.escape(w) for w in self._novel.title.split())
        prefix = re.compile(rf"^{name}\s*(?:[:\-–—]\s*)?", re.IGNORECASE)
        for ch in chapters:
            stripped = prefix.sub("", ch.title).strip()
            if stripped != ch.title:
                ch.title = stripped or ch.title
            elif _fold(ch.title).startswith(_fold(self._novel.title)):
                m = _MARKER_RE.search(ch.title)
                if m:
                    ch.title = ch.title[m.start() :].strip(" -–—:")
        chapters = _sort_chapters(chapters)
        for n, ch in enumerate(chapters, 1):
            ch.id = n
        self._novel.chapters = chapters
        self._novel.volumes = [Volume(id=1)]
        self._parse_extras(main, index_raw)

    def _parse_extras(self, main: dict[str, Any] | None, index_raw: str | None) -> None:
        raw: str | None = None
        if main is not None:
            data = self.scraper.get_json(f"{_API}pages/{int(main['id'])}?_fields=content.rendered")
            if isinstance(data, dict):
                raw = str((data.get("content") or {}).get("rendered") or "") or None
        if raw is None:
            raw = index_raw
        if not raw:
            return
        soup = self.scraper.make_soup(raw)
        img = soup.select_one("img")
        if img:
            orig = img.get("data-orig-file") or image_url(self, img)
            if orig and not _COVER_PLACEHOLDER_RE.search(str(orig)):
                self._novel.cover_url = str(orig).split("?")[0]

        synopsis: list[str] = []
        in_desc = False
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5"]):
            if not el:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if _TOC_RE.search(text) and len(text) < 40:
                break
            if "***" in text[:10]:
                break
            cut = text.find("–!–")
            if cut >= 0:
                if in_desc and text[:cut].strip():
                    synopsis.append(text[:cut].strip())
                break
            if el.name != "p":
                continue
            m_syn = _SYNOPSIS_RE.search(text) if "synopsis" in text.lower() else None
            if m_syn:
                in_desc = True
                if m_syn.group(1).strip():
                    synopsis.append(m_syn.group(1).strip())
                continue
            m_by = _BYLINE_RE.match(text)
            if m_by and not in_desc:
                if not self._novel.author:
                    self._novel.author = m_by.group(1).strip().strip(",")
                in_desc = True
                continue
            m_gen = _GENRES_RE.match(text)
            if m_gen:
                self._novel.genres = [g.strip() for g in m_gen.group(1).split(",") if g.strip()]
                in_desc = True
                continue
            # A "Status: ..." line on the main page, when one exists, is the
            # only status source (live main pages carry none, so the status
            # stays unknown rather than inferred from a page title).
            m_status = _STATUS_RE.match(text)
            if m_status:
                rest = m_status.group(1).lower()
                for word, status in (
                    ("ongoing", NovelStatus.ongoing),
                    ("completed", NovelStatus.completed),
                    ("complete", NovelStatus.completed),
                    ("hiatus", NovelStatus.hiatus),
                    ("cancelled", NovelStatus.cancelled),
                    ("canceled", NovelStatus.cancelled),
                    ("dropped", NovelStatus.cancelled),
                ):
                    if word in rest:
                        self._novel.status = status
                        break
                continue
            if _SKIP_LINE_RE.match(text) or _fold(text) == _fold(self._novel.title):
                continue
            if in_desc:
                synopsis.append(text)
        if synopsis:
            self._novel.synopsis = "\n\n".join(synopsis).strip()

    # -- chapter ---------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        extra = getattr(chapter, "extra", None) or {}
        parts: list[str] = []
        if extra.get("page_ids"):
            for pid in extra["page_ids"]:
                data = self.scraper.get_json(f"{_API}pages/{int(pid)}?_fields=content.rendered")
                parts.append(str(((data or {}).get("content") or {}).get("rendered") or ""))
        else:
            data = self.scraper.get_json(
                f"{_API}posts/{int(extra['post_id'])}?_fields=content.rendered"
            )
            parts.append(str(((data or {}).get("content") or {}).get("rendered") or ""))
        html = "".join(parts)
        if _LOCKED_RE.search(html[:8000]):
            raise LNException(f"Locked chapter: {chapter.url}")
        soup = self.scraper.make_soup(html)
        body = soup.body
        if not body:
            return html
        body_tag = body.tag
        if not body_tag:
            return html
        # Cut the comment thread by selector on the raw HTML first, then by
        # the "Leave a Reply" text match below: remove the top-level block
        # holding a comment element and everything after it.
        for el in list(body.select(".wp-block-comments, ol.comment-list, li.comment, #respond")):
            if not el:
                continue
            el_tag = el.tag
            if not el_tag:
                continue
            top: Any = el_tag
            while top.parent is not None and top.parent is not body_tag:
                top = top.parent
            if top.parent is body_tag:
                for sib in [top] + list(top.find_next_siblings()):
                    sib.decompose()
        # Cut the comment thread (page bodies carry it, sometimes nested):
        # the top-level block holding "Leave a Reply" and all after it.
        for el in body.find_all(True):
            own = " ".join(el.get_text(" ", strip=True).split())
            if own and _COMMENTS_RE.match(own):
                el_tag = el.tag
                if not el_tag:
                    continue
                top: Any = el_tag
                while top.parent is not None and top.parent is not body_tag:
                    top = top.parent
                if top.parent is body_tag:
                    for sib in [top] + list(top.find_next_siblings()):
                        sib.decompose()
                break
        for el in list(body.find_all(["p", "div", "blockquote"])):
            if not el or not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text or len(text) >= 250:
                continue
            if (
                _is_nav_only(text)
                or _CREDIT_RE.match(text)
                or (len(text) < 160 and _DONATE_RE.search(text))
            ):
                el.decompose()
        return self.cleaner.extract_contents(body)
