"""j-garden.fr — French fan translations (WordPress, Blocksy/Elementor)."""

from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

META_CATEGORIES = {"actualite", "non-classe"}
PAGE_SLUG_OVERRIDES = {
    "y2": "classroom-of-the-elite-year-2-ln",
    "y3": "classroom-of-the-elite-year-3-ln",
    "hyouka": "classics-club-series",
    "orv": "orv-ln",
}

VOLUME_RE = re.compile(r"\b(?:T|V|Tome|Vol)\.?\s*(\d+(?:[.,]\d+)?)\b", re.IGNORECASE)
TITLE_PREFIX_RE = re.compile(
    r"^.*?\b(?:T|V|Tome|Vol)\.?\s*\d+(?:[.,]\d+)?\s*[–—:\-]?\s*", re.IGNORECASE
)
BLURB_END_RE = re.compile(
    r"^(?:Cliquez sur la couverture|(?:Tome|Livre|Volume|Vol\.?)\s*\d+)", re.IGNORECASE
)


def _words(slug: str) -> List[str]:
    return [w for w in slug.lower().split("-") if w]


def match_page_slug(cat_slug: str, page_slugs: List[str]) -> Optional[str]:
    if cat_slug in PAGE_SLUG_OVERRIDES:
        target = PAGE_SLUG_OVERRIDES[cat_slug]
        return target if target in page_slugs else None

    cat_words = _words(cat_slug)
    if not cat_words:
        return None
    count = len(cat_words)
    joined = "".join(cat_words)

    scored: List[Tuple[Tuple[int, int], str]] = []
    for page in page_slugs:
        words = _words(page)
        if not words:
            continue
        if page == cat_slug:
            key = (0, 0)
        elif any(words[i : i + count] == cat_words for i in range(len(words) - count + 1)):
            key = (1, len(words) - count)
        elif len(joined) >= 3 and joined == "".join(w[0] for w in words):
            key = (2, len(words))
        elif any("".join(words[i:]).startswith(joined) for i in range(len(words))):
            key = (3, len(words))
        else:
            continue
        scored.append((key, page))

    if not scored:
        return None
    best = min(key for key, _ in scored)
    winners = [page for key, page in scored if key == best]
    return winners[0] if len(winners) == 1 else None


def _blurb(lines: List[str]) -> str:
    for i, line in enumerate(lines):
        if line.startswith("Adaptation Anime"):
            rest = lines[i + 1 :]
            if rest and len(rest[0]) < 40:
                rest = rest[1:]
            blurb: List[str] = []
            for text in rest:
                if BLURB_END_RE.match(text):
                    break
                if len(text) > 1:
                    blurb.append(text)
            return "\n".join(blurb)
    return ""


class JgardenCrawler(CrawlerTemplate):
    base_url = "https://j-garden.fr/"
    language = "fr"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._page_slug_cache: Optional[List[str]] = None

    def _origin(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_url(self, slug: str) -> str:
        return f"{self._origin()}category/{slug}/"

    def _api(self, path: str, **params: Any) -> Any:
        query = urlencode(params)
        return self.scraper.get_json(f"{self._origin()}wp-json/wp/v2/{path}?{query}")

    def _series_page_slugs(self) -> List[str]:
        if self._page_slug_cache is None:
            slugs: List[str] = []
            page = 1
            while True:
                response = self.scraper.get(
                    f"{self._origin()}wp-json/wp/v2/pages?per_page=100&page={page}&_fields=slug"
                )
                slugs.extend(unquote(p.get("slug") or "") for p in response.json())
                if page >= int(response.headers.get("X-WP-TotalPages") or 1):
                    break
                page += 1
            self._page_slug_cache = slugs
        return self._page_slug_cache

    def _clean_title(self, title: str) -> str:
        title = unescape(title).strip()
        stripped = TITLE_PREFIX_RE.sub("", title, count=1).strip()
        return stripped or title

    def search(self, query: str) -> Iterable[SearchResult]:
        cats = self._api("categories", search=query, per_page=50, _fields="name,slug,count")
        return [
            SearchResult(
                title=unescape(cat["name"]).strip(),
                url=self._novel_url(cat["slug"]),
            )
            for cat in cats or []
            if cat.get("count", 0) > 0 and cat.get("slug") not in META_CATEGORIES
        ]

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = unquote(urlparse(self.absolute_url(novel.url)).path.rstrip("/").split("/")[-1])
        cats = self._api("categories", slug=slug, _fields="id,name,slug,description")
        if not cats:
            raise LNException(f"No novel category found for slug '{slug}'")
        cat = cats[0]
        cat_id = cat["id"]

        novel.title = unescape(cat["name"]).strip()
        novel.synopsis = self.scraper.make_soup(cat.get("description") or "").get_text(
            "\n", strip=True
        )

        page_slug = match_page_slug(cat["slug"], self._series_page_slugs())
        if page_slug:
            pages = self._api("pages", slug=page_slug, _fields="content")
            if pages:
                self._read_series_page(
                    self.scraper.make_soup(pages[0]["content"]["rendered"]), novel
                )
        else:
            logger.info("No series page found for category '%s'", cat["slug"])

        posts: List[Dict[str, Any]] = []
        page = 1
        while True:
            response = self.scraper.get(
                f"{self._origin()}wp-json/wp/v2/posts"
                f"?categories={cat_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,slug,title,link"
            )
            posts.extend(response.json())
            total_pages = int(response.headers.get("X-WP-TotalPages") or 1)
            if page >= total_pages:
                break
            page += 1

        entries: List[Tuple[float, str, str]] = []
        labels: Dict[float, str] = {}
        vol_key, vol_label = 1.0, "1"
        seen_urls = set()
        for post in posts:
            url = post["link"]
            if url in seen_urls:
                continue
            seen_urls.add(url)
            raw_title = unescape(post["title"]["rendered"]).strip()
            match = VOLUME_RE.search(raw_title)
            if match:
                vol_label = match.group(1)
                vol_key = float(vol_label.replace(",", "."))
            labels.setdefault(vol_key, vol_label)
            entries.append((vol_key, raw_title, url))

        ordered = sorted(labels)
        vol_ids = {key: i for i, key in enumerate(ordered, start=1)}
        for key in ordered:
            novel.add_volume(id=vol_ids[key], title=f"Tome {labels[key]}")
        for index, (key, raw_title, url) in enumerate(entries, start=1):
            novel.add_chapter(
                id=index,
                volume=vol_ids[key],
                title=self._clean_title(raw_title),
                url=self.absolute_url(url),
            )

    def _read_series_page(self, soup: PageSoup, novel: Novel) -> None:
        lines = [
            line.strip() for line in soup.get_text("\n", strip=True).split("\n") if line.strip()
        ]
        flat = " ".join(lines)
        match = re.search(r"Auteur\s*:\s*(.+?)\s+(?:📖|Nombre)", flat)
        if match:
            novel.author = match.group(1).strip()
        match = re.search(r"Genres?\s*:\s*(.+?)\s+(?:🧠|Thèmes|📺|Adaptation)", flat)
        if match:
            novel.tags = [
                genre.strip()
                for genre in re.split(r"\s[–-]\s|\s[–-]$|,", match.group(1))
                if genre.strip()
            ]
        blurb = _blurb(lines)
        if blurb:
            novel.synopsis = blurb
        cover = image_url(self, soup.select_one("img"))
        if cover:
            novel.cover_url = cover
        low = flat.lower()
        if "(terminé)" in low or "(termin" in low:
            novel.status = "Completed"
        elif "(en pause)" in low or "hiatus" in low:
            novel.status = "Hiatus"
        else:
            novel.status = "Ongoing"

    def download_chapter(self, chapter: Chapter) -> None:
        slug = unquote(urlparse(self.absolute_url(chapter.url)).path.rstrip("/").split("/")[-1])
        posts = self._api("posts", slug=slug, _fields="content")
        if not posts:
            raise LNException(f"Chapter not found: {chapter.url}")
        soup = self.scraper.make_soup(posts[0]["content"]["rendered"])
        for tag in soup.select("script, style, iframe, form, .sharedaddy, .wp-block-buttons"):
            tag.decompose()
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
