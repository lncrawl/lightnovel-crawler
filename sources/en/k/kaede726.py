"""kaede726.blogspot.com: Blogger blog of a translator (official light novels).

Page-based: each static page of the blog's pages feed that links to chapter posts is a
novel, with the linked posts as chapters (link text = chapter title, "Volume N" headings
= volumes). A page whose posts are already claimed by a larger page (a grab-bag or a
shared page) is dropped. Labels are not used: a novel is spread over several labels.
"""

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException

#: early-access teasers of Ko-fi / membership posts
_LOCKED_RE = re.compile(r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE)
#: credit and notice lines the blog adds under chapters ("Translation: X", "Reposts are ...")
_NAV_RE = re.compile(r"(?i:^[\s←→]*((previous|next) chapter[\s←→]*)+$)")
_CREDIT_RE = re.compile(
    r"(?i:^\s*(?:translation|scans provided by|editor)\s*:"
    r"|^\s*reposts are prohibited"
    r"|^\s*support the official release"
    r"|^\s*-{3,}\s*$)"
)
#: blurb-free text blocks: notices, author/illustrator/store lines, "All translations ..."
_LABEL_RE = re.compile(
    r"^\s*\*|\b(author|illustrator|where to buy):|^\s*(notice|translations?\b|all translations|volume \d|latest revision)",
    re.IGNORECASE,
)
_VOLUME_RE = re.compile(r"^Volume (\d+)$")


class KaedeCrawler(CrawlerTemplate):
    base_url = ["https://kaede726.blogspot.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content"

    def _home_url(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- catalog ------------------------------------------------------- #

    def _post_re(self) -> re.Pattern[str]:
        # the blog's own post permalinks, http or https (both occur in the page HTML)
        host = urlparse(self._home_url()).netloc
        return re.compile(r"^https?://" + re.escape(host) + r"/\d{4}/\d{2}/")

    def _chapters(self, root: PageSoup) -> Tuple[List[Tuple[int, str, str]], Dict[int, str]]:
        """((volume, title, url) of the chapter posts in page order, {volume: cover url})."""
        post = self._post_re()
        home_url = self._home_url()
        seen: set[str] = set()
        out: List[Tuple[int, str, str]] = []
        covers: Dict[int, str] = {}
        vol, headed = 1, False
        for el in root.find_all(True):
            if el.name == "img" and headed and el.get("src"):
                covers.setdefault(vol, re.sub(r"/s\d+(?:-c)?/", "/s1600/", str(el["src"])))
            elif el.name == "a":
                url = urljoin(home_url, str(el.get("href") or "")).split("#")[0]
                text = el.get_text(" ", strip=True)
                if text and url not in seen and post.match(url):
                    seen.add(url)
                    out.append((vol, text, url))
            elif el.string:
                match = _VOLUME_RE.match(el.string.strip())
                if match:
                    vol, headed = int(match.group(1)), True
        return out, covers

    def _novels(self) -> List[Dict[str, Any]]:
        """Pages that link to chapter posts, in feed order. Largest page first claims its posts;
        a smaller page sharing any of them is dropped."""
        data = self.scraper.get_json(
            f"{self._home_url()}feeds/pages/default?alt=json&max-results=500"
        )
        pages: List[Dict[str, Any]] = []
        for e in data.get("feed", {}).get("entry") or []:
            link = next(
                (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                None,
            )
            title = e.get("title", {}).get("$t", "").strip()
            root = self.scraper.make_soup(e.get("content", {}).get("$t", ""))
            chapters, covers = self._chapters(root)
            if link and title and chapters:
                pages.append(
                    {
                        "title": title,
                        "url": link,
                        "root": root,
                        "chapters": chapters,
                        "covers": covers,
                    }
                )
        keep: set[int] = set()
        claimed: set[str] = set()
        for i in sorted(range(len(pages)), key=lambda i: -len(pages[i]["chapters"])):
            urls = {c[2] for c in pages[i]["chapters"]}
            if not urls & claimed:
                keep.add(i)
                claimed |= urls
        return [n for i, n in enumerate(pages) if i in keep]

    def search(self, query: str) -> List[SearchResult]:
        words = query.lower().split()
        return [
            SearchResult(title=n["title"], url=n["url"], info=f"{len(n['chapters'])} chapters")
            for n in self._novels()
            if all(w in n["title"].lower() for w in words)
        ][:50]

    # -- novel --------------------------------------------------------- #

    def _info(self, root: PageSoup) -> Tuple[str, str]:
        """(author, synopsis) from the text blocks above the first chapter link."""
        post = re.compile(r"/\d{4}/\d{2}/")
        author, synopsis, skip = "", "", False
        for el in (root.body or root).contents:
            if not isinstance(el, str):
                if el.find("a", href=post):
                    break
                if el.name in ("h3", "h4"):
                    continue
                text = el.get_text(" ", strip=True)
            else:
                text = el.strip()
            if skip or not text:
                skip = False
                continue
            if text.lower() == "notice:":
                skip = True  # the notice paragraph after it is not the synopsis
                continue
            m = re.search(r"\bAuthor:\s*(.+?)(?=\s*(?:Illustrator:|Where to Buy:|\"|$))", text)
            if m and not author:
                author = m.group(1).strip()
            if _LABEL_RE.search(text):
                q = text.find('"')
                if q < 0:
                    continue
                text = text[q:]
            text = text.strip('"“”* ')
            if not synopsis and len(text) >= 40:
                synopsis = text
        return author, synopsis

    def read_novel(self, novel: Novel) -> None:
        want = novel.url.rstrip("/")
        novel_data = next((n for n in self._novels() if n["url"].rstrip("/") == want), None)
        if not novel_data:
            raise LNException(f"No novel page at {novel.url}")
        novel.title = novel_data["title"]
        novel.author, novel.synopsis = self._info(novel_data["root"])
        img = novel_data["root"].find("img", src=True)
        novel.cover_url = re.sub(r"/s\d+(?:-c)?/", "/s1600/", str(img["src"])) if img else ""
        for vol, text, url in novel_data["chapters"]:
            novel.add_chapter(
                title=text,
                url=self.absolute_url(url, self._home_url()),
                volume=vol,
            )
        for v in sorted({c[0] for c in novel_data["chapters"]}):
            novel.add_volume(
                id=v,
                title=f"Volume {v}",
                cover_url=novel_data["covers"].get(v),
            )
        # the translator's credit is only in the chapter tails, so read it from the first chapter
        first: Optional[PageSoup] = (
            self.scraper.get_soup(novel.chapters[0].url).select_one(self.body_selector)
            if novel.chapters
            else None
        )
        m = re.search(
            r"^\s*Translation:\s*(\S.*?)\s*$",
            first.get_text("\n") if first else "",
            re.MULTILINE,
        )
        if m:
            novel.translators = [m.group(1)]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_RE.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for el in list(body.find_all(["p", "div"])):
            if el.find(["p", "div"]):
                continue
            text = el.get_text(" ", strip=True)
            if _NAV_RE.search(text) or _CREDIT_RE.search(text):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
