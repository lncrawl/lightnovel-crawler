"""Dragonholic Translations (dragonholictranslations.com). English, WordPress (Lumina theme).

The old host dragonholic.com only serves a "We Have Moved" page; it is kept in
``base_url`` so the move is recognised, but nothing is read from it.

- Catalog/search: ``/series/?search=<q>`` cards.
- Chapter list: ``/api/chapters?series_id=<id>&sort_order=asc&load_all=1`` (one call
  per novel). The series id is the ``seriesId`` value in the novel page script.
- Body: the chapter HTML page (``div.chapter-content``).
"""

from html import unescape
import logging
import re
from typing import Dict, Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume, parse_status
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)
_LOCK_MARK = "Premium Content"
_STATUS_RE = re.compile(r"(?i)\b(ongoing|completed|hiatus)\b")
_ZWSP = re.compile(r"\u200b")


class DragonholicCrawler(SoupTemplate):
    base_url = [
        "https://dragonholictranslations.com/",
        "https://dragonholic.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _cards(self, soup: PageSoup) -> List[SearchResult]:
        out: List[SearchResult] = []
        seen = set()
        for a in soup.select('a.group.flex[href^="/series/"]'):
            url = self.absolute_url(a.get("href")).rstrip("/")
            if url in seen:
                continue
            seen.add(url)
            img = a.select_one("img")
            title = unescape(str((img.get("alt") if img else "") or "")).strip()
            if not title:
                title = a.get_text(separator=" ", strip=True)
            status = _STATUS_RE.search(a.get_text(separator=" ", strip=True))
            out.append(
                SearchResult(
                    title=title,
                    url=url,
                    info=status.group(1).capitalize() if status else "",
                    cover=image_url(self, img) if img else "",
                )
            )
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}series/?search={quote_plus(query)}")
        return self._cards(soup)[:50]

    def _parse_page(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one("h1")
        novel.title = h1.text if h1 else ""

        author = soup.select_one('a[href*="/author/"]')
        if author:
            novel.author = author.text

        tags: List[str] = []
        for a in soup.select('a[href*="/genre/"]'):
            name = a.text
            if name and name.lower() not in {t.lower() for t in tags}:
                tags.append(name)
        novel.tags = tags

        head = next(
            (h for h in soup.select("h2, h3, h4") if h.text.lower() == "synopsis"),
            None,
        )
        if head and head.tag:
            paras: List[str] = []
            for sib in head.tag.next_siblings:
                if getattr(sib, "name", None) in ("h1", "h2", "h3", "h4"):
                    break
                if isinstance(sib, str):
                    text = sib.strip()
                else:
                    text = " ".join(sib.stripped_strings)
                if text:
                    paras.append(text)
            if paras:
                novel.synopsis = "\n\n".join(paras)

        box = soup.select_one('div[x-ref="synopsis"]')
        if box:
            blurb: List[str] = []
            for p in box.find_all("p"):
                text = re.sub(
                    r"\s+", " ", _ZWSP.sub("", p.get_text(separator=" ", strip=True))
                ).strip()
                if text:
                    blurb.append(text)
            if blurb:
                novel.synopsis = "\n\n".join(blurb)

        novel.status = "Unknown"
        if soup.tag:
            for node in soup.tag.find_all(string=True):
                word = node.strip().lower()
                parsed = parse_status(word)
                if parsed is not None:
                    novel.status = parsed
                    break

        for img in soup.select("img[alt]"):
            if str(img.get("alt") or "").strip() == novel.title and img.get("src"):
                novel.cover_url = image_url(self, img)
                break

    def read_novel(self, novel: Novel) -> None:
        url = novel.url.rstrip("/") + "/"
        soup = self.scraper.get_soup(url)
        self._parse_page(soup, novel)

        match = re.search(r"seriesId:\s*(\d+)", str(soup))
        if not match:
            raise LNException(f"Series id not found on {url}")
        data = self.scraper.get_json(
            f"{self.scraper.origin}api/chapters?series_id={match.group(1)}"
            "&sort_order=asc&load_all=1",
            headers={
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        items = (data or {}).get("chapters") or []
        if (data or {}).get("hasMore"):
            logger.warning("Chapter list of %s may be incomplete (hasMore)", url)

        names = [(i.get("volume_name") or "").strip() for i in items]
        first_name = next((n for n in names if n), "")
        vol_ids: Dict[str, int] = {}
        current = first_name
        locked = 0
        seen = set()
        for item, vname in zip(items, names):
            if item.get("is_premium"):
                locked += 1
                continue
            slug = (item.get("slug") or "").strip()
            chapter_url = f"{url}{slug}/"
            if not slug or chapter_url in seen:
                continue
            seen.add(chapter_url)
            if vname:
                current = vname
                vol_ids.setdefault(vname, len(vol_ids) + 1)
            name = _ZWSP.sub("", (item.get("heading") or item.get("name") or "")).strip()
            sub = _ZWSP.sub("", (item.get("subtitle") or "")).strip()
            title = f"{name} – {sub}" if name and sub else (name or sub)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=chapter_url,
                    title=title,
                    volume=vol_ids.get(current, 1),
                )
            )

        if locked:
            logger.info("Skipped %d locked (premium) chapter(s) of %s", locked, url)
        if not novel.chapters:
            raise LNException(f"No free chapters on {url} (all premium)")

        if vol_ids:
            novel.volumes = [Volume(id=i, title=n) for n, i in vol_ids.items()]
        else:
            novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.chapter-content") or soup.select_one(
            "div.prose.chapter-content"
        )
        if not body:
            raise LNException(f"Chapter body not found: {chapter.url}")
        text = body.get_text(separator=" ", strip=True)
        if _LOCK_MARK in text and len(text) < 300:
            raise LNException(f"Locked chapter (login/purchase): {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
