"""Konila (konila.com) — English novels, custom Vite/Tailwind site.

- Catalog: ``/novels?page=N`` (24 cards per page); search: ``/novels?q=``.
- Novel: ``/novels/<slug>`` (labelled metadata blocks); chapters:
  ``/novels/<slug>/chapters``, one server-rendered list (``a[data-chapter-number]``).
- Paywall, per novel, guest access: chapters 1..N are free, later ones serve a
  teaser and "Your access ends at Ch. N". N is read from the last chapter (one
  request); rows after N are skipped and counted in the log.
- Body: ``article.prose``.
"""

import logging
import re
from typing import Any, List

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_LOCK_RE = re.compile(r"Your access ends at Ch\. ?(\d+)")
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _meta_row(soup: Any, label: str) -> Any:
    for p in soup.select("div.my-4 p"):
        if p.get_text(" ", strip=True).startswith(label):
            return p
    return None


class KonilaCrawler(SoupTemplate):
    base_url = ["https://konila.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- listings ------------------------------------------------------ #

    def _cards(self, soup: Any) -> List[SearchResult]:
        results: dict[str, SearchResult] = {}
        for a in soup.select('a[href^="/novels/"]'):
            if not re.fullmatch(r"/novels/[^/?#]+", str(a.get("href", "") or "")):
                continue
            h2 = a.find("h2")
            if not h2:
                continue
            img = a.find("img")
            status = a.select_one("span.block")
            url = self.absolute_url(a["href"])
            results[url] = SearchResult(
                title=h2.get_text(" ", strip=True),
                url=url,
                info=status.get_text(" ", strip=True) if status else "",
                cover=image_url(self, img) if img else None,
            )
        return list(results.values())

    def search(self, query: str) -> List[SearchResult]:
        from urllib.parse import quote_plus

        soup = self.scraper.get_soup(f"{self._home()}novels?q={quote_plus(query)}")
        return self._cards(soup)[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        title = soup.select_one("h1")
        if not title:
            raise LNException(f"Not a Konila novel page: {novel.url}")
        novel.title = title.get_text(" ", strip=True)

        author = _meta_row(soup, "Author:")
        if author:
            novel.author = ", ".join(a.get_text(" ", strip=True) for a in author.select("a"))
        translator = _meta_row(soup, "Translator:")
        if translator:
            novel.translators = [a.get_text(" ", strip=True) for a in translator.select("a")]
        alt = _meta_row(soup, "Alt Title:")
        if alt:
            novel.alternative_titles = [alt.get_text(" ", strip=True)[len("Alt Title:") :].strip()]

        cover = soup.select_one('img[alt="novel cover"]')
        if cover:
            novel.cover_url = image_url(self, cover, novel.url) or ""

        heading = soup.find("h2", string=re.compile(r"^\s*Summary\s*$"))
        summary = heading.next_sibling if heading else None
        while summary and summary.name != "article":
            summary = summary.next_sibling
        if summary:
            novel.synopsis = self.cleaner.extract_contents(summary)

        genres = [a.get_text(" ", strip=True) for a in soup.select('a[href^="/genres/"]')]
        tags = [a.get_text(" ", strip=True) for a in soup.select('a[href^="/tags/"]')]
        novel.tags = list(dict.fromkeys(genres + tags))

        status = soup.select_one("div.flex.mb-4 span.ml-1")
        if status:
            novel.status = _STATUS.get(
                status.get_text(strip=True).lower(), NovelStatus.unknown.value
            )

        self._read_chapters(novel)

    def _read_chapters(self, novel: Novel) -> None:
        chapters_url = f"{novel.url.rstrip('/')}/chapters"
        soup = self.scraper.get_soup(chapters_url)
        rows: List[Any] = []
        for a in soup.select("a[data-chapter-number]"):
            h3 = a.select_one("h3")
            title = re.sub(r"^\d+\.\s*", "", h3.get_text(" ", strip=True)) if h3 else ""
            rows.append(
                (
                    int(str(a["data-chapter-number"])),
                    self.absolute_url(str(a["href"]), chapters_url),
                    title,
                )
            )
        rows.sort()
        if not rows:
            return

        # Guest cutoff: the last row is locked when the cutoff is below it.
        last = self.scraper.get_soup(rows[-1][1])
        m = _LOCK_RE.search(last.get_text(" ", strip=True))
        cutoff = int(m.group(1)) if m else rows[-1][0]
        kept = [r for r in rows if r[0] <= cutoff]
        if len(kept) < len(rows):
            logger.info(
                "Skipped %d locked chapter(s) of %s",
                len(rows) - len(kept),
                novel.url,
            )
        for _, url, title in kept:
            novel.add_chapter(url=url, title=title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if _LOCK_RE.search(soup.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        body = soup.select_one("article.prose")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
