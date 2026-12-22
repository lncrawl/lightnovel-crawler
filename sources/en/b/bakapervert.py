import logging
import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException

_SKIP_PATH = re.compile(
    r"/(?:projects|links|gallery|about_me|comment-page|category|tag|page|feed)(?:/|$)|\?|#",
    re.IGNORECASE,
)
_NOT_CHAPTER = re.compile(r"illustrat|manga|\bgallery\b|\bpdf\b", re.IGNORECASE)
_AUTHOR = re.compile(r"Author\s*:\s*([^\n]{1,160})")
_NAV_TEXT = re.compile(r"^(share|bagikan|comments?|next|prev(ious)?)$", re.IGNORECASE)
# Navigation line of a chapter page: 'Prev Table of Content Next', 'Previous Table of Content Next'.
# Licensor promo under licensed novels (site-wide, not a novel).
_PROMO = re.compile(r"\bJ-Novel Club\b", re.IGNORECASE)
_NAV_LINE = re.compile(
    r"^(Prev(ious)?|Next|Table of Contents?|\|)(\s+(Prev(ious)?|Next|Table of Contents?|\|))*\s*$",
    re.IGNORECASE,
)

logger = logging.getLogger(__name__)


def _status(label: str) -> Optional[str]:
    t = label.lower()
    if "ongoing" in t:
        return NovelStatus.ongoing.value
    if "finished" in t or "complete" in t:
        return NovelStatus.completed.value
    if "hiatus" in t:
        return NovelStatus.hiatus.value
    return None


class BakaPervert(Crawler):
    base_url = "https://bakapervert.wordpress.com/"
    language = "en"
    has_mtl = False
    request_rate_limit = 1
    can_search = True

    def initialize(self) -> None:
        self._novel_cache: Optional[List[Tuple[str, str, str]]] = None

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- catalog ------------------------------------------------------- #

    def _novels(self) -> List[Tuple[str, str, str]]:
        """(title, url, status) of every novel listed in the site menu."""
        if self._novel_cache is not None:
            return self._novel_cache
        soup = self.scraper.get_soup(self._home())
        out: List[Tuple[str, str, str]] = []
        seen = set()
        for group in soup.select("div.menu-header > ul.menu > li"):
            label = group.find("a")
            if not label:
                continue
            status = _status(label.get_text(" ", strip=True))
            if not status:
                continue
            for a in group.select("ul.sub-menu a[href]"):
                title = " ".join(a.get_text(" ", strip=True).split())
                url = str(a.get("href") or "").split("?")[0].split("#")[0]
                if not title or re.match(r"^\[.*\]$", title) or url in seen:
                    continue
                seen.add(url)
                out.append((title, url, status))
        self._novel_cache = out
        return out

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        return [
            self._result(t, u, s)
            for t, u, s in self._novels()
            if all(x in t.lower() for x in terms)
        ][:50]

    @staticmethod
    def _result(title: str, url: str, status: str) -> SearchResult:
        return SearchResult(title=title, url=url, info=status)

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        url = novel.url.split("?")[0].split("#")[0]
        entry = next((n for n in self._novels() if n[1].rstrip("/") == url.rstrip("/")), None)
        soup = self.scraper.get_soup(url)
        content = soup.select_one("div.entry-content")
        if not content:
            raise LNException(f"No novel page at {url}")

        h1 = soup.select_one("h1.entry-title, h1")
        novel.title = entry[0] if entry else (h1.get_text(" ", strip=True) if h1 else "")
        novel.status = entry[2] if entry else NovelStatus.unknown.value

        m = _AUTHOR.search(content.get_text("\n", strip=True))
        if m:
            authors = [a.strip() for a in m.group(1).split(" / ") if a.strip()]
            novel.author = ", ".join(authors)

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "")

        novel.synopsis = self._synopsis(content)
        self._chapters_from(content, url, novel)

    def _synopsis(self, content: PageSoup) -> str:
        parts: List[str] = []
        for el in content.find_all(["h2", "p"]):
            if el.name == "h2" and parts:
                break
            if el.name != "p":
                continue
            t = " ".join(el.get_text(" ", strip=True).split())
            if _PROMO.search(t):
                break  # licensor promo closes the blurb; nothing after it belongs in it
            if len(t) >= 80 and not re.match(r"^(Author|Illustrator|Translat)", t, re.IGNORECASE):
                parts.append(t)
        return "\n".join(parts[:4])

    def _chapters_from(self, content: PageSoup, novel_url: str, novel: Novel) -> None:
        host = urlparse(self.scraper.origin).netloc
        novel_path = urlparse(novel_url).path.rstrip("/")
        index: Dict[str, int] = {}
        titles: Dict[str, str] = {}
        volume_of: Dict[str, int] = {}
        volume = 0
        new_volume = True  # a heading since the last chapter; the next chapter opens a volume
        for el in content.find_all(["h1", "h2", "h3", "h4", "a"]):
            if el.name != "a":
                new_volume = True
                continue
            href = str(el.get("href") or "")
            p = urlparse(href)
            if p.netloc and p.netloc != host:
                continue
            path = p.path.rstrip("/")
            if not path or path == novel_path or _SKIP_PATH.search(href):
                continue
            label = " ".join(el.get_text(" ", strip=True).split())
            if _NOT_CHAPTER.search(path) or _NOT_CHAPTER.search(label):
                continue
            full = f"https://{host}{path}/"
            if full not in index:
                if new_volume:
                    volume += 1
                    new_volume = False
                index[full] = len(index)
                volume_of[full] = volume
                titles[full] = label
            elif label and not _NAV_TEXT.match(label) and _NAV_TEXT.match(titles[full] or "x"):
                titles[full] = label
        if not index:
            raise LNException(f"No chapters on {novel_url}")
        for url, _ in sorted(index.items(), key=lambda kv: kv[1]):
            title = titles[url] or url.rstrip("/").split("/")[-1]
            novel.add_chapter(url=url, title=title, volume=volume_of[url])
        for v in sorted({volume_of[url] for url in index}):
            novel.add_volume(id=v)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if not tag:
            raise LNException(f"No chapter body at {chapter.url}")
        for bad in tag.select("div.sharedaddy, div#jp-post-flair, .post-navigation, script, style"):
            bad.decompose()
        for el in tag.find_all("p"):
            if _NAV_LINE.match(" ".join(el.get_text(" ", strip=True).split())):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(tag)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
