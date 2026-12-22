import html
import logging
import re
from typing import Dict, Iterable, List, Optional, Set, Tuple
import unicodedata
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_NOVEL_ID_RE = re.compile(r"/novelbooks/(\d+)")
_CHAPTER_ID_RE = re.compile(r"/read/(\d+)/\?([^\s\"'#]+)")
_SUBSTR_RE = re.compile(
    r"([\w$]+)\s*\[[^\]]*\]\s*\.substr\("
    r"\s*[\w$]+\s*\*\s*([\w$]+|\d+)\s*%\s*([\w$]+|\d+)\s*,\s*([\w$]+|\d+)\s*\)"
)
_CHANNEL_RE = re.compile(r"%74%2f(\d+)%")
_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_STYLE_RE = re.compile(r"<style\b[^>]*>.*?</style\s*>", re.IGNORECASE | re.DOTALL)
_AD_COMMENT_RE = re.compile(r"<!--\s*<div\b.*?</div>\s*-->", re.IGNORECASE | re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_END_MARK_RE = re.compile(r"\s*[（(]本章完[）)]\s*$")
_PROMO_RE = re.compile(r"最快更新.*最新章[節节]")
_AUTHOR_PREFIX_RE = re.compile(r"^作者\s*[:：]?\s*")
_IMG_SRC_RE = re.compile(
    r"<img\b[^>]*?\bsrc\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>\"']+))",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")
_ILLUSTRATION_TITLE_RE = re.compile(r"插图|插圖|彩頁|彩页|illustration", re.IGNORECASE)
_MAX_SEARCH_PAGES = 2  # 24 cards/page; the source keeps at most 50 results
_MAX_RESULTS = 50

# Look-alike glyphs the site substitutes into its domain watermark
# (e.g. ⒏ВOOK.cОm, ⑧ΝｏvΕＬ．Ｃom). NFKC handles fullwidth/circled forms;
# this map covers the Cyrillic, Greek, box-drawing and katakana homoglyphs.
_CONFUSABLES = str.maketrans(
    {
        "А": "A",
        "а": "a",
        "В": "B",
        "Ь": "B",
        "ь": "b",
        "С": "C",
        "с": "c",
        "Е": "E",
        "е": "e",
        "Ё": "E",
        "ё": "e",
        "К": "K",
        "к": "k",
        "М": "M",
        "м": "m",
        "Н": "H",
        "н": "h",
        "О": "O",
        "о": "o",
        "Р": "P",
        "р": "p",
        "Т": "T",
        "т": "t",
        "Х": "X",
        "х": "x",
        "У": "Y",
        "у": "y",
        "Α": "A",
        "Β": "B",
        "Ε": "E",
        "Η": "H",
        "Ι": "I",
        "Κ": "K",
        "Μ": "M",
        "Ν": "N",
        "Ο": "O",
        "Ρ": "P",
        "Τ": "T",
        "Χ": "X",
        "Ζ": "Z",
        "ο": "o",
        "ν": "v",
        "σ": "o",
        "ρ": "p",
        "τ": "t",
        "χ": "x",
        "ι": "i",
        "κ": "k",
        "┕": "l",
        "┗": "l",
        "└": "l",
        "ヨ": "e",
    }
)
_WATERMARKS = {"8bookcom", "8novelcom"}


def _decode(content: bytes, content_type: str = "") -> str:
    """Decode a page by its declared charset, falling back UTF-8 → GBK → Big5."""
    declared = ""
    meta_match = re.search(
        rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w-]+)", content[:4096], re.IGNORECASE
    )
    if meta_match:
        declared = meta_match.group(1).decode("ascii", "ignore").lower()
    if not declared:
        ct_match = re.search(r"charset=([\w-]+)", content_type or "", re.IGNORECASE)
        if ct_match:
            declared = ct_match.group(1).lower()
    candidates: List[str] = []
    if declared:
        candidates.append("gbk" if declared.startswith("gb") else declared)
    candidates.extend(["utf-8", "gbk", "big5"])
    for encoding in dict.fromkeys(candidates):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
        except LookupError:  # unknown encoding name from a declared charset
            continue
    return content.decode("utf-8", "replace")


def _is_watermark(line: str) -> bool:
    key = unicodedata.normalize("NFKC", line).translate(_CONFUSABLES).casefold()
    return _NON_ALNUM_RE.sub("", key) in _WATERMARKS


def _chapter_kind(title: str) -> Optional[str]:
    return "illustration" if _ILLUSTRATION_TITLE_RE.search(title) else None


def _clean_body(text: str) -> str:
    """Turn the ``<br>``-separated fragment into ``<p>`` paragraphs."""
    text = _SCRIPT_RE.sub("", text)
    text = _STYLE_RE.sub("", text)
    text = _AD_COMMENT_RE.sub("", text)
    text = _COMMENT_RE.sub("", text)
    paragraphs: List[str] = []
    for piece in _BR_RE.split(text):
        piece = _TAG_RE.sub("", piece)
        piece = html.unescape(piece).replace("\u3000", "").strip()
        if not piece:
            continue
        if _is_watermark(piece):
            continue
        if len(piece) < 80 and _PROMO_RE.search(piece):
            continue
        piece = _END_MARK_RE.sub("", piece).strip()
        if piece:
            paragraphs.append(piece)
    return "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)


def _clean_cid(raw: str) -> str:
    """Chapter id from the query part, mirroring the site's own JS cleanup."""
    raw = re.split(r"[&#_\-]", raw, maxsplit=1)[0]
    return re.sub(r"[A-Za-z.]", "", raw)


def _var_value(script: str, token: str) -> int:
    if token.isdigit():
        return int(token)
    match = re.search(rf"(?<![\w$]){re.escape(token)}(?![\w$])\s*=\s*(\d+)", script)
    if not match:
        raise LNException(f"Cannot resolve JS constant {token!r} on chapter page")
    return int(match.group(1))


class Novel8Crawler(SoupTemplate):
    base_url = [
        "https://8novel.com/",
        "https://www.8novel.com/",
    ]
    language = "zh"
    can_search = True
    request_rate_limit = 1
    _params_cache: Dict[str, Tuple[str, int, int, int, str]]

    def initialize(self) -> None:
        self._params_cache = {}

    def _soup(self, url: str) -> PageSoup:
        response = self.scraper.get(url)
        text = _decode(response.content, str(response.headers.get("content-type", "")))
        return self.scraper.make_soup(text)

    def _card(self, link: PageSoup) -> PageSoup:
        node = link.parent
        while node:
            class_attr = node.attrs.get("class") or []
            if isinstance(class_attr, str):
                classes = class_attr.split()
            else:
                classes = [str(c) for c in class_attr]
            if any(c.startswith("col-") for c in classes):
                return node
            node = node.parent
        return link

    def _parse_listing(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for link in soup.select('a[href*="/novelbooks/"]'):
            if link.closest(".search_key_top") or link.closest(".search_top_sm_li"):
                continue
            match = _NOVEL_ID_RE.search(str(link.get("href") or ""))
            if not match or match.group(1) in seen:
                continue
            seen.add(match.group(1))
            card = self._card(link)
            title = ""
            title_tag = card.select_one("li.nowraphide")
            if title_tag:
                title = title_tag.text
            if not title:
                text_link = card.select_one("a.text-blue")
                if text_link:
                    title = str(text_link.get("title") or "").strip() or text_link.get_text(
                        " ", strip=True
                    )
            if not title:
                title_attr = str(link.get("title") or "").strip()
                title = title_attr if len(title_attr) < 80 else link.text
            if not title:
                continue
            info_parts: List[str] = []
            for selector in (".search_author", ".cat-smbtn"):
                tag = card.select_one(selector)
                if tag and tag.text:
                    info_parts.append(tag.text)
            count_tag = card.select_one(".more-right-eps") or card.select_one("eps")
            if count_tag and count_tag.text:
                info_parts.append(count_tag.get_text(" ", strip=True))
            end_tag = card.select_one(".more-right-end")
            if end_tag and end_tag.text:
                info_parts.append(end_tag.text)
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(link["href"]),
                    info=" | ".join(info_parts),
                    cover=image_url(self, card.select_one("img")),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        if not query.strip():
            return []
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            url = f"{self.scraper.origin.rstrip('/')}/search/?key={quote(query)}"
            if page > 1:
                url += f"&page={page}"
            fresh = [r for r in self._parse_listing(self._soup(url)) if r.url not in seen]
            if not fresh:
                break
            seen.update(r.url for r in fresh)
            results.extend(fresh)
            if len(results) >= _MAX_RESULTS:
                break
        return results[:_MAX_RESULTS]

    @staticmethod
    def _is_locked(link: PageSoup) -> bool:
        for tag in link.find_all(True):
            class_attr = tag.attrs.get("class") or []
            if isinstance(class_attr, str):
                class_attr = class_attr.split()
            classes = " ".join(str(c) for c in class_attr)
            tokens = re.split(r"[\s_-]+", classes.lower())
            if any(t in tokens for t in ("vip", "lock", "locked")) or "fa-lock" in tokens:
                return True
        return False

    @staticmethod
    def _meta(soup: PageSoup, prop: str) -> str:
        tag = soup.select_one(f'meta[property="{prop}"]')
        return str(tag.get("content") or "").strip() if tag else ""

    @staticmethod
    def _text_of(soup: PageSoup, selector: str) -> str:
        tag = soup.select_one(selector)
        return tag.get_text(" ", strip=True) if tag else ""

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self._soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        novel.title = (
            self._meta(soup, "og:title")
            or self._meta(soup, "og:novel:book_name")
            or self._text_of(soup, "li.h2")
        )

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = self._meta(soup, "og:novel:author") or _AUTHOR_PREFIX_RE.sub(
            "", self._text_of(soup, ".item-info-author")
        )
        novel.author = author.strip()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = self._meta(soup, "og:image")
        novel.cover_url = (
            self.absolute_url(cover)
            if cover
            else image_url(self, soup.select_one(".item-cover img"))
        )

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = self._text_of(soup, "li.full_text") or self._meta(soup, "og:description")

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        category = self._meta(soup, "og:novel:category")
        if category:
            novel.genres = [category]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status_text = self._text_of(soup, ".item-info-status")
        if any(word in status_text for word in ("完結", "完结", "完成")):
            novel.status = NovelStatus.completed.value
        elif any(
            word in status_text for word in ("停更", "暫停", "暂停", "斷更", "断更", "休更", "休刊")
        ):
            novel.status = NovelStatus.hiatus.value
        elif any(word in status_text for word in ("連載", "连载")):
            novel.status = NovelStatus.ongoing.value
        else:
            novel.status = NovelStatus.unknown.value

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        locked = 0
        seen: Set[str] = set()
        base = self.scraper.origin.rstrip("/")

        def group_items(container: PageSoup) -> Tuple[List[Tuple[str, str]], int]:
            items: List[Tuple[str, str]] = []
            skipped = 0
            for link in container.select("a.episode_li[href]"):
                match = _CHAPTER_ID_RE.search(str(link.get("href") or ""))
                if not match:
                    continue
                novel_id, cid = match.group(1), _clean_cid(match.group(2))
                if not cid or cid in seen:
                    continue
                seen.add(cid)
                if self._is_locked(link):
                    skipped += 1
                    continue
                title = re.sub(r"\s+", " ", link.get_text(" ", strip=True)).strip()
                url = f"{base}/read/{novel_id}/?{cid}"
                items.append((title, url))
            return items, skipped

        folders = soup.select("div.folder")
        if folders:
            for folder in folders:
                heading = folder.select_one("h3.px-2")
                vtitle = ""
                if heading:
                    vtitle = re.sub(r"\s*/\s*\d+\s*$", "", heading.get_text(" ", strip=True))
                    vtitle = re.sub(r"\s+", " ", vtitle).strip()
                items, skipped = group_items(folder)
                locked += skipped
                if not items:
                    continue
                volume_id = len(novel.volumes) + 1
                novel.add_volume(id=volume_id, title=vtitle)
                for title, url in items:
                    novel.add_chapter(
                        title=title,
                        url=url,
                        volume=volume_id,
                        kind=_chapter_kind(title),
                    )
        else:
            items, skipped = group_items(soup.select_one(".subtitles") or soup)
            locked += skipped
            for title, url in items:
                novel.add_chapter(url=url, title=title, kind=_chapter_kind(title))
        if locked:
            logger.info("Skipped %d locked chapters of %s", locked, novel.title)
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def _chapter_params(self, novel_id: str, chapter_url: str) -> Tuple[str, int, int, int, str]:
        """(blob, multiplier, modulus, suffix length, channel) for one novel."""
        cache = getattr(self, "_params_cache", None)
        if cache is None:
            cache = {}
            self._params_cache = cache
        if novel_id in cache:
            return cache[novel_id]
        match = _CHAPTER_ID_RE.search(chapter_url)
        page_url = chapter_url
        if match:
            page_url = (
                f"{self.scraper.origin.rstrip('/')}/read/{match.group(1)}"
                f"/?{_clean_cid(match.group(2))}"
            )
        response = self.scraper.get(page_url)
        script = _decode(response.content, str(response.headers.get("content-type", "")))
        substr = _SUBSTR_RE.search(script)
        if not substr:
            raise LNException(f"No body URL builder found on chapter page {page_url}")
        arr_name = substr.group(1)
        arr = re.search(rf"var\s+{re.escape(arr_name)}\s*=\s*\"([\d,]+)\"", script) or re.search(
            rf"{re.escape(arr_name)}\s*=\s*\"([\d,]+)\"", script
        )
        if not arr:
            raise LNException(f"No chapter id list found on chapter page {page_url}")
        blob = arr.group(1).split(",")[-1]
        mult = _var_value(script, substr.group(2))
        mod = _var_value(script, substr.group(3))
        length = _var_value(script, substr.group(4))
        get_at = script.find("$.get")
        segment = script[max(0, get_at - 2000) : get_at + 2000] if get_at >= 0 else script
        channel_match = _CHANNEL_RE.search(segment) or _CHANNEL_RE.search(script)
        if not channel_match:
            raise LNException(f"No channel number found on chapter page {page_url}")
        channel = channel_match.group(1)
        params = (blob, mult, mod, length, channel)
        cache[novel_id] = params
        return params

    def download_chapter(self, chapter: Chapter) -> None:
        match = _CHAPTER_ID_RE.search(chapter.url or "")
        novel_match = _NOVEL_ID_RE.search(self.novel_url or "")
        if match:
            novel_id = match.group(1)
            cid = _clean_cid(match.group(2))
        elif novel_match:
            novel_id = novel_match.group(1)
            cid = ""
        else:
            raise LNException(f"Cannot find novel/chapter id in {chapter.url!r}")
        if not cid.isdigit():
            raise LNException(f"Cannot find chapter id in {chapter.url!r}")
        blob, mult, mod, length, channel = self._chapter_params(novel_id, chapter.url)
        start = (int(cid) * mult) % mod
        suffix = blob[start : start + length]
        url = f"{self.scraper.origin.rstrip('/')}/txt/{channel}/{novel_id}/{cid}{suffix}.html"
        response = self.scraper.get(url)
        text = _decode(response.content, str(response.headers.get("content-type", "")))
        lowered = text.lower()
        if any(tag in lowered for tag in ("<html", "<head", "<title", "<body")):
            raise LNException(f"Unexpected body page for {url}")
        body = _clean_body(text)
        if body:
            chapter.body = body
            return
        images: List[str] = []
        for match_img in _IMG_SRC_RE.finditer(text):
            src = next((g for g in match_img.groups() if g), "")
            src = html.unescape(src).strip()
            if src:
                absolute = self.absolute_url(src, chapter.url)
                images.append(f'<p><img src="{html.escape(absolute, quote=True)}"></p>')
        if images:
            chapter.body = "".join(images)
            return
        raise LNException(f"Empty chapter body for {url}")
