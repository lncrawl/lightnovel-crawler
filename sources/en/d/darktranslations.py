"""Dark Translations (darktranslations.wordpress.com) - static WordPress.com pages.

No REST API. Each novel is a page at ``/<slug>/``. Its entry content links the
chapters, but not all of them: the site sitemap also lists chapter pages the
novel page leaves out. Chapters are the union of both, ordered by volume
(``/volume-N/`` in the URL), then chapter number and suffix (``-i``, ``a``...).
Novels are the top-level pages linked from the home page; there is no search,
so ``search`` filters that list.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_SITE = "https://darktranslations.wordpress.com"

_NOT_NOVELS = {
    "about",
    "author",
    "donations",
    "more-novels",
    "recruitment",
    "staff",
    "page",
}
_EDITION_RE = re.compile(r"\s*\([A-Za-z]{2,3}\)$")
_LEAF_RE = re.compile(r"^(?:(prologue)|chapter-(\d+)(?:-(i{1,2})|([a-z]))?)$")
_CREDIT_RE = re.compile(
    r"translat(?:ed|ions?|ors?)(?:\s+by)?\s*(?:\([^)]*\)\s*)?[:,]"
    r"|tlc(?:['’]?ed)?(?:\s+by)?\s*[:,]"
    r"|tl['’]?ed(?:\s+by)?\s*[:,]"
    r"|tl\s+checked\b|translation\s+checked\b"
    r"|edit(?:ed|ors?)(?:\s+by)?\s*(?:\([^)]*\)\s*)?[:,]"
    r"|(?:proofread|typeset)\w*(?:\s+by)?\s*[:,]"
    r"|imported\s+from\b|big thanks\b"
    r"|\[(?:en|ed|tl|tlc)\s*:[^\]]*\bplease thank\b"
    r"|\S{1,30}:\s*this is (?:translated|tl)\b"
    r"|translat(?:ed|ions?|ors?)\s+by\s+(?-i:[A-Z][\w'’.\-]*)"
    r"(?:(?:\s*,\s*|\s+and\s+|\s*&\s*)(?-i:[A-Z][\w'’.\-]*)){0,3}[\s.!~\-—–=*_·•|]*$"
    r"|(?:\S+\s+){0,3}tl['’]?er\s*:"
    r"|tlc\b[^:]{0,20}\bby\s*:",
    re.IGNORECASE,
)
_LABEL_RE = re.compile(r"(?:tl|tlc|ed)\s*(?:['’]?er|['’]?ed)?\s*:\s*(.+)$", re.IGNORECASE)
_FUNC_WORDS = {
    "is",
    "are",
    "was",
    "were",
    "be",
    "an",
    "a",
    "the",
    "this",
    "that",
    "these",
    "so",
    "uses",
    "here",
    "of",
    "to",
    "it",
    "in",
    "on",
    "at",
    "for",
    "from",
    "with",
    "like",
    "i",
    "we",
    "you",
    "his",
    "her",
    "their",
    "its",
    "my",
    "our",
    "your",
    "also",
    "means",
    "has",
    "have",
    "had",
    "not",
    "will",
    "can",
    "if",
    "but",
    "or",
    "some",
    "all",
    "more",
    "just",
    "only",
}
_THANKS_RE = re.compile(
    r"^(?:(?:oh and|and|please|remember to(?: say)?|say|don'?t forget to)\s+)?thanks?\s+"
    r"(?:to\s+|the\s+|our\s+)+(?:two\s+)?editors?\b.{0,40}$",
    re.IGNORECASE,
)
_GREET_RE = re.compile(
    r"(?:[\w.]{1,20}:\s*)?(?:(?:hi+|hai+|hey+|hihi+|heho)\b[\s~!,.]*)+", re.IGNORECASE
)
_GREET_WORD_RE = re.compile(
    r"welcome|enjoy|\bchapter|dark ?tl|translations\b|\bhere\b", re.IGNORECASE
)
_GREET_HELLO_RE = re.compile(
    r"(?:[\w.]{1,20}:\s*)?(?:(?:hello|hi|hey) (?:all|everyone|everybody|guys)|hello,? this is"
    r"|welcome to (?:dark ?translations|itranslateln)|merry christmas"
    r"|happy (?:new year|holidays))\b[\s~!,.:\-]*"
    r"(?:enjoy (?:the|your|this) (?:next |bonus )?(?:chapter|read)\b[\s~!,.]*)?$",
    re.IGNORECASE,
)
_SIGNOFF_RE = re.compile(
    r"enjoy (?:the|your|this) (?:next |bonus )?(?:chapter|read)\b", re.IGNORECASE
)
_WIDGET_RE = re.compile(
    r"share (?:this:?|on (?:facebook|twitter|pinterest|tumblr|reddit|whatsapp|email|linkedin))$"
    r"|(?:like|related|loading\.*)$",
    re.IGNORECASE,
)
_NAV_WORDS = {
    "previous",
    "next",
    "prev",
    "chapter",
    "prologue",
    "toc",
    "table",
    "of",
    "contents",
    "main",
    "page",
    "post",
    "back",
    "index",
    "home",
}
_NAV_ANCHOR = {"previous", "next", "prev", "toc", "table"}
_SYN_STOP_RE = re.compile(
    r"(?i)^(volume \d+|chapter|\[chapter|prologue|share this|english names|chinese names|original name)"
)
_VOL_RE = re.compile(r"/volume-\d+")
_CREDIT_SCAN = 5
_TRANSLATOR_RE = re.compile(
    r"^(?:translat(?:ed|ors?)(?:\s+by)?|tl(?:c)?['’]?ed(?:\s+by)?)\s*[:,]\s*(.+)$",
    re.IGNORECASE,
)
_EDITOR_RE = re.compile(r"(?:^|\s)edit(?:ed|ors?)(?:\s+by)?\s*[:,]\s*(.+)$", re.IGNORECASE)
_TEASER_RE = re.compile(r"void translations|teaser project|credit goes to", re.IGNORECASE)
_NAME_RE = re.compile(r"^[A-Z][\w.'’\-]*(?:\s+[A-Z][\w.'’\-]*)*$")
_NOT_NAME_RE = re.compile(
    r"\b(?:no ?one|nobody|someone|anyone|more|probably|none)\b", re.IGNORECASE
)
_MAX_SITEMAPS = 10


def _is_name_list(value: Any) -> bool:
    tokens = re.findall(r"[^\s,&()]+", value)
    if not tokens or len(tokens) > 8 or not all(t[0].isalpha() for t in tokens):
        return False
    if len(tokens) > 1 and value.rstrip().endswith("."):
        return False
    return not any(t.lower().rstrip(".") in _FUNC_WORDS for t in tokens)


def _is_noise(text: str) -> bool:
    text = re.sub(r"^[\s\-—–=~*_·•|]+", "", " ".join(text.split()))
    if not text:
        return False
    if len(text) < 400 and (_CREDIT_RE.match(text) or _WIDGET_RE.match(text)):
        return True
    m = _LABEL_RE.match(text)
    if m and len(text) < 160 and _is_name_list(m.group(1)):
        return True
    if len(text) < 200 and _THANKS_RE.search(text):
        return True
    if _GREET_HELLO_RE.match(text) and len(text) < 900:
        return True
    if _GREET_RE.match(text) and len(text) < 200 and _GREET_WORD_RE.search(text):
        return True
    if len(text) < 150 and _SIGNOFF_RE.search(text):
        return True
    words = set(re.findall(r"[^\W_]+", text.lower()))
    return len(text) < 400 and bool(words & _NAV_ANCHOR) and words <= _NAV_WORDS


def _line_groups(el: Any) -> List[List[Any]]:
    """Nodes of a leaf block, split into lines at <br> (a line keeps its <br>)."""
    groups: List[List[Any]] = [[]]

    def walk(node: Any) -> None:
        for child in list(node.children):
            if getattr(child, "name", None) == "br":
                groups[-1].append(child)
                groups.append([])
            elif getattr(child, "name", None) and child.find("br") is not None:
                walk(child)
            else:
                groups[-1].append(child)

    walk(el)
    return [g for g in groups if g]


def _group_text(group: Any) -> str:
    parts = [n.get_text(" ", strip=True) if hasattr(n, "get_text") else str(n) for n in group]
    return " ".join(" ".join(parts).split())


def _is_leading_heading(text: str) -> bool:
    core = re.sub(r"^《[^》]*》\s*", "", text)
    return len(text) < 100 and bool(re.match(r"(?i)^(chapter|prologue|volume)\b", core))


def _names(raw: Any) -> List[str]:
    raw = re.sub(r"\([^)]*\)?", "", raw)
    raw = re.split(
        r"\s+(?:TLC|TL|Editors?|Proof\w*|Typeset\w*)\b",
        raw,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    names: List[str] = []
    for part in re.split(r",|&|\band\b|\bby\b", raw, flags=re.IGNORECASE):
        name = " ".join(part.split()).strip(" .-—–")
        if name and _NAME_RE.match(name) and not _NOT_NAME_RE.search(name) and name not in names:
            names.append(name)
    return names


def _blurb(lines: List[str]) -> str:
    out: List[str] = []
    for line in lines:
        if _SYN_STOP_RE.match(line) or re.match(r"(?i)share\b", line):
            break
        if not line or re.match(r"(?i)(by\s*:?\s+[A-Z]|original name)", line) or _is_noise(line):
            continue
        out.append(line)
    return "\n".join(out)


def _page_info(lines: List[str]) -> Tuple[str, List[str], str]:
    author, alt_titles, synopsis = "", [], []
    syn_started = syn_done = False
    for line in lines:
        if not author:
            m = re.match(r"(?i:by)\s*:?\s+([A-ZÀ-ɏ一-鿿].*)$", line)
            if m:
                author = m.group(1).split(", ")[0].strip()
        m = re.match(r"(?i)^original name\s*:\s*(.+)$", line)
        if m:
            alt_titles = [m.group(1).strip()]
        if not syn_started:
            syn_started = bool(re.match(r"(?i)^(synopsis|sypnosis)\s*:?$", line))
            continue
        if not syn_done and _SYN_STOP_RE.match(line):
            syn_done = True
        if not syn_done and not _is_noise(line):
            synopsis.append(line)
    return author, alt_titles, "\n".join(s for s in synopsis if s)


def _clean_segment(seg: str) -> str:
    return re.sub(r"%20|\s", "", unquote(seg))


def _leaf_key(url: str) -> Optional[Tuple[int, int, str, str]]:
    parts = [_clean_segment(p) for p in urlparse(url).path.strip("/").split("/")]
    m = _LEAF_RE.match(parts[-1]) if len(parts) >= 2 else None
    if not m:
        return None
    vols = re.findall(r"/volume-(\d+)", "/" + "/".join(parts))
    vol = int(vols[-1]) if vols else 1
    if m.group(1):
        return vol, 0, "", "Prologue"
    num = int(m.group(2))
    suffix = m.group(3) or m.group(4) or ""
    title = f"Chapter {num}" + (f" {suffix.upper()}" if suffix else "")
    return vol, num, suffix, title


class DarkTranslationsCrawler(SoupTemplate):
    base_url = ["https://darktranslations.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._top_cache: Optional[List[Tuple[str, str, PageSoup]]] = None

    def _top_pages(self) -> List[Tuple[str, str, PageSoup]]:
        if self._top_cache is None:
            soup = self.scraper.get_soup(self.base_url[0])
            links: List[Tuple[str, str]] = []
            seen: Set[str] = set()
            for a in soup.select("a[href]"):
                parsed = urlparse(self.absolute_url(a.get("href")))
                if not parsed.netloc.endswith("darktranslations.wordpress.com"):
                    continue
                path = parsed.path.strip("/")
                title = a.get_text(separator=" ", strip=True)
                if not title or not path or "/" in path or path in seen:
                    continue
                if path in _NOT_NOVELS or re.match(r"chapters?(?:-|$)", path):
                    continue
                seen.add(path)
                links.append((f"{_SITE}/{path}/", title))
            self._top_cache = [(url, title, self.scraper.get_soup(url)) for url, title in links]
        return self._top_cache

    def _home_novels(self) -> List[SearchResult]:
        best: Dict[str, Tuple[int, SearchResult]] = {}
        for url, title, soup in self._top_pages():
            slug = urlparse(url).path.strip("/")
            keys = {k[:3] for k in map(_leaf_key, self._page_chapter_urls(soup, slug)) if k}
            if not keys:
                continue
            stem = _EDITION_RE.sub("", title).strip().casefold()
            if stem not in best or len(keys) > best[stem][0]:
                best[stem] = (len(keys), SearchResult(title=title, url=url))
        return [result for _, result in best.values()]

    def search(self, query: str) -> Iterable[SearchResult]:
        query = query.lower()
        return [
            r for r in self._home_novels() if query in r.title.lower() or query in r.url.lower()
        ][:50]

    def _hub_info(self, novel_url: str) -> Tuple[str, str]:
        target = novel_url.rstrip("/")
        for url, _, soup in self._top_pages():
            entry = soup.select_one("div.entry-content")
            if not entry or url.rstrip("/") == target:
                continue
            links = {
                self.absolute_url(a.get("href")).split("?")[0].split("#")[0].rstrip("/")
                for a in entry.select("a[href]")
            }
            if target not in links:
                continue
            lines = [ln.strip() for ln in entry.get_text(separator="\n", strip=True).split("\n")]
            author, _, synopsis = _page_info(lines)
            if author or synopsis:
                return author, synopsis
        return "", ""

    def _page_chapter_urls(self, soup: PageSoup, slug: str) -> List[str]:
        entry = soup.select_one("div.entry-content") or soup
        urls: List[str] = []
        for a in entry.select("a[href]"):
            url = self.absolute_url(a.get("href")).split("?")[0].split("#")[0].rstrip("/") + "/"
            if _clean_segment(urlparse(url).path.strip("/").split("/")[0]) == slug:
                urls.append(url)
        return urls

    def _sitemap_chapter_urls(self, slug: str) -> List[str]:
        soup = self.scraper.get_soup(f"{_SITE}/sitemap.xml")
        sitemaps = [soup]
        if soup.find("sitemapindex"):
            children = [str(loc.text) for loc in soup.find_all("loc")]
            if len(children) > _MAX_SITEMAPS:
                logger.warning(
                    "sitemapindex lists %d sitemaps; reading the first %d",
                    len(children),
                    _MAX_SITEMAPS,
                )
                children = children[:_MAX_SITEMAPS]
            sitemaps = [self.scraper.get_soup(u) for u in children]
        locs = [str(loc.text) for s in sitemaps for loc in s.find_all("loc")]
        prefix = f"{_SITE}/{slug}/"
        return [u.rstrip("/") + "/" for u in locs if u.startswith(prefix)]

    def _volume_names(self, lines: List[str]) -> Dict[int, str]:
        names: Dict[int, str] = {}
        for i, line in enumerate(lines):
            m = re.fullmatch(
                r"Volume\s+(\d+)(?:\s*<<\s*(.+?)\s*>>)?",
                " ".join(line.split()),
                re.IGNORECASE,
            )
            if not m:
                continue
            if m.group(2):
                name = m.group(2)
            elif i + 1 < len(lines):
                name = " ".join(lines[i + 1].split())
            else:
                continue
            if (
                re.search(r"[A-Za-z]", name)
                and "|" not in name
                and len(name) <= 80
                and not re.match(r"(Volume|Chapter|Prologue)\b", name, re.IGNORECASE)
            ):
                names.setdefault(int(m.group(1)), name)
        return names

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        slug = urlparse(novel.url).path.strip("/").split("/")[0]

        h1 = soup.select_one("h1.entry-title") or soup.select_one("h1")
        novel.title = h1.text if h1 else ""

        og_image = soup.select_one("meta[property='og:image']")
        if og_image and og_image.get("content"):
            novel.cover_url = str(og_image.get("content")).split("?")[0]

        entry = soup.select_one("div.entry-content")
        lines = (
            [ln.strip() for ln in entry.get_text(separator="\n", strip=True).split("\n")]
            if entry
            else []
        )

        author, alt_titles, synopsis = _page_info(lines)
        if not author or not synopsis:
            hub_author, hub_synopsis = self._hub_info(novel.url)
            author = author or hub_author
            synopsis = synopsis or hub_synopsis
        if not synopsis:
            synopsis = _blurb(lines)
        novel.author = author
        novel.alternative_titles = alt_titles
        novel.synopsis = synopsis

        by_key: Dict[Tuple[int, int, str], Tuple[Tuple[int, int, str, str], str]] = {}
        no_volume: List[str] = []
        for url in self._sitemap_chapter_urls(slug) + self._page_chapter_urls(soup, slug):
            key = _leaf_key(url)
            if not key:
                continue
            if not _VOL_RE.search(url):
                no_volume.append(url)
            by_key.setdefault(key[:3], (key, url))
        if no_volume:
            logger.info(
                "%d chapter URLs of %s have no /volume-N/; volume taken from the chapter key",
                len(no_volume),
                novel.url,
            )
        if not by_key:
            raise LNException(f"No chapter links found on {novel.url}")

        keyed = sorted(by_key.values(), key=lambda x: x[0][:3])
        names = self._volume_names(lines)
        vol_ids: Dict[int, int] = {}
        for key, _ in keyed:
            vol_ids.setdefault(key[0], len(vol_ids) + 1)
        novel.volumes = [
            Volume(id=vid, title=names.get(vnum, f"Volume {vnum}")) for vnum, vid in vol_ids.items()
        ]
        novel.chapters = [
            Chapter(id=i, url=url, title=key[3], volume=vol_ids[key[0]])
            for i, (key, url) in enumerate(keyed, 1)
        ]

        novel.translators, novel.editors = self._credits(novel.chapters[:_CREDIT_SCAN])

    def _credits(self, chapters: List[Chapter]) -> Tuple[List[str], List[str]]:
        translators: List[str] = []
        editors: List[str] = []
        for chapter in chapters:
            if translators and editors:
                break
            entry = self.scraper.get_soup(chapter.url).select_one("div.entry-content")
            if not entry:
                continue
            lines = [
                " ".join(ln.split())
                for ln in entry.get_text(separator="\n", strip=True).split("\n")
            ]
            teaser = any(_TEASER_RE.search(ln) for ln in lines)
            for ln in lines:
                m = _TRANSLATOR_RE.match(ln)
                if m and not translators and not teaser:
                    translators = _names(m.group(1))
                m = _EDITOR_RE.search(ln)
                if m and not editors:
                    editors = _names(m.group(1))
        return translators, editors

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.entry-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        tag = body.tag
        if tag is not None:
            for el in tag.select(
                "div.sharedaddy, div.jp-relatedposts, script, style, form, iframe"
            ):
                el.decompose()
            seen_text = False
            for el in tag.find_all(["p", "div"]):
                if el.find(["p", "div"]) is not None:
                    continue
                touched = False
                for group in _line_groups(el):
                    text = _group_text(group)
                    if not text:
                        continue
                    if (not seen_text and _is_leading_heading(text)) or _is_noise(text):
                        for node in group:
                            node.extract()
                        touched = True
                    else:
                        seen_text = True
                if touched and not el.get_text(strip=True):
                    el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
