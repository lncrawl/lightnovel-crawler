"""Universal Novel (universalnovel.com) - WordPress (lightnovel theme), REST API.

Catalog = the site's own ``/series/`` index (paged with ``?page=N``). A novel is
a WP category with the same slug; its posts are the chapters. Index entries
without a category that has posts are not novels here and are not listed.
"""

from functools import cached_property
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.templates.wpcategory import WpCategoryTemplate

_MAX_INDEX_PAGES = 40
_NOT_NOVELS = {"feed", "list-mode"}
_HEADING_RE = re.compile(r"^\s*<p>\s*<b>\s*Chapter\s*(\d+)\b[^<]*</b>\s*</p>\s*")


class UniversalNovelCrawler(WpCategoryTemplate):
    base_url = ["https://universalnovel.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    @cached_property
    def _index(self) -> Dict[str, Any]:
        """slug -> title for every novel card on the /series/ index (fetched once per run)."""
        out: Dict[str, Any] = {}
        for page in range(1, _MAX_INDEX_PAGES + 1):
            url = f"{self.home_url}series/" + (f"?page={page}" if page > 1 else "")
            soup = self.scraper.get_soup(url)
            new = 0
            for a in soup.select("div.listupd a.tip[href*='/series/']"):
                slug = str(a["href"]).rstrip("/").split("/")[-1]
                if slug and slug not in _NOT_NOVELS and slug not in out:
                    out[slug] = str(a.get("title", "") or "").strip() or slug
                    new += 1
            if not new:
                break
        return out

    @cached_property
    def _category_map(self) -> Dict[str, Any]:
        """slug -> WP category, fetched once per run."""
        return {c["slug"]: c for c in self._categories("", 3)}

    def _novels(self) -> List[SearchResult]:
        cats = self._category_map
        out: List[SearchResult] = []
        for slug, title in self._index.items():
            cat = cats.get(slug)
            if cat is None:
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=f"{self.home_url}series/{slug}/",
                    info=f"{cat.get('count', 0)} chapters",
                )
            )
        return out

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower().strip()
        return [r for r in self._novels() if q in r.title.lower()][:50]

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        # Titles are "<abbrev> Chapter N ...": keep "Chapter N ..." only.
        for chapter in novel.chapters:
            m = re.match(r"^(.{1,40}?)\s+(?=Chapter\s*\d)", chapter.title or "")
            if m:
                chapter.title = (chapter.title or "")[m.end() :]

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page = self.scraper.get_soup(novel.url)
        if cat.get("description"):
            novel.synopsis = str(cat["description"]).strip()
        img = page.select_one("div.thumb img")
        if img:
            novel.cover_url = self.image_url(img)
        blurb = page.select_one("div.entry-content")
        if blurb and not novel.synopsis:
            for junk in blurb.select("script, .code-block"):
                junk.decompose()
            novel.synopsis = blurb.get_text("\n", strip=True)
        for span in page.select("div.spe span"):
            label, _, value = span.get_text(" ", strip=True).partition(":")
            label, value = label.strip().lower(), value.strip()
            if label == "status":
                novel.status = {
                    "ongoing": NovelStatus.ongoing,
                    "completed": NovelStatus.completed,
                    "hiatus": NovelStatus.hiatus,
                }.get(value.lower(), NovelStatus.unknown).value
            elif label == "author" and value:
                novel.author = value
            elif label == "posted by" and value:
                novel.translators = [value]
        novel.alternative_titles = [
            a.get_text(strip=True) for a in page.select("span.alter") if a.get_text(strip=True)
        ]
        novel.tags = [
            a.get_text(strip=True) for a in page.select("div.genxed a, div.bottom.tags a")
        ]

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        super().parse_chapter_body(soup, chapter)
        # A leading "<b>Chapter N: Title</b>" repeats the chapter heading the downloader adds.
        html = chapter.body or ""
        m = _HEADING_RE.match(html)
        num = re.match(r"Chapter\s*(\d+)\b", chapter.title or "")
        if m and num and num.group(1) == m.group(1):
            chapter.body = html[m.end() :]
