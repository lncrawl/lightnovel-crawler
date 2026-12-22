"""Indra Translations (indratranslations.com): WordPress theme with a per-novel paywall.

- Catalog: /series/ and /series/page/N/ (``series-card`` tiles with an onclick link).
  Paging stops at the first page that adds no new novel.
- Novel: /<slug>/. The chapter list is the ``var TD_Story_Chapters`` JSON array
  (``link``, ``title``, ``vip``). ``vip`` "0" is free, "1" is locked (coins); locked
  chapters are skipped and counted in the log.
- Body: the chapter page's ``p.td-text-para`` paragraphs, ordered by ``data-order``
  (the theme shuffles them in the DOM). Translator noise paragraphs are dropped.
"""

import json
import logging
import re
from typing import Any, List

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://indratranslations.com"
_MAX_CATALOG_PAGES = 20
_CARD = re.compile(r'series-card[^"]*" onclick="location\.href=\'([^\']+)\'')
_CHAPTERS = re.compile(r"var TD_Story_Chapters = (\[.*?\]);\s*\n", re.DOTALL)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _is_free(chapter: dict[str, Any]) -> bool:
    return str(chapter.get("vip", "1")) == "0"


class IndraTranslationsCrawler(SoupTemplate):
    base_url = ["https://indratranslations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # ---- catalog -----------------------------------------------------

    def _catalog(self, limit: int = 0) -> List[str]:
        urls: List[str] = []
        seen = set()
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            url = f"{_SITE}/series/" if page == 1 else f"{_SITE}/series/page/{page}/"
            text = self.scraper.get(url).text
            fresh = [u for u in _CARD.findall(text) if u not in seen]
            if not fresh:
                break
            for u in fresh:
                seen.add(u)
                urls.append(self.absolute_url(u, url))
            if limit and len(urls) >= limit:
                break
        return urls

    def _result(self, url: str) -> SearchResult:
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        return SearchResult(
            title=slug.replace("-", " ").title(),
            url=url,
            info="",
        )

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            u for u in self._catalog() if q in u.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
        ]
        return [self._result(u) for u in hits[:50]]

    # ---- novel page --------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        h1 = soup.select_one("h1.story-main-title")
        if not h1:
            raise LNException(f"Novel title not found: {novel.url}")
        novel.title = h1.get_text(" ", strip=True)

        og = soup.find("meta", property="og:image")
        novel.cover_url = str(og["content"] if og and og.get("content") else "" or "")
        og = soup.find("meta", property="og:description")
        if og and og.get("content"):
            novel.synopsis = str(og["content"]).strip()
        block = soup.select_one(".synopsis-wrapper")
        if block:
            paras = [p.get_text(" ", strip=True) for p in block.find_all("p")]
            paras = [p for p in paras if p]
            if paras:
                novel.synopsis = "\n".join(paras)

        # The site does not show the original author; translators are the site team.
        novel.author = ""
        for label in soup.find_all("span", class_="td-hero-subtext"):
            text = label.get_text(" ", strip=True).rstrip(":").strip().lower()
            container = label.closest("div.d-flex")
            if not container or text != "genres":
                continue
            novel.tags = [
                a.get_text(" ", strip=True)
                for a in container.find_all("a")
                if a.get_text(strip=True)
            ]
        status_link = soup.find("a", href=re.compile(r"/(ongoing|completed|hiatus)/?$"))
        if status_link:
            word = str(status_link["href"]).rstrip("/").rsplit("/", 1)[-1]
            novel.status = _STATUS.get(word, NovelStatus.unknown.value)

        m = _CHAPTERS.search(str(soup))
        if not m:
            raise LNException("Chapter list (TD_Story_Chapters) not found")
        rows = json.loads(m.group(1))
        novel.add_volume(id=1, title="Volume 1")
        locked = 0
        for row in rows:
            if not _is_free(row):
                locked += 1
                continue
            novel.add_chapter(
                url=self.absolute_url(row["link"], novel.url),
                title=(row.get("title") or "").strip(),
                volume=1,
            )
        logger.info(
            "%s: %d free chapters, skipped %d locked",
            novel.url,
            len(novel.chapters),
            locked,
        )

    # ---- body --------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        # Hidden watermark spans (credit lines) are removed inline, before the text is read.
        for junk in soup.select("span.td-hidden-watermark, span.td-s-noise, p.td-s-para-noise"):
            junk.decompose()
        paras = soup.select("p.td-text-para")
        paras.sort(key=lambda p: float(str(p.get("data-order") or 0)))
        out: List[str] = []
        for p in paras:
            text = p.get_text(" ", strip=True)
            if text:
                out.append(f"<p>{text}</p>")
        chapter.body = "".join(out)
