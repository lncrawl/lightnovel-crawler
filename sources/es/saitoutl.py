"""saitoutl.com — Spanish translation hub (Next.js) with several groups."""

from html import unescape
import json
import logging
import re
from typing import Dict, Iterable, List
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

CARD_RE = re.compile(r'/novela/([a-z0-9-]+)\\?"|Portada de ([^\\"<]+)')
JSONLD_NAME_RE = re.compile(
    r'"url":"https://saitoutl\.com/novela/([a-z0-9-]+)","name":"((?:[^"\\]|\\.)*)"'
)
CHAPTER_HREF_RE = re.compile(r"^/novela/([a-z0-9-]+)/capitulo-(\d+)/?$")
FOOTER_RE = re.compile(
    r"Sígueme en|Visita mi página|saitoutl\.com|saitoutranslations", re.IGNORECASE
)
STATUSES = {
    "En curso": "Ongoing",
    "Finalizada": "Completed",
    "Completada": "Completed",
    "En pausa": "Hiatus",
}


def _jsonld_names(html: str) -> Dict[str, str]:
    names: Dict[str, str] = {}
    for slug, raw in JSONLD_NAME_RE.findall(html):
        try:
            names.setdefault(slug, json.loads('"' + raw + '"').strip())
        except ValueError:
            continue
    return names


class SaitouTlCrawler(SoupTemplate):
    base_url = ["https://saitoutl.com/"]
    language = "es"
    can_search = True
    request_rate_limit = 1

    def _origin(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_url(self, slug: str) -> str:
        return f"{self._origin()}novela/{slug}"

    def _cards(self, html: str) -> Dict[str, str]:
        found: Dict[str, str] = {}
        pending = None
        for match in CARD_RE.finditer(html):
            if match.group(1):
                slug = match.group(1)
                if slug not in found:
                    found[slug] = ""
                    pending = slug
            elif pending is not None:
                found[pending] = unescape(match.group(2)).strip()
                pending = None
        names = _jsonld_names(html)
        return {
            slug: names.get(slug) or title or slug.replace("-", " ").capitalize()
            for slug, title in found.items()
        }

    def search(self, query: str) -> Iterable[SearchResult]:
        response = self.scraper.get(f"{self._origin()}buscar?q={quote_plus(query)}")
        results: List[SearchResult] = []
        for slug, title in self._cards(response.text).items():
            results.append(SearchResult(title=title, url=self._novel_url(slug)))
            if len(results) >= 50:
                break
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = unquote(urlparse(self.absolute_url(novel.url)).path.rstrip("/").split("/")[-1])
        soup = self.scraper.get_soup(self._novel_url(slug))

        title = soup.select_one("h1.ficha__titulo")
        if not title:
            raise LNException(f"No novel page found for '{slug}'")
        novel.title = title.get_text(" ", strip=True)

        cover = soup.select_one(".ficha__portada img[src]")
        if cover:
            novel.cover_url = self.absolute_url(cover.get("src"))

        synopsis = soup.select_one(".sinopsis__texto")
        if synopsis:
            novel.synopsis = synopsis.get_text("\n", strip=True)

        body_text = soup.select_one(".ficha__cuerpo")
        text = body_text.get_text(" ", strip=True) if body_text else ""
        if re.search(r"\bEn curso\b", text):
            novel.status = "Ongoing"
        elif re.search(r"\b(Finalizada|Completada)\b", text):
            novel.status = "Completed"
        elif re.search(r"\bEn pausa\b", text):
            novel.status = "Hiatus"

        numbered: Dict[int, str] = {}
        for anchor in soup.select("a[href]"):
            match = CHAPTER_HREF_RE.match(str(anchor.get("href") or "").split("?")[0])
            if not match or match.group(1) != slug:
                continue
            num = int(match.group(2))
            if num not in numbered:
                title_tag = anchor.select_one(".cap__titulo")
                cap_title = title_tag.get_text(" ", strip=True) if title_tag else ""
                numbered[num] = "" if cap_title == "Empezar a leer" else cap_title

        if not numbered:
            raise LNException(f"No chapters listed for '{slug}'")

        for idx, num in enumerate(sorted(numbered), start=1):
            novel.add_chapter(
                id=idx,
                url=f"{self._novel_url(slug)}/capitulo-{num}",
                title=numbered[num],
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("article.lector .lector__texto")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        for para in body.find_all("p"):
            text = para.get_text(" ", strip=True)
            if len(text) < 200 and FOOTER_RE.search(text):
                para.decompose()
        for img in body.find_all("img", src=True):
            if img.tag is not None:
                img.tag["src"] = self.absolute_url(img.get("src"))
        chapter.body = self.cleaner.extract_contents(body)
