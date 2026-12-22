"""DragonTL (dragontl.net) — English translations of Chinese web novels.

Custom WordPress theme. Story pages at ``/story/<slug>/`` are the novels;
each carries a ``.mbs_story_summary`` block with Chinese title, genre, author,
raw-novel link and the synopsis under a "Synopsis:" label, a cover image, and
a ``.mbs_toc`` table of contents grouped under volume headings. Chapters are
dated posts under ``/<novel-slug>/…``; their text is ``.mbs_posts_text`` only.
"""

import logging
import re
from typing import Iterable, List, Optional
from urllib.parse import quote_plus, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_FIELD_RE = re.compile(
    r"^(Chinese Title|Original Title|Also known as|Genre|Genres|Author|Authors|"
    r"Status|Translation Status|Raw Novel Link|Novel Link|Source)\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)
_SYNOPSIS_RE = re.compile(r"^(Synopsis|Description)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
    "on hiatus": "Hiatus",
}
_ADULT_GENRES = {"smut", "adult", "erotica", "18+"}
_STORY_PATH_RE = re.compile(r"^/story/[^/]+/?$")


def _clean(text: str) -> str:
    return " ".join(str(text).split())


class DragonTLCrawler(SoupTemplate):
    base_url = ["https://dragontl.net/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {
                ".dtl-breadcrumbs",
                ".rank-math-breadcrumb",
                ".scriptlesssocialsharing",
                ".mbs_next",
                ".mbs_prev",
                ".mbs_toc_link",
            }
        )

    def _parse_cards(self, soup: PageSoup) -> List[SearchResult]:
        scopes: List[PageSoup] = list(soup.select("article")) or [soup]
        home_host = urlparse(self.scraper.origin).netloc
        results: List[SearchResult] = []
        seen = set()
        for scope in scopes:
            for card in scope.select(".novel-info"):
                title_el = card.select_one(".novel-title, h2, h3")
                link = card.select_one("a.read-button[href], a[href*='/story/']")
                if not title_el or not link:
                    continue
                url = self.absolute_url(link.get("href"))
                if url in seen:
                    continue
                seen.add(url)
                meta = card.select_one(".novel-meta")
                results.append(
                    SearchResult(
                        title=_clean(title_el.get_text(separator=" ", strip=True)),
                        url=url,
                        info=_clean(meta.get_text(separator=" ", strip=True)) if meta else "",
                    )
                )
            if results:
                continue
            for a in scope.select("a[href]"):
                href = str(a.get("href") or "")
                parsed = urlparse(href)
                if parsed.netloc and parsed.netloc != home_host:
                    continue
                if not _STORY_PATH_RE.match(parsed.path):
                    continue
                url = self.absolute_url(href)
                if url in seen:
                    continue
                title = _clean(a.get_text(separator=" ", strip=True))
                if title.lower() in ("", "read now"):
                    title = ""
                    node = a
                    for _ in range(5):
                        node = node.parent
                        if not node:
                            break
                        head = node.find(["h1", "h2", "h3"], recursive=False) or (
                            node.find("h2") or node.find("h3")
                        )
                        if head:
                            title = _clean(head.get_text(separator=" ", strip=True))
                            break
                if not title:
                    continue
                seen.add(url)
                results.append(SearchResult(title=title, url=url))
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?s={quote_plus(query)}")
        results = self._parse_cards(soup)
        if not results:
            home_host = urlparse(self.scraper.origin).netloc
            seen = set()
            for a in soup.select("a[href]"):
                ancestor = a.parent
                skip = False
                while ancestor:
                    if ancestor.name in ("nav", "header", "footer", "aside", "form"):
                        skip = True
                        break
                    ancestor = ancestor.parent
                if skip:
                    continue
                parsed = urlparse(str(a.get("href") or ""))
                if parsed.netloc and parsed.netloc != home_host:
                    continue
                if not _STORY_PATH_RE.match(parsed.path):
                    continue
                url = self.absolute_url(str(a.get("href") or ""))
                title = _clean(a.get_text(separator=" ", strip=True))
                if url in seen or title.lower() in ("", "read now"):
                    continue
                seen.add(url)
                results.append(SearchResult(title=title, url=url))
        return results[:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        article = soup.select_one("article.fl-article") or soup.select_one("article") or soup
        title_el = article.select_one("h1.title") or article.select_one("h1")
        if not title_el:
            raise LNException(f"Not a DragonTL story page: {novel.url}")
        novel.title = _clean(title_el.get_text(separator=" ", strip=True))

        cover_img = article.select_one("img.mbs_cover_image")
        if cover_img:
            novel.cover_url = image_url(self, cover_img)
        if not novel.cover_url:
            for img in article.select("img"):
                url = image_url(self, img)
                if url and "pagespeed" not in url:
                    novel.cover_url = url
                    break

        self._parse_summary(article, novel)
        self._parse_toc(article, novel)
        if not novel.chapters:
            logger.warning("No free chapters: %s", novel.url)

    def _parse_summary(self, article: PageSoup, novel: Novel) -> None:
        box = article.select_one(".mbs_story_summary")
        if not box:
            return
        genres: List[str] = []
        synopsis: List[str] = []
        in_synopsis = False
        for p in box.find_all("p"):
            text = _clean(p.get_text(separator=" ", strip=True))
            if not text:
                continue
            if not in_synopsis:
                m = _FIELD_RE.match(text)
                if m:
                    label = m.group(1).lower()
                    value = m.group(2).strip()
                    if label in ("chinese title", "original title", "also known as"):
                        if value:
                            novel.alternative_titles.append(value)
                    elif label in ("genre", "genres"):
                        genres = [g.strip() for g in value.split(",") if g.strip()]
                    elif label in ("author", "authors"):
                        if value:
                            names = [
                                re.sub(r"\s*\([^)]*\)\s*$", "", part).strip()
                                for part in value.split(",")
                            ]
                            novel.author = ", ".join(dict.fromkeys(n for n in names if n))
                    elif label in ("status", "translation status"):
                        status = _STATUS.get(value.strip().lower())
                        if status is not None:
                            novel.status = status
                    else:
                        hosts = [
                            urlparse(str(a.get("href") or "")).hostname
                            for a in p.find_all("a", href=True)
                        ]
                        if not any(hosts):
                            raw = value.split()[0] if value else ""
                            hosts = [urlparse(raw if "://" in raw else f"https://{raw}").hostname]
                        host = next((h for h in hosts if h), None)
                        if host:
                            novel.original_publisher = host.removeprefix("www.")
                    continue
                s = _SYNOPSIS_RE.match(text)
                if s:
                    in_synopsis = True
                    if s.group(2).strip():
                        synopsis.append(s.group(2).strip())
                    continue
                continue
            synopsis.append(text)
        novel.alternative_titles = list(dict.fromkeys(novel.alternative_titles))
        if genres:
            novel.genres = genres
            novel.tags = list(genres)
            if any(g.lower() in _ADULT_GENRES for g in genres):
                novel.is_adult = True
        if in_synopsis and synopsis:
            novel.synopsis = "\n\n".join(synopsis)

    def _parse_toc(self, article: PageSoup, novel: Novel) -> None:
        toc = article.select_one(".mbs_toc, #table-of-contents")
        if not toc:
            return
        home_host = urlparse(self.scraper.origin).netloc
        multi = len(toc.find_all(["h3", "h4"])) > 1
        pending_title = ""
        current_volume: Optional[int] = None
        seen = set()
        for el in toc.find_all(["h3", "h4", "a"]):
            if el.name in ("h3", "h4"):
                pending_title = _clean(el.get_text(separator=" ", strip=True))
                current_volume = None
                continue
            href = str(el.get("href") or "")
            if not href or href.startswith("#"):
                continue
            parsed = urlparse(href)
            if parsed.netloc and parsed.netloc != home_host:
                continue
            url = self.absolute_url(href)
            if url.rstrip("/") == novel.url.rstrip("/") or url in seen:
                continue
            seen.add(url)
            if current_volume is None:
                current_volume = len(novel.volumes) + 1
                novel.volumes.append(
                    Volume(id=current_volume, title=pending_title if multi else "")
                )
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=_clean(el.get_text(separator=" ", strip=True)),
                    url=url,
                    volume=current_volume,
                )
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(
                f"Password-protected chapter (password form, not downloadable): {chapter.url}"
            )
        body = soup.select_one(".mbs_posts_text") or soup.select_one("article .fl-post-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
