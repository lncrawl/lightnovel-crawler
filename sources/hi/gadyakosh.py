"""Gadya Kosh (https://www.gadyakosh.org/gk/), a Hindi public-domain prose wiki."""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

SITE = "https://www.gadyakosh.org/gk/"
API_PATH = "api.php"
ARTICLE_PATH = ""

_PARAM_RE = re.compile(
    r"\|\s*([^=\n|]+?)[ \t]*=[ \t]*"
    r"((?:\{\{(?:[^{}]|\{\{[^{}]*\}\})*\}\}|[^{}]|\{(?!\{)|\}(?!\}))*?)[ \t]*"
    r"(?=\n\s*[|}]|\s*\|\s*[^=\n|{}\[\]]+?[ \t]*=|\s*\}\}|$)",
    re.DOTALL,
)
_HTML_RE = re.compile(r"<[^>]+>")
_TOC_BAD_CSS = [
    ".headertemplate",
    ".header_notes",
    ".toccolours",
    ".mw-editsection",
    ".noprint",
    ".catlinks",
]
_BODY_BAD_CSS = [
    ".headertemplate",
    ".header_notes",
    ".toccolours",
    ".mw-editsection",
    ".noprint",
    ".catlinks",
    ".ws-noexport",
    "sup.reference",
    "table.navbox",
    "#gkrachna",
    "#gk-article-cust-heading-div",
]


class GadyaKoshCrawler(CrawlerTemplate):
    base_url = ["https://www.gadyakosh.org/gk/"]
    language = "hi"
    can_search = True
    request_rate_limit = 2

    type_tags = {"लेख"}

    FIELD_ALIASES: Dict[str, List[str]] = {
        "title": [
            "title",
            "नाम",
            "शीर्षक",
        ],
        "author": ["author", "रचनाकार", "लेखक"],
        "translator": ["translator", "अनुवाद", "अनुवादक"],
        "publisher": ["publisher", "प्रकाशक"],
        "genre": ["genre"],
        "year": ["year", "वर्ष"],
        "image": ["image", "चित्र"],
        "notes": ["notes", "विविध", "विवरण"],
    }

    def _api(self, params: Dict[str, Any]) -> Dict[str, Any]:
        query = dict(params)
        query["format"] = "json"
        url = SITE + API_PATH + "?" + urlencode(query)
        data = self.scraper.get_json(url)
        return data if isinstance(data, dict) else {}

    def _page_url(self, title: str) -> str:
        slug = quote(title.strip().replace(" ", "_"), safe="/_")
        return SITE + ARTICLE_PATH + slug

    def _title_from_url(self, url: str) -> str:
        path = unquote(urlparse(url).path)
        site_path = urlparse(SITE).path or "/"
        path = path.removeprefix(site_path)
        if ARTICLE_PATH and path.startswith(ARTICLE_PATH):
            path = path[len(ARTICLE_PATH) :]
        return path.replace("_", " ").strip("/")

    @staticmethod
    def _parse_params(wikitext: str) -> Dict[str, str]:
        return {
            match.group(1).strip(): match.group(2).strip()
            for match in _PARAM_RE.finditer(wikitext or "")
        }

    @staticmethod
    def _plain(text: str) -> str:
        text = re.sub(r"\[\[[^\]|]*\|([^\]]*)\]\]", r"\1", text or "")
        text = re.sub(r"\[\[([^\]]*)\]\]", r"\1", text)
        text = re.sub(r"\{\{[^}]*\}\}", "", text)
        text = re.sub(r"'{2,}", "", text)
        return re.sub(r"\s+", " ", text).strip()

    def _field(self, params: Dict[str, str], field: str) -> str:
        aliases = {a.lower() for a in self.FIELD_ALIASES.get(field, [])}
        for key, value in params.items():
            if key.lower() in aliases:
                text = self._plain(value)
                if text and text != "--":
                    return text
        return ""

    def _chapter_entries(self, page: str, soup: Any) -> List[Tuple[str, str]]:
        body = soup.select_one(".mw-parser-output") or soup
        for selector in _TOC_BAD_CSS:
            body.decompose(selector)
        found: Dict[str, str] = {}
        for anchor in body.select("a[title]"):
            if "index.php" in (anchor.get("href") or ""):
                continue
            title = (str(anchor.get("title") or "")).strip().replace("_", " ")
            if not title or ":" in title or title == page:
                continue
            if title.startswith(page + "/") and title not in found:
                found[title] = anchor.get_text(" ", strip=True).replace("_", " ").strip()
        return list(found.items())

    def _subpages(self, page: str) -> List[Tuple[str, str]]:
        data = self._api(
            {
                "action": "query",
                "list": "allpages",
                "apprefix": page + "/",
                "apnamespace": "0",
                "aplimit": "500",
            }
        )
        query = data.get("query") or {}
        return [
            (item["title"], item["title"].rsplit("/", 1)[-1]) for item in query.get("allpages", [])
        ]

    def _file_url(self, name: str) -> Optional[str]:
        data = self._api(
            {
                "action": "query",
                "titles": "File:" + name,
                "prop": "imageinfo",
                "iiprop": "url",
            }
        )
        pages = (data.get("query") or {}).get("pages") or {}
        for page in pages.values():
            info = page.get("imageinfo")
            if info and info[0].get("url"):
                return str(info[0]["url"])
        return None

    def _redirects(self, page: str) -> List[str]:
        data = self._api(
            {
                "action": "query",
                "titles": page,
                "prop": "redirects",
                "rdlimit": "20",
            }
        )
        pages = (data.get("query") or {}).get("pages") or {}
        titles: List[str] = []
        for entry in pages.values():
            for redirect in entry.get("redirects", []):
                title = redirect.get("title")
                if title and title not in titles:
                    titles.append(title)
        return titles

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self._api(
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": "10",
                "srnamespace": "0",
            }
        )
        query_data = data.get("query") or {}
        return [
            SearchResult(
                title=item["title"],
                url=self._page_url(item["title"]),
                info=_HTML_RE.sub("", item.get("snippet", "")).strip(),
            )
            for item in query_data.get("search", [])
        ]

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        page = self._title_from_url(self.absolute_url(novel.url))
        if not page:
            raise LNException(f"Cannot read a page title from {novel.url}")

        parsed = self._api(
            {
                "action": "parse",
                "page": page,
                "prop": "text|wikitext|categories|displaytitle",
                "redirects": "1",
            }
        ).get("parse")
        if not parsed:
            raise LNException(f"MediaWiki page not found: {page}")

        page = parsed.get("title") or page
        html = (parsed.get("text") or {}).get("*", "")
        wikitext = (parsed.get("wikitext") or {}).get("*", "")
        params = self._parse_params(wikitext)

        novel.title = self._field(params, "title") or page

        author = self._field(params, "author")
        if not author and " / " in page:
            author = page.split(" / ")[-1]
        annotation = re.search(
            r"(?:अनुवाद|అనువాదం|translator)\s*[:：]\s*([^)）\n|}]+)",
            author + "\n" + wikitext,
        )
        if annotation:
            translator = self._field(params, "translator")
            extra = annotation.group(1).strip()
            novel.translators = [
                x.strip() for x in (translator + ", " + extra).split(",") if x.strip()
            ]
            author = re.split(r"[（(]", author)[0].strip()
        else:
            translator = self._field(params, "translator")
            if translator:
                novel.translators = [x.strip() for x in translator.split(",") if x.strip()]
        novel.author = author

        novel.original_publisher = self._field(params, "publisher")
        novel.synopsis = self._field(params, "notes")
        novel.status = "Completed"

        categories = [(c.get("*") or "").replace("_", " ") for c in parsed.get("categories", [])]
        novel.genres = [
            name
            for name in categories
            if name and "wikisource" not in name.lower() and "template" not in name.lower()
        ]
        novel.tags = list(novel.genres)

        cover = self._field(params, "image")
        if cover:
            novel.cover_url = self._file_url(cover) or ""

        try:
            novel.alternative_titles = self._redirects(page)
        except Exception as error:
            logger.debug("Could not read redirects for %s: %s", page, error)

        soup = self.scraper.make_soup(html) if html else self.scraper.make_soup("<div></div>")
        entries = self._chapter_entries(page, soup) or self._subpages(page)

        volume = novel.add_volume(title="Volume 1")
        if entries:
            for title, label in entries:
                novel.add_chapter(
                    title=label or title,
                    url=self._page_url(title),
                    volume=volume.id,
                )
        else:
            novel.add_chapter(
                title=novel.title,
                url=self._page_url(page),
                volume=volume.id,
            )

        novel.title = novel.title.split(" / ")[0].strip() or novel.title
        for chapter in novel.chapters:
            chapter.title = chapter.title.split(" / ")[0].strip() or chapter.title
        novel.genres = [g for g in novel.genres if g not in self.type_tags]
        novel.tags = list(novel.genres)
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        title = self._title_from_url(self.absolute_url(chapter.url))
        parsed = self._api(
            {
                "action": "parse",
                "page": title,
                "prop": "text",
                "redirects": "1",
            }
        ).get("parse")
        if not parsed:
            logger.warning("MediaWiki page not found: %s", title)
            chapter.body = ""
            return

        soup = self.scraper.make_soup((parsed.get("text") or {}).get("*", ""))
        body = soup.select_one(".mw-parser-output") or soup
        for selector in _BODY_BAD_CSS:
            body.decompose(selector)
        cleaned = self.cleaner.extract_contents(body)

        result = self.scraper.make_soup(cleaned)
        for meta in result.select("metadesc"):
            para = next(meta.parents("p"), None)
            meta.decompose()
            if para is not None and not para.get_text(strip=True):
                para.decompose()
        chapter.body = "".join(str(para) for para in result.find_all("p"))
