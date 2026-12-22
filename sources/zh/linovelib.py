from html import unescape
import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

MAX_RANK_PAGES = 200
_CHALLENGE_MARKERS = ("Just a moment", "cf-browser-verification", "captcha-delivery")
_CATALOG_TTL = 7 * 24 * 60 * 60
_CATALOG: Optional[List[Dict[str, Any]]] = None
_CATALOG_AT = 0.0


def _normalize(text: str) -> str:
    return unescape(text or "").strip().lower()


def _image_path(url: Optional[str]) -> str:
    """Image path without the cache-busting query string."""
    return urlparse(url).path if url else ""


class LinovelibCrawler(SoupTemplate):
    base_url = "https://www.linovelib.com"
    language = "zh"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def _site(self) -> str:
        return self.scraper.origin.rstrip("/")

    def _download_all_novels(self) -> List[Dict[str, Any]]:
        novels: List[Dict[str, Any]] = []
        seen = set()
        for page in range(1, MAX_RANK_PAGES + 1):
            url = f"{self._site()}/topfull/allvisit/{page}.html"
            resp = self.scraper.get(url)
            if any(marker in resp.text[:4096] for marker in _CHALLENGE_MARKERS):
                raise LNException(f"Rank page {page} is a bot challenge, catalog not built")
            soup = self.scraper.make_soup(resp)
            items = soup.select(".rank_d_list .rank_d_b_name a[href]")
            if not items:
                # An empty first page or a page without the rank list is a block, not the end
                if page == 1 or not soup.select(".rank_d_list"):
                    raise LNException(f"Rank page {page} has no listing, catalog not built")
                break
            new_items = 0
            for a in items:
                item_url = self.absolute_url(a["href"])
                title = a.get_text(" ", strip=True)
                if item_url in seen or not title:
                    continue
                seen.add(item_url)
                new_items += 1
                novels.append(
                    {
                        "title": title,
                        "url": item_url,
                        "rank": len(novels) + 1,
                        "cover": self._cover(a),
                    }
                )
            if new_items == 0:
                break
        else:
            logger.warning("linovelib: rank page cap (%d) reached", MAX_RANK_PAGES)
        if len(novels) < 20:
            raise LNException(f"Rank walk found only {len(novels)} novels, catalog not built")
        return novels

    def _fetch_all_novels(self) -> List[Dict[str, Any]]:
        global _CATALOG, _CATALOG_AT
        now = time.time()
        if _CATALOG is not None and now - _CATALOG_AT < _CATALOG_TTL:
            return _CATALOG
        records = self._download_all_novels()
        _CATALOG = records
        _CATALOG_AT = now
        return records

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [_normalize(t) for t in query.split() if t.strip()]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._fetch_all_novels():
            title = _normalize(rec.get("title", ""))
            if all(term in title for term in terms):
                result = SearchResult(title=rec["title"], url=rec["url"])
                if rec.get("cover"):
                    result["cover"] = rec["cover"]
                results.append(result)
                if len(results) >= 20:
                    break
        return results

    def _cover(self, link: PageSoup) -> Optional[str]:
        """Real cover of the rank row holding ``link``; ``src`` is a placeholder svg."""
        row = link.closest(".rank_d_list")
        img = row.select_one(".rank_d_book_img img") if row else None
        if not img or not img.get("data-original"):
            return None
        return self.absolute_url(str(img["data-original"]))

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        match = re.search(r"/novel/(\d+)", novel.url)
        if not match:
            raise LNException(f"Cannot find novel id in {novel.url}")
        return self.scraper.get_soup(f"{self._site()}/novel/{match.group(1)}.html")

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1.book-name")
        if title:
            novel.title = title.get_text(" ", strip=True)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = soup.select_one(".au-name a")
        if author:
            novel.author = author.get_text(" ", strip=True)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".book-img img")
        if cover:
            src = cover.get("data-original") or cover.get("data-src") or cover.get("src")
            if src:
                novel.cover_url = self.absolute_url(src)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        paragraphs: List[str] = []
        for p in soup.select(".book-dec.Jbook-dec p"):
            text = p.get_text(" ", strip=True)
            if not text.startswith("别名：") and text:
                paragraphs.append(text)
        novel.synopsis = "\n".join(paragraphs)

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        aliases: List[str] = []
        for p in soup.select(".book-dec.Jbook-dec p"):
            text = p.get_text(" ", strip=True)
            if text.startswith("别名："):
                alias = text[len("别名：") :].strip()
                if alias:
                    aliases.append(alias)
        if aliases:
            novel.alternative_titles = aliases

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        label_box = soup.select_one(".book-label")
        state = label_box.select_one("a.state") if label_box else None
        state_text = state.text if state else ""
        if "完结" in state_text:
            novel.status = NovelStatus.completed.value
        elif "连载" in state_text:
            novel.status = NovelStatus.ongoing.value

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        label_box = soup.select_one(".book-label")
        if not label_box:
            return
        tags: List[str] = []
        for a in label_box.select("span a"):
            class_attr = a.attrs.get("class") or []
            if isinstance(class_attr, str):
                classes = set(class_attr.split())
            else:
                classes = {str(c) for c in class_attr}
            if classes & {"state", "label"}:
                continue
            name = a.get_text(" ", strip=True)
            if name:
                tags.append(name)
        novel.tags = tags

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel.edition = "Light Novel"
        label_box = soup.select_one(".book-label")
        publisher = label_box.select_one('a.label[href$="/1.html"]') if label_box else None
        if publisher:
            novel.original_publisher = publisher.text

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        match = re.search(r"/novel/(\d+)", novel.url)
        if not match:
            raise LNException(f"Cannot find novel id in {novel.url}")
        aid = match.group(1)
        catalog = self.scraper.get_soup(f"{self._site()}/novel/{aid}/catalog")
        seen = set()
        for vol_block in catalog.select("div.volume"):
            info = vol_block.select_one(".volume-info")
            vol_title = (
                info.get_text(" ", strip=True) if info else f"Volume {len(novel.volumes) + 1}"
            )
            vol_id = len(novel.volumes) + 1
            cover_url = image_url(self, vol_block.select_one("img"))
            # Special volumes show the series cover: that is not a volume cover.
            if cover_url and _image_path(cover_url) == _image_path(novel.cover_url):
                cover_url = None
            novel.add_volume(id=vol_id, title=vol_title, cover_url=cover_url)

            for a in vol_block.select("ul.chapter-list li a[href]"):
                href = str(a.get("href") or "")
                if not re.search(r"/novel/\d+/\d+\.html$", href):
                    continue
                url = self.absolute_url(href)
                if url in seen:
                    continue
                seen.add(url)
                novel.add_chapter(
                    volume=vol_id,
                    title=a.get_text(" ", strip=True),
                    url=url,
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        raw = str(soup)
        if re.search(r"chapterisvip:\s*'1'", raw):
            logger.warning("Locked (VIP) chapter, skipped: %s", chapter.url)
            chapter.body = ""
            return

        body = soup.select_one("#TextContent")
        if not body:
            chapter.body = ""
            return
        body.decompose("script, .mlfy_page")
        chapter.body = self.cleaner.extract_contents(body)
