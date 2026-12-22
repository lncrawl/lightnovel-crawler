"""cyrisia.com — EPUB light-novel reader with an authenticated bookshelf.

One *series* maps to one novel. The site exposes each series as a page
(``/series/<name>``) listing one EPUB per volume; those EPUBs live behind
``/bibi-bookshelf/<series>/<volume>.epub`` and require a logged-in session.
Each EPUB volume becomes a :class:`~lncrawl.core.Volume`, and the chapters of
that volume are the EPUB's spine documents.

Login
-----
``GET /api/account/csrf`` returns ``{"csrf": ...}`` and sets ``cyrisia_csrf``;
``POST /api/account/login`` (JSON ``{"login": <email>, "password": <pwd>}``,
header ``x-csrf-token``) sets ``cyrisia_session``.
"""

import hashlib
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

from lncrawl.core import Novel, PageSoup, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.epub import EpubCrawler

logger = logging.getLogger(__name__)

_VOLUME_RE = re.compile(r"vol(?:ume)?\.?\s*(\d+)(?:\s*[-–]\s*(\d+))?", re.IGNORECASE)
_BRACKET_RE = re.compile(r"\[[^\]]*\]")
_EMOJI_RE = re.compile(
    "[\U0001f000-\U0001faff\u2190-\u21ff\u2600-\u27bf\u2b00-\u2bff\ufe0f\u200d]+"
)
_EDITIONS = {"skind-ln": "Light Novel", "skind-webnovel": "Web Novel"}


class CyrisiaCrawler(EpubCrawler):
    base_url = "https://cyrisia.com/"
    language = "en"
    can_login = True
    can_search = True

    def initialize(self) -> None:
        super().initialize()
        self._login_done = False

    # -- auth ---------------------------------------------------------- #

    def login(self, username_or_email: str, password_or_token: str) -> None:
        if not username_or_email or not password_or_token:
            raise LNException("Missing cyrisia credentials")
        home = self.scraper.origin.rstrip("/") + "/"
        csrf = ""
        try:
            csrf = (self.scraper.get_json(f"{home}api/account/csrf") or {}).get("csrf", "")
        except Exception as e:
            logger.debug(f"csrf fetch failed: {e}")
        headers = {"x-csrf-token": csrf} if csrf else {}
        data = self.scraper.post(
            f"{home}api/account/login",
            json={"login": username_or_email, "password": password_or_token},
            headers=headers,
        ).json()
        if not data.get("ok"):
            raise LNException(f"cyrisia login failed: {data}")
        self._login_done = True
        logger.info(f"Logged in to cyrisia as {(data.get('user') or {}).get('username')}")

    # -- search -------------------------------------------------------- #

    @staticmethod
    def _meta_terms(meta: Optional[Dict[str, Any]]) -> List[str]:
        if not meta:
            return []
        terms: List[str] = []
        for key in ("aliases", "romaji", "synonyms", "title_en", "title_ja"):
            value = meta.get(key)
            if isinstance(value, str):
                terms.extend(part.strip() for part in value.split(","))
            elif isinstance(value, (list, tuple)):
                terms.extend(str(part).strip() for part in value)
        for value in (meta.get("genres") or []) + (meta.get("tags") or []):
            terms.append(str(value))
        return [term.lower() for term in terms if term]

    @staticmethod
    def _is_mtl(meta: Optional[Dict[str, Any]]) -> bool:
        tags = (meta or {}).get("tags") or []
        return any(str(tag).strip().lower() == "mtl" for tag in tags)

    @classmethod
    def _search_rank(cls, name: str, meta: Optional[Dict[str, Any]], query: str) -> Optional[int]:
        query = query.lower()
        name_l = name.lower()
        terms = cls._meta_terms(meta)
        if name_l == query:
            return 0
        if query in terms:
            return 1
        if name_l.startswith(query):
            return 2
        if any(term.startswith(query) for term in terms):
            return 3
        if query in name_l or any(query in term for term in terms):
            return 4
        return None

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        home = self.scraper.origin.rstrip("/") + "/"

        metadata: Dict[str, Any] = {}
        try:
            data = self.scraper.get_json(f"{home}api/metadata-all")
            if isinstance(data, dict):
                metadata = data
        except Exception as e:
            logger.warning(f"cyrisia catalog fetch failed: {e}")

        counts: Dict[str, int] = {}
        try:
            shelf = self.scraper.get_json(f"{home}api/bookshelf") or []
            for item in shelf:
                name = (item.get("name") or "").strip()
                if name:
                    counts[name] = len(item.get("epubs") or [])
        except Exception as e:
            logger.debug(f"cyrisia bookshelf fetch failed: {e}")

        names = list(metadata.keys())
        names.extend(name for name in counts if name not in metadata)

        ranked: List[Tuple[int, str]] = []
        for name in names:
            if self._is_mtl(metadata.get(name)):
                continue
            rank = self._search_rank(name, metadata.get(name), query)
            if rank is not None:
                ranked.append((rank, name))
        ranked.sort(key=lambda item: (item[0], item[1].lower()))

        results: List[SearchResult] = []
        for _rank, name in ranked[:10]:
            count = counts.get(name)
            results.append(
                SearchResult(
                    title=name,
                    url=f"{home}series/{quote(name, safe='')}",
                    info=f"{count} volume(s)" if count is not None else "",
                )
            )
        return results

    # -- series parsing ------------------------------------------------ #

    def _series_name(self, url: str) -> str:
        parsed = urlparse(url)
        book = (parse_qs(parsed.query).get("book") or [""])[0]
        target = book or parsed.path
        match = re.search(r"/(?:series|read|bibi-bookshelf)/([^/]+)", target)
        if match:
            return unquote(match.group(1))
        segments = [unquote(s) for s in parsed.path.split("/") if s]
        return segments[-1] if segments else ""

    def _parse_series_meta(self, soup: PageSoup, novel: Novel) -> None:
        meta = soup.select_one('meta[property="og:title"]')
        if meta and meta.get("content"):
            novel.title = str(meta["content"]).strip()

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(cover["content"])

        kind = soup.select_one("div.sh-meta a.skind")
        if kind:
            for css_class in str(kind.get("class") or "").split():
                if css_class in _EDITIONS:
                    novel.edition = _EDITIONS[css_class]

        desc = soup.select_one("p.synopsis-trunc")
        if desc:
            novel.synopsis = self.cleaner.extract_contents(desc)
        if not novel.synopsis:
            meta = soup.select_one('meta[property="og:description"]')
            if meta and meta.get("content"):
                novel.synopsis = str(meta["content"]).strip()

    def _parse_series_catalog(self, novel: Novel, series_name: str) -> None:
        home = self.scraper.origin.rstrip("/") + "/"
        try:
            catalog = self.scraper.get_json(f"{home}api/metadata-all") or {}
        except Exception as e:
            logger.debug(f"cyrisia metadata fetch failed: {e}")
            return
        meta = catalog.get(series_name)
        if not isinstance(meta, dict):
            return

        tags: List[str] = []
        for key in ("genres", "tags"):
            for value in meta.get(key) or []:
                text = str(value).strip()
                if text and text not in tags:
                    tags.append(text)
        if self._is_mtl(meta):
            novel.is_mtl = True
        novel.tags = [tag for tag in tags if tag.lower() != "mtl"]

        titles: List[str] = []
        for key in ("title_en", "title_ja", "romaji", "synonyms", "aliases"):
            value = meta.get(key)
            if key in ("synonyms", "aliases") and isinstance(value, str):
                value = value.split(",")
            if isinstance(value, str):
                value = [value]
            for item in value or []:
                text = str(item).strip()
                if text and text != novel.title and text not in titles:
                    titles.append(text)
        novel.alternative_titles = titles

    def _parse_volumes(self, soup: PageSoup) -> List[Tuple[str, str]]:
        seen = set()
        volumes: List[Tuple[Any, str, str]] = []
        for node in soup.select("[data-epub-url]"):
            epub_url = self.absolute_url(node["data-epub-url"])
            if epub_url in seen:
                continue
            seen.add(epub_url)
            name = str(node.get("data-volume-name") or node.text).strip()
            volumes.append((node.get("data-idx"), name, epub_url))
        try:
            volumes.sort(key=lambda v: int(v[0]))
        except (TypeError, ValueError):
            pass
        return [(name, url) for _idx, name, url in volumes]

    @staticmethod
    def _volume_match(name: str) -> Any:
        matches = list(_VOLUME_RE.finditer(name or ""))
        return matches[-1] if matches else None

    @classmethod
    def _volume_number(cls, name: str) -> Optional[Tuple[int, int]]:
        match = cls._volume_match(name)
        if not match:
            return None
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        return first, abs(last - first)

    @classmethod
    def _dedupe_volumes(cls, volumes: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
        publisher_counts: Dict[str, int] = {}
        for name, _url in volumes:
            bracket = _BRACKET_RE.search(name or "")
            key = bracket.group(0).lower() if bracket else ""
            publisher_counts[key] = publisher_counts.get(key, 0) + 1

        chosen: Dict[int, Tuple[Tuple[int, int, int], int, str, str]] = {}
        unnumbered: List[Tuple[int, str, str]] = []
        for index, (name, url) in enumerate(volumes):
            number = cls._volume_number(name)
            if not number:
                unnumbered.append((index, name, url))
                continue
            num, span = number
            bracket = _BRACKET_RE.search(name or "")
            pub = bracket.group(0).lower() if bracket else ""
            rank = (span, -publisher_counts.get(pub, 0), index)
            if num not in chosen or rank < chosen[num][0]:
                chosen[num] = (rank, index, name, url)

        merged = unnumbered + [(index, name, url) for _r, index, name, url in chosen.values()]
        merged.sort(key=lambda item: item[0])
        return [(name, url) for _index, name, url in merged]

    def _volumes_from_catalog(self, series_name: str) -> List[Tuple[str, str]]:
        home = self.scraper.origin.rstrip("/") + "/"
        try:
            catalog = self.scraper.get_json(f"{home}api/bookshelf") or []
        except Exception:
            return []
        for item in catalog:
            if (item.get("name") or "").strip() == series_name:
                return [
                    (
                        ep.rsplit(".", 1)[0],
                        f"{home}bibi-bookshelf/{quote(series_name, safe='')}/{quote(ep, safe='')}",
                    )
                    for ep in item.get("epubs") or []
                ]
        return []

    @classmethod
    def _volume_title(cls, name: str, volume_id: int) -> str:
        match = cls._volume_match(name)
        if match:
            return f"Volume {int(match.group(1))}"
        cleaned = _BRACKET_RE.sub(" ", name or "")
        cleaned = _EMOJI_RE.sub(" ", cleaned)
        cleaned = re.sub(r"^\s*s\d+\s*", " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–_")
        return cleaned or f"Volume {volume_id}"

    # -- Crawler API --------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Light Novel"
        self._init_state()
        home = self.scraper.origin.rstrip("/") + "/"

        series_name = self._series_name(novel.url)
        if not series_name:
            raise LNException(f"Cannot determine cyrisia series from {novel.url!r}")

        soup = self.scraper.get_soup(f"{home}series/{quote(series_name, safe='')}")
        self._parse_series_meta(soup, novel)
        self._parse_series_catalog(novel, series_name)
        volumes = self._parse_volumes(soup) or self._volumes_from_catalog(series_name)
        volumes = self._dedupe_volumes(volumes)
        if not volumes:
            raise LNException(f"No EPUB volumes found for {series_name!r}")
        self._volume_urls = [url for _name, url in volumes]

        next_id = 1
        for index, (name, url) in enumerate(volumes, start=1):
            book_key = (
                "v" + hashlib.md5(url.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
            )
            self._volume_urls_by_key[book_key] = url
            book = self._ensure_book(book_key, url)
            if book is None:
                logger.warning(f"Skipping unreadable EPUB volume: {name}")
                continue
            self.apply_book_metadata(novel, book)
            cover_url = self.book_cover_url(book)
            chapters, next_id = self.build_book_chapters(book, volume_id=index, start_id=next_id)
            novel.chapters.extend(chapters)
            novel.volumes.append(
                Volume(id=index, title=self._volume_title(name, index), cover_url=cover_url)
            )

        if not novel.title:
            novel.title = series_name
