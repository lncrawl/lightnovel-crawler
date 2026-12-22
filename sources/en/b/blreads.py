"""BLReads (blreads.tech) - Fictioneer theme.

Default Fictioneer layout (``/stories/``). Browse comes from the template.
Scheduled rows are skipped by the base template.
"""

import re
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_TAGS = re.compile(r"\s*\[[^\]]*\]")
_PREFIX = re.compile(
    r"^(?:translated_)|^[A-Za-z]{2,6}\s*[–—-]\s*(?=Chapter)|^[A-Za-z]{2,6}\s+(?=Chapter\s*\d)"
)
_RATING = re.compile(r"^\d(?:\.\d)?/5\b")
_RATE_PROMPT = re.compile(r"^Rate this Story\b", re.IGNORECASE)
_CODE_SUFFIX = re.compile(r"\s+(?:C\d{3}|Ch\.\s*\d+)$")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


_DATE = re.compile(r"^[A-Z][a-z]+ \d{1,2}, \d{4}")
_WATERMARK = re.compile(r"^This site\b.*\bPermanent domain:", re.IGNORECASE)


class BLReadsCrawler(FictioneerTemplate):
    base_url = ["https://blreads.tech/"]
    language = "en"
    has_mtl = False

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_title(soup, novel)
        novel.title = _TAGS.sub("", novel.title).strip()

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        # an author equal to the site's account name (the domain label) is not a real author
        label = _norm((urlparse(self.scraper.origin).hostname or "").split(".")[0])
        author = _norm(novel.author or "")
        if len(author) >= 5 and label.startswith(author):
            novel.author = ""

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        if novel.synopsis:
            text_soup = self.scraper.make_soup(novel.synopsis)
            for el in text_soup.select("figure, img"):
                el.decompose()
            novel.synopsis = "\n".join(
                t
                for t in (p.get_text(" ", strip=True) for p in text_soup.select("p"))
                if t and not _RATING.match(t) and not _RATE_PROMPT.match(t)
            )

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        for ch in novel.chapters:
            title = _CODE_SUFFIX.sub("", ch.title or "").strip()
            title = _PREFIX.sub("", title).strip()
            ch.title = "" if _DATE.match(title) else title

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        # aggregator domain-announcement paragraph
        for el in soup.find_all(["p", "div", "span"]):
            if not el.find(["p", "div"]) and _WATERMARK.match(el.get_text(" ", strip=True)):
                el.decompose()
        # the body repeats the chapter title as its first line; the downloader adds its own heading
        first = soup.find(
            lambda t: (
                getattr(t, "name", None) in ("p", "h1", "h2", "h3") and bool(t.get_text(strip=True))
            )
        )
        a, b = (
            _norm(first.get_text(" ", strip=True)) if first else "",
            _norm(chapter.title or ""),
        )
        # a separator such as "***" normalises to "": only a real text line may match
        if first and a and (a == b or (len(a) >= 12 and b.startswith(a[:20]))):
            first.decompose()
        super().parse_chapter_body(soup, chapter)
