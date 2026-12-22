"""Boba Tea Translations (bobateatranslations.com) - self-hosted WordPress, REST API.

Each novel is a WP category; chapters are its posts (oldest first). The novel
page is ``/projects/<slug>-<ABBR>/``, found through the site menu, whose groups
give the status: "In-progress" = ongoing, "Archived" = unknown (no such status).
Project pages hold Author and Summary/Synopsis (a bare number line starts a
footnote or excerpt, so the blurb stops there); the title is the tab title
without the site name and the series abbreviation; cover = og:image.
Chapter titles start with the series abbreviation, which is stripped.
Bodies end with a "Table of Contents" block and prev/next links: cut there.
"""

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

_WATERMARK = re.compile(
    r"reading this elsewhere|this chapter has been stolen|original translation is from",
    re.IGNORECASE,
)

_ABBR_PREFIX = re.compile(r"^[A-Z]{2,8}\s+(?=Chapter\b)")
_ABBR_SUFFIX = re.compile(r"\s*\([A-Z0-9]{2,8}\)\s*$")
_SITE_SUFFIX = re.compile(r"\s*[–-]\s*Boba Tea Translations\s*$", re.IGNORECASE)
_FIELD = re.compile(
    r"^(Title|Author|Translator|Release Schedule|Summary|Synopsis|Synposis|Table of Contents?)\s*:?$",
    re.IGNORECASE,
)
_TOC = re.compile(r"^Table of Contents?\s*:?$", re.IGNORECASE)
_TOC_BODY = re.compile(r"Table of Contents?\b", re.IGNORECASE)
_BARE_NUM = re.compile(r"^\d+$")
_FOOT = re.compile(r"^(Share this|Like this|Loading|Reply|Related)\b", re.IGNORECASE)
_KEEP = {"author", "summary", "synopsis", "synposis"}
_BLURB = {"summary", "synopsis", "synposis"}
_NAV_STATUS = {"in-progress": NovelStatus.ongoing, "archived": NovelStatus.unknown}


class BobaTeaCrawler(WpCategoryTemplate):
    base_url = ["https://bobateatranslations.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._menu_title_cache: Optional[Dict[str, str]] = None

    def _cat_result(self, c: Dict[str, Any]) -> Any:
        """Category name is the abbreviation; the site menu gives the full title."""
        res = super()._cat_result(c)
        title = self._menu_titles().get((c.get("slug") or "").lower())
        if title:
            res.title = title
        return res

    def _menu_titles(self) -> Dict[str, Any]:
        """Map abbreviation (lowercase, = category slug) to full title, from the menu."""
        if self._menu_title_cache is None:
            cache: Dict[str, str] = {}
            home = self.scraper.get_soup(self.home_url)
            for a in home.find_all("a", href=True):
                path = urlparse(str(a["href"])).path.strip("/").split("/")
                text = " ".join(a.get_text(" ", strip=True).split())
                m = re.search(r"\(([A-Z0-9]{2,8})\)\s*$", text)
                if len(path) == 2 and path[0] == "projects" and m:
                    cache.setdefault(m.group(1).lower(), _ABBR_SUFFIX.sub("", text).strip())
            self._menu_title_cache = cache
        return self._menu_title_cache

    def _project_url(self, slug: str) -> Tuple[str, NovelStatus]:
        """Return (project url, status) from the site menu (one request)."""
        soup = self.scraper.get_soup(self.home_url)
        found, status = "", NovelStatus.unknown
        for li in soup.select("li.menu-item-has-children"):
            head = li.find("a", href=True)
            group = (
                _NAV_STATUS.get(head.get_text(" ", strip=True).lower(), NovelStatus.unknown)
                if head
                else None
            )
            if group is None:
                continue
            for a in li.find_all("a", href=True):
                if self._is_project(str(a["href"]), slug):
                    return str(a["href"]).rstrip("/") + "/", group
        for a in soup.find_all("a", href=True):
            if self._is_project(str(a["href"]), slug):
                found = str(a["href"]).rstrip("/") + "/"
        return found, status

    @staticmethod
    def _is_project(href: str, slug: str) -> bool:
        path = urlparse(href).path.strip("/").split("/")
        return (
            len(path) == 2
            and path[0] == "projects"
            and (path[1] == slug or path[1].endswith("-" + slug))
        )

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        slug = str(novel.url).rstrip("/").split("/")[-1]
        url, status = self._project_url(slug)
        novel.status = status.value
        if not url:
            return
        page = self.scraper.get_soup(url)
        title_tag = page.select_one("title")
        if title_tag and title_tag.string:
            title = _SITE_SUFFIX.sub("", title_tag.string.strip())
            novel.title = _ABBR_SUFFIX.sub("", title).strip() or novel.title
        og = page.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = self.absolute_url(str(og["content"]))
        self._parse_fields(page, novel)

    def _parse_fields(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.tag
        if tag is None:
            return
        label = tag.find(string=re.compile(r"^\s*Author\s*:\s*$"))
        box = label.find_parent("div") if label is not None else None
        if box is None:
            return
        lines = [ln.strip() for ln in box.get_text("\n").split("\n") if ln.strip()]
        fields: Dict[str, List[str]] = {}
        key = None
        stop = set()
        for ln in lines:
            m = _FIELD.match(ln)
            if _FOOT.match(ln):
                break
            if m:
                key = (m.group(1) or "").lower()
                if _TOC.match(ln):
                    break
                fields.setdefault(key, [])
                continue
            if key in _KEEP and key not in stop:
                if key in _BLURB and _BARE_NUM.match(ln):
                    stop.add(key)
                else:
                    fields[key].append(ln)
        if fields.get("author"):
            novel.author = ", ".join(fields["author"])
        blurb = fields.get("summary") or fields.get("synopsis") or fields.get("synposis")
        if blurb:
            novel.synopsis = "\n".join(blurb)

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        for ch in novel.chapters:
            ch.title = _ABBR_PREFIX.sub("", ch.title or "").strip()

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        tag = soup.tag
        if tag is None:
            raise LNException(f"No chapter body at {chapter.url}")
        toc = tag.find(string=_TOC_BODY)
        if toc is not None:
            node = toc.parent
            while node is not None and node is not tag:
                for sib in list(node.find_next_siblings()):
                    sib.decompose()
                node = node.parent
            if toc.parent is not None:
                toc.parent.decompose()
        for p in list(soup.find_all("p")):
            if _WATERMARK.search(p.get_text(" ", strip=True)):
                p.decompose()
        super().parse_chapter_body(soup, chapter)
