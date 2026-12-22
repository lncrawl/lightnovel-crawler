"""experimentaltranslations.com — human English translations of light and web novels.

WordPress.com-hosted blog, no REST API and no public search.
Each novel has a landing page (a table-of-contents post) whose entry content
links every chapter post in reading order, with "Volume N" / "Part N:"
headings where the site groups chapters. The novel landing pages are linked
from the project index pages (ongoing, finished, one-shots). Chapter bodies
are the post's ``.entry-content`` with previous/next links and the share/like
footer removed.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_INDEX_PAGES = [
    "ongoing/",
    "finished/",
    "oneshots/",
]
_INDEX_SLUG_RE = re.compile(
    r"^(ongoing|finished|oneshots?|one-?shots?|completed|hiatus)$", re.IGNORECASE
)
_MIN_CHAPTERS = 5
_VOLUME_RE = re.compile(r"^(volume|vol\.?|part|book)\s*\d+\b", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^(author|by|written by)\s*:\s*(.+)$", re.IGNORECASE)
_CHAPTER_LIKE_RE = re.compile(
    r"^\s*((chapter|ch\.?|episode|vol\.?|volume|part)\s*\d|\d+\s*[:.]"
    r"|(prologue|interlude|epilogue)\b)",
    re.IGNORECASE,
)
_CHAPTER_SLUG_RE = re.compile(r"ch(apter)?-?\d|episode|interlude|epilogue|prologue", re.IGNORECASE)
_NAV_RE = re.compile(
    r"^((previous|next)( (chapter|episode|post))?"
    r"|(chapter|episode)\s*\d+\s*[⊥|]\s*(chapter|episode)\s*\d+)$",
    re.IGNORECASE,
)
_NOT_NOVEL_FIRST = {
    "category",
    "tag",
    "author",
    "page",
    "feed",
    "wp-content",
    "wp-json",
    "wp-login.php",
    "comments",
    "contact",
    "about",
    "cart",
    "shop",
    "share",
    "will-work-for-food",
}
_REMOVE_CSS = (
    "script, style, iframe, form, ins, .sharedaddy, #jp-post-flair, "
    ".jetpack-likes-widget-wrapper, .sd-sharing, .post-navigation, "
    ".wp-block-post-navigation-link, .wp-block-post-navigation, "
    ".comments-area, .post-password-form"
)


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(text).replace("\xa0", " ")).strip()


class ExperimentalTranslationsCrawler(SoupTemplate):
    base_url = ["https://experimentaltranslations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None

    def _host(self) -> str:
        return urlparse(self.scraper.origin).netloc.lower().removeprefix("www.")

    def _index_urls(self) -> List[str]:
        urls = [urljoin(self.scraper.origin, p) for p in _INDEX_PAGES]
        soup = self.scraper.get_soup(self.scraper.origin)
        for a in soup.select("a[href]"):
            url = self._internal(str(a.get("href") or ""), self.scraper.origin)
            if url and _INDEX_SLUG_RE.match(urlparse(url).path.strip("/")) and url not in urls:
                urls.append(url)
        return urls

    def _internal(self, href: Optional[str], page_url: str) -> Optional[str]:
        if not href:
            return None
        url = urljoin(page_url, href.strip())
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return None
        if p.netloc.lower().removeprefix("www.") != self._host():
            return None
        if p.query or p.fragment:
            return None
        parts = [x for x in p.path.split("/") if x]
        if not parts or parts[0].lower() in _NOT_NOVEL_FIRST:
            return None
        return f"{p.scheme}://{p.netloc}/" + "/".join(parts) + "/"

    def _is_index(self, url: str) -> bool:
        path = urlparse(url).path.strip("/")
        return bool(_INDEX_SLUG_RE.match(path)) and "/" not in path

    @staticmethod
    def _content(soup: PageSoup) -> Optional[PageSoup]:
        return soup.select_one(".entry-content") or None

    def _walk_toc(self, root: PageSoup, page_url: str) -> Generator[Tuple[Any, ...], None, None]:
        if not root.tag:
            return
        for node in root.tag.descendants:
            if isinstance(node, NavigableString):
                if node.find_parent("a") is not None:
                    continue
                text = _clean_space(str(node))
                if text and len(text) < 90 and _VOLUME_RE.match(text):
                    yield ("volume", text)
            elif isinstance(node, Tag) and node.name == "a":
                url = self._internal(str(node.get("href") or ""), page_url)
                if url and not self._is_index(url):
                    yield ("chapter", url, _clean_space(node.get_text(" ")))

    def _landing_info(
        self, root: PageSoup, soup: PageSoup, page_url: str
    ) -> Tuple[str, str, List[str], str, str]:
        title = ""
        for h1 in soup.select("main h1") + root.find_all("h1"):
            title = _clean_space(h1.get_text(separator=" "))
            if title:
                break
        if not title:
            t = soup.select_one("title")
            if t:
                title = _clean_space(t.get_text(separator=" ")).split(" – ")[0]
        if not title:
            t = soup.select_one(".entry-title")
            title = _clean_space(t.get_text(separator=" ")) if t else ""
        title = re.sub(r"\s*~+\s*$", "", title).strip()

        author = ""
        alt_titles: List[str] = []
        synopsis: List[str] = []
        cover = ""
        for el in root.find_all(["p", "h1", "h2", "h3", "h4", "img"]):
            if el.name == "img":
                src = str(el.get("src") or "")
                if cover == "" and "/wp-content/uploads/" in src and "gravatar" not in src:
                    cover = image_url(self, el)
                continue
            text = _clean_space(el.get_text(separator=" "))
            if re.match(r"^table of contents$", text, re.IGNORECASE):
                break
            if any(self._internal(str(a.get("href") or ""), page_url) for a in el.find_all("a")):
                break
            if not text or text.startswith("http") or re.fullmatch(r"[―\-–—_ ]+", text):
                continue
            m = _AUTHOR_RE.match(text)
            if m:
                value = m.group(2)
                value = re.split(
                    r"\s+(?:twitter|website|patreon|ko-fi|blog)\s*:|https?://",
                    value,
                    flags=re.IGNORECASE,
                )[0]
                author = author or value.strip()
                continue
            if el.name == "p":
                synopsis.append(text)
            elif (
                el.name != "h1"
                and not re.match(r"^[\x00-\x7f]*$", text)
                and re.search(r"[^\W\d_]", text)
            ):
                alt_titles.append(text)
        return title, author, alt_titles, "\n\n".join(synopsis), cover

    def _chapters_from(
        self, root: PageSoup, page_url: str
    ) -> Tuple[List[Tuple[int, str, str]], List[str]]:
        headings: List[str] = []
        entries: List[Tuple[int, str, str]] = []
        seen = set()
        current = 0
        for item in self._walk_toc(root, page_url):
            if item[0] == "volume":
                headings.append(item[1])
                current = len(headings)
                continue
            _, url, text = item
            if url in seen:
                continue
            seen.add(url)
            entries.append((current, url, text))
        used = sorted({v for v, _, _ in entries if v})
        renumber = {old: new for new, old in enumerate(used, 1)}
        titles = [headings[v - 1] for v in used]
        return [(renumber.get(v, 0), u, t) for v, u, t in entries], titles

    def _candidates(self, soup: PageSoup, index_url: str) -> List[str]:
        out: List[str] = []
        for a in soup.select("a[href]"):
            url = self._internal(str(a.get("href") or ""), index_url)
            if not url or self._is_index(url) or url in out:
                continue
            path = urlparse(url).path
            slug = path.rstrip("/").split("/")[-1]
            if re.match(r"^/\d{4}/", path) and _CHAPTER_SLUG_RE.search(slug):
                continue
            if slug.endswith("-images"):
                continue
            if _CHAPTER_LIKE_RE.match(_clean_space(a.get_text(separator=" "))):
                continue
            out.append(url)
        return out

    def _build_catalog(self) -> List[Dict[str, Any]]:
        candidates: List[str] = []
        for index_url in self._index_urls():
            try:
                soup = self.scraper.get_soup(index_url)
            except Exception as e:
                raise LNException(f"Index page {index_url} failed: {e}") from e
            candidates += [u for u in self._candidates(soup, index_url) if u not in candidates]

        novels: List[Dict[str, Any]] = []
        failed = 0
        for url in candidates:
            try:
                soup = self.scraper.get_soup(url)
            except Exception as e:
                logger.warning("Landing page %s failed: %s", url, e)
                failed += 1
                continue
            root = self._content(soup)
            if not root:
                continue
            entries, _ = self._chapters_from(root, url)
            if len(entries) < _MIN_CHAPTERS:
                continue
            title, author, alt, _, _ = self._landing_info(root, soup, url)
            if not title:
                continue
            novels.append(
                {
                    "title": title,
                    "url": url,
                    "author": author,
                    "alt": alt,
                    "chapters": len(entries),
                }
            )
        if failed:
            raise LNException(f"{failed} landing page(s) failed; catalog not updated")
        if not novels:
            raise LNException("No novel landing pages found on the index pages")
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    @staticmethod
    def _record(rec: Dict[str, Any]) -> SearchResult:
        return SearchResult(title=rec["title"], url=rec["url"], info=f"{rec['chapters']} chapters")

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._catalog():
            hay = " ".join([rec["title"], rec.get("author") or ""] + rec.get("alt", [])).lower()
            if all(t in hay for t in terms):
                results.append(self._record(rec))
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        root = self._content(soup)
        if not root:
            raise LNException(f"No landing content at {novel.url}")

        title, author, alt, synopsis, cover = self._landing_info(root, soup, novel.url)
        if not title:
            raise LNException(f"No novel title at {novel.url}")
        novel.title = title
        novel.author = author
        novel.synopsis = synopsis
        novel.cover_url = cover
        novel.alternative_titles = alt

        entries, volume_titles = self._chapters_from(root, novel.url)
        if not entries:
            raise LNException(f"No chapter links on {novel.url}")

        novel.volumes = [Volume(id=i, title=t) for i, t in enumerate(volume_titles, 1)]
        for i, (vol, url, text) in enumerate(entries, 1):
            novel.chapters.append(Chapter(id=i, url=url, title=text, volume=vol or None))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        root = self._content(soup)
        if not root:
            raise LNException(f"No post content at {chapter.url}")
        if root.select_one("form.post-password-form, input[name=post_password]"):
            raise LNException(f"Password-protected post: {chapter.url}")

        for bad in root.select(_REMOVE_CSS):
            bad.decompose()

        if root.tag:
            for s in root.tag.find_all(string=re.compile(r"^\s*Share this:")):
                node = s.parent
                if node is None:
                    continue
                while node.parent is not None and node.parent is not root.tag:
                    node = node.parent
                    if node is None:
                        break
                if node is root.tag or node.parent is not root.tag:
                    break
                for sib in list(node.find_next_siblings()):
                    sib.decompose()
                node.decompose()
                break

        for el in root.find_all(["p", "div", "span", "h3", "h4"]):
            text = _clean_space(el.get_text(separator=" "))
            if len(text) < 60 and el.find("a") and _NAV_RE.match(text):
                el.decompose()

        for para in root.find_all("p"):
            text = para.get_text(separator=" ", strip=True)
            if re.fullmatch(r"https?://\S+|table of contents", text, re.IGNORECASE) or (
                not text and not para.find(["img", "iframe", "br"])
            ):
                para.decompose()

        chapter.body = self.cleaner.extract_contents(root)
