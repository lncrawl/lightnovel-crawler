"""nyanovels.com (Nyanovels) - English fan translations of Chinese novels.

Self-hosted WordPress REST API: posts are chapters, dated permalinks.
Novels are the child categories of the Projects category, discovered from
the category list (no hardcoded novel list), plus any other top-level leaf
category that is not a site bucket (announcements, site pages, ...). Two
categories can carry the same novel name (an index category and the chapter
category); the one with more posts wins. A novel URL may be its category
link or its dated index post; index posts carry Title/Author/Genres/
Description fields and the cover image, and are not chapters. Posts
cross-filed in a non-novel bucket (the Announcements or Translation
Resources subtree) are aux posts, not chapters; a real chapter may
carry the Projects bucket and stays. A novel whose sampled chapters
carry a first-person machine-translation disclosure is MTL: flagged
``is_mtl`` and kept out of search/browse (still readable by URL).

Translators (TL/TLC) and proofreaders are sampled from chapter bylines.
Chapter navigation lines and pure credit bylines are stripped from bodies;
translator notes are kept.
"""

from html import unescape
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, unquote

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_MAX_PAGES = 50
_PROJECTS_SLUG = "projects"
# Non-novel buckets: posts filed under these subtrees are site aux posts.
# Projects is deliberately absent: real chapters can carry it.
_AUX_ROOT_SLUGS = {"announcements", "announcement", "translation-resources"}
# First-person MT use only ("I am using machine translation"): advice to
# readers ("utilize/use machine translation on the raws") must not flag.
_MTL_USE_RE = re.compile(
    r"\bI(?:[’']m|\s+am)?\s+(?:using|use)\s+machine[- ]translation\b",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[⺀-䶿一-鿿豈-﫿＀-￯　-〿]")
_DATE_RE = re.compile(r"/(\d{4}/\d{2}/\d{2})/")
_NUM_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
}
_NUM_WORD_RE = "(?:" + "|".join(_NUM_WORDS) + ")"
_NUM_CAND_RE = re.compile(
    r"\b(?:chapter|chap|chp)\b\.?\s*(\d+|[a-z]+)|\bch\b\.?\s*(\d+)",
    re.IGNORECASE,
)
_CHAPTER_MARKER_RE = re.compile(
    rf"\b(?:chapter|chap|chp)\b\.?\s*(?:\d+|{_NUM_WORD_RE})\b"
    rf"|\bch\b\.?\s*\d+\b|\b(?:arc|part)\s*\d+\b",
    re.IGNORECASE,
)
_TRANSLATOR_RE = re.compile(
    r"\b(?:Translator|TL|TLC)\s*:\s*(.+?)(?=\s*\b(?:Translator|TL|TLC|"
    r"English proofreader|Proofreader|Editor)\s*:|\s*$)"
)
_EDITOR_RE = re.compile(
    r"\b(?:English proofreader|Proofreader|Editor)\s*:?\s*(.+?)"
    r"(?=\s*\b(?:Translator|TL|TLC|English proofreader|Proofreader|Editor)\s*:|\s*$)"
)
_CREDIT_PARA_RE = re.compile(r"^\s*(?:TL|TLC|Translator)\s*:\s*\S", re.IGNORECASE)
_NAV_RE = re.compile(
    r"^<{0,2}\s*(?:Previous Chapter\s*\|?\s*)?(?:Index\s*\|?\s*)?"
    r"(?:Next Chapter\s*)?>*$",
    re.IGNORECASE,
)
_FOLD = {"‘": "'", "’": "'", "“": '"', "”": '"', " ": " "}


def _fold(text: str) -> str:
    return "".join(_FOLD.get(ch, ch) for ch in text)


def _norm_name(text: str) -> str:
    words = re.findall(r"[a-z0-9]+|[⺀-䶿一-鿿豈-﫿]+", unescape(text or "").lower())
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def _title_core(title: str) -> str:
    core = re.sub(r"\s*\([^()]*\)\s*$", "", title or "").strip()
    return _norm_name(core)


def _clean_chapter_title(title: str, novel: str) -> str:
    t = title.strip()
    if not novel.strip() or not t:
        return t
    folded_t, folded_n = _fold(t), _fold(novel.strip())
    rest = re.sub(rf"^\s*{re.escape(folded_n)}\s*[-–—:|]*\s*", "", folded_t, flags=re.IGNORECASE)
    if rest == folded_t or not rest.strip():
        return t
    return rest.strip(" \t-–—:|()[]") or t


def _num_key(title: str) -> Optional[Tuple[int, int, int]]:
    major: Optional[int] = None
    end = 0
    for m in _NUM_CAND_RE.finditer(title or ""):
        raw = (m.group(1) or m.group(2) or "").lower()
        if raw.isdigit():
            major = int(raw)
        elif raw in _NUM_WORDS:
            major = _NUM_WORDS[raw]
        else:
            continue
        end = m.end()
        break
    if major is None:
        return None
    arc_m = re.search(r"\barc\s*(\d+)", title or "", re.IGNORECASE)
    arc = int(arc_m.group(1) or 0) if arc_m else 0
    tail = re.match(
        r"(?:\.(\d+))?(?:\s*(?:part|pt\.?)\s*(\d+))?",
        (title or "")[end:],
        re.IGNORECASE,
    )
    minor = int((tail.group(1) or tail.group(2) or 0)) if tail else 0
    return arc, major, minor


def _sort_within_day(chapters: List[Chapter]) -> None:
    groups: Dict[str, List[int]] = {}
    for i, ch in enumerate(chapters):
        m = _DATE_RE.search(ch.url or "")
        if m:
            groups.setdefault(m.group(1) or "", []).append(i)
    if not groups:
        return
    ordered = list(chapters)
    for idxs in groups.values():
        parsed = []
        for i in idxs:
            key = _num_key(ordered[i].title or "")
            if key:
                parsed.append((i, key))
        if len(parsed) < 2:
            continue
        ranked = [ordered[i] for i, _ in sorted(parsed, key=lambda p: p[1])]
        for slot, item in zip([i for i, _ in parsed], ranked):
            ordered[slot] = item
    chapters[:] = ordered


def _split_names(value: str) -> List[str]:
    out: List[str] = []
    for part in re.split(r"\s*(?:&|,|\band\b)\s*", value):
        name = part.strip(" \t-–—:|()[]")
        if name and len(name) <= 40 and ":" not in name and name not in out:
            out.append(name)
    return out


def _clean_author(value: str) -> str:
    segments = [s.strip() for s in value.split(",") if s.strip()]
    latin = [s for s in segments if re.search(r"[A-Za-z]{2}", s) and not _CJK_RE.search(s)]
    if latin:
        return ", ".join(latin)
    cleaned = " ".join(_CJK_RE.sub(" ", value).split()).strip(" -–—:|()/")
    return cleaned or value.strip()


def _slug_of(url: str) -> str:
    return unquote((url or "").rstrip("/").split("/")[-1]).lower()


def _portrait_image(soup: PageSoup, page_url: str, absolute: Callable[..., str]) -> Optional[str]:
    first_undated: Optional[str] = None
    for img in soup.find_all("img"):
        src = ""
        for attr in ("data-src", "data-original", "_src", "src"):
            value = str(img.get(attr) or "").strip()
            if value and not value.startswith("data:"):
                src = absolute(value, page_url)
                break
        if not src:
            continue
        m = re.search(r"-(\d{2,4})x(\d{2,4})\.[a-z]+(?:\?|$)", src)
        if m:
            if int(m.group(1) or 0) <= int(m.group(2) or 0):
                return src
        elif first_undated is None:
            first_undated = src
    return first_undated


class NyanovelsCrawler(WpCategoryTemplate):
    base_url = ["https://nyanovels.com/"]
    language = "en"
    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "site-pages",
        "projects",
        "translation-resources",
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._index_post_id: Optional[int] = None
        self._cats_cache: Optional[List[Dict[str, Any]]] = None
        self._aux_cat_ids: Set[Any] = set()
        self._mtl_cat_ids_cache: Optional[Set[Any]] = None
        self._novel_soup: PageSoup = PageSoup()

    # -- catalog -------------------------------------------------------- #

    def _novel_cats(self, cats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        parents_with_children = {c.get("parent") for c in cats if c.get("parent")}
        projects_data = self._api(f"categories?slug={_PROJECTS_SLUG}&_fields=id,slug")
        projects_id = (
            projects_data[0].get("id")
            if isinstance(projects_data, list)
            and projects_data
            and isinstance(projects_data[0], dict)
            else None
        )
        cand = [
            c
            for c in cats
            if c.get("count")
            and str(c.get("slug", "")).lower() not in self.excluded_categories
            and (
                (projects_id is not None and c.get("parent") == projects_id)
                or (not c.get("parent") and c.get("id") not in parents_with_children)
            )
        ]
        best: Dict[str, Dict[str, Any]] = {}
        for c in cand:
            key = _norm_name(str(c.get("name", "")))
            if key not in best or (c.get("count", 0), c.get("id", 0)) > (
                best[key].get("count", 0),
                best[key].get("id", 0),
            ):
                best[key] = c
        return sorted(best.values(), key=lambda c: (-int(c.get("count") or 0), str(c.get("name"))))

    def _all_cats(self) -> List[Dict[str, Any]]:
        if self._cats_cache is None:
            self._cats_cache = self._categories("", 2)
        return self._cats_cache

    def _mtl_cat_ids(self, cats: List[Dict[str, Any]]) -> Set[Any]:
        """Novel categories whose latest posts carry a first-person MT disclosure.

        One small request per novel (latest three posts, content only),
        cached on the instance; used to keep MTL novels out of the catalog.
        novel_category() does not consult it, so they stay readable by URL.
        """
        if self._mtl_cat_ids_cache is not None:
            return self._mtl_cat_ids_cache
        out: Set[Any] = set()
        for cat in cats:
            cid = cat.get("id")
            if cid is None:
                continue
            data = self._api(
                f"posts?categories={cid}&per_page=3"
                "&orderby=date&order=desc&_fields=id,title,slug,content"
            )
            if not isinstance(data, list):
                continue
            for p in data:
                if not isinstance(p, dict):
                    continue
                if str(p.get("slug", "")).lower().startswith("chapter-index"):
                    continue
                html = (p.get("content") or {}).get("rendered", "")
                if html and _MTL_USE_RE.search(self._flat_text(html)):
                    out.add(cid)
                    break
        self._mtl_cat_ids_cache = out
        return out

    def _flat_text(self, html: str) -> str:
        return " ".join(self.scraper.make_soup(html).get_text(" ", strip=True).split())

    def _catalog_cats(self) -> List[Dict[str, Any]]:
        cats = self._novel_cats(self._all_cats())
        mtl_ids = self._mtl_cat_ids(cats)
        return [c for c in cats if c.get("id") not in mtl_ids]

    def search(self, query: str) -> List[SearchResult]:
        terms = _norm_name(query).split()
        if not terms:
            return []
        out: List[SearchResult] = []
        for cat in self._catalog_cats():
            name = _norm_name(str(cat.get("name", "")))
            if all(t in name for t in terms):
                out.append(self._cat_result(cat))
                if len(out) >= 50:
                    break
        return out

    # -- novel ---------------------------------------------------------- #

    def _post_by_url_slug(self, fields: str, novel: Novel) -> List[Dict[str, Any]]:
        # WordPress stores CJK slugs percent-encoded; try the raw URL segment
        # first, then the decoded form.
        raw = (novel.url or "").rstrip("/").split("/")[-1]
        for candidate in dict.fromkeys([raw, _slug_of(novel.url)]):
            if not candidate:
                continue
            data = self._api(f"posts?slug={quote_plus(candidate)}&_fields={fields}")
            if isinstance(data, list) and data:
                return [d for d in data if isinstance(d, dict)]
        return []

    def novel_category(self, novel: Novel) -> Dict[str, Any]:
        slug = _slug_of(novel.url)
        all_cats = self._all_cats()
        novel_cats = self._novel_cats(all_cats)
        novel_ids = {c.get("id") for c in novel_cats}
        for cat in novel_cats:
            if str(cat.get("slug", "")).lower() == slug:
                return cat

        # Index-post URL: resolve through the post's own categories, then
        # take the same-name winner (the index category may hold few posts).
        data = self._post_by_url_slug("categories,title", novel)
        if data and isinstance(data[0], dict):
            by_id = {c.get("id"): c for c in all_cats}
            cand_ids: Set[Any] = set()
            for cid in data[0].get("categories") or []:
                if cid in novel_ids:
                    cand_ids.add(cid)
                src = by_id.get(cid)
                if src is not None:
                    cand_ids |= {
                        n.get("id")
                        for n in novel_cats
                        if _norm_name(str(n.get("name", "")))
                        == _norm_name(str(src.get("name", "")))
                    }
            winners = [n for n in novel_cats if n.get("id") in cand_ids]
            if winners:
                return max(winners, key=lambda c: (c.get("count", 0), c.get("id", 0)))

        for cat in all_cats:
            if str(cat.get("slug", "")).lower() == slug:
                same = [
                    n
                    for n in novel_cats
                    if _norm_name(str(n.get("name", ""))) == _norm_name(str(cat.get("name", "")))
                ]
                if same:
                    return max(same, key=lambda c: (c.get("count", 0), c.get("id", 0)))
                return cat
        raise LNException(f"No category for {novel.url}")

    @staticmethod
    def _chapter_categories(ch: Chapter) -> List[Any]:
        cats = ch.get("categories") or []
        if not cats:
            extra = ch.get("extra")
            if isinstance(extra, dict):
                cats = extra.get("categories") or []
        return cats if isinstance(cats, list) else []

    def _is_aux_post(self, ch: Chapter) -> bool:
        cats = self._chapter_categories(ch)
        return bool(self._aux_cat_ids) and any(cid in self._aux_cat_ids for cid in cats)

    def _aux_bucket_ids(self) -> Set[Any]:
        """Category ids of the Announcements / Translation Resources subtrees.

        Fetched unfiltered: the catalog category list drops the bucket
        roots themselves, which parents that identify the subtree.
        """
        cats: List[Dict[str, Any]] = []
        for page in range(1, 3):
            data = self._api(
                f"categories?per_page=100&page={page}&hide_empty=true"
                "&_fields=id,name,slug,parent,count"
            )
            if not isinstance(data, list) or not data:
                break
            cats += [c for c in data if isinstance(c, dict)]
            if len(data) < 100:
                break
        by_id = {c.get("id"): c for c in cats}

        def is_aux(cat: Dict[str, Any]) -> bool:
            seen: Set[Any] = set()
            cur: Optional[Dict[str, Any]] = cat
            while cur is not None and cur.get("id") not in seen:
                seen.add(cur.get("id"))
                if str(cur.get("slug", "")).lower() in _AUX_ROOT_SLUGS:
                    return True
                cur = by_id.get(cur.get("parent"))
            return False

        return {c["id"] for c in cats if c.get("id") is not None and is_aux(c)}

    def _filter_aux_posts(self, cat: Dict[str, Any], novel: Novel) -> None:
        """Drop aux posts cross-filed in a non-novel bucket from the chapter list.

        Enriches each chapter with its post categories (the template fetch
        does not request them); real chapters carrying only the novel
        category and/or Projects are kept.
        """
        self._aux_cat_ids = self._aux_bucket_ids()
        cat_id = cat.get("id")
        if cat_id is None or not self._aux_cat_ids or not novel.chapters:
            return
        by_post: Dict[Any, Any] = {}
        for page in range(1, _MAX_PAGES + 1):
            data = self._api(
                f"posts?categories={cat_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,categories"
            )
            if not isinstance(data, list) or not data:
                break
            for p in data:
                if isinstance(p, dict):
                    by_post[p.get("id")] = p.get("categories") or []
            if len(data) < 100 or len(by_post) >= cat.get("count", float("inf")):
                break
        if not by_post:
            return
        for ch in novel.chapters:
            pid = self.chapter_post_id(ch)
            if pid in by_post:
                ch["categories"] = by_post[pid]
        novel.chapters = [ch for ch in novel.chapters if not self._is_aux_post(ch)]

    def _is_index_chapter(self, ch: Chapter, novel: Novel) -> bool:
        if self._is_aux_post(ch):
            return True
        slug = _slug_of(ch.url)
        if slug.startswith("chapter-index"):
            return True
        if self.chapter_post_id(ch) == self._index_post_id:
            return True
        title = ch.title or ""
        if _CHAPTER_MARKER_RE.search(title):
            return False
        return _title_core(title) == _title_core(novel.title or "")

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self._novel_soup = soup

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        self.parse_novel_extras(self._category, self._novel_soup, novel)
        kept = [ch for ch in novel.chapters if not self._is_index_chapter(ch, novel)]
        _sort_within_day(kept)
        novel.chapters = kept
        for idx, ch in enumerate(novel.chapters, 1):
            ch.title = _clean_chapter_title(ch.title or "", novel.title or "")
            ch.id = idx
            ch["novel_title"] = novel.title

    def _find_index_post_id(self, cat: Dict[str, Any], novel: Novel) -> Optional[int]:
        novel_core = _title_core(novel.title or "")

        def is_index(title: str, slug: str) -> bool:
            if slug.lower().startswith("chapter-index"):
                return True
            if _CHAPTER_MARKER_RE.search(title or ""):
                return False
            return _title_core(title) == novel_core

        for ch in novel.chapters:
            pid = self.chapter_post_id(ch)
            if pid and is_index(ch.title or "", _slug_of(ch.url)):
                return int(pid) if str(pid).isdigit() else None

        # Index post reached directly by its dated URL.
        data = self._post_by_url_slug("id,title,slug,categories", novel)
        if data and isinstance(data[0], dict):
            p = data[0]
            if is_index(
                unescape((p.get("title") or {}).get("rendered", "")),
                str(p.get("slug", "")),
            ):
                pid = p.get("id")
                return int(pid) if pid is not None else None

        # Same-name sibling category holding the index post.
        for sib in self._all_cats():
            if sib.get("id") == cat.get("id"):
                continue
            if _norm_name(str(sib.get("name", ""))) != _norm_name(str(cat.get("name", ""))):
                continue
            posts = self._api(
                f"posts?categories={sib.get('id')}&per_page=100"
                "&orderby=date&order=asc&_fields=id,title,slug"
            )
            if isinstance(posts, list):
                for p in posts:
                    if isinstance(p, dict) and is_index(
                        unescape((p.get("title") or {}).get("rendered", "")),
                        str(p.get("slug", "")),
                    ):
                        pid = p.get("id")
                        return int(pid) if pid is not None else None
        return None

    def _index_synopsis(self, soup: PageSoup) -> str:
        body = soup.body or soup
        paras: List[str] = []
        started = False
        for el in body.find_all(["p", "li", "h2", "h3"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if el.name in ("h2", "h3"):
                if started and _norm_name(text) in {"chapters", "mini theatre"}:
                    break
                continue
            if not started:
                m = re.match(r"^Description\b[^:]*:\s*(.*)$", text, re.IGNORECASE)
                if m:
                    started = True
                    if (m.group(1) or "").strip():
                        paras.append((m.group(1) or "").strip())
                continue
            if re.match(r"^(?:Mini Theatre|Chapters)\s*:?\s*$", text, re.IGNORECASE):
                break
            paras.append(text)
        return "\n".join(paras)

    def _sampled_credits(self, novel: Novel) -> Tuple[List[str], List[str]]:
        translators: List[str] = []
        editors: List[str] = []
        pool = [
            ch
            for ch in novel.chapters
            if not _slug_of(ch.url).startswith("chapter-index")
            and self.chapter_post_id(ch) != self._index_post_id
        ]
        if not pool:
            pool = list(novel.chapters)
        if not pool:
            return translators, editors
        picks = sorted({0, len(pool) // 2, len(pool) - 1})
        for i in picks:
            pid = self.chapter_post_id(pool[i])
            if not pid:
                continue
            data = self._api(f"posts/{pid}?_fields=content")
            if not isinstance(data, dict):
                continue
            html = (data.get("content") or {}).get("rendered", "")
            page = self.scraper.make_soup(html)
            if _MTL_USE_RE.search(" ".join(page.get_text(" ", strip=True).split())):
                novel.is_mtl = True
                self.has_mtl = True
            for p in page.find_all("p"):
                text = " ".join(p.get_text(" ", strip=True).split())
                for m in _TRANSLATOR_RE.finditer(text):
                    for name in _split_names(m.group(1) or ""):
                        if name not in translators:
                            translators.append(name)
                for m in _EDITOR_RE.finditer(text):
                    for name in _split_names(m.group(1) or ""):
                        if name not in editors:
                            editors.append(name)
        return translators, editors

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        self._filter_aux_posts(cat, novel)
        self._index_post_id = self._find_index_post_id(cat, novel)
        if self._index_post_id is None:
            logger.info("No index post for %s", cat.get("slug"))
            return
        data = self._api(f"posts/{self._index_post_id}?_fields=content,featured_media")
        if not isinstance(data, dict):
            return
        html = (data.get("content") or {}).get("rendered", "")
        page = self.scraper.make_soup(html)
        body = page.body or page
        paras = [" ".join(p.get_text(" ", strip=True).split()) for p in body.find_all("p")]

        def field(label: str) -> str:
            for text in paras:
                m = re.match(rf"^{label}\s*:\s*(.+)$", text, re.IGNORECASE)
                if m:
                    return (m.group(1) or "").strip()
            return ""

        title_field = field("Title")
        if title_field:
            alts = []
            for part in title_field.split(","):
                part = part.strip()
                if part and _norm_name(part) != _norm_name(novel.title or "") and part not in alts:
                    alts.append(part)
            if alts:
                novel.alternative_titles = alts

        author = field("Author")
        if author:
            novel.author = _clean_author(author)

        genres_field = field(r"Genres?")
        if genres_field:
            genres = [g.strip(" []") for g in re.findall(r"\[([^\]]+)\]", genres_field)] or [
                g.strip(" []") for g in re.split(r"[,;]", genres_field) if g.strip()
            ]
            novel.genres = [g for g in genres if g and len(g) <= 40]

        synopsis = self._index_synopsis(page)
        if synopsis:
            novel.synopsis = synopsis

        cover = _portrait_image(body, novel.url, self.absolute_url)
        if cover:
            novel.cover_url = cover

        translators, editors = self._sampled_credits(novel)
        novel.translators = translators
        novel.editors = editors

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        novel_title = str(chapter.get("novel_title") or "")
        for p in list(soup.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if not text:
                continue
            if _CREDIT_PARA_RE.match(text):
                p.decompose()
                continue
            if _NAV_RE.match(text) and re.search(
                r"previous chapter|next chapter|\bindex\b", text, re.IGNORECASE
            ):
                p.decompose()
                continue
            if (
                novel_title
                and _norm_name(text).startswith(_norm_name(novel_title))
                and ", by " in text
                and len(text) <= 120
            ):
                p.decompose()
        super().parse_chapter_body(soup, chapter)
