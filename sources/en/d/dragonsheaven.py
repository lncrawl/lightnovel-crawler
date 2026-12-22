"""Dragon's Heaven (dragonsheaven.com) — Phoenix LiveView site, Korean web novels in English.

- Catalog/search: ``/catalog?q=``.
- Novel: ``/novel/<slug>``. JSON-LD ``Book`` block carries title, alternate
  titles, author, genres, description, cover and chapter count. Translator is
  the "Translated by" heading; status is the "Status" eyebrow.
- Chapters: ``a.group`` rows with ``href=/novel/<slug>/<n>``, paged via ``?from=<n>``.
- Paywall: early-access chapters show ``free in N`` or ``Early N`` in their row.
"""

import json
import logging
import re
from typing import Any, Dict, Iterable, List

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_LOCK_ROW = re.compile(r"free in \d|\bEarly \d", re.IGNORECASE)
_LOCK_BODY = re.compile(r"early access", re.IGNORECASE)
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "hiatus": "Hiatus",
}
_MAX_LIST_PAGES = 10


class DragonsHeavenCrawler(SoupTemplate):
    base_url = "https://dragonsheaven.com/"
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _novel_links(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select('a[href^="/novel/"]'):
            href = str(a.get("href") or "")
            match = re.fullmatch(r"/novel/([^/?#]+)", href)
            if not match or match.group(1) in seen:
                continue
            seen.add(match.group(1))
            img = a.select_one("img")
            heading = a.select_one("h3")
            title = heading.get_text(separator=" ", strip=True) if heading else ""
            title = str(
                title
                or (str(img.get("alt") or "") if img else "")
                or match.group(1).replace("-", " ")
                or ""
            )
            info = " · ".join(
                el.get_text(separator=" ", strip=True)
                for el in (a.select_one(".poster-pill"), a.select_one(".poster-chapters"))
                if el
            )
            results.append(
                SearchResult(
                    title=title.strip(),
                    url=self.absolute_url(href),
                    info=info,
                    cover=image_url(self, img) if img else "",
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}catalog?q={query.replace(' ', '+')}")
        return self._novel_links(soup)[:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        data = self._json_ld_book(soup)
        h1 = soup.select_one("h1")
        novel.title = (
            str(data.get("name") or (h1.get_text(separator=" ", strip=True) if h1 else ""))
        ).strip()
        if not novel.title:
            raise LNException(f"Not a Dragon's Heaven novel page: {novel.url}")

        novel.cover_url = str(data.get("image") or "")
        blurb = None
        head = soup.find("h3", string=re.compile(r"^\s*Description\s*$"))
        prose = head.tag.find_next("div", class_="prose") if head and head.tag else None
        if prose is not None:
            paras = [" ".join(p.stripped_strings) for p in prose.find_all("p")]
            paras = [x for x in paras if x]
            blurb = "\n\n".join(paras) or prose.get_text(" ", strip=True) or ""
        novel.synopsis = blurb or str(data.get("description") or "")
        tags = list(dict.fromkeys(data.get("genre") or []))
        tags += [
            a.get_text(separator=" ", strip=True) for a in soup.select('a[href^="/catalog?tag="]')
        ]
        novel.tags = list(dict.fromkeys(tags))

        author = data.get("author")
        if isinstance(author, dict) and author.get("name"):
            novel.author = str(author["name"])

        alt = data.get("alternateName")
        if isinstance(alt, str):
            alt = [alt]
        if alt:
            novel.alternative_titles = list(dict.fromkeys(alt))

        root = soup.tag
        if root is not None:
            for label in root.find_all(string=re.compile(r"^\s*Translated by\s*$")):
                parent = label.find_parent()
                sib = parent.find_next_sibling() if parent else None
                name = sib.get_text(" ", strip=True) if sib else ""
                if name:
                    novel.translators = [name]
                    break

            status_label = root.find(string=re.compile(r"^\s*Status\s*$"))
            if status_label is not None:
                parent = status_label.find_parent()
                link = parent.find_next_sibling() if parent else None
                text = link.get_text(" ", strip=True).lower() if link else ""
                novel.status = _STATUS.get(text, "Unknown")

            age = root.find(string=re.compile(r"^\s*Age rating\s*$"))
            if age is not None:
                nxt = next((s.strip() for s in age.find_all_next(string=True) if s.strip()), "")
                if nxt.startswith("18"):
                    novel.is_adult = True

        self._read_chapters(soup, novel)

    def _json_ld_book(self, soup: PageSoup) -> Dict[str, Any]:
        for sc in soup.select('script[type="application/ld+json"]'):
            raw = sc.string or sc.get_text() or ""
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict) and item.get("@type") == "Book":
                    return item
        return {}

    def _chapter_rows(self, soup: PageSoup, slug_path: str) -> List[PageSoup]:
        rows: List[PageSoup] = []
        for a in soup.select(f'a.group[href^="{slug_path}/"]'):
            if re.search(r"/\d+$", str(a.get("href") or "")):
                rows.append(a)
        return rows

    def _read_chapters(self, soup: PageSoup, novel: Novel) -> None:
        base = novel.url.split("?")[0].rstrip("/")
        slug_path = "/novel/" + base.rsplit("/novel/", 1)[-1]
        found: Dict[int, PageSoup] = {}
        for page in range(_MAX_LIST_PAGES):
            url = base if page == 0 else f"{base}?from={page * 100}"
            rows = self._chapter_rows(self.scraper.get_soup(url) if page else soup, slug_path)
            new = 0
            for a in rows:
                number = int(str(a.get("href") or "").rsplit("/", 1)[1])
                if number not in found:
                    found[number] = a
                    new += 1
            if new == 0:
                break

        locked = 0
        for number in sorted(found):
            a = found[number]
            text = a.get_text(separator=" ", strip=True)
            if _LOCK_ROW.search(text):
                locked += 1
                continue
            title_el = a.select_one("span.block.truncate")
            title = (title_el.text if title_el else "").strip()
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=self.absolute_url(a.get("href")),
                    title=title or f"Chapter {number}",
                )
            )
        if locked:
            logger.info("Skipped %d early-access (locked) chapter(s) of %s", locked, novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        article = soup.select_one("div.reader article") or soup.select_one("article")
        if not article:
            raise LNException(f"No chapter body at {chapter.url}")
        text = article.get_text(separator=" ", strip=True)
        if len(text) < 1500 and _LOCK_BODY.search(text):
            raise LNException(f"Early-access chapter is locked: {chapter.url}")
        body = article.select_one("#reader-body") or article
        tag = body.tag
        if tag is not None:
            for lst in tag.find_all(["ul", "ol"]):
                for li in lst.find_all("li"):
                    li.name = "p"
                lst.unwrap()
        for p in body.find_all("p"):
            if not p.text and not p.find("img"):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(body)
