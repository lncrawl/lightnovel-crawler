"""fufuzone.blogspot.com (Fufu Novel) — Indonesian and English fan translations, Blogger.

Catalog: the site's own novel lists (``p/daftar-novel.html``, ``p/daftar-novel-fantasi.html``,
``p/novels-list.html``). Every ``/p/<slug>.html`` link in their post bodies is a novel page.
The KukuMTL page is not one of these lists, so its machine-translated entries are never read.
Novel page: metadata block (Judul/Title, Penulis/Author, Genre, Sinopsis/Description) and a
table of contents of chapter posts, grouped under "Jilid N" / "Arc N" headings when present.
Indonesian and English share one host (one class per host), so the source is ``multi``.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

#: the site's own novel lists (index URL, language of its novels; the lists hold no novel themselves)
INDEX_PAGES = (
    ("p/daftar-novel.html", "id"),
    ("p/daftar-novel-fantasi.html", "id"),
    ("p/novels-list.html", "en"),
)
#: a novel page path inside an index list
_NOVEL_PAGE = re.compile(r"^/p/[^/?#]+\.html$")
#: a dated Blogger post permalink (a chapter)
_POST = re.compile(r"^/20\d\d/\d\d/[^/]+\.html$")
#: a table-of-contents heading that starts a volume
_VOLUME = re.compile(r"^(?:jilid|volume|vol\.?|arc)\s+\S+$", re.IGNORECASE)
#: chapter links that are illustrations, not text
_NOT_CHAPTER = re.compile(r"^(?:ilustrasi|illustration)$", re.IGNORECASE)
#: novel page labels (lowercase, colon removed) -> field
_FIELDS = {
    "judul": "title",
    "title": "title",
    "judul alternatif": "alt",
    "alternative title": "alt",
    "alternative titles": "alt",
    "tipe": "type",
    "type": "type",
    "genre": "genre",
    "penulis": "author",
    "author": "author",
    # translation group credits; "sember" is the site's own spelling of "Sumber Inggris"
    "sumber": "source",
    "source": "source",
    "sumber inggris": "source",
    "sember inggris": "source",
    "penerbit": "publisher",
    "publisher": "publisher",
    "sinopsis": "synopsis",
    "synopsis": "synopsis",
    "description": "synopsis",
    "ilustrator": "skip",
    "illustrator": "skip",
}
#: the table of contents starts here: the end of the metadata block
_TOC_START = {"index", "daftar isi"}
_TOC_LINE = re.compile(
    r"^(?:volume|vol\.?|jilid|arc)\s+\S+$|^(?:prolog(?:ue)?|chapter|bab)\b",
    re.IGNORECASE,
)
#: a "Sumber" value that names a translation group (not a raw site)
_TRANSLATOR = re.compile(r"translat|scanlat|\bmtl\b", re.IGNORECASE)
#: a line that reads as prose (a sentence), not a name
_PROSE = re.compile(r"[.!?…”\"]$")
#: translator/editor credit line at the end of a chapter ("Translator: X | Editor: Y")
_CREDIT = re.compile(r"^(?:translator|editor|penerjemah)\s*:", re.IGNORECASE)
#: site boilerplate inside a synopsis (a link to the side-story page)
_SYNOPSIS_LINK = re.compile(r"^(?:baca kumpulan|baca versi|di sini\.?$)", re.IGNORECASE)


def _line(text: str) -> str:
    return " ".join(text.split())


class FufuzoneCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://fufuzone.blogspot.com/"]
    language = "multi"

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        """Novels of the site's own lists, in list order, one request per list."""
        cached: list[SearchResult] | None = getattr(self, "_novels", None)
        if cached is not None:
            return cached
        host = urlparse(self.home_url).netloc
        found: dict[str, tuple[str, str]] = {}
        for path, lang in INDEX_PAGES:
            soup = self.raw_soup(urljoin(self.home_url, path))
            body = soup.select_one(".post-body")
            if body is None:
                raise LNException(f"No novel list at {path}")
            for a in body.find_all("a", href=True):
                url = urljoin(self.home_url, str(a["href"])).split("#")[0]
                parts = urlparse(url)
                if parts.netloc != host or not _NOVEL_PAGE.match(parts.path) or url in found:
                    continue
                title = _line(a.get_text(" ", strip=True))
                if not title:
                    # Image-only link: the title is the rest of its block.
                    block = a.find_parent(["div", "p", "li", "td"])
                    if block is not None and len(block.select('a[href*="/p/"]')) == 1:
                        title = _line(block.get_text(" ", strip=True))
                if not title:
                    title = _line(parts.path.rsplit("/", 1)[-1][:-5].replace("-", " "))
                found[url] = (title, lang)
        self._langs = {u: lang for u, (_, lang) in found.items()}
        self._novels = [SearchResult(title=t, url=u) for u, (t, _) in found.items()]
        return self._novels

    def search(self, query: str) -> list[SearchResult]:
        """The site has no search: the lists are filtered on the query words."""
        words = query.lower().split()
        results = [r for r in self._catalog() if all(w in r.title.lower() for w in words)]
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        soup = self.raw_soup(self.novel_url)
        root = soup.select_one(".post-body")
        if root is None:
            raise LNException(f"No novel page at {self.novel_url}")

        self._catalog()
        novel.language = self._langs.get(self.novel_url, self.language)

        fields = self._metadata(root)
        if fields.get("title"):
            novel.title = fields["title"][0]
        if fields.get("author"):
            novel.author = ", ".join(fields["author"])
        if fields.get("alt"):
            novel.alternative_titles = [
                x.rstrip(",").strip() for x in fields["alt"] if x.strip(",").strip()
            ]
        if fields.get("genre"):
            novel.tags = [x.strip() for x in ", ".join(fields["genre"]).split(",") if x.strip()]
        if fields.get("type"):
            novel.edition = " ".join(fields["type"])
        if fields.get("publisher"):
            novel.original_publisher = " ".join(fields["publisher"])
        groups = [x for x in fields.get("source", []) if _TRANSLATOR.search(x)]
        if groups:
            novel.translators = groups
        if fields.get("synopsis"):
            lines = [x for x in fields["synopsis"] if not _SYNOPSIS_LINK.match(x)]
            novel.synopsis = "\n".join(lines)

        first_img = root.find("img")
        if first_img is not None:
            novel.cover_url = self.image_url(first_img)

        self._read_toc(novel, root)

    def _metadata(self, root: Tag) -> dict[str, list[str]]:
        """Field values of the metadata block, up to the table of contents.
        A value sits on its label's line ("Judul: X") or on the lines under a bare
        label. Unlabelled lines after the last field are the synopsis."""
        fields: dict[str, list[str]] = {}
        key: str | None = None  # bare label: its value lines follow
        loose: list[str] = []  # unlabelled lines since the last label
        for raw in root.get_text("\n", strip=True).split("\n"):
            line = _line(raw)
            name, colon, value = line.partition(":")
            name = name.strip().lower()
            if name in _TOC_START or _TOC_LINE.match(line):
                break
            if colon and name in _FIELDS:
                key = _FIELDS[name]
                fields.setdefault(key, [])
                loose = []
                if value.strip():
                    fields[key].append(value.strip())
                    key = None
            elif key is not None:
                if key == "source" and _PROSE.search(line):
                    # a repeated bare label can be followed by synopsis prose
                    fields.setdefault("synopsis", []).append(line)
                elif line:
                    fields[key].append(line)
            elif line:
                loose.append(line)
        if loose and "synopsis" not in fields:
            fields["synopsis"] = loose
        return fields

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        html = chapter.body or ""
        body = self.raw_make_soup(html).body
        if not body:
            raise LNException(f"Missing chapter body at {chapter.url}")
        first = True
        for p in list(body.find_all("p")):
            text = _line(p.get_text(" ", strip=True))
            # The downloader adds the chapter heading; the body repeats it as its first line.
            if (
                (first and text and _line(chapter.title) and text.startswith(_line(chapter.title)))
                or _CREDIT.match(text)
                and len(text) < 200
            ):
                p.decompose()
            if text:
                first = False
        chapter.body = "".join(str(x) for x in body.contents)

    def _read_toc(self, novel: Novel, root: Tag) -> None:
        """Chapter posts in document order, grouped by volume headings."""
        groups: list[tuple[str, list[tuple[str, str]]]] = [("", [])]
        seen: set[str] = set()
        for node in root.descendants:
            if isinstance(node, NavigableString):
                if node.parent is not None and node.parent.name == "a":
                    continue
                text = _line(str(node))
                if _VOLUME.match(text):
                    groups.append((text, []))
            elif isinstance(node, Tag) and node.name == "a" and node.get("href"):
                url = urljoin(self.home_url, str(node["href"])).split("#")[0]
                path = urlparse(url).path
                title = _line(node.get_text(" ", strip=True))
                if (
                    url.startswith(self.home_url)
                    and _POST.match(path)
                    and title
                    and not _NOT_CHAPTER.match(title)
                    and url not in seen
                ):
                    seen.add(url)
                    groups[-1][1].append((title, url))

        for heading, items in groups:
            if not items:
                continue
            volume = Volume(id=len(novel.volumes) + 1, title=heading)
            novel.volumes.append(volume)
            for title, url in items:
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        title=title,
                        url=url,
                        volume=volume.id,
                    )
                )
        if not novel.chapters:
            raise LNException(f"No chapter links at {self.novel_url}")
