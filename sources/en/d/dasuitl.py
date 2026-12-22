"""dasuitl.com (DasuITL) - English translations of Japanese web novels.

WordPress (GeneratePress) with the REST API. Each novel is a post category under
the parent category ``wn``, and its chapters are the posts in that category
(``WpCategoryTemplate``). The shared ``wn`` category holds every chapter, so it
is excluded from the catalog.

The novel page is a flat ``/<slug>/`` WordPress page. Its ``div.entry-content``
holds labelled plain text: the Japanese title, ``Author:``, ``Synopsis``, a
``Source:`` link to kakuyomu.jp, and ``Chapter N: <arc>`` headings that group
the episode links. Those headings become volumes. The episode links match the
REST category one to one (checked on a 45-chapter novel).

Not on the site: a cover, tags, a translator credit, a rating, and a status.
Status is implied only by which section page a novel sits on (Current Projects,
On Hold/Caught Up, Completed), so ``status`` stays unknown.

Body: the REST ``content.rendered``. Removed: the kakuyomu source pullquote, the
Ko-fi / Saweria donation lines, and the "Toc Next" button row. Protected or
"Private:" posts are skipped and counted by the template.
"""

import logging
import re
from typing import Any, Dict, List, Optional

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, Volume
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_LABEL_RE = re.compile(
    r"^(Chapter \d+\s*:|Volume \d+\s*$|Table of contents|Episode \d+|Synopsis$|Author\s*:)",
    re.IGNORECASE,
)
_CONTENT_START_RE = re.compile(
    r"^(Chapter \d+\s*:|Volume \d+|Table of contents|Episode \d+)", re.IGNORECASE
)
_VOL_RE = re.compile(r"^((?:Chapter|Volume)\s+\d+)\s*(.*)$", re.IGNORECASE)


def _vol_label(text: str) -> Optional[str]:
    """Label for a volume heading, or None. 'Chapter N: arc' keeps its arc. Every
    'Volume N' line (heading, side story, extra or episode) files under 'Volume N',
    so side stories stay inside their parent volume."""
    m = _VOL_RE.match(text)
    if not m or len(text) > 200:
        return None
    if m.group(1).lower().startswith("volume"):
        return m.group(1)
    rest = m.group(2).lstrip(": ").strip()
    if not rest or re.match(r"^(Episode|Prologue|Epilogue|Interlude)\b", rest, re.IGNORECASE):
        return m.group(1)
    return text


_SOURCE_RE = re.compile(r"^Source\s*:?\s*https?://", re.IGNORECASE)
_DONATE_RE = re.compile(r"ko-fi\.com|saweria\.co|patreon\.com|donate", re.IGNORECASE)
_NAV_ONLY_RE = re.compile(
    r"^(prev|previous|toc|next)(\s+(prev|previous|toc|next))*$", re.IGNORECASE
)
# Text made only of separators and nav words, used to trim the chapter ends.
_EDGE_JUNK_RE = re.compile(r"^(?:[\s\-–—_*•·~|]|prev|previous|toc|next)*$", re.IGNORECASE)


def _text(tag: PageSoup) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


class DasuitlCrawler(WpCategoryTemplate):
    base_url = ["https://dasuitl.com/"]
    language = "en"
    excluded_categories = WpCategoryTemplate.excluded_categories | {"wn"}

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._novel_soup: PageSoup = PageSoup()

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self._novel_soup = soup

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        self.parse_novel_extras(self._category, self._novel_soup, novel)
        for chapter in novel.chapters:
            chapter["novel_title"] = novel.title

    # -- novel page metadata ------------------------------------------- #

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page_url = f"{self.home_url}{cat['slug']}/"
        page = self.scraper.get_soup(page_url)
        ec = page.select_one("div.entry-content")
        if not ec:
            logger.warning("No novel text on %s", page_url)
            return
        lines = [" ".join(x.split()) for x in ec.get_text("\n").split("\n")]
        lines = [x for x in lines if x]
        novel.status = NovelStatus.unknown.value  # the site shows no status
        self._parse_labels(lines, novel)
        self._volumes_from_headings(ec, novel)

    def _parse_labels(self, lines: List[str], novel: Novel) -> None:
        author = ""
        for i, line in enumerate(lines):
            m = re.match(r"^Author\s*:\s*(.*)$", line, re.IGNORECASE)
            if m:
                value = (m.group(1) or "").strip()
                if not value and i + 1 < len(lines):
                    value = lines[i + 1]
                if value and not _LABEL_RE.match(value):
                    author = value
                break
        if author:
            novel.author = author

        synopsis: List[str] = []
        start = next(
            (i + 1 for i, x in enumerate(lines) if re.match(r"^Synopsis$", x, re.IGNORECASE)),
            None,
        )
        for line in lines[start or len(lines) :]:
            if _LABEL_RE.match(line) or _CJK_RE.search(line) or _SOURCE_RE.match(line):
                break
            synopsis.append(line)
        if synopsis:
            novel.synopsis = "\n".join(synopsis)

        for line in lines:
            if _CONTENT_START_RE.match(line):
                break
            if _CJK_RE.search(line) and line != author:
                novel.alternative_titles = [line]
                break

        # The credit is "Source:" with the URL on the next line, or inline.
        url = ""
        for i, line in enumerate(lines):
            if re.match(r"^Source\s*:?$", line, re.IGNORECASE) and i + 1 < len(lines):
                url = lines[i + 1]
                break
            m = re.match(r"^Source\s*:?\s*(https?://\S+)", line, re.IGNORECASE)
            if m:
                url = m.group(1)
                break
        if url.startswith("http"):
            host = url.split("/")[2].lower()
            host = host.removeprefix("www.")
            novel.original_publisher = host.split(".")[0].capitalize()

    def _volumes_from_headings(self, ec: PageSoup, novel: Novel) -> None:
        """Map each episode link to the nearest preceding 'Chapter N: arc' heading."""
        url_to_vol: Dict[str, str] = {}
        current: Optional[str] = None
        for el in ec.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "a"]):
            if el.name == "a":
                href = self.absolute_url(str(el.get("href") or "")).rstrip("/")
                if "/wn/" not in href:
                    continue
                if current:
                    url_to_vol.setdefault(href, current)
            else:
                label = _vol_label(_text(el))
                if label:
                    current = label
        if not url_to_vol:
            return

        # Volumes follow reading order: a new volume starts whenever the heading
        # changes, so a label that recurs after a side story gets a new, contiguous
        # volume number instead of reusing an earlier one.
        novel.volumes = []
        unmapped = 0
        current = None
        for ch in novel.chapters:
            t = url_to_vol.get(ch.url.rstrip("/"))
            if t is None:
                unmapped += 1
                t = current if current is not None else ""
            if not novel.volumes or t != current:
                novel.volumes.append(Volume(id=len(novel.volumes) + 1, title=t))
                current = t
            ch.volume = len(novel.volumes)
        if unmapped:
            logger.info("%d chapter(s) of %s had no volume heading", unmapped, novel.url)

    # -- chapter body -------------------------------------------------- #

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        title = " ".join((str(chapter.get("novel_title") or "") or "").split()).lower()

        drop: List[PageSoup] = []
        # The kakuyomu credit is a pullquote: "Source" and the URL sit in
        # separate paragraphs, so drop the top-level block that holds it.
        for fig in soup.find_all("figure"):
            t = _text(fig)
            if re.match(r"^Source\b", t) or re.match(r"^https?://\S+$", t):
                top = self._top_block(fig, soup)
                if len(_text(top)) < 300:
                    drop.append(top)
        for el in soup.find_all(["p", "div", "h2", "h3", "h4"]):
            t = _text(el)
            if not t:
                continue
            if len(t) < 250 and _DONATE_RE.search(t) or len(t) < 40 and _NAV_ONLY_RE.match(t):
                drop.append(el)
        seen = set()
        for el in drop:
            if id(el.tag) in seen or not el.parent:
                continue
            seen.add(id(el.tag))
            el.extract()

        head = title[:30]
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4"])[:5]:
            if head and _text(el).lower().startswith(head) and len(_text(el)) < 300:
                el.extract()
                break

        self._trim_edges(soup)
        super().parse_chapter_body(soup, chapter)

    @staticmethod
    def _top_block(el: PageSoup, body: PageSoup) -> PageSoup:
        top = el
        for anc in el.parents():
            if anc.tag is body.tag or anc.name in ("body", "html", "[document]"):
                break
            top = anc
        return top

    @staticmethod
    def _trim_edges(body: PageSoup) -> None:
        for side in ("first", "last"):
            while True:
                kids = [
                    k
                    for k in body.contents
                    if (isinstance(k, PageSoup) and k.name) or (isinstance(k, str) and k.strip())
                ]
                if not kids:
                    break
                edge = kids[0] if side == "first" else kids[-1]
                if isinstance(edge, PageSoup):
                    text = _text(edge)
                    is_hr = edge.name == "hr"
                else:
                    text = edge.strip()
                    is_hr = False
                if is_hr or _EDGE_JUNK_RE.match(text):
                    if isinstance(edge, PageSoup):
                        edge.extract()
                    else:
                        edge_parent = body.tag
                        if edge_parent is not None:
                            for node in list(edge_parent.contents):
                                if isinstance(node, str) and node == edge:
                                    node.extract()
                                    break
                else:
                    break
