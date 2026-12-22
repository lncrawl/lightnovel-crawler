"""Generic Wikimedia Wikisource crawler (MediaWiki API).

Public-domain texts from the language Wikisource editions. A "work" is a wiki
page; its chapters are usually subpages (``Work/Chapter 1``) listed on the work
page, otherwise the single page is one chapter. Everything is read through the
stable ``/w/api.php`` endpoints.

The language comes from the edition's host subdomain, mapped per novel.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple, cast
from urllib.parse import quote, unquote, urlencode, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

# Host subdomain -> language; also the explicit base_url list so the lazy host
# index maps each edition to this file without importing every source.
WIKISOURCE_LANGS = [
    "ml",
    "mr",
    "te",
    "kn",
    "gu",
    "or",
    "as",
    "pa",
    "ta",
    "bn",
    "hi",
    "ur",
    "fa",
    "ne",
]

# ``|key = value`` within a template call, stopping at the next template
# parameter. Only spaces/tabs may follow ``=`` before the value, otherwise an
# empty parameter would swallow the next line. Parameters written on one line
# (``| translator = | section = ...``) end at the next ``| key =`` or ``}}``.
# A value may contain a balanced nested template (``{{nowrap|bar}}``), which is
# consumed whole so its ``}}`` does not end the value.
_PARAM_RE = re.compile(
    r"\|\s*([^=\n|]+?)[ \t]*=[ \t]*"
    r"((?:\{\{(?:[^{}]|\{\{[^{}]*\}\})*\}\}|[^{}]|\{(?!\{)|\}(?!\}))*?)[ \t]*"
    r"(?=\n\s*[|}]|\s*\|\s*[^=\n|{}\[\]]+?[ \t]*=|\s*\}\}|$)",
    re.DOTALL,
)
_HTML_RE = re.compile(r"<[^>]+>")


class WikisourceCrawler(CrawlerTemplate):
    base_url = [
        "https://ml.wikisource.org/",
        "https://mr.wikisource.org/",
        "https://te.wikisource.org/",
        "https://kn.wikisource.org/",
        "https://gu.wikisource.org/",
        "https://or.wikisource.org/",
        "https://as.wikisource.org/",
        "https://pa.wikisource.org/",
        "https://ta.wikisource.org/",
        "https://bn.wikisource.org/",
        "https://hi.wikisource.org/",
        "https://ur.wikisource.org/",
        "https://fa.wikisource.org/",
        "https://ne.wikisource.org/",
        # Multilingual hub (also carries the Sinhala texts).
        "https://wikisource.org/",
    ]
    language = "multi"
    can_search = True
    request_rate_limit = 2

    api_path = "w/api.php"
    article_path = "wiki/"

    # Template parameters carrying the same meaning across editions. Matching
    # is exact (case-insensitive).
    FIELD_ALIASES: Dict[str, Any] = {
        "title": [
            "title",
            "नाम",
            "శీర్షిక",
            "ശീർഷകം",
            "শিরোনাম",
            "શીર્ષક",
            "ଶୀର୍ଷକ",
            "தலைப்பு",
            "शीर्षक",
            "عنوان",
            "سرخی",
        ],
        "author": [
            "author",
            "रचनाकार",
            "लेखक",
            "రచయిత",
            "രചയിതാവ്",
            "লেখক",
            "લેખક",
            "ଲେଖକ",
            "ஆசிரியர்",
            "مصنف",
        ],
        "translator": ["translator", "अनुवाद", "अनुवादक", "అనువాదం", "অনুবাদ", "ترجمہ"],
        "publisher": ["publisher", "प्रकाशक", "প্রকাশক", "પ્રકાશક", "ప్రచురణకర్త", "ناشر"],
        "genre": ["genre"],
        "year": ["year", "वर्ष", "సంవత్సరం", "বছর", "વર્ષ", "سال"],
        "image": ["image", "चित्र", "চিত্র", "ચિત્ર", "ଚିତ୍ର", "تصویر"],
        "notes": ["notes", "विविध", "विवरण", "వివరములు", "টীকা", "نوٹ"],
    }

    # Stripped before reading the work page's chapter links.
    _toc_bad_css = [
        ".headertemplate",
        ".header_notes",
        ".toccolours",
        ".mw-editsection",
        ".noprint",
        ".catlinks",
    ]
    # Stripped from a chapter body before extraction.
    body_bad_css = [
        ".headertemplate",
        ".header_notes",
        ".toccolours",
        ".mw-editsection",
        ".noprint",
        ".catlinks",
        ".ws-noexport",
        "sup.reference",
        "table.navbox",
    ]

    # -- url / language helpers --------------------------------------- #

    def _detect_language(self) -> str:
        host = (urlparse(self.scraper.origin).hostname or "").lower()
        if host.endswith(".wikisource.org"):
            return host.split(".")[0]
        if host in ("wikisource.org", "www.wikisource.org"):
            return "si"
        return ""

    def _site(self) -> str:
        origin = self.scraper.origin
        return origin if origin.endswith("/") else origin + "/"

    def _api(self, params: Dict[str, str]) -> Dict[str, Any]:
        query = dict(params)
        query["format"] = "json"
        url = self._site() + self.api_path + "?" + urlencode(query)
        return cast(Dict[str, Any], self.scraper.get_json(url))

    def _page_url(self, title: str) -> str:
        slug = quote(title.strip().replace(" ", "_"), safe="/_")
        return self._site() + self.article_path + slug

    def _title_from_url(self, url: str) -> str:
        path = unquote(urlparse(url).path)
        site_path = urlparse(self._site()).path or "/"
        if path.startswith(site_path):
            path = path[len(site_path) :]
        if self.article_path and path.startswith(self.article_path):
            path = path[len(self.article_path) :]
        return path.replace("_", " ").strip("/")

    # -- template / wikitext helpers ---------------------------------- #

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

    # -- chapter discovery hooks -------------------------------------- #

    def _is_chapter(self, title: str, page: str) -> bool:
        return title.startswith(page + "/")

    def _chapter_entries(self, page: str, soup: PageSoup) -> List[Tuple[str, str]]:
        """Ordered ``(title, label)`` chapter links from the work page."""
        body = soup.select_one(".mw-parser-output") or soup
        for selector in self._toc_bad_css:
            for tag in body.select(selector):
                tag.decompose()

        found: Dict[str, str] = {}
        for anchor in body.select("a[title]"):
            if "index.php" in (anchor.get("href") or ""):
                continue
            title = str(anchor.get("title") or "").strip().replace("_", " ")
            if not title or ":" in title or title == page:
                continue
            if self._is_chapter(title, page) and title not in found:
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
        return [
            (item["title"], item["title"].rsplit("/", 1)[-1])
            for item in data.get("query", {}).get("allpages", [])
        ]

    # -- search -------------------------------------------------------- #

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
        return [
            SearchResult(
                title=item["title"],
                url=self._page_url(item["title"]),
                info=_HTML_RE.sub("", item.get("snippet", "")).strip(),
            )
            for item in data.get("query", {}).get("search", [])
        ]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = self._detect_language() or novel.language or self.language

        page = self._title_from_url(novel.url)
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
        html_text = parsed.get("text", {}).get("*", "")
        wikitext = parsed.get("wikitext", {}).get("*", "")
        params = self._parse_params(wikitext)

        novel.title = self._field(params, "title") or page

        author = self._field(params, "author")
        if not author and " / " in page:
            author = page.split(" / ")[-1]  # "Work / Author" naming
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
        novel.status = NovelStatus.completed.value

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

        soup = (
            self.scraper.make_soup(html_text)
            if html_text
            else self.scraper.make_soup("<div></div>")
        )
        entries = self._chapter_entries(page, soup) or self._subpages(page)

        volume = Volume(id=1, title="Volume 1")
        novel.volumes.append(volume)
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
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def _file_url(self, name: str) -> Optional[str]:
        data = self._api(
            {
                "action": "query",
                "titles": "File:" + name,
                "prop": "imageinfo",
                "iiprop": "url",
            }
        )
        for page in data.get("query", {}).get("pages", {}).values():
            info = page.get("imageinfo")
            if info:
                return cast(Optional[str], info[0].get("url"))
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
        titles: List[str] = []
        for entry in data.get("query", {}).get("pages", {}).values():
            for redirect in entry.get("redirects", []):
                title = redirect.get("title")
                if title and title not in titles:
                    titles.append(title)
        return titles

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        title = self._title_from_url(chapter.url)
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

        soup = self.scraper.make_soup(parsed.get("text", {}).get("*", ""))
        body = soup.select_one(".mw-parser-output") or soup
        for selector in self.body_bad_css:
            for tag in body.select(selector):
                tag.decompose()
        chapter.body = self.cleaner.extract_contents(body)
