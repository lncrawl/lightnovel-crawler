"""dreamsofjianghu.ca (wwyxhqc.wordpress.com redirects here) - fan translations, WordPress REST API.

One WordPress category = one novel, posts = chapters (WpCategoryTemplate).

Quirks handled here:
- Category slugs are opaque codes, so the novel title comes from the chapter
  post titles: the text before "Chapter N", "Prologue", "Volume N"... When that
  text is itself a code, the English name is read from the novel's index post
  (the text before "Author:").
- A category with fewer than _MIN_CHAPTERS chapter posts (meta, pictures,
  empty buckets) is not a novel and is left out of the catalog.
- Two categories can hold the same novel (an older and a newer one): the one
  with more chapters is kept.
- Index / summary posts ("... - Summary and Chapters") are not chapters. The
  first post with an "Author:" line gives author, status, synopsis and cover.
- A chapter post whose title names another novel (fuzzy match) is cross-filed:
  it is left out of this novel.
- The translator credit ("brought to you by ...") gives the translators and is
  removed from chapter text.
- A CJK-only category name gets its English title from the WordPress page of
  the same name; the CJK name is kept as an alternative title.
- The catalog is cached per process for a week.
"""

from collections import Counter
import difflib
from html import unescape
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import unicodedata
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_CATALOG_KEY = "dreamsofjianghu_novels"
_CATALOG_TTL = 7 * 24 * 3600
_CATALOG_CACHE: Optional[Tuple[float, List[Dict[str, Any]]]] = None
_MIN_CHAPTERS = 3
_MAX_POST_PAGES = 10

_CHAPTER_LIKE = re.compile(
    r"\b(?:Chapter\s*\d|Chapters?\b|Ch\.|Prologue|Epilogue|Volume|Vol\.|Part\s+\d+|Extra\s+\d+|Interlude|Afterword|Preface|Side Story|V\d+-S\d+-C\d+)\b",
    re.IGNORECASE,
)
_INDEX_LIKE = re.compile(r"\b(?:Summary|Index|Table of Contents|Chapter List)\b", re.IGNORECASE)
_NUMBERED = re.compile(r"\bChapters?\s+(?!List\b|Summary\b|and\b|&)(?:\d+|[A-Z][a-z]+)\b")
_SPLIT = re.compile(
    r"\s*[–—:|]?\s*\b(?:Chapter\s*\d|Chapters?|Ch\.|Prologue|Epilogue|Volume|Vol\.|Part\s+\d+|Extra\s+\d+|Interlude"
    r"|Afterword|Preface|Side Story|Summary|Table of Contents|V\d+-S\d+-C\d+)\b.*$",
    re.IGNORECASE,
)
_CODE = re.compile(r"[A-Z0-9]{2,}")
_HEAD = re.compile(r"^(.*?)\s*(?:Author|作者|Summary|Status)\s*[:：]", re.DOTALL)
_AUTHOR = re.compile(
    r"Author\s*[:：]\s*([^\n]{1,80}?)(?=\s+(?:Status|Summary|Blurb|Length|Genre|Tags?|One line"
    r"|link|Cp link|CP link|Novel updates|Copyright|Translator|Original|Chapters?)\b|\s*[(\[]|\s*$)",
    re.IGNORECASE,
)
_SYNOPSIS = re.compile(
    r"Summary\s*[:：]\s*(.{20,4000}?)(?=\s+(?:Copyright|Translator|Translation|Note|Table of Contents"
    r"|Glossary|Previous)\b|\s+Chapters?\s*[:：]?\s*(?:\d|Chapter\b)|\s+Status\s*[:：]|\s*$)",
    re.IGNORECASE,
)
_STATUS = re.compile(
    r"Status\s*[:：]\s*(.{1,60}?)(?=\s+(?:Summary|Author|Blurb|Genre)\b|\s*$)",
    re.IGNORECASE,
)
_NOTE = re.compile(
    r"^\s*(?:[^\n]{0,80}\s)?(?:Author|Status|Summary)\s*[:：]|ko-?fi|patreon|early access|support this translation|brought to you by|^\s*(?:Previous Chapter|Next Chapter|Prev\s*\|\s*TOC\s*\|\s*Next|Chapter\s*\d+\s*\|\s*Table of Contents)|^\s*Next\s*$",
    re.IGNORECASE,
)
_CJK = re.compile(r"[⺀-鿿＀-￯　-〿]+")
_CREDIT = re.compile(r"brought to you by ([^.]{1,200})\.", re.IGNORECASE)


def _norm(text: str) -> str:
    """Lowercase name without CJK or accents, for comparing titles."""
    s = unicodedata.normalize("NFKD", _strip_cjk(text))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", s))


def _cross_filed(prefix: str, own: str, others: List[str]) -> bool:
    """True when a chapter's novel name fits another novel better (difflib >= 0.9)."""
    p = _norm(prefix)
    if not p:
        return False

    def score(name: str) -> float:
        n = _norm(name)
        if not n:
            return 0.0
        if len(p) >= 3 and p == "".join(w[0] for w in n.split()):  # acronym of the name
            return 1.0
        return difflib.SequenceMatcher(None, p, n).ratio()

    best = max((score(o) for o in others), default=0.0)
    return best >= 0.9 and best > score(own)


def _credit_names(text: str) -> List[str]:
    """Translator names from "me, A, and B"."""
    parts = re.split(r",\s*(?:and\s+)?|\s+and\s+", text)
    return [n.strip() for n in parts if n.strip() and n.strip().lower() not in ("me", "i")]


def _strip_cjk(text: str) -> str:
    return " ".join(_CJK.sub(" ", text).split()).strip(" -–—:|/,")


def _has_latin(text: str) -> bool:
    return bool(re.search(r"[A-Za-z]{2}", text))


def _is_index(title: str) -> bool:
    return bool(_INDEX_LIKE.search(title)) and not _NUMBERED.search(title)


def _is_chapter(title: str) -> bool:
    return bool(_CHAPTER_LIKE.search(title)) and not _is_index(title)


def _prefix(title: str) -> str:
    """The novel name in a chapter title: the text before the chapter marker."""
    cut = _SPLIT.sub("", title).strip(" \t –—-:|\"“”'‘’")
    return cut if len(cut) >= 2 else ""


def _status(text: str) -> NovelStatus:
    if re.search(r"finish|complete", text, re.IGNORECASE):
        return NovelStatus.completed
    if re.search(r"hiatus", text, re.IGNORECASE):
        return NovelStatus.hiatus
    if re.search(r"ongoing|updating", text, re.IGNORECASE):
        return NovelStatus.ongoing
    return NovelStatus.unknown


class DreamsOfJiangHuCrawler(WpCategoryTemplate):
    base_url = [
        "https://dreamsofjianghu.ca/",
        "https://wwyxhqc.wordpress.com/",
    ]
    language = "en"
    has_mtl = False
    is_adult = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    # -- catalog ------------------------------------------------------- #

    def _catalog(self, build: bool = False) -> List[Dict[str, Any]]:
        global _CATALOG_CACHE
        now = time.monotonic()
        if not build and _CATALOG_CACHE is not None and now - _CATALOG_CACHE[0] < _CATALOG_TTL:
            return _CATALOG_CACHE[1]
        data = self._build_catalog()
        _CATALOG_CACHE = (now, data)
        return data

    def _build_catalog(self) -> List[Dict[str, Any]]:
        cats: List[Any] = []
        for cat in self._categories("", 5):
            if (cat.get("count") or 0) < _MIN_CHAPTERS:
                continue
            posts = self._titled_posts(cat["id"])
            titles = [t for _, t in posts if _is_chapter(t)]
            if len(titles) < _MIN_CHAPTERS:
                logger.info(
                    "Category %s has %d chapter posts: not a novel",
                    cat.get("slug"),
                    len(titles),
                )
                continue
            cats.append((cat, posts, self._title_for(cat, posts, titles)))
        found: Dict[str, Any] = {}
        for i, (cat, posts, name) in enumerate(cats):
            others = [n for j, (_, _, n) in enumerate(cats) if j != i]
            chapters = [
                t for _, t in posts if _is_chapter(t) and not _cross_filed(_prefix(t), name, others)
            ]
            if len(chapters) < _MIN_CHAPTERS:
                logger.info(
                    "Category %s: %d chapters after cross-filing check",
                    cat.get("slug"),
                    len(chapters),
                )
                continue
            key = re.sub(r"\W+", "", name.lower())
            if not key:
                continue
            rec = {
                "name": name,
                "url": cat.get("link") or f"{self.home_url}category/{cat['slug']}/",
                "chapters": len(chapters),
            }
            if key not in found or rec["chapters"] > found[key]["chapters"]:
                found[key] = rec
        if not found:
            raise LNException("No novel categories found")
        return sorted(found.values(), key=lambda r: (-r["chapters"], r["name"]))

    def _result(self, rec: Dict[str, Any]) -> SearchResult:
        return SearchResult(title=rec["name"], url=rec["url"], info=f"{rec['chapters']} chapters")

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: List[Any] = []
        for rec in self._catalog():
            if all(t in rec["name"].lower() for t in terms):
                results.append(self._result(rec))
                if len(results) >= 50:
                    break
        return results

    # -- helpers ------------------------------------------------------- #

    def _titled_posts(self, cat_id: int) -> List[Tuple[int, str]]:
        """(post id, title) of every post in the category, oldest first."""
        out: List[Tuple[int, str]] = []
        for page in range(1, _MAX_POST_PAGES + 1):
            data = self._api(
                f"posts?categories={cat_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,title"
            )
            if not isinstance(data, list) or not data:
                break
            out += [
                (p["id"], unescape((p.get("title") or {}).get("rendered", "")).strip())
                for p in data
                if isinstance(p, dict) and "id" in p
            ]
            if len(data) < 100:
                break
        return out

    def _post_text(self, post_id: int) -> Tuple[Dict[str, Any], str]:
        data = self._api(f"posts/{post_id}?_fields=content.rendered,featured_media")
        if not isinstance(data, dict):
            return {}, ""
        html = (data.get("content") or {}).get("rendered", "")
        if not html:
            return data, ""
        body = self.scraper.make_soup(html).body
        return data, " ".join(body.get_text(" ", strip=True).split()) if body else ""

    def _title_for(
        self,
        cat: Dict[str, Any],
        posts: List[Tuple[int, str]],
        chapters: List[str],
    ) -> str:
        # A non-chapter post titled with the novel name (e.g. "Dawn and Dusk").
        for _, title in posts[:3]:
            if (
                not _is_chapter(title)
                and not _is_index(title)
                and _has_latin(title)
                and not _CODE.fullmatch(title)
            ):
                return title
        counts = Counter(p for p in (_prefix(t) for t in chapters) if p)
        mode = counts.most_common(1)[0][0] if counts else ""
        if mode and _has_latin(mode) and not _CODE.fullmatch(mode):
            return mode
        if mode and not _has_latin(mode):
            # CJK-only name: the English name is in the WordPress page of the same name.
            page = self._page_title(mode)
            if page:
                return page
        # Opaque code (or no Latin name): read the English name from an index post.
        for pid, title in posts[:3]:
            if _is_chapter(title):
                continue
            _, text = self._post_text(pid)
            m = _HEAD.match(text)
            head = _strip_cjk((m.group(1) or "") if m else text[:200])
            if _has_latin(head):
                return head[:120]
        if mode:
            return mode
        return unescape(cat.get("name") or "").strip() or cat.get("slug", "")

    def _page_title(self, cjk: str) -> str:
        """English part of the WordPress page titled "<CJK name> <English name>"."""
        data = self._api(f"pages?search={quote_plus(cjk)}&_fields=title")
        for page in data if isinstance(data, list) else []:
            title = unescape((page.get("title") or {}).get("rendered", "")).strip()
            english = _strip_cjk(title) if title.startswith(cjk) else ""
            if _has_latin(english):
                return english[:120]
        return ""

    def _media_url(self, media_id: Optional[int]) -> Optional[str]:
        if not media_id:
            return None
        data = self._api(f"media/{media_id}?_fields=source_url")
        return data.get("source_url") if isinstance(data, dict) else None

    # -- novel --------------------------------------------------------- #

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        posts = self._titled_posts(cat["id"])
        chapters = [t for _, t in posts if _is_chapter(t)]
        if chapters:
            novel.title = self._title_for(cat, posts, chapters)
        cjk = next(
            (p for p, _ in Counter(_prefix(t) for t in chapters).most_common() if _CJK.search(p)),
            "",
        )
        if cjk and cjk != novel.title:
            novel.alternative_titles = [cjk]
        # The credit appears only in some chapters: sample the list and union the names.
        names: List[str] = []
        step = max(1, len(chapters) // 12)
        for pid, _ in [p for p in posts if _is_chapter(p[1])][::step][:12]:
            _, body = self._post_text(pid)
            m = _CREDIT.search(body)
            if m:
                names += [n for n in _credit_names(m.group(1) or "") if n not in names]
        novel.translators = names

        meta, text = {}, ""
        for pid, _ in posts[:3]:
            data, body = self._post_text(pid)
            if re.search(r"Author\s*[:：]", body):
                meta, text = data, body
                break
        if not text:
            logger.info("No metadata post for %s", cat.get("slug"))
            return

        m = _AUTHOR.search(text)
        if m:
            novel.author = re.sub(r"\s+Author$", "", _strip_cjk(m.group(1) or ""))
        m = _SYNOPSIS.search(text)
        if m:
            novel.synopsis = (m.group(1) or "").strip()
        m = _STATUS.search(text)
        if m:
            novel.status = _status(m.group(1) or "").value
        novel.cover_url = self._media_url(meta.get("featured_media")) or ""

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        for p in soup.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) < 600 and _NOTE.search(text):
                p.decompose()
        super().parse_chapter_body(soup, chapter)

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        own = novel.title
        others = [r["name"] for r in self._catalog(build=True) if r["name"] != own]
        kept = [
            c
            for c in novel.chapters
            if _is_chapter(c.title or "") and not _cross_filed(_prefix(c.title or ""), own, others)
        ]
        if not kept:
            raise LNException("No chapter posts (only index or meta posts)")
        for idx, ch in enumerate(kept, 1):
            ch.id = idx
        novel.chapters = kept
