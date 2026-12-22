"""Cloud Translations (cloudtls.wordpress.com) - WordPress.com blog, no REST API.

Series are listed on ``/projects/``; each series page holds the metadata block
(author, translator, status, synopsis) and is the novel URL. Chapters come from
the series' category archive ``/category/<slug>/`` (slug = page slug without
its ``-0`` suffix): it is more complete than the static list on the series
page. A series without an archive falls back to the chapter list of its page.

Some series are only partly on the site; the chapter list is what the archive shows.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wpcom_html import WPComHTMLTemplate
from lncrawl.utils.source_tools import drop_matching

logger = logging.getLogger(__name__)
_FIELD_RE = re.compile(r"^([A-Za-z][A-Za-z ./-]{1,30}?)\s*[:–—-]\s*(.*)$")
_LABEL_ONLY_RE = re.compile(r"^[A-Za-z][A-Za-z ./-]{1,30}$")
_TAGS_RE = re.compile(r"\bTags?\s*[:–—-]\s*([^\n]+)")
_KNOWN = {
    "author",
    "translator",
    "chapters",
    "translation status",
    "translator status",
    "tl status",
    "status",
    "tags",
    "tag",
    "theme",
    "original publisher",
    "title",
    "synopsis",
    "description",
}
_STOP_RE = re.compile(
    r"^(Support|Consider|If you|Here|P\.S|NU\b|RAW"
    # the labels stay case-sensitive: prose such as "Tags of the heroine" or "Theme parks" goes on
    r"|(?-i:Theme|Tags?|CHAPTERS|One-sentence(?: summary)?)\s*(?:[:–-]|$)"
    r"|Share this|This Translation|.*\(Opens in|(First|Second|Third|Fourth|Final) Arc)",
    re.IGNORECASE,
)
# a Latin letter followed by CJK text gets a space: "Mountain King請叫我山大王" -> "Mountain King 請叫我山大王"
_CJK_JOIN_RE = re.compile(r"(?<=[A-Za-z])(?=[぀-ヿ㐀-鿿豈-﫿])")


def _fields(lines: Any) -> Any:
    """Map 'Label : value' lines to {label: value}; the value may sit on the next line.

    A label alone on its line ('Author') takes the following ': value' line, and a
    leading '[' ('[TL Status :') is ignored.
    """
    out: dict[str, Any] = {}
    for i, line in enumerate(lines):
        line = line.lstrip("[").strip()
        if _LABEL_ONLY_RE.match(line) and i + 1 < len(lines) and lines[i + 1].startswith(":"):
            line = f"{line} {lines[i + 1]}"
        m = _FIELD_RE.match(line)
        if not m:
            continue
        val = m.group(2).strip()
        if not val and i + 1 < len(lines):
            # the value may be "On-hold", which reads like a label: only a known label ends it
            nxt = _FIELD_RE.match(lines[i + 1])
            if not nxt or nxt.group(1).strip().lower() not in _KNOWN:
                val = lines[i + 1]
        out.setdefault(m.group(1).strip().lower(), val)
    return out


_BAD_TEXT_PATTERNS = (
    r"^Share on .+\(Opens in new window\)$",
    r"^(Like|Loading\.\.\.|Related)$",
    r"^TOC$",
    r"^Support Me$",
    r"^(?i:Support me)[.!?]*$",
    r"^Next( Chapter)?$",
    r"^NU LINK$",
    r"^SUPPORT CLOUD ON KO-FI$",
    r"^If you like the translations and wants? to show some love\b",
    r"^Support the translator for more updates\b",
)


class CloudTLSCrawler(WPComHTMLTemplate):
    base_url = ["https://cloudtls.wordpress.com/"]
    language = "en"
    novel_index = ["https://cloudtls.wordpress.com/projects/"]
    novel_link_selector = "div.entry-content a[href]"
    body_selector = "div.entry-content"

    _novel_page: tuple[Any, PageSoup | None] = ("", None)

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        for pattern in _BAD_TEXT_PATTERNS:
            body = drop_matching(body, pattern)
        return body

    def get_soup(self, url: Any, **kwargs: Any) -> PageSoup:
        # The series page is read for chapters and for metadata: fetch it once.
        if url != self.novel_url:
            return super().get_soup(url, **kwargs)
        if self._novel_page[0] != url:
            self._novel_page = (url, super().get_soup(url, **kwargs))
        return cast(PageSoup, self._novel_page[1])

    def _archive_links(self, soup: PageSoup, page_url: str) -> Any:
        # A post appears as a title link and a comments link; keep the title link.
        out, seen = [], set()
        for a in soup.select("a[href]"):
            href = a["href"]
            if "#" in href:
                continue
            url = self._chapter_href(href, page_url)
            title = " ".join(a.get_text(" ", strip=True).split())
            if not url or not title or title.lower().startswith("comments on") or url in seen:
                continue
            seen.add(url)
            out.append((url, title))
        return out

    def _paged(self, first_url: Any, extract: Any, first_soup: Any = None) -> Any:
        if extract == self._chapter_links and first_url == self.novel_url:
            slug = first_url.rstrip("/").split("/")[-1]
            cat = f"{self.home_url}category/{slug.removesuffix('-0')}/"
            try:
                soup = self.get_soup(cat)
            except Exception as e:
                if getattr(getattr(e, "response", None), "status_code", None) != 404:
                    raise
                soup = None
            if soup is not None and self._archive_links(soup, cat):
                return super()._paged(cat, self._archive_links, first_soup=soup)
            logger.info("No category archive for %s; using the series page list", first_url)
        return super()._paged(first_url, extract, first_soup)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        page = self.get_soup(self.novel_url)
        body = page.select_one("div.entry-content") or page
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        fields = _fields(lines)

        syn: list[Any] = []
        for i, line in enumerate(lines):
            m = _FIELD_RE.match(line)
            if not m or m.group(1).strip().lower() not in ("description", "synopsis"):
                continue
            first = m.group(2).strip()
            if not first and i + 1 < len(lines):
                first = lines[i + 1]
                i += 1
            syn = [first] if first else []
            for j in range(i + 1, min(i + 40, len(lines))):
                nxt = lines[j]
                f = _FIELD_RE.match(nxt)
                # a bare label followed by its ': value' line starts a field, not the blurb
                bare = (
                    _LABEL_ONLY_RE.match(nxt)
                    and j + 1 < len(lines)
                    and lines[j + 1].startswith(":")
                )
                if _STOP_RE.match(nxt) or bare or (f and f.group(1).strip().lower() in _KNOWN):
                    break
                syn.append(nxt)
            break
        self.novel_synopsis = "\n".join(x for x in syn if x).strip()

        if fields.get("author"):
            self.novel_author = _CJK_JOIN_RE.sub(" ", fields["author"])
        else:
            # some pages credit the author as 'BY <author>' under the title (a title may wrap
            # onto two lines, so look at the first few lines)
            for line in lines[:4]:
                by = re.search(r"\b[Bb][Yy]\s+(.+?)\s*(?:Translator\b.*)?$", line)
                if by:
                    self.novel_author = _CJK_JOIN_RE.sub(" ", by.group(1).strip())
                    break
        translator = re.sub(r"^\(Me\)\s*", "", fields.get("translator", ""), flags=re.IGNORECASE)
        if translator:
            self.translators = [translator]
        if fields.get("original publisher"):
            self.original_publisher = fields["original publisher"].split(" RAW")[0].strip()
        alt = fields.get("title", "")
        if alt and alt != self.novel_title:
            self.alternative_titles = [alt]
        tm = _TAGS_RE.search("\n".join(lines))
        if tm:
            self.novel_tags = [t.strip().rstrip(".") for t in tm.group(1).split(",") if t.strip()]

        # The status field wins over the chapter-count line.
        # A label whose value is not a status word ("Translation Status :" followed by a
        # posting schedule) is skipped, not taken as the status.
        status_text = ""
        for k in (
            "translation status",
            "translator status",
            "tl status",
            "status",
            "chapters",
        ):
            text = fields.get(k, "").lower()
            if re.search(r"complet|hold|ongoing|sporadic|update", text):
                status_text = text
                break
        if "complet" in status_text:
            self.status = NovelStatus.completed
        elif "hold" in status_text:
            self.status = NovelStatus.hiatus
        elif re.search(r"ongoing|sporadic|update", status_text):
            self.status = NovelStatus.ongoing
        else:
            self.status = NovelStatus.unknown

        # Posts sharing a date (e.g. C068. 1 and C068. 2) come out of date order:
        # sort by the numbers in the title instead ("YLGH C068. 2" -> 68, 2).
        ordered = sorted(
            self.chapters,
            # titles without digits go last, in archive order (an empty key would sort first)
            key=lambda c: tuple(int(x) for x in re.findall(r"\d+", c.title)) or (float("inf"),),
        )
        self.chapters = [
            Chapter(
                id=i,
                url=c.url,
                title=f"Chapter {c.title}"
                if re.fullmatch(r"\d+(\s*[-–]\s*\d+)?", c.title)
                else c.title,
                volume=1,
            )
            for i, c in enumerate(ordered, 1)
        ]
