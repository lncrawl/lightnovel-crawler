"""oasistranslations.wordpress.com — Spanish fan translations."""

from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
import unicodedata
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API = "https://public-api.wordpress.com/wp/v2/sites/oasistranslations.wordpress.com/posts"
CHAPTER_RE = re.compile(
    r"^(?P<series>.+?)\s+(?:Volumen\s+(?P<vol>\d+(?:\.\d+)?)\s+)?"
    r"(?P<suffix>(?:Cap[ií]tulo|Parte)\b.*)$",
    re.IGNORECASE,
)
NON_NOVEL_RE = re.compile(r"\b(manga|manhwa|manhua|c[oó]mic)\b", re.IGNORECASE)
MAX_PAGES = 20
MAX_SEARCH_PAGES = 3
MAX_RESULTS = 50
FIELD_LABEL_RE = re.compile(
    r"\b(Título Alternativo|Título Japonés|Autor|Ilustrador|Género|Tipo"
    r"|Fecha de Publicación|Número de Volúmenes|Sinopsis)\s*:"
)
EDITIONS = {"Novela Ligera": "Light Novel"}


def _clean_title(raw: str) -> str:
    text = unescape(raw or "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _volume_id(label: Optional[str]) -> Optional[int]:
    if not label:
        return None
    whole, _, frac = label.partition(".")
    return int(whole) * 100 + (int(frac) if frac else 0)


def _ficha(text: str) -> Dict[str, str]:
    parts = FIELD_LABEL_RE.split(_clean_title(text))
    fields: Dict[str, str] = {}
    for label, value in zip(parts[1::2], parts[2::2]):
        fields.setdefault(label, value.strip())
    return fields


def _slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


class OasisTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://oasistranslations.wordpress.com/"]
    language = "es"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._series_index: Optional[Dict[str, Dict[str, Any]]] = None

    def _origin(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _series_url(self, slug: str) -> str:
        return f"{self._origin()}serie/{slug}/"

    def _fetch_posts(self, extra: str = "") -> List[Dict[str, Any]]:
        posts: List[Dict[str, Any]] = []
        page = 1
        while page <= MAX_PAGES:
            response = self.scraper.get(
                f"{API}?status=publish&order=asc&orderby=date&per_page=100"
                f"&page={page}&_fields=id,title,date,link{extra}"
            )
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            posts.extend(batch)
            total_pages = int(response.headers.get("X-WP-TotalPages") or 1)
            if page >= total_pages:
                break
            page += 1
        return posts

    def _build_series(self, posts: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        series: Dict[str, Dict[str, Any]] = {}
        for post in posts:
            title = _clean_title(post.get("title", {}).get("rendered", ""))
            match = CHAPTER_RE.match(title)
            if not match:
                continue
            name = match.group("series").strip()
            slug = _slugify(name)
            if not slug or NON_NOVEL_RE.search(name):
                continue
            entry = series.setdefault(slug, {"name": name, "slug": slug, "chapters": []})
            vol = _volume_id(match.group("vol"))
            entry["chapters"].append(
                {
                    "url": post["link"],
                    "title": match.group("suffix").strip(),
                    "vol": vol,
                    "vol_label": match.group("vol"),
                    "date": post.get("date") or "",
                }
            )
        return series

    def _get_index(self) -> Dict[str, Dict[str, Any]]:
        if self._series_index is None:
            self._series_index = self._build_series(self._fetch_posts())
        return self._series_index

    def search(self, query: str) -> Iterable[SearchResult]:
        posts: List[Dict[str, Any]] = []
        series: Dict[str, Dict[str, Any]] = {}
        for page in range(1, MAX_SEARCH_PAGES + 1):
            response = self.scraper.get(
                f"{API}?status=publish&per_page=100&page={page}"
                f"&_fields=id,title,date,link&search={quote_plus(query)}"
            )
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            posts.extend(batch)
            series = self._build_series(posts)
            total_pages = int(response.headers.get("X-WP-TotalPages") or 1)
            if len(series) >= MAX_RESULTS or page >= total_pages:
                break
        return [
            SearchResult(title=item["name"], url=self._series_url(slug))
            for slug, item in list(series.items())[:MAX_RESULTS]
        ]

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = unquote(urlparse(self.absolute_url(novel.url)).path.rstrip("/").split("/")[-1])
        entry = self._get_index().get(slug)
        if entry is None:
            raise LNException(f"No chapters found for series '{slug}'")

        novel.title = entry["name"]
        self._read_series_page(slug, novel)

        chapters = sorted(entry["chapters"], key=lambda c: c["date"])
        volume_titles: Dict[int, str] = {}
        current_vol: Optional[int] = None
        for idx, item in enumerate(chapters, start=1):
            vol = item.get("vol")
            if vol is not None:
                current_vol = int(vol)
                volume_titles.setdefault(current_vol, f"Volumen {item['vol_label']}")
            novel.add_chapter(
                id=idx,
                url=self.absolute_url(item["url"]),
                title=item["title"],
                volume=current_vol,
            )

        for vol_id in sorted(volume_titles):
            novel.add_volume(id=vol_id, title=volume_titles[vol_id])

    def _read_series_page(self, slug: str, novel: Novel) -> None:
        try:
            soup = self.scraper.get_soup(self._series_url(slug))
        except Exception as error:
            logger.warning("Series page for '%s' unavailable: %s", slug, error)
            return
        entry = soup.select_one(".entry-content")
        if not entry:
            return

        paras = entry.find_all("p", recursive=False)
        texts = [_clean_title(p.get_text(" ", strip=True)) for p in paras]
        ficha: Dict[str, str] = {}
        for text in texts:
            if re.search(r"\b(Autor|Género|Tipo|Número de Volúmenes)\s*:", text):
                ficha = _ficha(text)
                break

        synopsis: List[str] = []
        in_synopsis = False
        for para, text in zip(paras, texts):
            if not in_synopsis:
                match = re.match(r"Sinopsis\s*:?\s*(.*)$", text)
                if not match:
                    continue
                in_synopsis = True
                text = match.group(1)
            elif para.find("a") or text.startswith("Volumen"):
                break
            if text:
                synopsis.append(text)
        if not ficha and not synopsis:
            return
        novel.synopsis = "\n".join(synopsis)

        novel.author = ficha.get("Autor", "")
        novel.tags = [t.strip() for t in ficha.get("Género", "").split(",") if t.strip()]
        novel.alternative_titles = [
            ficha[k] for k in ("Título Alternativo", "Título Japonés") if ficha.get(k)
        ]
        if ficha.get("Tipo") in EDITIONS:
            novel.edition = EDITIONS[ficha["Tipo"]]

        volumes_field = ficha.get("Número de Volúmenes", "")
        if re.search(r"en progreso|en curso", volumes_field, re.IGNORECASE):
            novel.status = "Ongoing"
        elif re.search(r"complet|finaliz", volumes_field, re.IGNORECASE):
            novel.status = "Completed"
        elif re.search(r"en pausa", volumes_field, re.IGNORECASE):
            novel.status = "Hiatus"

        og_image = soup.select_one('meta[property="og:image"]')
        if og_image and og_image.get("content"):
            novel.cover_url = self.absolute_url(og_image.get("content"))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
