import html
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_BASE = "https://www.fuyuneko.org"
_MAX_PAGES = 400  # item pages per collection
_MIN_ITEMS = 50  # a catalog with fewer items is treated as a failed build
_MAX_RESULTS = 50

# "<Novel> - Ch 232", "Wu Gate Ch 33.2", "OOC Villainess - Extra 12 (End)"
_CHAPTER_RE = re.compile(
    r"^(?P<name>.*?)\s*(?:-\s*)?\b(?P<kind>Ch(?:apter)?\.?|Extra)\s*(?P<num>\d+(?:\.\d+)?)\b\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
_TRANSLATOR_RE = re.compile(r"Translator:\s*(.+)$", re.IGNORECASE)
_FIELD_TRANSLATOR_RE = re.compile(
    r"Translator:\s*\|?\s*(.+?)\s*(?=\||Summary:|Alternative Name:|Click here|$)",
    re.IGNORECASE,
)
_FIELD_ALT_RE = re.compile(
    r"Alternative Name:\s*\|?\s*(.+?)\s*(?=\||Translator:|Summary:|Click here|$)",
    re.IGNORECASE,
)
_NAV_RE = re.compile(r"Table of Contents|Previous\s*\|", re.IGNORECASE)
_SLUG_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9-]*)/?$")
_NOT_COLLECTIONS = {"work", "search", "index"}
_CATALOG_CACHE: Optional[List[Dict[str, Any]]] = None


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def _slug(href: str) -> str:
    """Collection/TOC slug of a site-relative or absolute link, or ''."""
    href = str(href or "").split("?")[0].split("#")[0]
    href = href.removeprefix(_BASE)
    m = _SLUG_RE.match(href)
    if m and m.group(1) not in _NOT_COLLECTIONS:
        return m.group(1)
    return ""


def _norm(name: str) -> str:
    """Generic name key: casefolded, letters only, single spaces."""
    s = str(name or "").replace("’", "'").casefold()
    return re.sub(r"[\W\d_]+", " ", s).strip()


def _score(name: str, cand: str) -> int:
    """How well a chapter's name key matches one candidate name of a TOC."""
    if not name or not cand:
        return 0
    if name == cand:
        return 3
    n, c = name.split(), cand.split()
    if c[: len(n)] == n or n[: len(c)] == c:
        return 2  # shared leading words
    if len(name) >= 6 and f" {name} " in f" {cand} ":
        return 1  # the name is a run of words inside the TOC title
    return 0


def _fields(text: str) -> Tuple[str, str]:
    """(translator, alternative name) from a "Field: value | ..." text."""
    tm = _FIELD_TRANSLATOR_RE.search(text)
    am = _FIELD_ALT_RE.search(text)
    tr = tm.group(1).strip() if tm else ""
    alt = am.group(1).strip() if am else ""
    if len(tr) > 40 or "http" in tr:
        tr = ""
    if len(alt) > 200 or "http" in alt:
        alt = ""
    return tr, alt


def _text_blocks(tag: PageSoup) -> str:
    if not tag or tag.tag is None:
        return ""
    return " | ".join(str(s).strip() for s in tag.tag.stripped_strings if str(s).strip())


def _append_translator(names: List[str], name: str) -> None:
    # A credit is a short name; anything longer or with a link is not.
    if not name or len(name) > 40 or "http" in name:
        return
    if name not in names:
        names.append(name)


class Fuyuneko(Crawler):
    base_url = [
        "https://www.fuyuneko.org/",
        "https://fuyuneko.org/",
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

    def _collections(self, work: PageSoup) -> List[str]:
        slugs: List[str] = []
        for a in work.select("a[href]"):
            slug = _slug(str(a.get("href") or ""))
            if slug and slug not in slugs:
                slugs.append(slug)
        if not slugs:
            raise LNException("No collections found in the site navigation")
        return slugs

    def _toc_cards(self, work: PageSoup) -> List[Dict[str, Any]]:
        """TOC pages named on /work: project cards and teaser pages."""
        tocs: Dict[str, Dict[str, Any]] = {}
        for card in work.select("div.project[data-url]"):
            slug = _slug(str(card.get("data-url") or ""))
            if not slug or slug in tocs:
                continue
            desc = card.select_one(".project-description")
            tocs[slug] = {
                "slug": slug,
                "card_text": _text_blocks(desc) if desc else "",
                "card_cover": image_url(self, card.select_one("img")),
            }
        for li in work.select("li.page-collection a[href]"):
            slug = _slug(str(li.get("href") or ""))
            if slug and slug not in tocs:
                tocs[slug] = {"slug": slug, "card_text": "", "card_cover": None}
        return list(tocs.values())

    def _walk(self, slug: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        path: Optional[str] = f"/{slug}?format=json"
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(_BASE + (path or ""))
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

    def _items(self, slugs: List[str]) -> Tuple[int, List[Dict[str, Any]]]:
        """Every chapter post: name, key, number, label, url."""
        out: List[Dict[str, Any]] = []
        seen_urls = set()
        seen_keys = set()
        total = 0
        for slug in slugs:
            for item in self._walk(slug):
                total += 1
                title = str(item.get("title") or "").strip()
                full = str(item.get("fullUrl") or "")
                m = _CHAPTER_RE.match(title)
                if not m or not full:
                    continue
                url = self.absolute_url(full)
                name = re.sub(r"[‘’]", "'", m.group("name")).strip()
                if not name or url in seen_urls:
                    continue
                num = m.group("num")
                rest = m.group("rest").strip()
                key = name.casefold()
                if (key, num, rest) in seen_keys:
                    continue
                seen_urls.add(url)
                seen_keys.add((key, num, rest))
                word = "Extra" if m.group("kind").lower() == "extra" else "Chapter"
                label = f"{word} {num}" + (f" {rest}" if rest else "")
                out.append(
                    {
                        "name": name,
                        "key": _norm(name),
                        "num": float(num),
                        "label": label,
                        "url": url,
                        "path": _path(url),
                    }
                )
        return total, out

    def _load_tocs(
        self, cards: List[Dict[str, Any]], items: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Fetch each TOC page: its title, metadata and the chapters it links."""
        by_path = {it["path"]: it for it in items}
        claimed = set()
        tocs: List[Dict[str, Any]] = []
        for card in cards:
            slug = card["slug"]
            try:
                soup = self.scraper.get_soup(f"{_BASE}/{slug}")
            except Exception as e:
                logger.info("TOC page /%s unavailable: %s", slug, e)
                continue
            linked: List[Dict[str, Any]] = []
            for a in soup.select("a[href]"):
                it = by_path.get(_path(self.absolute_url(str(a.get("href") or ""))))
                if it and it["path"] not in claimed:
                    claimed.add(it["path"])
                    linked.append(it)
            og_t = soup.select_one('meta[property="og:title"]')
            title = str(og_t.get("content") or "") if og_t else ""
            title = re.split(r"\s+—\s+", title)[0]
            title = re.sub(r"\s+-\s+TOC$", "", title).replace("’", "'").strip()
            body_text = " | ".join(_text_blocks(b) for b in soup.select(".sqs-html-content"))
            tr, alt = _fields(body_text)
            if not tr or not alt:
                c_tr, c_alt = _fields(card["card_text"])
                tr = tr or c_tr
                alt = alt or c_alt
            cover_tag = soup.select_one(".sqs-block-image img")
            cover = image_url(self, cover_tag) or card["card_cover"]
            tocs.append(
                {
                    "slug": slug,
                    "title": title,
                    "translator": tr,
                    "alt": alt,
                    "cover": cover,
                    "synopsis": self._synopsis(soup) or self._synopsis_text(card),
                    "linked": linked,
                }
            )
        return tocs

    @staticmethod
    def _synopsis_text(card: Dict[str, Any]) -> str:
        m = re.search(r"\bSummary:\s*\|?\s*(.+)$", card.get("card_text", ""), re.IGNORECASE)
        if not m:
            return ""
        text = m.group(1).strip()
        return f"<p>{html.escape(text)}</p>" if text else ""

    @staticmethod
    def _assign(key: str, tocs: List[Dict[str, Any]]) -> Optional[int]:
        """Index of the one TOC whose names best match a chapter key, else None."""
        best = 0
        winners: List[int] = []
        for i, toc in enumerate(tocs):
            names = {_norm(it["name"]) for it in toc["linked"]} | {_norm(toc["title"])}
            score = max((_score(key, c) for c in names), default=0)
            if score > best:
                best, winners = score, [i]
            elif score == best and score > 0:
                winners.append(i)
        return winners[0] if best > 0 and len(winners) == 1 else None

    def _download_catalog(self) -> List[Dict[str, Any]]:
        work = self.scraper.get_soup(f"{_BASE}/work")
        total, items = self._items(self._collections(work))
        if total < _MIN_ITEMS:
            raise LNException(f"Catalog incomplete: only {total} items found")

        cards = self._toc_cards(work)
        tocs = self._load_tocs(cards, items)
        toc_of: Dict[str, int] = {}
        for i, toc in enumerate(tocs):
            for it in toc["linked"]:
                toc_of[it["path"]] = i

        groups: Dict[Any, Dict[str, Any]] = {}
        for it in items:
            toc_idx = toc_of.get(it["path"])
            if toc_idx is None:
                toc_idx = self._assign(it["key"], tocs)
            if toc_idx is not None:
                gid: Any = ("toc", toc_idx)
                name = tocs[toc_idx]["title"] or it["name"]
            else:
                gid = ("title", it["key"])
                name = it["name"]
            group = groups.setdefault(gid, {"name": name, "chapters": []})
            group["chapters"].append({"url": it["url"], "title": it["label"], "num": it["num"]})

        novels: List[Dict[str, Any]] = []
        for gid, group in groups.items():
            chapters = sorted(group["chapters"], key=lambda c: c["num"])
            group_toc = tocs[gid[1]] if gid[0] == "toc" else None
            novels.append(
                {
                    "title": group["name"],
                    "url": chapters[0]["url"],
                    "count": len(chapters),
                    "chapters": chapters,
                    "toc": group_toc["slug"] if group_toc else "",
                    "translators": [group_toc["translator"]]
                    if group_toc and group_toc["translator"]
                    else [],
                    "alt": [group_toc["alt"]] if group_toc and group_toc["alt"] else [],
                    "cover": group_toc["cover"] if group_toc else None,
                    "synopsis": group_toc["synopsis"] if group_toc else "",
                }
            )
        if len(novels) < 5:
            raise LNException(f"Catalog holds only {len(novels)} novels")
        return novels

    def _find(self, url: str) -> Optional[Dict[str, Any]]:
        for rec in self._catalog():
            if rec["url"] == url:
                return rec
        return None

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.casefold().strip()
        out = [
            SearchResult(title=r["title"], url=r["url"], info=f"{r['count']} chapters")
            for r in self._catalog()
            if q in r["title"].casefold()
        ]
        return out[:_MAX_RESULTS]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        rec = self._find(novel.url)
        if rec is None:
            raise LNException(f"Novel not in the catalog: {novel.url}")
        novel.title = rec["title"]
        novel.cover_url = rec.get("cover") or ""
        novel.synopsis = rec.get("synopsis") or ""
        novel.alternative_titles = list(rec.get("alt") or [])
        novel.translators = []
        for name in rec.get("translators") or []:
            _append_translator(novel.translators, str(name))
        novel.status = NovelStatus.unknown.value
        for i, c in enumerate(rec["chapters"], 1):
            novel.add_chapter(id=i, title=c["title"], url=c["url"])
        soup = self.scraper.get_soup(novel.url)
        body = self._pick_body(soup)
        if body is not None:
            first = body.find("p")
            if first:
                m = _TRANSLATOR_RE.search(first.get_text(" ", strip=True))
                if m:
                    _append_translator(novel.translators, m.group(1).strip())

    # -- chapters ------------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = self._pick_body(soup)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_credits_and_nav(body)
        first = next((p for p in body.find_all("p")), None)
        if first is not None:
            text = first.get_text(" ", strip=True)
            if len(text) < 200 and _CHAPTER_RE.match(text):
                first.decompose()
        chapter.body = self.cleaner.extract_contents(body)

    @staticmethod
    def _synopsis(soup: PageSoup) -> str:
        # The TOC page holds "Title: ... Translator: ... Summary: <blurb>".
        for block in soup.select(".sqs-html-content"):
            ps = block.find_all("p")
            for i, p in enumerate(ps):
                text = p.get_text(" ", strip=True)
                m = re.search(r"\bSummary:\s*", text, re.IGNORECASE)
                if not m:
                    continue
                parts = [text[m.end() :].strip()]
                for nxt in ps[i + 1 :]:
                    t = nxt.get_text(" ", strip=True)
                    if not t or _NAV_RE.search(t) or "Copyright" in t:
                        break
                    parts.append(t)
                parts = [x for x in parts if x]
                return "".join(f"<p>{html.escape(x)}</p>" for x in parts)
        return ""

    @staticmethod
    def _pick_body(soup: PageSoup) -> Optional[PageSoup]:
        blocks = soup.select(".sqs-html-content")
        if not blocks:
            return None
        return max(blocks, key=lambda t: len(t.get_text(strip=True)))

    def _strip_credits_and_nav(self, body: PageSoup) -> None:
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if text.lower().startswith("title:") and "translator" in text.lower():
                p.decompose()
            elif len(text) < 200 and _NAV_RE.search(text):
                p.decompose()

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
