from collections import Counter
import html
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_BASE = "https://www.fringecapybara.com"
_MAX_PAGES = 120  # item pages per collection (10 items per page)
_MIN_ITEMS = 50  # a catalog with fewer items is treated as a failed build
_MAX_RESULTS = 50

# Blog item titles: "<Novel> - 438", "<Novel> - Chapter 12 - ...",
# "<Novel> - Ch 376", "<Novel> - CH084" (the label varies per collection).
# A combined item ("- Ch 1 & 2") parses as its first number.
_TAIL_NUM_RE = re.compile(
    r"^(?P<name>.+?)\s*-\s*(?:(?:Chapter|Ch)\.?\s*)?(?P<num>\d{1,4})(?:\s*&\s*\d{1,4})?(?:\s*-\s*(?P<rest>.*))?$",
    re.IGNORECASE,
)
_HEAD_NUM_RE = re.compile(
    r"^(?:Chapter|Ch)\.?\s+(?P<num>\d{1,4})(?:\s*&\s*\d{1,4})?\b\s*(?:-\s*(?P<rest>.*))?$",
    re.IGNORECASE,
)
_LINK_NUM_RE = re.compile(r"^(?:Chapter|Ch)\.?\s*(\d{1,4})\b", re.IGNORECASE)
_TRANSLATOR_LINE_RE = re.compile(r"^Translator:\s*(.+)$", re.IGNORECASE)
_CHAPTER_LABEL_RE = re.compile(r"^Chapter\s+[\d.]+\s*(?:-\s*[^-]*?)?\s*-\s+|^Chapter\s+[\d.]+\s+")
_NAV_LINE_RE = re.compile(
    r"^(Become a Patron|Table of Content\s*\||Previous\s*(?:\||Chapter))",
    re.IGNORECASE,
)
_SUMMARY_RE = re.compile(r"^Summary*:?\s*(.*)$", re.IGNORECASE)
_SLUG_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9-]*)/?$")
_CATALOG_CACHE: Optional[List[Dict[str, Any]]] = None


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def _collection_of(path: str) -> str:
    parts = [p for p in path.split("/") if p]
    return parts[0] if parts else ""


def _slug(href: str) -> str:
    """Single-segment site path slug of a link, or '' (host-agnostic)."""
    path = _path(str(href or ""))
    if path and not path.startswith("/"):
        path = f"/{path}"
    m = _SLUG_RE.match(path)
    return m.group(1) if m else ""


def _http_status(error: BaseException) -> Optional[int]:
    """HTTP status carried by a fetch error (curl_cffi/urllib shapes), or None."""
    response = getattr(error, "response", None)
    for candidate in (
        getattr(response, "status_code", None),
        getattr(response, "status", None),
        getattr(error, "status_code", None),
        getattr(error, "status", None),
        getattr(error, "code", None),
    ):
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            return candidate
    return None


def _text_blocks(tag: PageSoup) -> str:
    if not tag or tag.tag is None:
        return ""
    return " | ".join(str(s).strip() for s in tag.tag.stripped_strings if str(s).strip())


class Fringecapybara(Crawler):
    base_url = [
        "https://www.fringecapybara.com/",
        "https://fringecapybara.com/",
    ]
    language = "en"
    request_rate_limit = 1
    can_search = True

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> List[Dict[str, Any]]:
        global _CATALOG_CACHE
        if _CATALOG_CACHE is None:
            _CATALOG_CACHE = self._download_catalog()
        return _CATALOG_CACHE

    def _nav_slugs(self, soup: PageSoup) -> List[str]:
        slugs: List[str] = []
        header = soup.find("header") or soup
        for a in header.find_all("a", href=True):
            slug = _slug(str(a.get("href") or ""))
            if slug and slug not in slugs:
                slugs.append(slug)
        if not slugs:
            raise LNException("No collections found in the site navigation")
        return slugs

    def _walk(self, slug: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        path: Optional[str] = f"/{slug}?format=json"
        for page in range(1, _MAX_PAGES + 1):
            try:
                data = self.scraper.get_json(_BASE + (path or ""))
            except Exception as e:
                if _http_status(e) in (401, 403, 429):
                    raise
                logger.info("Collection %s page %d returned no JSON: %s", slug, page, e)
                break
            if not isinstance(data, dict):
                break
            batch = [x for x in (data.get("items") or []) if isinstance(x, dict)]
            items.extend(batch)
            pg = data.get("pagination") or {}
            nxt = pg.get("nextPageUrl")
            if not batch or not pg.get("nextPage") or not nxt:
                break
            path = str(nxt) + ("&" if "?" in str(nxt) else "?") + "format=json"
        else:
            logger.warning("Collection %s exceeds %d pages; list truncated", slug, _MAX_PAGES)
        return items

    @staticmethod
    def _chapter_items(raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in raw:
            title = str(item.get("title") or "").strip()
            full = str(item.get("fullUrl") or "")
            if not title or not full:
                continue
            m = _TAIL_NUM_RE.match(title)
            name = ""
            if m:
                name = m.group("name").strip()
                num = int(m.group("num"))
            else:
                m = _HEAD_NUM_RE.match(title)
                if not m:
                    continue
                num = int(m.group("num"))
            out.append(
                {
                    "title": title,
                    "fullUrl": full,
                    "name": name,
                    "num": num,
                }
            )
        return out

    def _download_catalog(self) -> List[Dict[str, Any]]:
        home = self.scraper.get_soup(_BASE + "/")
        slugs = self._nav_slugs(home)

        items: List[Dict[str, Any]] = []
        seen_paths = set()
        total = 0
        for slug in slugs:
            for raw in self._walk(slug):
                total += 1
                for parsed in self._chapter_items([raw]):
                    url = self.absolute_url(parsed["fullUrl"])
                    path = _path(url)
                    if path in seen_paths:
                        continue
                    seen_paths.add(path)
                    parsed["url"] = url
                    parsed["path"] = path
                    parsed["collection"] = _collection_of(path)
                    items.append(parsed)
        if total < _MIN_ITEMS:
            raise LNException(f"Catalog incomplete: only {total} items found")

        by_path = {it["path"]: it for it in items}
        link_text: Dict[str, str] = {}
        toc_of_collection: Dict[str, Dict[str, Any]] = {}
        for slug in slugs:
            if not slug.endswith("-toc"):
                continue
            toc = self._load_toc(slug, by_path, link_text)
            if toc is None:
                continue
            # The TOC belongs to the collection most of its claimed links
            # point into.
            own = toc.pop("_claimed")
            counts = Counter(by_path[p]["collection"] for p in own if p in by_path)
            if counts:
                best_collection = counts.most_common(1)[0][0]
                toc_of_collection.setdefault(best_collection, toc)

        novels: List[Dict[str, Any]] = []
        collections_seen: List[str] = []
        for it in items:
            if it["collection"] not in collections_seen:
                collections_seen.append(it["collection"])
        for collection in collections_seen:
            chapters_raw = [it for it in items if it["collection"] == collection]
            if len(chapters_raw) < 3:
                continue  # stray blog posts, not a novel collection
            toc = toc_of_collection.get(collection)
            names = Counter(it["name"] for it in chapters_raw if it["name"])
            name = names.most_common(1)[0][0] if names else ""
            toc_title = str((toc or {}).get("title") or "")
            if toc_title.casefold().endswith(" toc"):
                toc_title = ""  # placeholder TOC-page name ("MSM TOC"), not the novel
            title = toc_title or name
            if not title:
                continue
            chapters = []
            for it in sorted(chapters_raw, key=lambda x: x["num"]):
                text = link_text.get(it["path"]) or ""
                m = _LINK_NUM_RE.match(text)
                if not text or not m or int(m.group(1)) != it["num"]:
                    text = f"Chapter {it['num']}"
                chapters.append({"url": it["url"], "title": text, "num": it["num"]})
            novels.append(
                {
                    "title": title,
                    "url": f"{_BASE}/{toc['slug']}" if toc else chapters[0]["url"],
                    "toc": toc["slug"] if toc else "",
                    "collection": collection,
                    "cover": (toc or {}).get("cover"),
                    "synopsis": (toc or {}).get("synopsis", ""),
                    "translators": (toc or {}).get("translators", []),
                    "chapters": chapters,
                }
            )
        if len(novels) < 5:
            raise LNException(f"Catalog holds only {len(novels)} novels")
        return novels

    def _load_toc(
        self,
        slug: str,
        by_path: Dict[str, Dict[str, Any]],
        link_text: Dict[str, str],
    ) -> Optional[Dict[str, Any]]:
        try:
            soup = self.scraper.get_soup(f"{_BASE}/{slug}")
        except Exception as e:
            logger.info("TOC page /%s unavailable: %s", slug, e)
            return None
        claimed: List[str] = []
        for a in soup.select("a[href]"):
            path = _path(self.absolute_url(str(a.get("href") or "")))
            if path in by_path and path not in claimed:
                claimed.append(path)
                if path not in link_text:
                    link_text[path] = a.get_text(" ", strip=True)
        og_t = soup.select_one('meta[property="og:title"]')
        title = str(og_t.get("content") or "") if og_t else ""
        title = re.split(r"\s+—\s+", title)[0].strip()
        if not title:
            title_tag = soup.select_one("title")
            if title_tag:
                title = re.split(r"\s+[—-]\s+", title_tag.get_text(strip=True))[0].strip()
        cover_tag = soup.select_one(".sqs-block-image img")
        return {
            "slug": slug,
            "title": title.replace("’", "'"),
            "cover": image_url(self, cover_tag) if cover_tag else None,
            "synopsis": self._synopsis(soup),
            "translators": self._translators(soup),
            "_claimed": claimed,
        }

    @staticmethod
    def _translators(soup: PageSoup) -> List[str]:
        for p in soup.select(".sqs-html-content p"):
            m = _TRANSLATOR_LINE_RE.search(p.get_text(" ", strip=True))
            if not m:
                continue
            name = m.group(1).strip()
            if name and len(name) <= 40 and "http" not in name:
                return [name]
        return []

    @staticmethod
    def _synopsis(soup: PageSoup) -> str:
        # The TOC page's first text block opens with "Summary:" followed by
        # the blurb paragraphs, up to the "Table of Contents:" line. One TOC
        # page drops the label: its blurb is whatever precedes that line.
        blocks: List[List[str]] = []
        for block in soup.select(".sqs-html-content"):
            ps = [p.get_text(" ", strip=True) for p in block.find_all("p")]
            blocks.append([t for t in ps if t])
        for ps in blocks:
            for i, text in enumerate(ps):
                m = _SUMMARY_RE.match(text)
                if not m:
                    continue
                parts = [m.group(1).strip()] if m.group(1).strip() else []
                for nxt in ps[i + 1 :]:
                    if nxt.casefold().startswith("table of contents") or (
                        "Copyright" in nxt and len(nxt) < 120
                    ):
                        break
                    parts.append(nxt)
                parts = [x for x in parts if x]
                return "".join(f"<p>{html.escape(x)}</p>" for x in parts)
        for ps in blocks:
            for i, text in enumerate(ps):
                if text.casefold().startswith("table of contents") and i > 0:
                    return "".join(f"<p>{html.escape(x)}</p>" for x in ps[:i])
        return ""

    def _find(self, url: str) -> Optional[Dict[str, Any]]:
        slug = _slug(url)
        url_path = _path(url)
        for rec in self._catalog():
            if (
                rec["url"] == url
                or (url_path and _path(rec["url"]) == url_path)
                or (slug and rec.get("toc") == slug)
                or (slug and slug == rec["collection"])
            ):
                return rec
            if any(
                c["url"] == url or (url_path and _path(c["url"]) == url_path)
                for c in rec["chapters"]
            ):
                return rec
        return None

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        q = (query or "").casefold().strip()
        if not q:
            return []
        return [
            SearchResult(
                title=r["title"],
                url=r["url"],
                info=f"{len(r['chapters'])} chapters",
                cover=r.get("cover") or "",
            )
            for r in self._catalog()
            if q in r["title"].casefold()
        ][:_MAX_RESULTS]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        rec = self._find(novel.url)
        if rec is None:
            raise LNException(f"Novel not in the catalog: {novel.url}")
        novel.title = rec["title"]
        novel.cover_url = rec.get("cover") or ""
        novel.synopsis = rec.get("synopsis") or ""
        novel.translators = list(rec.get("translators") or [])
        novel.status = NovelStatus.unknown.value
        volume = novel.add_volume(id=1, title="")
        for i, c in enumerate(rec["chapters"], 1):
            novel.add_chapter(id=i, volume=volume.id, title=c["title"], url=c["url"])

    # -- chapters ------------------------------------------------------ #

    @staticmethod
    def _pick_body(soup: PageSoup) -> Optional[PageSoup]:
        blocks = soup.select(".sqs-html-content")
        if not blocks:
            return None
        return max(blocks, key=lambda t: len(t.get_text(strip=True)))

    def _strip_credits(self, body: PageSoup) -> None:
        first = next((p for p in body.find_all("p") if p.get_text(strip=True)), None)
        if first is None:
            return
        for br in first.find_all("br"):
            if br.tag is not None:
                br.tag.replace_with("\n")
        lines = [x.strip() for x in first.get_text("\n").splitlines() if x.strip()]
        kept: List[str] = []
        for line in lines:
            if _TRANSLATOR_LINE_RE.match(line):
                continue
            if not kept and len(line) <= 80 and not re.search(r"[.!?…]\s*$", line):
                continue  # the novel-title line
            kept.append(line)
        if kept:
            kept[0] = _CHAPTER_LABEL_RE.sub("", kept[0], count=1).strip()
            if first.tag is not None:
                first.tag.clear()
                first.tag.append(" ".join(kept))
        else:
            first.decompose()
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if text and (len(text) < 200 and _NAV_LINE_RE.match(text)):
                p.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = self._pick_body(soup)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_credits(body)
        chapter.body = self.cleaner.extract_contents(body)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
