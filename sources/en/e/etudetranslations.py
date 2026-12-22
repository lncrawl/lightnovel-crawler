"""etudetranslations.com (Etude Translations) — Madara translation-group site."""

import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_GATE_RE = re.compile(
    r"To view this content, you must be a member|available exclusively to members|Unlock with Patreon",
    re.IGNORECASE,
)
_PROMO_RE = re.compile(
    r"(?i)(novel updates|discord\.gg|discord!|patreon\.com|ko-fi\.com|join my discord|"
    r"enjoying the story|enjoy this novel|consider reading at|etudetranslations\.com|"
    r"leave a rating|hey everyone|hi guys|release frequency|thanks for your support|"
    r"updates?:\s*\d+\s*/\s*week)"
)
_SHORT_BLOCK = 300
_TL_RE = re.compile(r"^TL\s*:\s*(.+)$", re.IGNORECASE)
_CHAPTER_NUM_RE = re.compile(r"\d")
_LAST_NUM_RE = re.compile(r"(\d+)$")
_TIER_RE = re.compile(r"^\s*\[[^\]]+\]\s*")
_RANGE_TAIL_RE = re.compile(r"\s+[\d\s+\-–]+$")
_NOTICE_RE = re.compile(r"translation (?:is )?paused|hiatus|announcement|\bnotice\b", re.IGNORECASE)


def _chapter_num(url: str) -> str:
    match = _LAST_NUM_RE.search(url.rstrip("/").rsplit("/", 1)[-1])
    return match.group(1) if match else ""


def _tier_titles(title: str) -> Set[str]:
    core = _TIER_RE.sub("", title, count=1).strip().casefold()
    return {core, _RANGE_TAIL_RE.sub("", core)}


class EtudeTranslationsCrawler(MadaraTLTemplate):
    base_url = ["https://etudetranslations.com/"]
    language = "en"

    locked_body_re = _GATE_RE

    def parse_madara_chapters(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_madara_chapters(soup, novel)
        keep = [
            c
            for c in novel.chapters
            if _CHAPTER_NUM_RE.search(c.url.rstrip("/").rsplit("/", 1)[-1])
            and not _NOTICE_RE.search(c.title)
        ]
        if len(keep) < len(novel.chapters):
            logger.info("Dropped %d notice or unnumbered row(s)", len(novel.chapters) - len(keep))
        novel.chapters = [
            Chapter(id=i, title=ch.title, url=ch.url, volume=ch.volume)
            for i, ch in enumerate(keep, 1)
        ]

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_credits_and_promo(soup)
        super().parse_chapter_body(soup, chapter)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        html = novel.synopsis or ""
        if not html:
            return
        frag = self.scraper.make_soup(html).body
        if not frag:
            return
        for block in frag.find_all(["p", "div"]):
            text = block.get_text(" ", strip=True)
            if len(text) < _SHORT_BLOCK and _PROMO_RE.search(text):
                block.decompose()
        novel.synopsis = self.cleaner.extract_contents(frag)

    def _strip_credits_and_promo(self, body: PageSoup) -> None:
        for p in body.find_all("p"):
            lines = [ln.strip() for ln in p.get_text("\n").split("\n") if ln.strip()]
            if lines and _TL_RE.match(lines[0]):
                p.decompose()
        for block in body.find_all(["p", "div"]):
            text = block.get_text(" ", strip=True)
            if text and len(text) < _SHORT_BLOCK and _PROMO_RE.search(text):
                block.decompose()

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        for tag in super().select_search_item_list(str(query)):
            a = tag.select_one(".post-title h3 a, .post-title a")
            if not a or not _TIER_RE.match(a.get_text(" ", strip=True)):
                yield tag

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        extra = self._paid_listing_count(novel.title, novel.chapters)
        if extra:
            logger.info(
                "Skipped %d locked chapter(s) of %s (paid tier listings)",
                extra,
                self.novel_url,
            )

    def _paid_listing_count(self, title: str, chapters: List[Chapter]) -> int:
        base = title.casefold()
        free = {_chapter_num(c.url) for c in chapters}
        nums: Set[str] = set()
        for tag in super().select_search_item_list(title):
            a = tag.select_one(".post-title h3 a, .post-title a")
            if not a:
                continue
            label = a.get_text(" ", strip=True)
            if not _TIER_RE.match(label) or base not in _tier_titles(label):
                continue
            try:
                nums |= self._card_chapter_nums(self.absolute_url(a.get("href")))
            except Exception as e:
                logger.info("Paid listing %s not counted: %s", label, e)
        return len(nums - free - {""})

    def _card_chapter_nums(self, url: str) -> Set[str]:
        soup = self.scraper.get_soup(url)
        saved_url = self.novel_url
        self.novel_url = url
        try:
            lst = self.fetch_chapter_list_soup(soup)
        finally:
            self.novel_url = saved_url
        out: Set[str] = set()
        for li in lst.select("li.wp-manga-chapter"):
            a = li.select_one("a[href]")
            if not a or _NOTICE_RE.search(a.get_text(" ", strip=True)):
                continue
            out.add(_chapter_num(a.get("href")))
        return out
