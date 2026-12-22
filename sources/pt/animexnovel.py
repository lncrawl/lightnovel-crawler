"""www.animexnovel.com (Anime X Novel) - light novels traduzidas para pt-BR.

WordPress: cada obra é uma subcategoria de "Light Novel" (``/light-novel/<slug>/``)
e os capítulos são posts dessa categoria. A página da obra traz os metadados num
bloco de mídia e a lista de capítulos via a API própria
``/wp-json/axn/v1/chapters/<categoria>?page=N``. Busca usa a API padrão de
categorias do WordPress, filtrada para as subcategorias de "Light Novel".
"""

import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
    Volume,
    parse_status,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_MAX_CATEGORY_PAGES = 20
_MAX_CHAPTER_PAGES = 50

_VOLUME_SLUG_RE = re.compile(r"(?:^|-)volume-(\d+)")
_CHAPTER_SLUG_RE = re.compile(r"capitulo-(\d+)")
_VOLUME_TITLE_RE = re.compile(r"[–-]\s*Volume\s+(\d+)", re.IGNORECASE)
_CHAPTER_TITLE_RE = re.compile(r"Cap[ií]tulo\s+(\d+)", re.IGNORECASE)
_PREFIX_RE = re.compile(
    r"^\s*.+?\s+[–-]\s+(?=(?:Cap[ií]tulo|Pr[oó]logo|Ilustra[cç][oõ]es|Posf[aá]cio|Ep[ií]logo)\b)",
    re.IGNORECASE,
)
_STATUS_MAP = {
    "em andamento": NovelStatus.ongoing.value,
    "concluído": NovelStatus.completed.value,
    "concluido": NovelStatus.completed.value,
    "finalizado": NovelStatus.completed.value,
    "hiato": NovelStatus.hiatus.value,
    "pausado": NovelStatus.hiatus.value,
}
# Order inside a volume: illustrations, prologue, numbered chapters, afterword.
_KIND_BAND = {"illustration": 0, "prologue": 1, "main": 2, "epilogue": 3}


def _series_ld(soup: PageSoup) -> Dict[str, Any]:
    """The page's CreativeWorkSeries JSON-LD (field names of the site's block)."""
    content = soup.select_one(".entry-content")
    scope = content if content else soup
    for script in scope.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except (TypeError, ValueError):
            continue
        if (
            isinstance(data, dict)
            and data.get("@type") == "CreativeWorkSeries"
            and (isinstance(data.get("author"), dict) or data.get("alternateName"))
        ):
            return data
    return {}


def _ld_name(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or "").strip()
    return str(value or "").strip()


class AnimeXNovelCrawler(SoupTemplate):
    base_url = ["https://www.animexnovel.com/"]
    language = "pt"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._light_novel_id: Optional[int] = None

    # -- categories (search) ------------------------------------------- #

    def _parent_id(self) -> int:
        if self._light_novel_id is None:
            data = self.scraper.get_json(
                f"{self.scraper.origin}wp-json/wp/v2/categories?slug=light-novel"
            )
            for rec in data if isinstance(data, list) else []:
                if isinstance(rec, dict) and rec.get("slug") == "light-novel":
                    self._light_novel_id = int(rec["id"])
                    break
            if self._light_novel_id is None:
                raise LNException("AnimeXNovel: light-novel category not found")
        return self._light_novel_id

    def _to_result(self, rec: Dict[str, Any]) -> SearchResult:
        slug = str(rec.get("slug") or "")
        count = rec.get("count")
        return SearchResult(
            title=str(rec.get("name") or "").strip(),
            url=self.absolute_url(f"light-novel/{slug}/", page_url=self.scraper.origin),
            info=f"{count} chapters" if isinstance(count, int) and count else "",
        )

    def _categories_page(self, page: int, search: str = "") -> Tuple[List[Any], int]:
        query = f"per_page=100&page={page}"
        if search:
            query += f"&search={quote(search)}"
        else:
            query += f"&parent={self._parent_id()}"
        response = self.scraper.get(f"{self.scraper.origin}wp-json/wp/v2/categories?{query}")
        batch = response.json()
        total = int(response.headers.get("X-WP-TotalPages") or 1)
        return (batch if isinstance(batch, list) else []), total

    def search(self, query: str) -> Iterable[SearchResult]:
        if not query.strip():
            return []
        parent = self._parent_id()
        results: List[SearchResult] = []
        seen: List[str] = []
        batch, _total = self._categories_page(1, search=query)
        for rec in batch:
            if not isinstance(rec, dict) or rec.get("parent") != parent:
                continue
            slug = str(rec.get("slug") or "")
            if not slug or slug in seen:
                continue
            seen.append(slug)
            results.append(self._to_result(rec))
            if len(results) >= 50:
                break
        return results

    # -- novel --------------------------------------------------------- #

    def _info_rows(self, soup: PageSoup) -> Dict[str, str]:
        rows: Dict[str, str] = {}
        media = soup.select_one(".wp-block-media-text__content")
        if media:
            for item in media.select("li"):
                text = item.get_text(" ", strip=True)
                if ":" in text:
                    label, value = text.split(":", 1)
                    rows[label.strip().lower()] = value.strip()
        return rows

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(novel.url)
        ld = _series_ld(soup)
        rows = self._info_rows(soup)

        heading = soup.select_one("h1.entry-title")
        novel.title = (heading.get_text(" ", strip=True) if heading else "") or _ld_name(
            ld.get("name")
        )
        logger.info("Novel title: %s", novel.title)

        media_img = soup.select_one(".wp-block-media-text img")
        novel.cover_url = image_url(self, media_img, novel.url)
        if not novel.cover_url:
            og = soup.select_one('meta[property="og:image"]')
            if og and str(og.get("content") or "").strip():
                novel.cover_url = self.absolute_url(str(og.get("content")), page_url=novel.url)

        novel.author = str(rows.get("autor") or _ld_name(ld.get("author")))
        if rows.get("gênero") or rows.get("genero"):
            novel.genres = [
                g.strip()
                for g in re.split(r"[,;]", rows.get("gênero") or rows.get("genero") or "")
                if g.strip()
            ]
        elif isinstance(ld.get("genre"), list):
            novel.genres = [str(g).strip() for g in ld["genre"] if str(g).strip()]
        if rows.get("tradução") or rows.get("traducao"):
            translator = rows.get("tradução") or rows.get("traducao") or ""
            if translator:
                novel.translators = [translator]
        elif _ld_name(ld.get("translator")):
            novel.translators = [_ld_name(ld.get("translator"))]
        if rows.get("editora"):
            novel.original_publisher = rows["editora"]
        elif _ld_name(ld.get("publisher")):
            novel.original_publisher = _ld_name(ld.get("publisher"))
        if rows.get("tipo"):
            novel.edition = rows["tipo"]

        alt_names = ld.get("alternateName")
        if isinstance(alt_names, list):
            novel.alternative_titles = [
                str(name).strip() for name in alt_names if str(name).strip()
            ]
        status_word = str(ld.get("creativeWorkStatus") or "")
        novel.status = (
            _STATUS_MAP.get(status_word.strip().lower())
            or parse_status(status_word)
            or NovelStatus.unknown.value
        )

        panel = soup.select_one(".wp-block-accordion-panel")
        if panel:
            novel.synopsis = self.cleaner.extract_contents(panel)
        elif str(ld.get("description") or "").strip():
            description = str(ld.get("description")).strip()
            novel.synopsis = f"<p>{description}</p>"

        wrapper = soup.select_one(".axn-sc-wrapper")
        cat_id = str(wrapper.get("data-categoria") or "") if wrapper else ""
        if not cat_id:
            slug = unquote(urlparse(novel.url).path.rstrip("/").split("/")[-1])
            found = self.scraper.get_json(
                f"{self.scraper.origin}wp-json/wp/v2/categories?slug={quote(slug)}"
            )
            for rec in found if isinstance(found, list) else []:
                if isinstance(rec, dict) and rec.get("slug") == slug:
                    cat_id = str(rec.get("id") or "")
                    break
        if not cat_id:
            raise LNException(f"No chapter-list category for {novel.url}")

        items: List[Dict[str, Any]] = []
        for page in range(1, _MAX_CHAPTER_PAGES + 1):
            response = self.scraper.get(
                f"{self.scraper.origin}wp-json/axn/v1/chapters/{cat_id}?page={page}"
            )
            total_pages = int(response.headers.get("X-WP-TotalPages") or 1)
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            items.extend(rec for rec in batch if isinstance(rec, dict))
            if page >= total_pages:
                break

        novel_path = urlparse(novel.url).path.rstrip("/")
        parsed: List[Dict[str, Any]] = []
        for index, item in enumerate(items):
            link = str(item.get("link") or "")
            if not link:
                continue
            if urlparse(link).path.rstrip("/") == novel_path:
                continue
            slug = unquote(urlparse(link).path.rstrip("/").split("/")[-1])
            title = _PREFIX_RE.sub("", str(item.get("title") or "").strip())
            vol_match = _VOLUME_SLUG_RE.search(slug) or _VOLUME_TITLE_RE.search(title)
            num_match = _CHAPTER_SLUG_RE.search(slug) or _CHAPTER_TITLE_RE.search(title)
            lower_slug = slug.lower()
            if "ilustra" in lower_slug:
                kind = "illustration"
            elif "prologo" in lower_slug:
                kind = "prologue"
            elif "posfacio" in lower_slug or "epilogo" in lower_slug:
                kind = "epilogue"
            else:
                kind = "main"
            fixed_link = "https://" + link[7:] if link.startswith("http://") else link
            parsed.append(
                {
                    "index": index,
                    "url": self.absolute_url(fixed_link, page_url=novel.url),
                    "title": title,
                    "volume": int(vol_match.group(1)) if vol_match else None,
                    "number": int(num_match.group(1)) if num_match else 0,
                    "kind": kind,
                }
            )

        current_volume: Optional[int] = None
        for entry in parsed:
            if entry["volume"] is not None:
                current_volume = entry["volume"]
            elif current_volume is not None:
                entry["volume"] = current_volume
        parsed.sort(
            key=lambda e: (
                e["volume"] is None,
                e["volume"] or 0,
                _KIND_BAND.get(str(e["kind"]), 2),
                int(e["number"]),
                int(e["index"]),
            )
        )

        volumes: Dict[int, str] = {}
        seen_urls = set()
        for entry in parsed:
            url = str(entry["url"])
            if url in seen_urls:
                continue
            seen_urls.add(url)
            volume = entry["volume"]
            vol_id = volume if isinstance(volume, int) else None
            if isinstance(vol_id, int):
                volumes.setdefault(vol_id, f"Volume {vol_id}")
            novel.add_chapter(
                title=str(entry["title"]),
                url=url,
                volume=vol_id,
            )
        if volumes:
            novel.volumes = [Volume(id=vid, title=volumes[vid]) for vid in sorted(volumes)]
        logger.info("Found %d chapters", len(novel.chapters))

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"Locked chapter: {chapter.url}")
        if body.select_one("form.post-password-form"):
            raise LNException(f"Locked chapter: {chapter.url}")

        for bad in body.select(
            "script, style, iframe, form, ins, hr, "
            ".rmp-widgets-container, .post-views, .axn-related-recommendations"
        ):
            bad.decompose()
        for tag in body.find_all(True):
            classes = str(tag.get("class") or "").split()
            if any(c.startswith("advads") for c in classes):
                tag.decompose()
        for child in list(body.children):
            classes = str(child.get("class") or "").split()
            if "wp-block-essential-blocks-breadcrumbs" in classes:
                child.decompose()
            elif child.get_text(" ", strip=True).startswith("Tradução feita por fãs"):
                child.decompose()
        for child in body.children:
            if child.name in ("p", "figure", "blockquote", "ul", "ol", "img"):
                break
            if child.name in ("h2", "h3", "h4"):
                child.decompose()

        if not body.get_text(strip=True):
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
