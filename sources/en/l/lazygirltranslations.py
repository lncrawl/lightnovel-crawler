from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from bs4 import Comment

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.core.models import parse_status
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_LETTERS = ["0-9"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]
_MAX_LETTER_PAGES = 20
# The index held 122 novels when written; far fewer means it did not load fully.
_MIN_NOVELS = 60
_MAX_RESULTS = 50

_SERIES_RE = re.compile(r"/series/([^/?#]+)/?")
_CH_COUNT_RE = re.compile(r"\bCh\.\s*(\d+)\b")
_VOL_RE = re.compile(r"\bVol\.?\s*(\d+)\b", re.IGNORECASE)
# Site-wide support blocks added to chapter ends (Patreon / Ko-fi / PayPal calls to action).
_PROMO_RE = re.compile(
    r"patreon|ko-?fi|paypal|early access|support the translator|donat|"
    r"unlocks? up to \d+ chapters|show (?:your )?(?:support|appreciation)|"
    r"if you (?:enjoy|like) this (?:novel|story)",
    re.IGNORECASE,
)
# "< Previous Chapter < Table of Contents > Next Chapter >" lines.
_NAV_RE = re.compile(r"previous chapter|next chapter|table of contents", re.IGNORECASE)
_LOCK_SELECTOR = "[class*=lock], [class*=vip], [class*=premium]"
_REMOVE_CSS = (
    "script, style, iframe, form, ins, .sharedaddy, .sd-sharing, "
    "#jp-post-flair, .post-navigation, .wp-block-post-navigation, "
    ".comments-area, [id^=ezoic], [data-placement-location]"
)
_CATALOG_CACHE: Optional[List[Dict[str, Any]]] = None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(text or "").replace("\xa0", " ")).strip()


def _trim_edges(body: PageSoup) -> None:
    """Drop empty paragraphs and rules left at the start or end of a body."""

    def empty(el: PageSoup) -> bool:
        return el.name == "hr" or (
            el.name == "p" and not el.get_text(strip=True) and el.find("img") is None
        )

    while True:
        kids = body.find_all(recursive=False)
        if not kids or not empty(kids[-1]):
            break
        kids[-1].decompose()
    while True:
        kids = body.find_all(recursive=False)
        if not kids or not empty(kids[0]):
            break
        kids[0].decompose()


class LazyGirlTranslationsCrawler(Crawler):
    base_url = "https://lazygirltranslations.com/"
    language = "en"
    request_rate_limit = 1
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_url(self, slug: str) -> str:
        return f"{self._home()}series/{slug}/"

    def _result(self, rec: Dict[str, Any]) -> SearchResult:
        latest = rec.get("latest") or 0
        return SearchResult(
            title=rec["title"],
            url=self._novel_url(rec["slug"]),
            info=f"Latest: Ch. {latest}" if latest else "",
            cover=rec.get("cover") or "",
        )

    def _catalog_record(self, art: PageSoup) -> Optional[Dict[str, Any]]:
        link = art.select_one("a[href*='/series/']")
        if not link:
            return None
        m = _SERIES_RE.search(str(link.get("href") or ""))
        heading = art.select_one("h2")
        title = _clean(str(heading.get_text(" ") if heading else link.get("title") or ""))
        if m is None or not title:
            return None
        counts = _CH_COUNT_RE.findall(art.get_text(" ", strip=True))
        img = art.select_one("img")
        return {
            "slug": m.group(1),
            "title": title,
            "cover": image_url(self, img) if img else None,
            "latest": int(counts[-1]) if counts else 0,
        }

    def _download_catalog(self) -> List[Dict[str, Any]]:
        novels: Dict[str, Dict[str, Any]] = {}
        home = self._home()
        for letter in _LETTERS:
            for page in range(1, _MAX_LETTER_PAGES + 1):
                path = "" if page == 1 else f"page/{page}/"
                soup = self.scraper.get_soup(f"{home}az-lists/{path}?show={letter}")
                title_tag = soup.select_one("title")
                if title_tag and "Just a moment" in title_tag.get_text():
                    raise LNException(f"A–Z index page {letter}/{page} is a challenge page")
                arts = soup.select("article.maindet")
                new = 0
                for art in arts:
                    rec = self._catalog_record(art)
                    if rec and rec["slug"] not in novels:
                        novels[rec["slug"]] = rec
                        new += 1
                if not arts or new == 0:
                    break
        if len(novels) < _MIN_NOVELS:
            raise LNException(
                f"A–Z index is incomplete: {len(novels)} novels found, expected at least {_MIN_NOVELS}"
            )
        return list(novels.values())

    def _fetch_catalog(self) -> List[Dict[str, Any]]:
        global _CATALOG_CACHE
        if _CATALOG_CACHE is None:
            _CATALOG_CACHE = self._download_catalog()
        return _CATALOG_CACHE

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._fetch_catalog():
            if all(t in rec["title"].lower() for t in terms):
                results.append(self._result(rec))
            if len(results) >= _MAX_RESULTS:
                break
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one("h1.entry-title") or soup.select_one("h1")
        novel.title = _clean(title.get_text(" ")) if title else ""
        if not novel.title:
            raise LNException(f"No novel title on {novel.url}")

        cover = soup.select_one(".sertothumb img")
        if cover:
            novel.cover_url = image_url(self, cover)

        authors: List[str] = []
        for row in soup.select(".sertoauth .serl"):
            label = row.select_one(".sername")
            value = row.select_one(".serval")
            if not label or not value:
                continue
            name = _clean(label.get_text(" "))
            if name == "Author":
                names = [_clean(a.get_text(" ")) for a in value.select("a")]
                if not names:
                    names = [_clean(value.get_text(" "))]
                authors.extend(n for n in names if n)
            elif name == "Type":
                novel.edition = re.sub(r"\s+,", ",", _clean(value.get_text(" ")))
        novel.author = ", ".join(dict.fromkeys(authors))

        status = soup.select_one(".sertostat")
        if status:
            novel.status = (
                parse_status(_clean(status.get_text(" ")).lower()) or NovelStatus.unknown.value
            )

        synopsis = soup.select_one(".sersys")
        if synopsis:
            paragraphs = [_clean(p.get_text(" ")) for p in synopsis.find_all("p")]
            if not any(paragraphs):
                paragraphs = [_clean(synopsis.get_text(" "))]
            novel.synopsis = "\n".join(p for p in paragraphs if p)

        tags = [_clean(a.get_text(" ")) for a in soup.select(".sertogenre a")]
        novel.tags = list(dict.fromkeys(t for t in tags if t))

        self._read_chapters(soup, novel)

    def _read_chapters(self, soup: PageSoup, novel: Novel) -> None:
        seen = set()
        locked = 0
        current_volume: Optional[int] = None
        for item in soup.select(".eplister li"):
            link = item.select_one("a[href]")
            if not link:
                continue
            url = _clean(str(link.get("href") or ""))
            if url in seen:
                continue
            seen.add(url)
            if item.select_one(_LOCK_SELECTOR) is not None:
                locked += 1
                continue

            num = item.select_one(".epl-num")
            num_text = _clean(num.get_text(" ")) if num else ""
            vol_match = _VOL_RE.search(num_text)
            if vol_match:
                current_volume = int(vol_match.group(1))
            title_tag = item.select_one(".epl-title")
            chapter_title = _clean(title_tag.get_text(" ")) if title_tag else ""
            if chapter_title.lower().startswith(novel.title.lower()):
                chapter_title = chapter_title[len(novel.title) :].strip()

            novel.add_chapter(
                url=url,
                title=chapter_title,
                volume=current_volume or 1,
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.title)
        volume_ids = sorted({c.volume for c in novel.chapters if c.volume is not None})
        for v in volume_ids:
            novel.add_volume(id=v, title=f"Volume {v}")
        if not novel.chapters:
            logger.warning("No chapters found for %s", novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"No chapter body on {chapter.url}")

        for bad in body.select(_REMOVE_CSS):
            bad.extract()
        # Empty ad placeholders left by the theme.
        for div in body.find_all("div"):
            if not div.get_text(strip=True) and div.find("img") is None:
                div.extract()
        if body.tag is not None:
            for comment in body.tag.find_all(string=lambda t: isinstance(t, Comment)):
                comment.extract()

        # Site-wide promo and navigation paragraphs. Long paragraphs are translator notes
        # and stay even when they mention Patreon or Ko-fi.
        for p in body.find_all("p"):
            text = _clean(p.get_text(" "))
            if (
                (not text and p.find("img") is None)
                or (len(text) <= 500 and _PROMO_RE.search(text))
                or (len(text) <= 200 and _NAV_RE.search(text))
            ):
                p.decompose()
        _trim_edges(body)

        chapter.body = self.cleaner.extract_contents(body)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
