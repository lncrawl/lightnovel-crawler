import logging
import re
from typing import Dict, Iterable, List, Optional
from urllib.parse import urlencode

from ..core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume
from ..core.models import parse_status as to_status
from ..exceptions import LNException

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "on going": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hiatus": NovelStatus.hiatus.value,
}
_LOCK_SELECTOR = ".coin-price-pill, img[alt=Locked], .fa-lock"
_LOCK_EMOJI = "\U0001f512"
_ADULT_TERMS = {"adult", "smut", "hentai", "erotica", "r18", "r-18", "r19", "18+"}
_TRANSLATOR_LABELS = ("translator", "translation", "translated", "team")
_TL_MARK_RE = re.compile(r"\(\s*TL\s*\)", re.IGNORECASE)
_DONE_BY_RE = re.compile(r"\bDone by\b", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"placeholder|no-?image|default|blank", re.IGNORECASE)
_EDITION_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")


def _label(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(":").strip().lower()


def _row_locked(row: PageSoup) -> bool:
    num = row.select_one(".epl-num")
    title = row.select_one(".epl-title")
    num_text = num.get_text(" ", strip=True) if num else ""
    title_text = title.get_text(" ", strip=True) if title else ""
    return (
        _LOCK_EMOJI in num_text
        or _LOCK_EMOJI in title_text
        or "[locked]" in num_text.lower()
        or title_text.startswith("Protected:")
    )


def _cell_values(tag: PageSoup) -> List[str]:
    links = [a.get_text(" ", strip=True) for a in tag.select("a")]
    values = links or [tag.get_text(" ", strip=True)]
    return [v for v in dict.fromkeys(values) if v]


def _rows_matching(rows: Dict[str, List[str]], prefixes: Iterable[str]) -> List[str]:
    out: List[str] = []
    for key, values in rows.items():
        if key.startswith(tuple(prefixes)):
            out.extend(values)
    return list(dict.fromkeys(out))


class MangaStreamTemplate(SoupTemplate):
    is_template = True

    search_item_list_selector = ".listupd > article, .listupd .bsx"
    search_item_url_selector = "a.tip, a[href]"
    search_item_title_selector = "h2, span.ntitle, .tt, a.tip"
    search_item_info_selector = "span.nchapter"

    novel_title_selector = "h1.entry-title"
    novel_cover_selector = ".thumbook img, meta[property='og:image'],.sertothumb img"
    novel_author_selector = ".spe a[href*='/writer/']"
    novel_tags_selector = ".bottom.tags a[href*='/tag/']"
    novel_genres_selector = ".bottom.genred a[href*='/genre/'], .genred a[href*='/genre/']"
    novel_status_selector = ".sertostat"
    novel_alt_titles_selector = ".infox .alter, .sertoinfo .alter"
    novel_synopsis_selector = ".entry-content"

    chapter_title_selector = ".epl-title"
    chapter_body_selector = "#readernovel, #readerarea, .entry-content"

    def initialize(self) -> None:
        self.cleaner.bad_tags.update(["h3"])

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}?{urlencode({'s': query})}"

    def image_url(self, tag: PageSoup) -> str:
        if not tag:
            return ""
        for attr in ("data-src", "data-lazy-src", "src", "content"):
            url = tag.get(attr)
            if url:
                return self.absolute_url(url)
        return ""

    def parse_search_item_title(self, soup: PageSoup) -> str:
        for tag in soup.select(self.search_item_title_selector):
            title = tag.text.strip()
            if title:
                return title
        link = soup.select_one("a[title]")
        return str(link.get("title") or "").strip() if link else ""

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        first_li = tag.select_one(".eplister li")
        li_class = first_li.get_attr("class", "") if first_li else ""
        data_num = first_li.get_attr("data-num", "0") if first_li else "0"
        chapters = tag.select(".eplister li a")
        if data_num == "1" or "tseplsfrst" not in str(li_class):
            return reversed(list(chapters))
        else:
            return chapters


class MangaStreamTLTemplate(MangaStreamTemplate):
    """Translation-group flavour: info rows, locked chapters and edition/status metadata."""

    is_template = True
    can_search = True
    request_rate_limit = 1

    search_item_list_selector = ".listupd article, .listupd .bsx"

    _novel_title = ""

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        super().read_novel(novel)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1.entry-title")
        if not title:
            raise LNException("No novel title")
        novel.title = title.text.strip()
        self._novel_title = novel.title

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        img = soup.select_one(".thumbook img, .sertothumb img")
        url = self.image_url(img) if img else ""
        if not url:
            og = soup.select_one("meta[property='og:image']")
            content = og.get("content") if og else ""
            url = self.absolute_url(content) if content else ""
        novel.cover_url = "" if (not url or _PLACEHOLDER_RE.search(url)) else url

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        links = soup.select(".spe a[href*='/writer/']")
        if not links:
            block = self._info_block(soup)
            if block:
                links = block.select("a[href*='/writer/']")
        names = [a.get_text(" ", strip=True) for a in links if a.get_text(" ", strip=True)]
        if names:
            novel.author = ", ".join(dict.fromkeys(names))
        else:
            super().parse_authors(soup, novel)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        block = self._info_block(soup)
        terms = [
            a.get_text(" ", strip=True)
            for a in block.select("a[href*='/genre/']")
            if a.get_text(" ", strip=True)
        ]
        unique: Dict[str, str] = {}
        for term in terms:
            unique.setdefault(term.lower(), term)
        novel.genres = list(unique.values())

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        block = self._info_block(soup)
        terms = [
            a.get_text(" ", strip=True)
            for a in block.select("a[href*='/tag/']")
            if a.get_text(" ", strip=True)
        ]
        unique: Dict[str, str] = {}
        for term in terms:
            unique.setdefault(term.lower(), term)
        novel.tags = list(unique.values())

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".entry-content")
        if not tag:
            novel.synopsis = ""
            return
        for p in tag.find_all("p"):
            if _DONE_BY_RE.search(p.get_text(" ", strip=True)):
                p.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        rows = self._info_rows(soup)
        alts = _rows_matching(rows, ("alternative", "other name", "alt name", "also known"))
        if not alts:
            alter = soup.select_one(".infox .alter, .sertoinfo .alter")
            text = " ".join(alter.get_text(" ", strip=True).split()) if alter else ""
            alts = [text] if text else []
        if alts:
            novel.alternative_titles = alts

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        rows = self._info_rows(soup)
        status = rows.get("status") or []
        status_text = status[0] if status else ""
        if not status_text:
            badge = soup.select_one(".sertostat")
            status_text = badge.get_text(" ", strip=True) if badge else ""
        if not status_text:
            return
        word = " ".join(status_text.strip().lower().split())
        value = _STATUS.get(word) or to_status(word)
        if value:
            novel.status = value

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        rows = self._info_rows(soup)
        teams = _rows_matching(rows, _TRANSLATOR_LABELS)
        for artist in _rows_matching(rows, ("artist",)):
            if _TL_MARK_RE.search(artist):
                teams.append(_TL_MARK_RE.sub("", artist).strip(" ,;"))
        teams = [t for t in dict.fromkeys(teams) if t]
        if teams:
            novel.translators = teams

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        rows = self._info_rows(soup)
        types = _rows_matching(rows, ("type",))
        if types:
            edition = _EDITION_SUFFIX_RE.sub("", types[0]).strip()
            if edition:
                novel.edition = edition
        if any(t.lower() in _ADULT_TERMS for t in (*novel.genres, *novel.tags)):
            novel.is_adult = True

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        link = soup.select_one("a.tip[href]") or soup.select_one("h2 a[href]")
        title_tag = soup.select_one(".ntitle") or soup.select_one("h2")
        title = title_tag.get_text(" ", strip=True) if title_tag else ""
        if not title and link:
            title = str(link.get("title") or "").strip()
        info = soup.select_one("span.nchapter")
        img = soup.select_one("img")
        return SearchResult(
            title=title,
            url=self.absolute_url(link.get("href")) if link else "",
            info=info.get_text(" ", strip=True) if info else "",
            cover=self.image_url(img) if img else "",
        )

    @staticmethod
    def _info_block(soup: PageSoup) -> PageSoup:
        for selector in ("article.hentry", ".sertoinfo", ".infox"):
            block = soup.select_one(selector)
            if block:
                return block
        return PageSoup()

    def _info_terms(self, soup: PageSoup) -> List[str]:
        block = self._info_block(soup)
        if not block:
            return []
        terms = [
            a.get_text(" ", strip=True)
            for a in block.select("a[href*='/genre/'], a[href*='/tag/']")
        ]
        unique: Dict[str, str] = {}
        for term in terms:
            if term:
                unique.setdefault(term.lower(), term)
        return list(unique.values())

    def _info_rows(self, soup: PageSoup) -> Dict[str, List[str]]:
        rows: Dict[str, List[str]] = {}
        for row in soup.select(".serl"):
            key = row.select_one(".sername")
            value = row.select_one(".serval")
            if key and value:
                rows.setdefault(_label(key.get_text(" ", strip=True)), _cell_values(value))
        for span in soup.select(".spe > span"):
            label = span.find("b")
            if not label:
                continue
            label_text = label.get_text(" ", strip=True)
            links = [a.get_text(" ", strip=True) for a in span.select("a")]
            if links:
                values = links
            else:
                text = span.get_text(" ", strip=True)
                values = [text[len(label_text) :].strip()] if text.startswith(label_text) else []
            rows.setdefault(_label(label_text), [v for v in values if v])
        return rows

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        items = tag.select(".eplister li")
        if not items:
            return
        first_li = items[0]
        data_num = first_li.get_attr("data-num", "0")
        li_class = first_li.get_attr("class", "")
        newest_first = data_num == "1" or "tseplsfrst" not in li_class
        ordered = list(reversed(items)) if newest_first else list(items)

        locked = 0
        for li in ordered:
            link = li.select_one("a[href]")
            if not link:
                continue
            if li.select_one(_LOCK_SELECTOR) or _row_locked(li):
                locked += 1
                continue
            yield link
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = Chapter(id=chapter_id)
        title = soup.select_one(".epl-title") or soup.select_one("span")
        chapter.title = title.text.strip() if title else soup.get_text(" ", strip=True).strip()
        chapter.url = self.absolute_url(soup.get("href"))
        name = self._novel_title.strip()
        title_text = chapter.title or ""
        if name and title_text[: len(name)].lower() == name.lower():
            rest = title_text[len(name) :].lstrip(" -–:|")
            if rest:
                chapter.title = rest[0].upper() + rest[1:]
        return chapter

    def select_chapter_body(self, soup: PageSoup) -> PageSoup:
        return soup.select_one(self.chapter_body_selector)

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.build_chapter_url(chapter)
        soup = self.scraper.get_soup(url)
        body = self.select_chapter_body(soup)
        self.parse_chapter_body(body, chapter)
