from html import escape
import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

_CHALLENGE_MARKERS = ("Just a moment", "cf-browser-verification", "captcha-delivery")


def _normalize(text: str) -> str:
    return (text or "").strip().lower()


SITE = "https://haodoo.net"
BOOK_ID_RE = re.compile(r"M=book&P=([0-9A-Za-z]+)")
READ_ONLINE_RE = re.compile(r"ReadOnline\('([^']+)',\s*'book'\)")
SET_TITLE_RE = re.compile(r"SetTitle\(\"([^\"]+)\"\)")
AUTHOR_BOOK_TITLE_RE = re.compile(r"([^\W_]{1,10})《([^《》]+)》")
MAX_ID_RE = re.compile(r"maxChapterID\s*=\s*(\d+)")
CHAPTER_HEAD_RE = re.compile(r"第[〇○零一二三四五六七八九十百千萬\d]+回")
CHAPTER_HEAD_START_RE = re.compile(r"^\s*" + CHAPTER_HEAD_RE.pattern)
PAGE_NUM_RE = re.compile(r"^第\s*\d+。?$")
PAGE_PREFIX_RE = re.compile(r"^第\s*\d+。\s*")
FRONT_MATTER_RE = re.compile(r"^\s*︽|^\s*好讀書櫃")
ENDING_RE = re.compile(r"完結|完结")
# Red-font candidates for the author fallback: site UI (search box) and reader comment dates.
AUTHOR_REJECT_RE = re.compile(r"google|搜尋|[\s-]", re.IGNORECASE)
AUTHOR_MAX_LEN = 20

BROWSE_CATEGORIES = [
    "100",
    "martial",
    "wisdom",
    "history",
    "mystery",
    "romance",
    "scifi",
    "fiction",
]
MAX_BROWSE_PAGES = 30
MAX_VOLUMES = 50
MAX_CHAPTERS = 500
_CATALOG_TTL = 7 * 24 * 60 * 60
_CATALOG: Optional[List[Dict[str, Any]]] = None
_CATALOG_AT = 0.0


class HaodooCrawler(SoupTemplate):
    base_url = [
        "https://haodoo.net/",
    ]
    language = "zh"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def _catalog_entries(self, cat: str, page: int) -> List[Tuple[str, str]]:
        """Like _listing_entries, but fails fast on a bot challenge page."""
        resp = self.scraper.get(f"{SITE}/?M=hd&P={cat}-{page}")
        if any(marker in resp.text[:4096] for marker in _CHALLENGE_MARKERS):
            raise LNException(f"Listing {cat}-{page} is a bot challenge, catalog not built")
        return self._parse_entries(self.scraper.make_soup(resp))

    def _download_all_novels(self) -> List[Dict[str, Any]]:
        """Walk every category listing sequentially. The same held-page rule drops
        the generic repeated page past the last real one."""
        records: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for cat in BROWSE_CATEGORIES:
            held: List[Tuple[str, str]] = []
            held_ids: Set[str] = set()
            for page in range(1, MAX_BROWSE_PAGES + 1):
                entries = self._catalog_entries(cat, page)
                ids = {sid for sid, _ in entries}
                if ids and ids == held_ids:
                    held = []
                    break
                self._add_records(held, records, seen)
                held, held_ids = entries, ids
                if not ids:
                    break
            else:
                logger.warning(
                    "haodoo: page cap (%d) reached in category %s",
                    MAX_BROWSE_PAGES,
                    cat,
                )
                self._add_records(held, records, seen)
        return records

    @staticmethod
    def _add_records(
        entries: List[Tuple[str, str]],
        records: List[Dict[str, Any]],
        seen: Set[str],
    ) -> None:
        for sid, title in entries:
            if sid in seen:
                continue
            seen.add(sid)
            records.append({"title": title, "url": f"{SITE}/?M=book&P={sid}"})

    def _fetch_all_novels(self) -> List[Dict[str, Any]]:
        global _CATALOG, _CATALOG_AT
        now = time.time()
        if _CATALOG is not None and now - _CATALOG_AT < _CATALOG_TTL:
            return _CATALOG
        records = self._download_all_novels()
        _CATALOG = records
        _CATALOG_AT = now
        return records

    def search(self, query: str) -> Iterable[SearchResult]:
        """haodoo.net search is client-side (Google CSE) with no endpoint, so match
        the query against the category catalog."""
        terms = [_normalize(t) for t in query.split() if t.strip()]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._fetch_all_novels():
            if all(term in _normalize(rec.get("title", "")) for term in terms):
                results.append(SearchResult(title=rec["title"], url=rec["url"]))
                if len(results) >= 20:
                    break
        return results

    @staticmethod
    def _parse_entries(soup: PageSoup) -> List[Tuple[str, str]]:
        entries: List[Tuple[str, str]] = []
        for a in soup.select("a[href]"):
            match = BOOK_ID_RE.search(str(a.get("href") or ""))
            if not match or match.group(1).startswith("audio"):
                continue
            title = a.text.strip("【】《》").strip()
            if title:
                entries.append((match.group(1), title))
        return entries

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        match = BOOK_ID_RE.search(novel.url)
        if match:
            novel.url = f"{SITE}/?M=book&P={match.group(1)}"
        logger.info("Visiting %s", novel.url)
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        # The title is set by an inline script as SetTitle("作者【书名】").
        match = SET_TITLE_RE.search(str(soup))
        match = require(match, "novel title", novel.url)
        raw = match.group(1).strip()
        author, title = "", raw
        if "【" in raw:
            author, _, rest = raw.partition("【")
            title = rest.rstrip("】").strip()
        else:
            # Only the exact "<author>《<title>》" shape is split.
            author_match = AUTHOR_BOOK_TITLE_RE.fullmatch(raw)
            if author_match:
                author, title = author_match.group(1), author_match.group(2).strip()
        novel.title = title or raw
        if author.strip():
            novel.author = author.strip()

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        if not novel.author:
            novel.author = self._author_fallback(soup)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        lines = [line.strip() for line in soup.get_text("\n", strip=True).split("\n")]
        syn = self._synopsis_lines(lines)
        if syn:
            novel.synopsis = "".join(f"<p>{escape(p, quote=False)}</p>" for p in syn)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        lines = [line.strip() for line in soup.get_text("\n", strip=True).split("\n")]
        novel.tags = ["世紀百強"] if "世紀百強" in lines else []

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        lines = [line.strip() for line in soup.get_text("\n", strip=True).split("\n")]
        if ENDING_RE.search(" ".join(lines)):
            novel.status = NovelStatus.completed.value

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        img = soup.select_one("img[src*='covers/']")
        if img and img.get("src"):
            novel.cover_url = self.absolute_url(img["src"])

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        match = BOOK_ID_RE.search(novel.url)
        book_id = match.group(1) if match else novel.url
        logger.info("Getting volumes and chapters...")
        volumes: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        for btn in soup.select("input[onclick]"):
            btn_match = READ_ONLINE_RE.search(str(btn.get("onclick") or ""))
            if not btn_match or btn_match.group(1) in seen:
                continue
            seen.add(btn_match.group(1))
            volumes.append((btn_match.group(1), self._volume_label(btn)))
        if not volumes:
            raise LNException(f"Missing volume list at {novel.url}")
        if len(volumes) > MAX_VOLUMES:
            logger.warning(
                "Book %s: dropping %d volumes beyond MAX_VOLUMES=%d",
                book_id,
                len(volumes) - MAX_VOLUMES,
                MAX_VOLUMES,
            )

        chapter_seen: Set[str] = set()
        for volid, label in volumes[:MAX_VOLUMES]:
            vol_id = len(novel.volumes) + 1
            max_id, toc = self._read_toc(volid, book_id)
            if max_id <= 0:
                logger.warning("No chapters found for volume %s", volid)
                continue

            # Prefer the TOC lines when they line up one-to-one with the chapter ids.
            titles = (
                toc
                if len(toc) == max_id
                else [line for line in toc if CHAPTER_HEAD_RE.search(line)]
            )
            if len(titles) != max_id:
                titles = []

            start = len(novel.chapters) + 1
            for number in range(1, max_id + 1):
                url = f"{SITE}/?M=u&P={volid}:{number}&L=book"
                if url in chapter_seen:
                    continue
                chapter_seen.add(url)
                if titles:
                    title = titles[number - 1]
                else:
                    title = self._title_from_body(url)
                novel.add_chapter(
                    title=title or f"Chapter {number}",
                    url=url,
                    volume=vol_id,
                )

            count = len(novel.chapters) - start + 1
            if count <= 0:
                continue
            novel.add_volume(
                id=vol_id,
                title=label or f"Volume {vol_id}",
            )
        if not novel.chapters:
            raise LNException(f"Missing chapter list at {novel.url}")
        logger.info("Found %d chapters in %d volumes", len(novel.chapters), len(novel.volumes))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        pre = soup.select_one("pre#SourceText")
        if not pre:
            logger.warning("No reader body in %s", chapter.url)
            chapter.body = ""
            return

        parts: List[str] = []
        leading = True
        for line in pre.get_text("\n").split("\n"):
            line = line.replace("　", " ").strip()
            if not line:
                continue
            # Drop the ︽…︾ banner and the 好讀書櫃 credit that open the first chapter.
            if leading and FRONT_MATTER_RE.search(line):
                continue
            leading = False
            line = self.cleaner.clean_text(line)
            if line:
                parts.append(f"<p>{escape(line, quote=False)}</p>")
        chapter.body = "".join(parts)

    def _read_toc(self, volid: str, book_id: str) -> Tuple[int, List[str]]:
        """Return (maxChapterID, non-empty TOC lines) from the volume's reader page N=0."""
        soup = self.scraper.get_soup(f"{SITE}/?M=u&P={volid}:0&L=book")
        match = MAX_ID_RE.search(str(soup))
        found = int(match.group(1)) if match else 0
        max_id = min(found, MAX_CHAPTERS)
        if found > MAX_CHAPTERS:
            logger.warning(
                "Book %s, volume %s: dropping %d chapters beyond MAX_CHAPTERS=%d",
                book_id,
                volid,
                found - MAX_CHAPTERS,
                MAX_CHAPTERS,
            )
        toc: List[str] = []
        pre = soup.select_one("pre#SourceText")
        if pre:
            for line in pre.get_text("\n").split("\n"):
                # Collapse U+3000 and spaces; some TOC headings have a stray space before 回.
                line = re.sub(r"\s*(?=回)", "", " ".join(line.split()))
                if line:
                    toc.append(line)
        return max_id, toc

    def _title_from_body(self, url: str) -> str:
        """Fallback chapter title: the first 第…回 heading in the reader body."""
        soup = self.scraper.get_soup(url)
        pre = soup.select_one("pre#SourceText")
        if pre:
            for line in pre.get_text("\n").split("\n"):
                line = " ".join(line.split())
                if CHAPTER_HEAD_START_RE.search(line):
                    return line
        return ""

    @staticmethod
    def _author_fallback(soup: PageSoup) -> str:
        """First red <font> on the page that looks like a name; on this layout it holds the author.
        Red fonts also carry site UI (e.g. 搜尋好讀 - Google) and comment dates, which are rejected."""
        for font in soup.find_all("font"):
            text = font.text
            if str(font.get("color") or "").upper() != "CC0000" or not text:
                continue
            if len(text) > AUTHOR_MAX_LEN or AUTHOR_REJECT_RE.search(text):
                continue
            return text
        return ""

    @staticmethod
    def _volume_label(btn: PageSoup) -> str:
        """The volume name is the nearest text node before its ReadOnline button, e.g. 《射鵰英雄傳一》."""
        if not btn.tag:
            return ""
        for sibling in btn.tag.previous_siblings:
            if isinstance(sibling, NavigableString):
                text = str(sibling).strip()
                if text:
                    return text.strip("《》").strip()
        return ""

    @staticmethod
    def _synopsis_lines(lines: List[str]) -> List[str]:
        """Paragraphs after the 名列 (ranking) line, up to the errata (勘誤表) block."""
        start = next((i + 1 for i, line in enumerate(lines) if "名列" in line), None)
        if start is None:
            return []
        out: List[str] = []
        for line in lines[start:]:
            if "勘誤表" in line or FRONT_MATTER_RE.search(line):
                break
            # A page marker can share its line with the next label (第 26。作者 …).
            line = PAGE_PREFIX_RE.sub("", line).strip()
            if not line or PAGE_NUM_RE.match(line) or line == "世紀百強":
                continue
            out.append(line)
        return out
