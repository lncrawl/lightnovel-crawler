from html import unescape
import logging
import re
from typing import Dict, Iterable, List, Optional
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_NOVEL_RE = re.compile(r"^https://dummynovels\.com/novel/([^/]+)/?$")
_CHAPTER_RE = re.compile(r"^https://dummynovels\.com/novel/([^/]+)/([^/?#]+)/?$")
_LOCK_RE = re.compile(r"\b(locked|patreon only|early access)\b", re.IGNORECASE)
# On this site pages 2+ of the listing repeat the novels of page 1, so the walk
# stops at the first page that adds no new novel. The param is an Elementor widget id.
_LISTING_PAGES = 6
_LISTING_PARAM = "e-page-41293e8"
_CREDIT_RE = re.compile(
    r"^\s*(editor|translator|proofreader|proof-?read|cleaner|typesetter)s?\s*:",
    re.IGNORECASE,
)
_PROMO_RE = re.compile(
    r"ko-?fi|discord|patreon|reuploading|buying chapters|shubl|\bps\.|notifications every time"
    r"|react to the|has been stolen|anywhere except on|try these out|read next",
    re.IGNORECASE,
)
# Short watermark lines only, so a long translator's note that mentions VIP chapters is kept.
_SHORT_PROMO_RE = re.compile(
    r"currently translating|found at https?://|vip chapters|support (the )?author|author-?sama|jjwxc\.net|\btl by\b|you can try out",
    re.IGNORECASE,
)
_STATUS_RE = re.compile(r"\b(Completed|Ongoing|Hiatus)\b")
_EMPTY_FIELD = {"none", "-", "–", "—", "n/a"}
_BUTTON_TEXT = {"start reading", "read", "read now", "read more"}
_CATALOG_CACHE: Optional[List[Dict[str, str]]] = None


def _is_promo(text: str) -> bool:
    if _PROMO_RE.search(text):
        return True
    return len(text) < 200 and bool(_SHORT_PROMO_RE.search(text))


def _is_other_novel_links(p: PageSoup, slug: str) -> bool:
    # A paragraph made only of links to other novels on the site: a "related novels" list.
    links = p.find_all("a", href=True)
    if not links:
        return False
    text = p.get_text("", strip=True)
    if not text or len(text) > 300 or text != "".join(a.get_text("", strip=True) for a in links):
        return False
    return all(
        (m := _NOVEL_RE.match(str(a.get("href") or "").split("#")[0].split("?")[0]))
        and m.group(1) != slug
        for a in links
    )


class DummyNovelsCrawler(Crawler):
    base_url = "https://dummynovels.com/"
    language = "en"
    request_rate_limit = 1
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, str]]:
        """Union of the novel listing pages, keeping the first real title seen per slug."""
        found: Dict[str, Dict[str, str]] = {}
        home = self._home()
        for page in range(1, _LISTING_PAGES + 1):
            soup = self.scraper.get_soup(f"{home}novels/?{_LISTING_PARAM}={page}")
            new = 0
            for a in soup.select("a[href]"):
                href = self.absolute_url(str(a.get("href") or "")).split("#")[0].split("?")[0]
                m = _NOVEL_RE.match(href)
                if not m:
                    continue
                slug = m.group(1)
                if slug not in found:
                    found[slug] = {"url": href.rstrip("/") + "/", "title": ""}
                    new += 1
                # A card has an image link (empty text) and a "Read »" button before the title link.
                text = a.get_text(" ", strip=True)
                if (
                    not found[slug]["title"]
                    and text
                    and text.strip(" »").lower() not in _BUTTON_TEXT
                ):
                    found[slug]["title"] = text
            if new == 0:
                logger.info("Listing page %d added no new novels; stopping the walk", page)
                break
        catalog = [
            {"title": rec["title"] or slug.replace("-", " ").title(), "url": rec["url"]}
            for slug, rec in found.items()
        ]
        if not catalog:
            raise LNException("No novels found on the listing pages")
        return catalog

    def _catalog(self) -> List[Dict[str, str]]:
        global _CATALOG_CACHE
        if _CATALOG_CACHE is None:
            _CATALOG_CACHE = self._build_catalog()
        return _CATALOG_CACHE

    # -- search -------------------------------------------------------- #

    @staticmethod
    def _record(rec: Dict[str, str]) -> SearchResult:
        return SearchResult(title=rec["title"], url=rec["url"], info="")

    def search(self, query: str) -> Iterable[SearchResult]:
        # The site search is limited; filter the catalog by title words.
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        return [
            self._record(r) for r in self._catalog() if all(w in r["title"].lower() for w in words)
        ][:50]

    # -- novel --------------------------------------------------------- #

    @staticmethod
    def _field(text: str, label: str) -> str:
        # The lookbehind keeps "Co-Author:" from matching "Author:".
        m = re.search(rf"(?<![\w-]){label}\s*:\s*([^|\n]+)", text)
        value = m.group(1).strip() if m else ""
        return "" if value.lower() in _EMPTY_FIELD else value

    @staticmethod
    def _synopsis(lines: List[str]) -> str:
        # The synopsis heading appears twice; the text follows the last one.
        starts = [i for i, line in enumerate(lines) if re.fullmatch(r"\W*Synopsis\W*", line)]
        if not starts:
            return ""
        out: List[str] = []
        for line in lines[starts[-1] + 1 :]:
            if re.match(
                r"\W*(Table of Contents|Translators?\s*:|Editors?\s*:|Proofreaders?\s*:)",
                line,
            ):
                break
            out.append(line)
        return "\n".join(out).strip()

    @staticmethod
    def _info_status(soup: PageSoup) -> Optional[str]:
        # The info line reads "Chapters: N Translator: ... Editors: ... <Status> Schedule: ..."
        # across widgets, so the window after "Chapters:" is searched, up to "Schedule".
        full = soup.get_text(" ", strip=True)
        m = re.search(r"\bChapters\s*:(.{0,150})", full)
        if not m:
            return None
        s = _STATUS_RE.search(re.split(r"Schedule|Synopsis", m.group(1))[0])
        return NovelStatus(s.group(1)).value if s else None

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        for t in soup.select("script, style"):
            t.decompose()

        h1 = soup.select_one("h1")
        if h1:
            novel.title = unescape(h1.get_text(" ", strip=True))

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "")

        lines = [
            line.strip() for line in soup.get_text("\n", strip=True).split("\n") if line.strip()
        ]
        text = " | ".join(lines)

        author = self._field(text, "Author")
        if author:
            novel.author = author
        translator = self._field(text, "Translator")
        if translator:
            novel.translators = [translator]
        editors = self._field(text, "Editors")
        if editors:
            novel.editors = [e.strip() for e in editors.split(",") if e.strip()]

        # Status comes from the info line only, so a word in the synopsis cannot change it.
        status = self._info_status(soup)
        if status is not None:
            novel.status = status

        novel.synopsis = self._synopsis(lines)

        slug = urlparse(novel.url).path.rstrip("/").split("/")[-1]
        seen = set()
        for a in soup.select("a[href]"):
            href = self.absolute_url(str(a.get("href") or "")).split("#")[0]
            m = _CHAPTER_RE.match(href)
            if not m or m.group(1) != slug or "replytocom" in href:
                continue
            if href in seen or m.group(2) in {"comments", "feed"}:
                continue
            seen.add(href)
            # The first link is the "Start Reading" button, so titles come from the slug then.
            text = re.sub(r"\s*\(NEW\)\s*$", "", a.get_text(" ", strip=True))
            if not text or text.lower() in _BUTTON_TEXT:
                text = m.group(2).replace("-", " ").title()
            novel.add_chapter(url=href, title=text)

        if not novel.chapters:
            logger.warning("No chapters found for %s", novel.url)

    @staticmethod
    def _story_widgets(soup: PageSoup) -> List[PageSoup]:
        # The chapter text is in the theme post-content widget; comments and the short
        # nav/credit widgets around it are not story text.
        widgets = []
        for w in soup.select(".elementor-widget-container"):
            parent = w.parent
            widget_type = str(parent.get("data-widget_type") or "") if parent else ""
            if widget_type.startswith("theme-post-content"):
                widgets.append(w)
        if widgets:
            return widgets
        # Fallback: the non-comment text widget with the most paragraph text.
        best: Optional[PageSoup] = None
        best_len = 0
        for w in soup.select(".elementor-widget-container"):
            parent = w.parent
            widget_type = str(parent.get("data-widget_type") or "") if parent else ""
            if widget_type.startswith("post-comments"):
                continue
            n = sum(len(p.get_text(strip=True)) for p in w.find_all("p"))
            if n > best_len:
                best, best_len = w, n
        return [best] if best is not None else []

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        paragraphs = [p for w in self._story_widgets(soup) for p in w.find_all("p")]
        body_text = " ".join(p.get_text(" ", strip=True) for p in paragraphs)
        if not body_text:
            chapter.body = ""
            return
        if len(body_text) < 200 and _LOCK_RE.search(body_text):
            # Locked placeholder: returned empty so the caller skips it.
            logger.info("Locked chapter skipped: %s", chapter.url)
            chapter.body = ""
            return

        # Promo and theft notices appear at the head, middle and end of the text, in
        # paragraphs of up to ~600 characters: drop any paragraph that matches.
        slug_m = _CHAPTER_RE.match(chapter.url)
        slug = slug_m.group(1) if slug_m else ""
        kept = [
            p
            for p in paragraphs
            if not _is_promo(p.get_text(" ", strip=True)) and not _is_other_novel_links(p, slug)
        ]

        # Credit lines open the chapter.
        start = 0
        while (
            start < len(kept)
            and len(kept[start].get_text(strip=True)) < 120
            and _CREDIT_RE.match(kept[start].get_text(" ", strip=True))
        ):
            start += 1

        wrap_html = "".join(str(p) for p in kept[start:])
        wrap = self.scraper.make_soup(f"<div>{wrap_html}</div>").select_one("div")
        chapter.body = self.cleaner.extract_contents(wrap) if wrap else ""

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
