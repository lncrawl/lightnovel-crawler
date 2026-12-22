"""BookEmpress (bookempress.org). WordPress "novel" and "chapter" CPTs, vui theme.

Catalog: REST /wp-json/wp/v2/novel. Chapter list: admin-ajax
``vici_ui_chapters`` (novel id from the novel page). Locked rows
(li.vui-ch.is-locked, Patreon/early access) are skipped and counted.
Bodies: paragraphs of div.vi-container on the chapter page.

Some URLs answer 200 with a JS-only "Checking your browser" gate page; the
scraper handles the challenge.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class BookEmpressCrawler(CrawlerTemplate):
    base_url = ["https://bookempress.org/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        # Ad slots, Telegram/Discord boxes and the Patreon/stats footer sit
        # inside div.vi-container next to the paragraphs.
        self.cleaner.bad_css.update(
            {
                "[class*='be-slot']",
                "[class*='be-box']",
                "[class*='vi-micro']",
                "[class*='vi-action']",
                "[class*='vi-mini']",
                "[class*='vi-stats']",
                "[class*='vi-bar']",
                "[class*='vi-next']",
            }
        )

    def _novels(self, query: str = "") -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for page in range(1, 6):
            data = self.scraper.get_json(
                f"{self._home}wp-json/wp/v2/novel?per_page=100&page={page}"
                f"&_fields=id,link,title{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    def _result(self, n: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(n["title"]["rendered"]).strip(),
            url=self.absolute_url(str(n["link"]), page_url=self._home),
        )

    def search(self, query: str) -> List[SearchResult]:
        return [self._result(n) for n in self._novels(f"&search={query}")][:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        h1 = soup.select_one("h1")
        novel.title = h1.get_text(" ", strip=True) if h1 else ""

        fields: Dict[str, Any] = {}
        for dt in soup.select("dl dt"):
            dd = dt.next_sibling
            while dd and dd.name != "dd":
                dd = dd.next_sibling
            if dd:
                fields[dt.get_text(strip=True).lower()] = dd.get_text(" ", strip=True)
        author = str(fields.get("author(s)", ""))
        novel.author = "" if author.upper() in ("", "N/A") else author
        status = str(fields.get("status", "")).lower()
        novel.status = NovelStatus.unknown.value
        if "complet" in status:
            novel.status = NovelStatus.completed.value
        elif "ongoing" in status or "running" in status:
            novel.status = NovelStatus.ongoing.value

        novel.tags = [a.get_text(strip=True) for a in soup.select(".vui-genres a")]
        og = soup.select_one("meta[property='og:image']")
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(str(og.get("content") or ""), page_url=novel.url)
        summary = soup.select_one("section[aria-label=Summary]")
        if summary:
            novel.synopsis = "\n".join(
                p.get_text(" ", strip=True) for p in summary.select("p") if p.get_text(strip=True)
            )

        holder = soup.select_one("[data-novel]")
        novel_id = holder.get("data-novel") if holder else ""
        locked = 0
        seen = set()
        offset = 0
        # No [data-novel] list on the page: the novel has no chapters yet.
        # 100 rows per call; the cap allows lists of up to 10,000 chapters.
        for _ in range(100) if novel_id else []:
            res = self.scraper.get_json(
                f"{self._home}wp-admin/admin-ajax.php?action=vici_ui_chapters"
                f"&novel={novel_id}&order=asc&offset={offset}&limit=100"
            )
            if not res.get("success"):
                raise LNException(f"Chapter list failed for {novel.url}")
            rows = self.scraper.make_soup(res["data"]["html"]).select("li.vui-ch")
            for li in rows:
                a = li.select_one("a.vui-ch-title")
                if "is-locked" in (li.get("class") or "").split():
                    locked += 1
                    continue
                if not a or a["href"] in seen:
                    continue
                seen.add(a["href"])
                name = a.get_text(" ", strip=True)
                if name.lower().startswith(novel.title.lower()):
                    name = name[len(novel.title) :].strip()
                if re.fullmatch(r"\d+(\.\d+)?", name):
                    name = f"Chapter {name}"
                novel.add_chapter(
                    id=len(novel.chapters) + 1,
                    volume=1,
                    url=self.absolute_url(str(a["href"]), page_url=novel.url),
                    title=name,
                )
            nxt = res["data"].get("next")
            if not nxt or not rows:
                break
            offset = int(nxt)
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        novel.add_volume(id=1)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        box = soup.select_one("div.vi-container")
        if not box or not box.find_all("p"):
            raise LNException(f"No chapter body: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(box)
