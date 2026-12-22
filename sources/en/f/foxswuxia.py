"""foxswuxia.wordpress.com (Foxs' Wuxia) — human fan translations of Chinese wuxia novels.

The trap on this site: the blog has exactly one post, so the template's posts
route finds nothing. Every novel is a WordPress *page*
(``rest/v1.1/sites/<host>/posts/?type=page``): chapters are flat pages titled
"<Novel> [Book N | Part N] Chapter M", or nested under book group pages below
the novel's index page. Novels are therefore discovered by scanning the page
titles and grouping them by that title prefix; the novel's index page (the
shared ancestor of its chapters, a title-matched top page, or the page its
chapters' navigation tables link back to) supplies the real title for the
acronym-prefixed novels (SPW, BXJ, DTSLZ, …), the author, the synopsis and
the cover. Book/Part numbers in the titles become volumes.

Titles are titles only (no content) when scanning: 100 per page, ``date``
required for the API's ``next_page`` handle. Search reads the locally cached
catalog built from that scan. Chapter bodies are
fetched one page at a time by slug through the same API, with the HTML page
as fallback. Human-translated throughout (translator credits on the index
pages and in chapter heads); no MTL labels, no paywall.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_SCAN_FIELDS = "ID,title,URL,slug,parent,date"
_CONTENT_FIELDS = "ID,title,URL,slug,parent,content"
_MAX_SCAN_PAGES = 40
_MIN_GROUPS = 5  # fewer discovered novels than this means a truncated scan
_ROMAN = {
    "I": 1,
    "II": 2,
    "III": 3,
    "IV": 4,
    "V": 5,
    "VI": 6,
    "VII": 7,
    "VIII": 8,
    "IX": 9,
    "X": 10,
}

_BOOK_CH_RE = re.compile(r"^(.+?)\s+Book\s+(\d+)\s+Chapter\s+(\d+)(?:\s*[–—-]\s*(\d+))?(.*)$")
_PART_CH_RE = re.compile(r"^(.+?),\s*Part\s+([IVX]+)\s+Chapter\s+(\d+)(.*)$")
_CH_RE = re.compile(r"^(.+?)\s+Chapter\s+(\d+)(?:\s*[–—-]\s*(\d+))?(.*)$")
_BOOK_SPECIAL_RE = re.compile(r"^(.+?)\s+Book\s+(\d+)\s*(?:[–—-]\s*)?(Prologue|Epilogue|Preface)$")
_TAIL_SPECIAL_RE = re.compile(r"^(.+?)\s*[–-]\s*(Epilogue|Afterword)$")
_BARE_SPECIAL_RE = re.compile(r"^(.+?)\s+(Afterword)$")
_AUTHOR_PAREN_RE = re.compile(r"^\(([^)]+)\)\s+(.+)$")
_AUTHOR_LINE_RE = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_TRANSLATED_RE = re.compile(r"^Translated by\s*:?\s*(.+)$", re.IGNORECASE)
_AKA_RE = re.compile(r"^(.+?),\s*aka\s+(.+)$", re.IGNORECASE)
_SYNOPSIS_RE = re.compile(r"\bSynopsis\s*[:：]\s*(.*)$", re.IGNORECASE)
_OFFICIAL_RE = re.compile(r"^Official Brief Introduction\b", re.IGNORECASE)
_SYN_STOP_RE = re.compile(
    r"^(?:Contents\b|About the author\b|Note\s*:|Unlike the other stories"
    r"|\[\d+\]|Facts and Figures\b|Book \d+\s*[–—-])",
    re.IGNORECASE,
)
_STATUS_LINE_RE = re.compile(r"^Status\s*[:：]\s*(.+)$", re.IGNORECASE)
_BOOK_PAGE_RE = re.compile(r"^Book\s+(\d+)\s*[:：-]\s*(.+)$")
_COVER_BAD_RE = re.compile(r"arrow-|cute-little-fox|blank|gravatar|blavatar", re.IGNORECASE)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")
_HEAD_CREDIT_RE = re.compile(r"\bTranslated by\b")
_HEAD_TITLE_RE = re.compile(r"^Chapter\s+[\d]")
_KIND_BY_SPECIAL = {
    "Prologue": "prologue",
    "Preface": "prologue",
    "Epilogue": "epilogue",
    "Afterword": "epilogue",
}


def _lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _slug_of(url: str) -> str:
    return unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])


def _norm(url: str) -> str:
    return (url or "").rstrip("/")


def _parent_id(item: dict[str, Any]) -> int | None:
    parent = item.get("parent")
    if isinstance(parent, dict) and parent.get("ID") is not None:
        return int(parent["ID"])
    return None


def _strip_author_paren(title: str) -> tuple[str, str]:
    """("(Huang Yi) Shattering the Void") -> ("Huang Yi", "Shattering the Void")."""
    m = _AUTHOR_PAREN_RE.match(title)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", title


def _parse_title(raw_title: str) -> dict[str, Any] | None:
    """Chapter-like page title -> grouping/sorting/display parts, or None."""
    title = squash_html_text(raw_title)
    m = _BOOK_SPECIAL_RE.match(title)
    if m:
        word = m.group(3)
        return {
            "prefix": m.group(1).strip(),
            "vol": int(m.group(2)),
            "num": 0 if word in ("Prologue", "Preface") else 999999,
            "sub": 0,
            "kind": _KIND_BY_SPECIAL.get(word),
            "display": word,
        }
    m = _TAIL_SPECIAL_RE.match(title) or _BARE_SPECIAL_RE.match(title)
    if m:
        word = m.group(2)
        return {
            "prefix": m.group(1).strip(),
            "vol": None,
            "num": 999999,
            "sub": 0,
            "kind": _KIND_BY_SPECIAL.get(word),
            "display": word,
        }
    m = _BOOK_CH_RE.match(title)
    if m:
        sub = int(m.group(4)) if m.group(4) else 0
        display = f"Chapter {int(m.group(3))}" + (f"–{sub}" if sub else "") + m.group(5).strip()
        return {
            "prefix": m.group(1).strip(),
            "vol": int(m.group(2)),
            "num": int(m.group(3)),
            "sub": sub,
            "kind": None,
            "display": display,
        }
    m = _PART_CH_RE.match(title)
    if m and m.group(2) in _ROMAN:
        display = f"Chapter {int(m.group(3))}" + m.group(4).strip()
        return {
            "prefix": m.group(1).strip(),
            "vol": _ROMAN[m.group(2)],
            "num": int(m.group(3)),
            "sub": 0,
            "kind": None,
            "display": display,
            "part": m.group(2),
        }
    m = _CH_RE.match(title)
    if m:
        sub = int(m.group(3)) if m.group(3) else 0
        display = f"Chapter {int(m.group(2))}" + (f"–{sub}" if sub else "") + m.group(4).strip()
        return {
            "prefix": m.group(1).strip(),
            "vol": None,
            "num": int(m.group(2)),
            "sub": sub,
            "kind": None,
            "display": display,
        }
    return None


class FoxsWuxiaCrawler(CrawlerTemplate):
    base_url = ["https://foxswuxia.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _scan: list[dict[str, Any]] | None
    _expected: int
    _content_cache: dict[str, dict[str, Any]]
    _index_by_prefix: dict[str, dict[str, Any] | None]

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._scan = None
        self._expected = 0
        self._content_cache = {}
        self._index_by_prefix = {}

    # -- API ------------------------------------------------------------ #

    def _scan_pages(self) -> list[dict[str, Any]]:
        """Every page's title record (no bodies), oldest first."""
        if self._scan is not None:
            return self._scan
        host = urlparse(self.scraper.origin).netloc
        out: list[dict[str, Any]] = []
        handle = None
        seen: set[str] = set()
        for _ in range(_MAX_SCAN_PAGES):
            url = f"{_API}{host}/posts/?type=page&number=100&fields={_SCAN_FIELDS}&order=ASC"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.scraper.get_json(url) or {}
            if not self._expected and data.get("found") is not None:
                self._expected = int(data["found"])
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d scan pages of %s: later pages not read",
                _MAX_SCAN_PAGES,
                host,
            )
        self._scan = out
        return out

    def _fetch_by_slug(self, slug: str) -> dict[str, Any]:
        """One page with its content, by slug (cached per instance)."""
        if slug in self._content_cache:
            return self._content_cache[slug]
        host = urlparse(self.scraper.origin).netloc
        data = (
            self.scraper.get_json(
                f"{_API}{host}/posts/slug:{quote(slug, safe='')}?fields={_CONTENT_FIELDS}"
            )
            or {}
        )
        item = data if isinstance(data, dict) else {}
        self._content_cache[slug] = item
        return item

    # -- grouping ------------------------------------------------------- #

    def _by_id(self, pages: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        return {int(p["ID"]): p for p in pages if p.get("ID") is not None}

    def _ancestors(
        self, item: dict[str, Any], by_id: dict[int, dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Nearest ancestor first."""
        out: list[dict[str, Any]] = []
        seen: set[int] = set()
        pid = _parent_id(item)
        while pid is not None and pid in by_id and pid not in seen:
            seen.add(pid)
            parent = by_id[pid]
            out.append(parent)
            pid = _parent_id(parent)
        return out

    def _descendant_prefixes(
        self, page: dict[str, Any], pages: list[dict[str, Any]]
    ) -> Counter[str]:
        pid = page.get("ID")
        children: dict[int, list[dict[str, Any]]] = {}
        for p in pages:
            par = _parent_id(p)
            if par is not None:
                children.setdefault(par, []).append(p)
        found: Counter[str] = Counter()
        stack = list(children.get(pid, [])) if pid is not None else []
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            cid = cur.get("ID")
            if cid in seen:
                continue
            seen.add(cid or -1)
            parsed = _parse_title(str(cur.get("title") or ""))
            if parsed:
                found[parsed["prefix"]] += 1
            stack += children.get(cid, []) if cid is not None else []
        return found

    def _groups(self, pages: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for p in pages:
            parsed = _parse_title(str(p.get("title") or ""))
            if parsed:
                groups.setdefault(parsed["prefix"], []).append(p)
        return groups

    def _resolve_prefix(
        self, pages: list[dict[str, Any]], groups: dict[str, list[dict[str, Any]]]
    ) -> tuple[str, dict[str, Any]] | None:
        by_slug: dict[str, dict[str, Any]] = {}
        by_url: dict[str, dict[str, Any]] = {}
        for p in pages:
            by_url[_norm(str(p.get("URL") or ""))] = p
            slug = str(p.get("slug") or "") or _slug_of(str(p.get("URL") or ""))
            by_slug.setdefault(slug, p)
        page = by_url.get(_norm(self.novel_url)) or by_slug.get(_slug_of(self.novel_url))
        if page is None:
            return None
        parsed = _parse_title(str(page.get("title") or ""))
        if parsed:
            return parsed["prefix"], page
        desc = self._descendant_prefixes(page, pages)
        if len(desc) == 1:
            return next(iter(desc)), page
        _author, bare = _strip_author_paren(squash_html_text(str(page.get("title") or "")))
        for prefix in groups:
            if slugify(bare) == slugify(prefix):
                return prefix, page
        # Last resort: the page's own content links to this novel's chapters
        # (flat novels have no parent/child structure to resolve by).
        slug = str(page.get("slug") or "") or _slug_of(str(page.get("URL") or ""))
        content = str(self._fetch_by_slug(slug).get("content") or "")
        found: Counter[str] = Counter()
        for href in re.findall(r'href="([^"]+)"', content):
            target = by_slug.get(_slug_of(href))
            if target is not None:
                tp = _parse_title(str(target.get("title") or ""))
                if tp:
                    found[tp["prefix"]] += 1
        if len(found) == 1:
            return next(iter(found)), page
        if found:
            return found.most_common(1)[0][0], page
        return None

    def _index_for(
        self,
        prefix: str,
        items: list[dict[str, Any]],
        pages: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """The novel's index page: shared ancestor root, a title-matched top
        page, or the non-chapter page the first chapter's navigation links to."""
        if prefix in self._index_by_prefix:
            return self._index_by_prefix[prefix]
        by_id = self._by_id(pages)
        roots: Counter[int] = Counter()
        for item in items:
            chain = self._ancestors(item, by_id)
            if chain:
                root = chain[-1]
                if _parse_title(str(root.get("title") or "")) is None:
                    roots[int(root.get("ID") or 0)] += 1
        index: dict[str, Any] | None = None
        if roots:
            index = by_id.get(roots.most_common(1)[0][0])
        if index is None:
            for p in pages:
                if _parse_title(str(p.get("title") or "")) is not None:
                    continue
                _a, bare = _strip_author_paren(squash_html_text(str(p.get("title") or "")))
                if slugify(bare) == slugify(prefix):
                    index = p
                    break
        if index is None and items:
            ordered = self._sorted_items(items)
            first = ordered[0]
            slug = str(first.get("slug") or "") or _slug_of(str(first.get("URL") or ""))
            content = str(self._fetch_by_slug(slug).get("content") or "")
            by_slug = {
                (str(p.get("slug") or "") or _slug_of(str(p.get("URL") or ""))): p for p in pages
            }
            for href in re.findall(r'href="([^"]+)"', content):
                target = by_slug.get(_slug_of(href))
                if target is not None and _parse_title(str(target.get("title") or "")) is None:
                    index = target
                    break
        self._index_by_prefix[prefix] = index
        return index

    def _sorted_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        parsed = [_parse_title(str(i.get("title") or "")) for i in items]
        vols = [p["vol"] for p in parsed if p and p.get("vol") is not None]
        max_vol = max(vols) if vols else 1

        def key(pair: tuple[dict[str, Any], dict[str, Any] | None]) -> tuple[Any, ...]:
            item, p = pair
            if p is None:
                return (9999, 999999, 0, str(item.get("date") or ""))
            vol = p["vol"] if p.get("vol") is not None else max_vol
            return (vol, p["num"], p["sub"], str(item.get("date") or ""))

        return [i for i, _p in sorted(zip(items, parsed, strict=True), key=key)]

    # -- index metadata ------------------------------------------------- #

    def _apply_index(
        self, prefix: str, index: dict[str, Any] | None, novel: Novel
    ) -> dict[str, str]:
        """Title/author/synopsis/cover from the index page; returns the
        chapter-link-text map (URL/slug -> anchor text) for title enrichment."""
        link_texts: dict[str, str] = {}
        if index is None:
            novel.title = prefix
            return link_texts
        title = squash_html_text(str(index.get("title") or ""))
        paren_author, bare = _strip_author_paren(title)
        novel.title = bare or prefix
        slug = str(index.get("slug") or "") or _slug_of(str(index.get("URL") or ""))
        content = str(self._fetch_by_slug(slug).get("content") or "")
        lines = _lines(content)
        if paren_author:
            novel.author = paren_author
        for ln in lines[:10]:
            m = _AUTHOR_LINE_RE.match(ln)
            if m:
                author = m.group(1).split(" [")[0].strip()
                if author and len(author) <= 80:
                    novel.author = author
                break
        for ln in lines[:10]:
            m = _TRANSLATED_RE.match(ln)
            if m:
                raw = re.sub(r"\([^)]*\)", "", m.group(1))
                raw = re.sub(r",\s+and\s+", ", ", raw)
                names = re.split(r"\s*,\s*|\s+and\s+", raw)
                names = [n.strip() for n in names if n.strip()]
                if names:
                    novel.translators = names
                break
        for ln in lines[:3]:
            m = _AKA_RE.match(ln)
            if m and slugify(m.group(2)) == slugify(novel.title):
                novel.alternative_titles = [m.group(1).strip()]
                break
        for ln in lines[:15]:
            m = _STATUS_LINE_RE.match(ln)
            if m:
                low = m.group(1).lower()
                if "complet" in low:
                    novel.status = "Completed"
                elif "ongoing" in low or "active" in low:
                    novel.status = "Ongoing"
                elif "hiatus" in low:
                    novel.status = "Hiatus"
                break
        synopsis = self._synopsis(lines)
        if synopsis:
            novel.synopsis = synopsis
        soup = self.scraper.make_soup(content)
        for a in soup.select("a[href]"):
            text = squash_html_text(a.get_text(" ", strip=True))
            if text:
                link_texts.setdefault(_norm(str(a["href"])), text)
                link_texts.setdefault(_slug_of(str(a["href"])), text)
        cover: str | None = None
        fallback: str | None = None
        for img in soup.find_all("img"):
            src = str(img.get("data-orig-file") or img.get("src") or "")
            if "wp-content/uploads/" not in src or _COVER_BAD_RE.search(src):
                continue
            url = _photon(src)
            if "blank.jpg" in url:
                continue
            if fallback is None:
                fallback = url
            if "cover" in src.lower():
                cover = url
                break
        novel.cover_url = cover or fallback or ""
        return link_texts

    def _synopsis(self, lines: list[str]) -> str:
        blurb: list[str] = []
        start = None
        for i, ln in enumerate(lines):
            m = _SYNOPSIS_RE.search(ln)
            if m:
                if len(m.group(1).strip()) > 30:
                    blurb.append(m.group(1).strip())
                start = i + 1
                break
            if _OFFICIAL_RE.match(ln):
                start = i + 1
                break
        if start is None:
            head = -1
            for i, ln in enumerate(lines[:8]):
                if _AUTHOR_LINE_RE.match(ln) or _TRANSLATED_RE.match(ln):
                    head = i
            if head < 0:
                return ""
            start = head + 1
            while start < len(lines) and _cjk_heavy(lines[start]):
                start += 1
        for ln in lines[start:]:
            if _SYN_STOP_RE.match(ln):
                break
            if (
                ln.strip().lower() in ("contents", "contents:")
                or squash_html_text(ln).lower() == "contents"
            ):
                break
            blurb.append(ln)
            if len(blurb) >= 20:
                break
        return "\n".join(blurb).strip()

    # -- catalog -------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        pages = self._scan_pages()
        if not pages:
            raise LNException("FoxsWuxia catalog scan returned no pages; not stored")
        if self._expected and len(pages) < self._expected * 0.9:
            raise LNException(
                f"FoxsWuxia catalog incomplete: fetched {len(pages)} "
                f"of {self._expected} pages; not stored"
            )
        groups = self._groups(pages)
        if len(groups) < _MIN_GROUPS:
            raise LNException(
                f"FoxsWuxia catalog implausibly small: {len(groups)} novel(s); not stored"
            )
        rows: list[dict[str, Any]] = []
        for prefix, items in groups.items():
            index = self._index_for(prefix, items, pages)
            if index is not None:
                _a, title = _strip_author_paren(squash_html_text(str(index.get("title") or "")))
                url = str(index.get("URL") or "")
            else:
                title, url = prefix, str(items[0].get("URL") or "")
            rows.append(
                {
                    "title": title or prefix,
                    "url": url,
                    "info": "Unknown",
                }
            )
        rows.sort(key=lambda r: r["title"].lower())
        return rows

    def _catalog_rows(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog(self) -> list[SearchResult]:
        return [
            SearchResult(title=r["title"], url=r["url"], info=str(r.get("info") or ""))
            for r in self._catalog_rows()
        ]

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel ---------------------------------------------------------- #

    def _volume_title(
        self,
        vol: int | None,
        part: str | None,
        items: list[dict[str, Any]],
        by_id: dict[int, dict[str, Any]],
    ) -> str:
        if vol is None:
            return ""
        if part:
            return f"Part {part}"
        for item in items:
            parsed = _parse_title(str(item.get("title") or ""))
            if not parsed or parsed.get("vol") != vol:
                continue
            for anc in self._ancestors(item, by_id):
                atitle = squash_html_text(str(anc.get("title") or ""))
                m = _BOOK_PAGE_RE.match(atitle)
                if m and int(m.group(1)) == vol:
                    return atitle
        return f"Book {vol}"

    def _display_title(
        self, item: dict[str, Any], parsed: dict[str, Any], link_texts: dict[str, str]
    ) -> str:
        url = str(item.get("URL") or "")
        text = link_texts.get(_norm(url)) or link_texts.get(_slug_of(url)) or ""
        if text:
            if re.match(r"^Chapter\s+[\d]", text):
                return text
            lp = _parse_title(text)
            if lp and lp.get("display"):
                return str(lp["display"])
        return str(parsed.get("display") or "")

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        pages = self._scan_pages()
        if not pages:
            raise LNException(f"No pages found for {self.novel_url}")
        groups = self._groups(pages)
        resolved = self._resolve_prefix(pages, groups)
        if resolved is None:
            raise LNException(f"No novel for {self.novel_url}")
        prefix, _page = resolved
        items = self._sorted_items(groups[prefix])
        index = self._index_for(prefix, items, pages)
        link_texts = self._apply_index(prefix, index, novel)
        by_id = self._by_id(pages)
        parsed_items = [(item, _parse_title(str(item.get("title") or ""))) for item in items]
        vols = sorted({p["vol"] for _i, p in parsed_items if p and p.get("vol") is not None})
        max_vol = max(vols) if vols else 1
        vol_titles: dict[int, str] = {}
        for _i, p in parsed_items:
            if p and p.get("vol") is not None and p["vol"] not in vol_titles:
                vol_items = [it for it, pp in parsed_items if pp and pp.get("vol") == p["vol"]]
                vol_titles[p["vol"]] = self._volume_title(p["vol"], p.get("part"), vol_items, by_id)
        if vols:
            novel.volumes = [Volume(id=v, title=vol_titles.get(v, f"Volume {v}")) for v in vols]
        else:
            novel.volumes = [Volume(id=1)]
        for item, parsed in parsed_items:
            if parsed is None:
                continue
            vol = parsed.get("vol") if parsed.get("vol") is not None else max_vol
            if not vols:
                vol = 1
            chapter = Chapter(
                id=len(novel.chapters) + 1,
                url=str(item.get("URL") or ""),
                title=self._display_title(item, parsed, link_texts),
                volume=vol,
            )
            novel.chapters.append(chapter)
        if not novel.chapters:
            raise LNException(f"No chapters for {self.novel_url}")
        if index is None and not novel.title:
            novel.title = prefix

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        slug = _slug_of(chapter.url)
        content = str(self._fetch_by_slug(slug).get("content") or "")
        if content:
            soup = self.scraper.make_soup(content)
            body = soup.body or soup
            self._clean_body(body)
            chapter.body = self.cleaner.extract_contents(body)
            return
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if tag is None:
            raise LNException(f"No chapter body at {chapter.url}")
        self._clean_body(tag)
        chapter.body = self.cleaner.extract_contents(tag)

    def _clean_body(self, body: Any) -> None:
        for el in list(body.find_all(["figure", "table"])):
            if el.parent is None:
                continue
            if el.find("img") is not None and not el.get_text(strip=True):
                el.decompose()
        for p in list(body.find_all("p"))[:3]:
            if p.parent is None:
                continue
            text = " ".join(p.get_text(" ", strip=True).split())
            if len(text) > 300:
                continue
            if (
                _HEAD_TITLE_RE.match(text)
                or (_HEAD_CREDIT_RE.search(text) and "Chapter" in text)
                or _HEAD_CREDIT_RE.match(text)
            ):
                p.extract()


def _cjk_heavy(line: str) -> bool:
    if not line:
        return False
    cjk = sum(1 for ch in line if "一" <= ch <= "鿿")
    return cjk >= 3 and cjk >= len(line.replace(" ", "")) // 2
