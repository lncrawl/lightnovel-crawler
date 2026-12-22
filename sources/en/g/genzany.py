"""genzany.com - fan translations, WordPress REST API.

One WordPress category = one novel, posts = chapters (WpCategoryTemplate).

Quirks handled here:
- A novel's first post ("<Title> - Summary and Chapters") carries "Title:",
  "Author:", "Blurb:" / "Summary:" and the cover (featured image). It is parsed
  for metadata and is never a chapter; the same goes for index-like posts.
- Announcement categories (by description) and categories without story text
  are left out of the catalog. A single-story novel is one post: that post is
  its chapter.
- Post titles give the novel name ("<Title> - Chapter N"), so the catalog title
  comes from them.
- The catalog is cached per process for a week.
"""

from collections import Counter
from html import unescape
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_CATALOG_KEY = "genzany_novels"
_CATALOG_TTL = 7 * 24 * 3600
_CATALOG_CACHE: Optional[Tuple[float, List[Dict[str, Any]]]] = None
_MAX_POST_PAGES = 10
_NON_NOVEL = re.compile(r"\bannouncements?\b", re.IGNORECASE)
_STORY = re.compile(r"\bAuthor\s*[:：]|\bSummary\s*[:：]", re.IGNORECASE)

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


class GenzanyCrawler(WpCategoryTemplate):
    base_url = ["https://genzany.com/"]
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
        found: Dict[str, Any] = {}
        for cat in self._categories("", 5):
            if _NON_NOVEL.search(f"{cat.get('name') or ''} {cat.get('description') or ''}"):
                logger.info("Category %s is an announcement page: not a novel", cat.get("slug"))
                continue
            posts = self._titled_posts(cat["id"])
            chapters = [t for _, t in posts if _is_chapter(t)]
            if not chapters and not self._is_story(posts):
                logger.info("Category %s has no story text: not a novel", cat.get("slug"))
                continue
            name = self._title_for(cat, posts, chapters)
            key = re.sub(r"\W+", "", name.lower())
            if not key:
                continue
            rec = {
                "name": name,
                "url": cat.get("link") or f"{self.home_url}category/{cat['slug']}/",
                "chapters": len(chapters) or len(posts),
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
        # Opaque code (or no Latin name): read the English name from an index post.
        for pid, title in posts[:3]:
            if _is_chapter(title):
                continue
            _, text = self._post_text(pid)
            m = _HEAD.match(text)
            head = _strip_cjk(m.group(1) if m else text[:200])
            head = re.sub(r"^Title\s*[:：]\s*", "", head)
            if _has_latin(head):
                return head[:120]
        if mode:
            return mode
        return unescape(cat.get("name") or "").strip() or cat.get("slug", "")

    def _is_story(self, posts: List[Tuple[int, str]]) -> bool:
        """A single-story novel: its only post is the story, with Author:/Summary: text."""
        if not posts:
            return False
        _, body = self._post_text(posts[0][0])
        return bool(_STORY.search(body))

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
            novel.author = re.sub(r"\s+Author$", "", _strip_cjk(m.group(1)))
        m = _SYNOPSIS.search(text)
        if m:
            novel.synopsis = m.group(1).strip()
        m = _STATUS.search(text)
        if m:
            novel.status = _status(m.group(1)).value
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
        kept = [c for c in novel.chapters if _is_chapter(c.title or "")]
        if not kept and len(novel.chapters) == 1:  # single-story novel: its one post is the story
            kept = novel.chapters
            kept[0].title = novel.title
        if not kept:
            raise LNException("No chapter posts (only index or meta posts)")
        for idx, ch in enumerate(kept, 1):
            ch.id = idx
        novel.chapters = kept
