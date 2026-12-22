"""luminaretranslations.com (Lumina Translations) — English translations of light novels.

WordPress site with a ``series`` custom post type. The public ``/wp-json/wp/v2``
API lists the series (catalog, search, browse). Each series page carries the
metadata (author, status, cover) and the chapter list, grouped in ``.volume``
blocks; chapter rows are ``li[data-id] a.ch-row``. Chapter text is in
``#r-content`` in the server HTML.

Manga series (``series_type`` term "Manga") are not novels and are left out of
search; they are also refused in ``read_novel``.
Rows carrying a lock marker are skipped and counted in the log.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Set
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    Novel,
    SearchResult,
    SoupTemplate,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_FACT_RE = re.compile(
    r"\b(Type|Status|Author|Illustrator|Chapters)\s+(.+?)(?=\s+(?:Type|Status|Author|Illustrator|Chapters|Last update)\s|$)"
)
_LOCK_CLASS_RE = re.compile(r"lock|premium|patreon|coin", re.IGNORECASE)
_MAX_CATALOG_PAGES = 20
_VOLUME_NAME_RE = re.compile(r"Volume\s+\d+", re.IGNORECASE)
_ILLUSTRATION_RE = re.compile(r"illustration", re.IGNORECASE)


class LuminaretranslationsCrawler(SoupTemplate):
    base_url = ["https://luminaretranslations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._manga_term_ids: Set[Any] = set()
        self._manga_loaded = False

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- helpers ------------------------------------------------------- #

    def _terms(self, taxonomy: str) -> Dict[int, str]:
        data = self.scraper.get_json(
            f"{self._home()}wp-json/wp/v2/{taxonomy}?per_page=100&_fields=id,name"
        )
        if not isinstance(data, list):
            return {}
        return {
            t["id"]: unescape(t.get("name") or "").strip()
            for t in data
            if isinstance(t, dict) and "id" in t
        }

    def _manga_ids(self) -> Set[Any]:
        if not self._manga_loaded:
            types = self._terms("series_type")
            self._manga_term_ids = {tid for tid, name in types.items() if "manga" in name.lower()}
            self._manga_loaded = True
        return self._manga_term_ids

    def _series_records(self, query: str = "") -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        manga = self._manga_ids()
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            data = self.scraper.get_json(
                f"{self._home()}wp-json/wp/v2/series?{query}"
                "&per_page=100&page=%d&_fields=id,slug,link,title,series_type" % page
            )
            if not isinstance(data, list):
                break
            for rec in data:
                if not isinstance(rec, dict) or not rec.get("slug"):
                    continue
                if manga.intersection(rec.get("series_type") or []):
                    continue
                records.append(rec)
            if len(data) < 100:
                break
        else:
            raise LNException(f"Series list exceeds {_MAX_CATALOG_PAGES} pages")
        return records

    def _to_result(self, rec: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(rec["title"]["rendered"]).strip()
            if isinstance(rec.get("title"), dict)
            else rec.get("slug", ""),
            url=rec.get("link") or f"{self._home()}series/{rec['slug']}/",
        )

    # -- search / browse ----------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        records = self._series_records(f"search={quote_plus(query)}")
        return [self._to_result(r) for r in records[:50]]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        if not soup.select_one(".series-info"):
            raise LNException(f"Series page not found: {novel.url}")

        heading_el = soup.select_one(".series-info h1, h1")
        if heading_el:
            novel.title = heading_el.get_text(" ", strip=True)

        facts: Dict[str, Any] = {}
        facts_el = soup.select_one(".series-side .facts")
        if facts_el:
            text = re.sub(r"\s+", " ", facts_el.get_text(" ", strip=True))
            for label, value in _FACT_RE.findall(text):
                facts.setdefault(label, value.strip())

        if "manga" in facts.get("Type", "").lower():
            raise LNException("Manga series, not a novel: " + novel.url)

        author = facts.get("Author")
        if author and author.lower() not in ("unknown", "-", ""):
            novel.author = author
        status = facts.get("Status", "").strip().lower()
        parsed = parse_status(status)
        if parsed is not None:
            novel.status = parsed

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(og["content"], novel.url)

        # The full blurb is in the synopsis block; the meta description is only
        # its first line (often a quote), so it is the fallback.
        blurb = [(p.get_text(" ", strip=True)) for p in soup.select("div.synopsis > .text p")]
        blurb = [b for b in blurb if b]
        if blurb:
            novel.synopsis = "\n".join(blurb)
        else:
            desc = soup.select_one('meta[name="description"]')
            if desc and desc.get("content"):
                novel.synopsis = unescape(str(desc["content"])).strip()

        seen = set()
        locked = 0
        for block_index, block in enumerate(soup.select(".volume"), start=1):
            name_el = block.select_one(".vol-head .name")
            vol_raw = name_el.get_text(" ", strip=True) if name_el else ""
            vol_match = _VOLUME_NAME_RE.match(vol_raw)
            vol_name = vol_match.group(0) if vol_match else ""
            volume_id = block_index
            volume_used = False
            for li in block.select("li[data-id]"):
                link = li.select_one("a.ch-row[href]")
                if not link:
                    continue
                classes = " ".join(li.get("class") or [])
                if _LOCK_CLASS_RE.search(classes) or li.select_one("[class*=lock]"):
                    locked += 1
                    continue
                title_el = link.select_one(".ttl")
                title = (title_el or link).get_text(" ", strip=True)
                if _ILLUSTRATION_RE.search(title):
                    continue
                url = self.absolute_url(str(link["href"]), novel.url)
                if url in seen:
                    continue
                seen.add(url)
                if not volume_used:
                    novel.add_volume(
                        id=volume_id,
                        title=vol_name
                        if vol_name and vol_name.lower() != "all chapters"
                        else f"Volume {volume_id}",
                    )
                    volume_used = True
                novel.add_chapter(url=url, title=title, volume=volume_id)

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.title)
        if not novel.chapters:
            logger.warning("No readable chapters found for %s", novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("#r-content .r-text, #r-content, .r-text")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select("script, style, ins, iframe, form, button, .sharedaddy"):
            bad.decompose()

        chapter.body = self.cleaner.extract_contents(body)
