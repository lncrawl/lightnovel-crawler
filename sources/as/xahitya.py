"""Xahitya.org (Assamese) — serialised novels, memoirs and columns."""

import html
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API = "https://xahitya.org/wp-json/wp/v2"
SERIAL_CATEGORY = 57
_GENERIC_CATEGORIES = {"serial", "uncategorized"}
_POST_FIELDS = "id,slug,link,title,date,categories,tags,featured_media"
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\ufeff]")
_SPACES = re.compile(r"\s+")
_TRAILING_NUMBER = re.compile(r"[\s\-,।–—]*[0-9০-৯]+\S*$")
_PART_LABEL = re.compile(r"খণ্ড|ভাগ|অধ্যায়|পৰ্ব")
_GENRE_LABELS = {"উপন্যাস", "গল্প", "কবিতা", "প্ৰবন্ধ", "ধাৰাবাহিক"}

_ORDINAL_STEMS = (
    "প্ৰথম",
    "দ্বিতীয়",
    "তৃতীয়",
    "চতুৰ্থ",
    "পঞ্চম",
    "ষষ্ঠ",
    "সপ্তম",
    "অষ্টম",
    "নৱম",
    "দশম",
    "একাদশ",
    "দ্বাদশ",
    "ত্ৰয়োদশ",
    "চতুৰ্দশ",
    "পঞ্চদশ",
    "ষোড়শ",
    "সপ্তদশ",
    "অষ্টাদশ",
    "ঊনবিংশ",
    "বিংশ",
    "একবিংশ",
    "দ্বাবিংশ",
    "ত্ৰয়োবিংশ",
    "চতুৰ্বিংশ",
    "পঞ্চবিংশ",
    "ষড়বিংশ",
    "সপ্তবিংশ",
    "অষ্টাবিংশ",
    "ঊনত্ৰিংশ",
    "ত্ৰিংশ",
)
_LABELS = {"অধ্যায়", "খণ্ড", "ভাগ", "পৰ্ব"}


def _clean(text: str) -> str:
    text = _ZERO_WIDTH.sub("", html.unescape(text or ""))
    return _SPACES.sub(" ", text).strip()


def _series_key(title: str) -> str:
    text = _clean(title)
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.split(r"\s*[:|–—]\s*|\s*-\s+", _clean(text))[0]
    previous = None
    while previous != text:
        previous = text
        text = _TRAILING_NUMBER.sub("", text)
    text = _clean(text).strip(" -–—,।")
    return text or _clean(title)


def _is_unnamed(key: str) -> bool:
    words = [w for w in key.split() if w not in _LABELS]
    return not words or all(w.startswith(_ORDINAL_STEMS) for w in words)


def _group(posts: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for post in posts:
        groups.setdefault(_series_key(post["title"]["rendered"]), []).append(post)
    return groups


def _author_from_title(title: str) -> Optional[str]:
    for note in re.findall(r"\(([^()]*)\)", _clean(title)):
        name = note.strip(" -–—")
        if not name or _PART_LABEL.search(name) or name in _GENRE_LABELS:
            continue
        if not re.search(r"[^\W\d_]", name):
            continue
        return name
    return None


def _same_slug(a: str, b: str) -> bool:
    return unquote(a or "").strip("/") == unquote(b or "").strip("/")


class XahityaCrawler(CrawlerTemplate):
    base_url = [
        "https://www.xahitya.org/",
        "https://xahitya.org/",
    ]
    language = "as"
    has_manga = False
    has_mtl = False
    can_search = True

    def initialize(self) -> None:
        self._serial_cache: Optional[List[Dict[str, Any]]] = None

    def _api(self, path: str, **params: Any) -> Any:
        return self.scraper.get_json(f"{API}{path}", params=params)

    @staticmethod
    def _slug_from_url(url: str) -> str:
        return unquote(urlparse(url or "").path.strip("/").rsplit("/", 1)[-1])

    def _serial_posts(self) -> List[Dict[str, Any]]:
        if self._serial_cache is None:
            posts: List[Dict[str, Any]] = []
            for page in range(1, 21):
                try:
                    batch = self._api(
                        "/posts",
                        categories=SERIAL_CATEGORY,
                        per_page=100,
                        page=page,
                        orderby="date",
                        order="asc",
                        _fields=_POST_FIELDS,
                    )
                except Exception:
                    break
                if not batch:
                    break
                posts.extend(batch)
                if len(batch) < 100:
                    break
            self._serial_cache = posts
        return self._serial_cache

    def _terms(self, ids: List[int]) -> List[str]:
        if not ids:
            return []
        try:
            terms = self._api(
                "/categories",
                include=",".join(str(i) for i in ids),
                per_page=100,
                _fields="name,slug",
            )
        except Exception:
            return []
        names: List[str] = []
        for term in terms:
            name = _clean(term.get("name", ""))
            if name and term.get("slug") not in _GENERIC_CATEGORIES and name not in names:
                names.append(name)
        return names

    @staticmethod
    def _page_description(soup: Any) -> str:
        for selector in ('meta[property="og:description"]', 'meta[name="description"]'):
            tag = soup.select_one(selector)
            if tag and tag.get("content"):
                return _clean(str(tag["content"]))
        return ""

    def _novels(self) -> List[Dict[str, Any]]:
        groups = _group(self._serial_posts())
        return [
            {"title": key, "posts": posts}
            for key, posts in groups.items()
            if len(posts) >= 2 and not _is_unnamed(key)
        ]

    def search(self, query: str) -> Iterable[SearchResult]:
        needle = _clean(query).lower()
        if not needle:
            return []
        results: List[SearchResult] = []
        for novel in self._novels():
            if needle not in novel["title"].lower():
                continue
            results.append(
                SearchResult(
                    title=novel["title"],
                    url=novel["posts"][0]["link"],
                    info=_author_from_title(novel["posts"][0]["title"]["rendered"]) or "",
                )
            )
            if len(results) >= 10:
                break
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = self._slug_from_url(self.absolute_url(novel.url))
        posts = self._serial_posts()
        post = next((p for p in posts if _same_slug(p["slug"], slug)), None)
        if post is None:
            found = self._api("/posts", slug=slug, per_page=1, _fields=_POST_FIELDS)
            if not found:
                raise LNException(f"No post found for slug: {slug}")
            post = found[0]
            series = [post]
        elif _is_unnamed(_series_key(post["title"]["rendered"])):
            series = [post]
        else:
            series = _group(posts)[_series_key(post["title"]["rendered"])]

        novel.title = _series_key(post["title"]["rendered"])
        novel.author = (
            next(
                (
                    name
                    for name in (_author_from_title(p["title"]["rendered"]) for p in series)
                    if name
                ),
                "",
            )
            or ""
        )
        novel.genres = self._terms(post.get("categories") or [])
        novel.tags = list(novel.genres)
        novel.status = "Unknown"

        first_page = self.scraper.get_soup(post["link"])
        novel.synopsis = self._page_description(first_page)
        novel.cover_url = self._cover(post) or ""

        volume = novel.add_volume(title="Volume 1")
        for index, item in enumerate(series, start=1):
            novel.add_chapter(
                id=index,
                title=_clean(item["title"]["rendered"]) or f"Chapter {index}",
                url=self.absolute_url(item["link"]),
                volume=volume.id,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def _cover(self, post: Dict[str, Any]) -> Optional[str]:
        media_id = post.get("featured_media")
        if not media_id:
            return None
        try:
            media = self.scraper.get_json(
                f"{API}/media/{media_id}", params={"_fields": "source_url"}
            )
        except Exception:
            return None
        return media.get("source_url") or None

    def download_chapter(self, chapter: Chapter) -> None:
        slug = self._slug_from_url(self.absolute_url(chapter.url))
        posts = self._api("/posts", slug=slug, per_page=1, _fields="content")
        if not posts:
            chapter.body = ""
            return
        raw = (posts[0].get("content") or {}).get("rendered") or ""
        chapter.body = self.cleaner.extract_contents(self.scraper.make_soup(raw)) if raw else ""
