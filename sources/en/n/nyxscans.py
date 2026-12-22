"""nyxscans.com (Nyx Scans) — novels among comics/manga on a TanStack SPA.

The front end is server-rendered: the novel page embeds its post object in
the ``$_TSR`` stream (post id, title, cover, status, author, genres,
translator intro), and the synopsis/status/cover are also in the visible
DOM. The full chapter list comes from the public JSON API
(``api.nyxscans.com/api/chapters?postId=<id>&skip=0&take=all&order=asc``);
search uses ``api.nyxscans.com/api/query`` with ``seriesType=NOVEL``.
Chapter bodies are the ``.novel-reader-content`` prose of the SSR chapter
page; the leading ``Translator:`` line and the ``<h1>`` are dropped.

Locked rows are skipped and counted, and a chapter page without the
reader-content prose — or whose SSR hydration marks the chapter locked —
raises ``LNException``.
"""

from datetime import datetime, timezone
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlencode

from bs4.element import NavigableString
from scraper import PageSoup

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_API = "https://api.nyxscans.com"
_PAGE_SIZE = 50
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
    "dropped": "Cancelled",
}
_ADULT = {"adult", "mature", "smut", "erotica", "hentai", "r18", "r-18", "18+"}
_TITLE_SUFFIX_RE = re.compile(r"\s*\[novel\]\s*$", re.IGNORECASE)
_JS_ESCAPE_RE = re.compile(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)", re.DOTALL)


def _js_unescape(text: str) -> str:
    def repl(match: "re.Match[str]") -> str:
        esc = match.group(1)
        if esc.startswith(("x", "u")):
            try:
                return chr(int(esc[1:], 16))
            except ValueError:
                return match.group(0)
        return {"n": "\n", "t": "\t", "r": "\r"}.get(esc, esc)

    return _JS_ESCAPE_RE.sub(repl, text)


def _clean_title(title: str) -> str:
    return _TITLE_SUFFIX_RE.sub("", title).strip()


def _field(segment: str, name: str) -> str:
    match = re.search(name + r':"((?:[^"\\]|\\.)*)"', segment)
    return _js_unescape(match.group(1)).strip() if match else ""


def _clean_cover(url: Optional[str]) -> Optional[str]:
    if not url or "nocover" in url.casefold():
        return None
    return url


def _unlock_in_future(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        unlock = datetime.fromisoformat(value)
    except ValueError:
        return False
    if unlock.tzinfo is None:
        unlock = unlock.replace(tzinfo=timezone.utc)
    return unlock > datetime.now(timezone.utc)


def _chapter_is_locked(chapter: Dict[str, Any]) -> bool:
    # Frontend ``zr()`` (chunk-DROkvHkM.js): accessible/purchased is free
    # first. ShortLink alone stays fail-closed: the chapter-item lock
    # display in the same chunk locks on it, where ``zr()`` only counts it
    # together with a future ``unlockAt``.
    if chapter.get("isAccessible") or chapter.get("chapterPurchased") or chapter.get("isPurchased"):
        return False
    return bool(
        chapter.get("isLocked")
        or chapter.get("isPermanentlyLocked")
        or chapter.get("isLockedByCoins")
        or chapter.get("isShortLinkLocked")
        or chapter.get("isAccessible") is False
        or _unlock_in_future(chapter.get("unlockAt"))
    )


def _hydration_chapter_locked(soup: PageSoup, chapter_url: str) -> bool:
    """Lock flags of the chapter object embedded in the SSR ``$_TSR`` page."""
    slug = unquote(chapter_url.rstrip("/").rsplit("/", 1)[-1])
    script_text = "\n".join(script.get_text() for script in soup.select("script"))
    match = re.search(
        r'chapter:\$R\[\d+\]=\{id:\d+,slug:"' + re.escape(slug) + r'",',
        script_text,
    )
    if not match:
        return False
    segment = script_text[match.start() :].split("publicContentHtml:", 1)[0]

    def flag(name: str) -> Optional[bool]:
        found = re.search(name + r":(!0|!1|true|false)", segment)
        return (found.group(1) in ("!0", "true")) if found else None

    unlock = re.search(r'unlockAt:(?:"([^"]*)"|null)', segment)
    return _chapter_is_locked(
        {
            "isLocked": flag("isLocked"),
            "isAccessible": flag("isAccessible"),
            "isPurchased": flag("isPurchased"),
            "chapterPurchased": flag("chapterPurchased"),
            "isPermanentlyLocked": flag("isPermanentlyLocked"),
            "isLockedByCoins": flag("isLockedByCoins"),
            "isShortLinkLocked": flag("isShortLinkLocked"),
            "unlockAt": unlock.group(1) if unlock else None,
        }
    )


class NyxScansCrawler(CrawlerTemplate):
    base_url = ["https://nyxscans.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- helpers -------------------------------------------------------- #

    def _novel_slug(self, url: str) -> str:
        parts = [unquote(p) for p in url.split("/") if p]
        if "series" in parts and parts.index("series") + 1 < len(parts):
            return parts[parts.index("series") + 1]
        raise LNException(f"No novel slug in {url}")

    def _novel_url(self, slug: str) -> str:
        return f"{self.scraper.origin}series/{slug}"

    def _query_posts(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        base: Dict[str, Any] = {
            "seriesType": "NOVEL",
            "orderBy": "totalViews",
            "orderDirection": "desc",
        }
        base.update(params)
        data = self.scraper.get_json(f"{_API}/api/query?{urlencode(base)}")
        if not isinstance(data, dict):
            return []
        posts = data.get("posts")
        if not isinstance(posts, list):
            return []
        return [p for p in posts if isinstance(p, dict)]

    def _result(self, post: Dict[str, Any]) -> SearchResult:
        slug = str(post.get("slug") or "")
        status = str(post.get("seriesStatus") or "").strip()
        info = status.title() if status else ""
        chapters = post.get("chapters")
        if isinstance(chapters, list) and chapters:
            latest = chapters[0]
            if isinstance(latest, dict) and latest.get("number") is not None:
                info = f"{info} · Chapter {latest['number']}".strip(" ·")
        cover = _clean_cover(str(post.get("featuredImage") or ""))
        return SearchResult(
            title=_clean_title(str(post.get("postTitle") or "")),
            url=self._novel_url(slug),
            info=info,
            cover=cover,
        )

    # -- search --------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        posts = self._query_posts({"page": 1, "perPage": _PAGE_SIZE, "searchTerm": query.strip()})
        return [self._result(p) for p in posts]

    # -- novel ---------------------------------------------------------- #

    @staticmethod
    def _post_segment(soup: PageSoup, slug: str) -> "tuple[str, str]":
        """(post id, embedded post fields) from the ``$_TSR`` stream."""
        script_text = "\n".join(script.get_text() for script in soup.select("script"))
        match = re.search(r'\{id:(\d+),slug:"' + re.escape(slug) + r'",postTitle:', script_text)
        if not match:
            return "", ""
        segment = script_text[match.start() :]
        segment = segment.split("initialChapters", 1)[0]
        return match.group(1), segment

    def _parse_status(self, soup: PageSoup, segment: str) -> str:
        raw = _field(segment, "seriesStatus")
        if not raw:
            for dt in soup.select("dt"):
                if dt.get_text(strip=True).lower() == "status":
                    dd = dt.tag.find_next_sibling("dd") if dt.tag else None
                    raw = dd.get_text(strip=True) if dd else ""
                    break
        return _STATUS.get(raw.strip().lower(), "Unknown")

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        post_id, segment = self._post_segment(soup, slug)
        series_type = _field(segment, "seriesType")
        if series_type.upper() not in ("", "NOVEL"):
            raise LNException(f"Not a novel series ({series_type}): {novel.url}")

        h1 = soup.select_one("h1")
        novel.title = _clean_title(
            _field(segment, "novelTitle") or (h1.get_text(" ", strip=True) if h1 else "")
        )
        cover = _field(segment, "featuredImage")
        if not cover:
            img = soup.select_one('img[alt^="Cover of"]')
            cover = image_url(self, img) if img else ""
        novel.cover_url = _clean_cover(cover) or ""

        synopsis = soup.select_one('[itemprop="description"]')
        novel.synopsis = self.cleaner.extract_contents(synopsis) if synopsis else ""

        author = _field(segment, "author")
        if author:
            novel.author = author
        artist = _field(segment, "artist")
        if artist and artist != author:
            novel.author = ", ".join(part for part in (novel.author, artist) if part)
        alternatives = _field(segment, "alternativeTitles")
        if alternatives:
            novel.alternative_titles = [
                part.strip() for part in re.split(r"\s*[,;]\s*", alternatives) if part.strip()
            ]
        intro = _field(segment, "novelIntroText")
        translator = re.sub(r"^translator:\s*", "", intro, flags=re.IGNORECASE)
        if translator and translator != intro:
            novel.translators = [translator]

        genres_match = re.search(r"genres:(.*?)(?:,team:|,ratings:)", segment, re.DOTALL)
        if genres_match:
            names = re.findall(r'\{id:\d+,name:"([^"]*)"', genres_match.group(1))
            novel.genres = [
                name.strip()
                for name in (_js_unescape(n) for n in names)
                if name.strip() and name.strip().casefold() != "novel"
            ]
            novel.is_adult = any(g.casefold() in _ADULT for g in novel.genres)

        novel.status = self._parse_status(soup, segment)
        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1)
        self._parse_chapters(novel, slug, post_id)

    def _parse_chapters(self, novel: Novel, slug: str, post_id: str) -> None:
        if not post_id:
            raise LNException(f"No post id found for {novel.url}")
        params = urlencode({"postId": post_id, "skip": 0, "take": "all", "order": "asc"})
        data = self.scraper.get_json(f"{_API}/api/chapters?{params}")
        chapters: List[Dict[str, Any]] = []
        if isinstance(data, dict):
            post = data.get("post")
            if isinstance(post, dict) and isinstance(post.get("chapters"), list):
                chapters = [c for c in post["chapters"] if isinstance(c, dict)]

        locked = 0
        seen = set()
        for chapter in chapters:
            if _chapter_is_locked(chapter):
                locked += 1
                continue
            chapter_slug = str(chapter.get("slug") or "").strip()
            if not chapter_slug:
                continue
            url = f"{self._novel_url(slug)}/{chapter_slug}"
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(
                title=str(chapter.get("title") or "").strip(),
                url=url,
                volume=1,
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        if not novel.chapters:
            raise LNException("No free chapters are available for this novel")

    # -- chapters ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.absolute_url(chapter.url)
        soup = self.scraper.get_soup(url)
        if _hydration_chapter_locked(soup, url):
            raise LNException(f"Locked chapter: {chapter.url}")
        body = soup.select_one(".novel-reader-content")
        if not body or not body.select("p"):
            raise LNException(f"Locked chapter: {chapter.url}")
        if body.tag is not None:
            for child in list(body.tag.contents):
                if isinstance(child, NavigableString) and str(child).strip().lower().startswith(
                    "translator:"
                ):
                    child.extract()
                    break
        for h1 in body.select("h1"):
            h1.decompose()
        for h4 in body.select("h4"):
            if h4.tag is not None:
                h4.tag.name = "p"
        chapter.body = self.cleaner.extract_contents(body)
