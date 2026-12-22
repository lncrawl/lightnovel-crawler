"""NovelScroll (novelscroll.com) - WordPress (GeneratePress), REST API.

Each novel is a WP category; chapters are its posts, bodies come from the API.
Novel metadata (cover, status, synopsis) and volumes come from the novel page,
which chapter 1 links as "TOC". The page has no author field. Its chapter
accordion ("Chapter 1 – 15", ...) gives the volumes, named with the site's labels.
Final chapters end with a "THE END" line followed by a related-stories block,
cut here. Chapter titles repeat the novel name, which is stripped. Nav lines
("Prev | TOC | Next"), the translator-site note, the "Here's the extra chapter"
split note and a leading heading repeating the chapter title are removed.
"""

import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_END_RE = re.compile(
    r"(?:—|&#8212;|&mdash;|--)\s*THE END\s*(?:—|&#8212;|&mdash;|--)", re.IGNORECASE
)
_JUNK_RE = re.compile(
    r"^\s*(Prev\s*\|\s*TOC\s*\|\s*Next|Prev|TOC|Next)\s*$|Please support this translation by reading",
    re.IGNORECASE,
)
# Site-wide paragraph the translator repeats in chapters that are not yet out: a 'wait for update' note.
_WAIT_NOTE_RE = re.compile(
    r"^Waiting for update\?\s*Maybe try reading my other translated story\?",
    re.IGNORECASE,
)
_JUNK_P_RE = re.compile(r"<p>\s*(?:Prev\s*\|\s*TOC\s*\|\s*Next|Prev|TOC|Next)\s*</p>")
_SITE_NOTE_RE = re.compile(r"^Here.s the extra chapter \(\d+/\d+\)\.?\s*Enjoy!$", re.IGNORECASE)
# The synopsis block carries extra notes after the blurb: stop at the first one.
_SYN_STOP_RE = re.compile(r"^(?:Reading Tips|Note:|One-sentence summary|=+$)", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class NovelScrollCrawler(WpCategoryTemplate):
    base_url = ["https://novelscroll.com/"]
    language = "en"
    has_mtl = False
    # Site labels that are not novels: status tags, a blog tag, a layout tag, a TOC tag.
    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "blog-and-review",
        "completed",
        "new-layout",
        "ongoing",
        "toc",
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._novel_soup: PageSoup = PageSoup()

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        # Novel metadata and volumes are read after the chapters exist.
        self._novel_soup = soup

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        self.parse_novel_extras(self._category, self._novel_soup, novel)
        for chapter in novel.chapters:
            if novel.title and (chapter.title or "").startswith(novel.title):
                chapter.title = (chapter.title or "")[len(novel.title) :].strip()

    def _categories(self, query: str, pages: int) -> List[Any]:
        # The template asks for hide_empty=true already; this keeps a category
        # with no published posts out of search and browse even if the API returns one.
        return [c for c in super()._categories(query, pages) if int(c.get("count") or 0) > 0]

    def download_chapter(self, chapter: Chapter) -> None:
        html = self.fetch_chapter_html(chapter)
        m = _END_RE.search(html)
        if m:
            html = html[: m.start()]
        body = self.scraper.make_soup(html).body
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if _JUNK_RE.search(text) or _SITE_NOTE_RE.match(text) or _WAIT_NOTE_RE.match(text):
                p.decompose()
        first = body.find("p")
        if (
            first
            and chapter.title
            and first.get_text(" ", strip=True).lower().startswith(chapter.title.lower())
        ):
            first.decompose()
        chapter.body = _JUNK_P_RE.sub("", self.cleaner.extract_contents(body))

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        try:
            toc = self._toc_url(novel)
            if toc:
                self._parse_novel_page(self.scraper.get_soup(toc), novel)
        except Exception as e:
            logger.warning("Novel page not parsed for %s: %s", novel.url, e)

    def _toc_url(self, novel: Novel) -> str:
        if not novel.chapters:
            return ""
        post_id = novel.chapters[0].get("post_id")
        if not post_id:
            return ""
        data = self._api(f"posts/{post_id}?_fields=content")
        html = str((data.get("content") or {}).get("rendered") or "")
        for a in self.scraper.make_soup(html).select("a[href]"):
            if a.get_text(" ", strip=True).lower() == "toc":
                return str(a["href"])
        return ""

    def _parse_novel_page(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".ns-cv")
        m = re.search(r"url\(([^)]+)\)", str(cover.get("style", "") or "")) if cover else None
        if m:
            novel.cover_url = self.absolute_url((m.group(1) or "").strip("'\" "))

        for row in soup.select(".ns-info .ns-row"):
            label, value = row.select_one("b"), row.select_one("span")
            if label and value and label.get_text(strip=True).lower() == "status":
                novel.status = _STATUS.get(
                    value.get_text(strip=True).lower(), NovelStatus.unknown
                ).value

        paras: List[Any] = []
        block = soup.select_one(".ns-sum")
        for p in block.find_all("p") if block else []:
            if any("accordion" in str(anc.get("class") or "") for anc in p.parents()):
                continue
            t = p.get_text(" ", strip=True)
            if _SYN_STOP_RE.match(t):
                break
            if t:
                paras.append(t)
        if paras:
            novel.synopsis = "\n".join(paras)

        groups: List[Any] = []
        for item in soup.select(".wp-block-coblocks-accordion-item"):
            title = item.select_one(".wp-block-coblocks-accordion-item__title")
            if title is None:
                continue
            name = re.sub(r"\s+", " ", title.get_text(" ", strip=True))
            name = re.sub(r"^(Chapter [\d.]+)\s*[-–]\s*(?=\d)", r"\1 – ", name)
            urls = [str(a["href"]).split("#")[0] for a in item.select("a[href]")]
            groups.append((name, urls))
        if not groups:
            return

        index: Dict[str, Any] = {}
        for i, (_, urls) in enumerate(groups):
            for u in urls:
                index.setdefault(u, i)
        assigned: List[int] = []
        current = 0
        for ch in novel.chapters:
            current = index.get(ch.url, current)
            assigned.append(current)
        # A trailing group with no chapter link ("Chapter 18.3 onwards") takes
        # every chapter after the last linked one.
        hit_pos = [i for i, ch in enumerate(novel.chapters) if ch.url in index]
        matched = {index[novel.chapters[i].url] for i in hit_pos}
        last_pos = hit_pos[-1] if hit_pos else -1
        tail = [g for g in range(len(groups)) if g not in matched and g > max(matched, default=-1)]
        if tail and last_pos >= 0:
            for i in range(last_pos + 1, len(assigned)):
                assigned[i] = tail[0]
        used = sorted(set(assigned))
        ids = {g: n + 1 for n, g in enumerate(used)}
        novel.volumes = [Volume(id=ids[g], title=groups[g][0]) for g in used]
        for ch, g in zip(novel.chapters, assigned):
            ch.volume = ids[g]
