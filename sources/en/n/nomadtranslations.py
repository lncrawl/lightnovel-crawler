"""nomad-translations.com: self-hosted WordPress, English fan translations.

Catalog: the "novel list" page (/novel-list-2/, paginated with ?query-0-page=N).
Each entry is a novel page whose h2 heading names it. The WordPress categories
are status buckets (Completed / Ongoing / Future), not novels, so they are not
used for the catalog; they give the status when a novel page has no status line.

Novel page: a "Nomad translation - <status>" line, the blurb, and the chapter
links (under the novel's URL, or in a folder whose name differs from it; each
chapter URL ends in "chapter-N"). Chapters are read in page order; each chapter
page's body is the article content.
"""

import re
from typing import Dict, List, Optional
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

_LIST = "https://nomad-translations.com/novel-list-2/"
_MAX_LIST_PAGES = 10
_STATUS = re.compile(r"Nomad translation\s*[–-]\s*(\w+)", re.IGNORECASE)
_NAV_TEXT = re.compile(r"^(next|prev(ious)?|next page.*|→|←)$", re.IGNORECASE)
# Footer lines of a chapter page: 'Next: X ->', 'X Contents Page', 'Leave a Reply'.
_FOOTER = re.compile(
    r"^(←\s*)?(Previous|Prev|Next)\b.*|.*Contents Page$|^Leave a Reply", re.IGNORECASE
)
# The comment block under a chapter: 'One response to "..."', '2 responses to "..."'.
_COMMENTS = re.compile(r"^(One|\d+) responses? to\b", re.IGNORECASE)
_CHAPTER_URL = re.compile(r"chapter-\d", re.IGNORECASE)
_API = "https://nomad-translations.com/wp-json/wp/v2"


def _status(word: str) -> str:
    w = word.lower()
    if w.startswith("complet"):
        return NovelStatus.completed.value
    if w.startswith(("ongoing", "current")):
        return NovelStatus.ongoing.value
    if w.startswith("hiatus"):
        return NovelStatus.hiatus.value
    return NovelStatus.unknown.value


class NomadTranslationsCrawler(SoupTemplate):
    base_url = ["https://nomad-translations.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    novel_title_selector = "h1.entry-title, h1"
    novel_cover_selector = 'meta[property="og:image"]'

    def initialize(self) -> None:
        self._novel_cache: Optional[List[SearchResult]] = None

    def _novels(self) -> List[SearchResult]:
        if self._novel_cache is not None:
            return self._novel_cache
        host = urlparse(self.scraper.origin).netloc
        out: Dict[str, str] = {}
        for page in range(1, _MAX_LIST_PAGES + 1):
            url = _LIST if page == 1 else f"{_LIST}?query-0-page={page}"
            soup = self.scraper.get_soup(url)
            container = soup.select_one("div.entry-content") or soup.select_one("main") or soup
            before = len(out)
            for a in container.select("a[href]"):
                parsed = urlparse(str(a.get("href")))
                if parsed.netloc and parsed.netloc != host:
                    continue
                segs = [s for s in parsed.path.split("/") if s]
                if len(segs) != 1 or segs[0] in ("novel-list-2", "category", "tag", "page"):
                    continue
                full = f"https://{host}/{segs[0]}/"
                title = " ".join(a.get_text(" ", strip=True).split()) if a.closest("h2, h3") else ""
                if full not in out or (title and not out[full]):
                    out[full] = title
            if len(out) == before:
                break
        rows: List[SearchResult] = []
        for url, title in out.items():
            if not title:
                title = url.rstrip("/").split("/")[-1].replace("-", " ").title()
            rows.append(SearchResult(title=title, url=url))
        self._novel_cache = rows
        return rows

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        return [r for r in self._novels() if all(t in r.title.lower() for t in terms)][:50]

    def build_novel_url(self, novel: Novel) -> str:
        url = self.absolute_url(novel.url).split("?")[0].split("#")[0]
        if not url.endswith("/"):
            url += "/"
        novel.url = url
        return url

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        soup = super().get_novel_soup(novel)
        if not soup.select_one("div.entry-content"):
            raise LNException(f"No novel page at {novel.url}")
        return soup

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one(self.novel_title_selector)
        novel.title = " ".join(h1.get_text(" ", strip=True).split()) if h1 else novel.url

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = ""

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = []

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one("div.entry-content")
        text = content.get_text(" ", strip=True) if content else ""
        match = _STATUS.search(text)
        novel.status = _status(match.group(1)) if match else NovelStatus.unknown.value
        if novel.status == NovelStatus.unknown.value:
            novel.status = self._bucket_status(self.absolute_url(novel.url))

    def _bucket_status(self, url: str) -> str:
        """Status from the WP category of the novel's post."""
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        try:
            posts = self.scraper.get_json(f"{_API}/posts?slug={slug}&_fields=categories")
            cats = self.scraper.get_json(f"{_API}/categories?per_page=100&_fields=id,name")
        except Exception:  # the bucket is optional
            return NovelStatus.unknown.value
        names = {c["id"]: c["name"] for c in cats}
        for cid in posts[0]["categories"] if posts else []:
            status = _status(names.get(cid, "").split(" ")[0])
            if status != NovelStatus.unknown.value:
                return status
        return NovelStatus.unknown.value

    def _synopsis(self, content: PageSoup) -> str:
        parts: List[str] = []
        for el in content.find_all(["p", "h3"]):
            if el.name == "h3":
                break
            text = " ".join(el.get_text(" ", strip=True).split())
            if len(text) >= 40 and not _STATUS.search(text):
                parts.append(text)
        return "\n".join(parts[:8])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one("div.entry-content")
        if content:
            novel.synopsis = self._synopsis(content)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one("div.entry-content")
        if not content:
            raise LNException(f"No novel page at {novel.url}")
        url = self.absolute_url(novel.url)
        host = urlparse(url).netloc
        base = urlparse(url).path.rstrip("/") + "/"
        titles: Dict[str, str] = {}
        for a in content.select("a[href]"):
            href = str(a.get("href") or "").split("?")[0].split("#")[0]
            parsed = urlparse(href)
            if parsed.netloc and parsed.netloc != host:
                continue
            path = parsed.path if parsed.path.endswith("/") else parsed.path + "/"
            last = path.rstrip("/").rsplit("/", 1)[-1]
            if path == base or "comment-page" in path:
                continue
            if not (path.startswith(base) or _CHAPTER_URL.search(last)):
                continue
            label = " ".join(a.get_text(" ", strip=True).split())
            full = f"https://{host}{path}"
            if (
                full not in titles
                or (titles[full] and _NAV_TEXT.match(titles[full]))
                or (label and not _NAV_TEXT.match(label) and not titles[full])
            ):
                titles[full] = label
        if not titles:
            raise LNException(f"No chapters on {url}")
        volume = novel.add_volume(id=1, title="Volume 1")
        for chapter_url, label in titles.items():
            if not label or _NAV_TEXT.match(label):
                label = chapter_url.rstrip("/").split("/")[-1].replace("-", " ").title()
            novel.add_chapter(url=chapter_url, title=label, volume=volume.id)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if not tag:
            raise LNException(f"No chapter body at {chapter.url}")
        for bad in tag.select("div.sharedaddy, .post-navigation, script, style"):
            bad.decompose()
        for el in tag.find_all(["div", "section"]):
            if _COMMENTS.match(" ".join(el.get_text(" ", strip=True).split())):
                el.decompose()
        for el in tag.find_all(["p", "div", "h3", "small"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if text and len(text) < 160 and _FOOTER.match(text):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(tag)
