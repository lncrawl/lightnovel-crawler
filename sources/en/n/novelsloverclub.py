"""Novels Lover (novelsloverclub.wordpress.com) — human fan translations of light/web novels.

WordPress.com blog read through the public API. Each novel is a group of posts
sharing a title prefix before the chapter marker (e.g. "<Series> – Chapter N");
chapters are listed oldest-first from the site posts. The blog has no per-novel
index pages or categories, so novels are discovered from post title prefixes.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

# "<Series> – Chapter 152 ..." / "<Series> - Chapter 1 ..." / "<Series> Chapter 1 ..."
_PREFIX_RE = re.compile(
    r"^(?P<name>.+?)\s*[–—-]\s*"
    r"(?=(?:Chapter|Ch\.?\s*\d|Prologue|Epilogue|Finale|Interlude|Extra|Side\s+Story)\b)"
    r"(?P<rest>.*)$",
    re.IGNORECASE,
)
_PREFIX_BARE_RE = re.compile(
    r"^(?P<name>.+?)\s+"
    r"(?=(?:Chapter|Ch\.?\s*\d)\s*\d)"
    r"(?P<rest>.*)$",
    re.IGNORECASE,
)
# DMCA-disabled stub content left by WordPress.com takedowns.
_DMCA_RE = re.compile(r"content on this page was disabled\b", re.IGNORECASE)
# Generic promo links/lines (support, Discord, etc.) that leak into chapter bodies.
_PROMO_RE = re.compile(
    r"patreon\.com|patreon\b|ko-fi\.com|buymeacoffee\.com"
    r"|discord\.gg|discord\s+channel|join\s+our\s+discord"
    r"|check\s+out\s+my\s+other\b[^.!\n]{0,80}\b(?:project|novel|work|series|translation)s?\b"
    r"|read\s+more\s+than\s+\d+\s+(?:translated\s+)?chapters?\b"
    r"|become\s+(?:a\s+|my\s+)?patron\b"
    r"|read\s+(?:the\s+)?advance[d]?\s+chapters?\b",
    re.IGNORECASE,
)
# Translator drop/discontinuation signal.
_DROPPED_RE = re.compile(
    r"\b(?:this\s+)?(?:novel|series|translation|project)\s+"
    r"(?:is\s+)?(?:officially\s+)?(?:being\s+)?(?:dropped|discontinued|cancelled)\b",
    re.IGNORECASE,
)
_COMPLETED_RE = re.compile(
    r"\b(?:completed|finished)\b|(?:^|[\s:–—-])(?:the\s+)?end[.!?\s]*$",
    re.IGNORECASE,
)
_CATALOG_KEY = "novelsloverclub_series"
_MAX_POST_PAGES = 50
_CH_NUM_RE = re.compile(r"\b(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)", re.IGNORECASE)


def _clean_title(text: str) -> str:
    text = unescape(text or "")
    text = text.replace("\u2013", "-").replace("\u2014", "-")
    return " ".join(text.split()).strip()


def _norm_prefix(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split())


def _series_url(home: str, name: str) -> str:
    return f"{home.rstrip('/')}/series/{slugify(name)}/"


class NovelsLoverClubCrawler(WordPressComBlogTemplate):
    base_url = [
        "https://novelsloverclub.wordpress.com/",
    ]
    language = "en"

    _posts_cache: list[dict[str, Any]] | None
    _prefix_canon: dict[str, str]

    def initialize(self) -> None:
        self._posts_cache = None
        self._prefix_canon = {}

    # -- prefix grouping ----------------------------------------------- #

    def _extract_prefix(self, title: str) -> str | None:
        text = _clean_title(title)
        for rx in (_PREFIX_RE, _PREFIX_BARE_RE):
            m = rx.match(text)
            if not m:
                continue
            name = " ".join(m.group("name").split()).strip(" -–—:")
            if not name:
                return None
            # Guard: bare "Chapter ..." / "cN" titles are not series prefixes.
            if re.fullmatch(r"(?i:c\d+|chapter\s*\d*)", name):
                return None
            return name
        return None

    def _canon_prefix(self, name: str) -> str:
        norm = _norm_prefix(name)
        if not norm:
            return name
        tokens = set(norm.split())
        for known_norm, known_name in list(self._prefix_canon.items()):
            if norm == known_norm:
                return known_name
            known_tokens = set(known_norm.split())
            shorter, longer = (tokens, known_tokens)
            if len(known_tokens) < len(tokens):
                shorter, longer = (known_tokens, tokens)
            # Merge only when the shorter name's tokens are a subset of the
            # longer (e.g. "Gensouki" inside the full Seirei Gensouki title).
            if len(shorter) >= 1 and len(" ".join(shorter)) >= 4 and shorter <= longer:
                chosen = name if len(tokens) >= len(known_tokens) else known_name
                self._prefix_canon[known_norm] = chosen
                self._prefix_canon[norm] = chosen
                return chosen
        self._prefix_canon[norm] = name
        return name

    def _build_prefix_map(self, posts: list[dict[str, Any]]) -> None:
        """Pre-scan all titles so merged series use one canonical name."""
        for post in posts:
            if self._is_dmca_stub(post):
                continue
            prefix = self._extract_prefix(post.get("title") or "")
            if prefix:
                self._canon_prefix(prefix)

    def _is_dmca_stub(self, post: dict[str, Any]) -> bool:
        content = post.get("content") or ""
        if not content:
            return False
        soup = self.make_soup(content)
        text = soup.get_text(" ", strip=True)
        return bool(_DMCA_RE.search(text))

    def novel_key(self, post: dict[str, Any]) -> str | None:
        if self._is_dmca_stub(post):
            return None
        prefix = self._extract_prefix(post.get("title") or "")
        if not prefix:
            return None
        return self._canon_prefix(prefix)

    # -- posts --------------------------------------------------------- #

    def _posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        host = urlparse(self.home_url).netloc
        posts: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for page_no in range(_MAX_POST_PAGES):
            url = (
                f"https://public-api.wordpress.com/rest/v1.1/sites/{host}/posts/"
                "?number=100&fields=ID,title,URL,content,categories,tags,date"
                "&order=ASC"
            )
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts.extend(batch)
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d pages of %s: later posts not read",
                _MAX_POST_PAGES,
                host,
            )
        self._posts_cache = posts
        return posts

    # -- catalog ------------------------------------------------------- #

    def _download_catalog(self) -> list[dict[str, Any]]:
        posts = self._posts()
        self._build_prefix_map(posts)
        groups: dict[str, dict[str, Any]] = {}
        for post in posts:
            name = self.novel_key(post)
            if not name:
                continue
            norm = _norm_prefix(name)
            entry = groups.setdefault(
                norm,
                {"title": name, "url": _series_url(self.home_url, name), "count": 0},
            )
            # Keep the longest/canonical display name.
            if len(name) > len(entry["title"]):
                entry["title"] = name
                entry["url"] = _series_url(self.home_url, name)
            entry["count"] += 1

        catalog = [v for v in groups.values() if v["count"] >= 5]
        if not posts:
            raise LNException("No posts returned while building catalog")
        if not catalog:
            raise LNException("No novel series found while building catalog")
        # Small but real site: expect at least a few series when posts exist.
        if len(posts) >= 100 and len(catalog) < 3:
            raise LNException(
                f"Catalog implausibly small ({len(catalog)} series from {len(posts)} posts)"
            )
        catalog.sort(key=lambda x: (-int(x["count"]), str(x["title"]).lower()))
        return catalog

    def _fetch_catalog(self, *, build: bool = False) -> list[dict[str, Any]]:
        return self._download_catalog()

    def _catalog_records(self) -> list[dict[str, Any]]:
        try:
            return self._fetch_catalog(build=False)
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"Catalog not available: {e}") from e

    def search(self, query: str) -> list[SearchResult]:
        """Search the cached series catalog by title (no on-site search API)."""
        needle = (query or "").strip().lower()
        if not needle:
            return []
        records = self._catalog_records()
        out: list[SearchResult] = []
        for rec in records:
            title = str(rec.get("title") or "")
            if needle not in title.lower():
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=str(rec.get("url") or ""),
                    info=f"{rec.get('count', 0)} chapters",
                )
            )
        return out

    # -- novel --------------------------------------------------------- #

    def _resolve_chapter_url(self, posts: list[dict[str, Any]]) -> str | None:
        """If novel_url is a chapter post, return its canonical series URL."""
        want_url = self.novel_url.rstrip("/")
        want_slug = unquote(want_url.rsplit("/", 1)[-1])
        for post in posts:
            post_url = str(post.get("URL") or "").rstrip("/")
            post_slug = unquote(post_url.rsplit("/", 1)[-1])
            if post_url == want_url or post_slug == want_slug:
                name = self.novel_key(post)
                if name:
                    return _series_url(self.home_url, name)
        return None

    def _series_slug_candidates(self, name: str, post: dict[str, Any]) -> set[str]:
        slugs = {slugify(name)}
        raw = self._extract_prefix(post.get("title") or "")
        if raw:
            slugs.add(slugify(raw))
        return slugs

    def _read_novel(self, novel: Novel) -> None:
        posts = self._posts()
        self._build_prefix_map(posts)

        want = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
        if not want or want == slugify(urlparse(self.home_url).netloc):
            raise LNException(f"No novel series in URL: {self.novel_url}")

        matches: list[tuple[str, dict[str, Any]]] = []
        for post in posts:
            name = self.novel_key(post)
            if not name:
                continue
            if want in self._series_slug_candidates(name, post):
                matches.append((name, post))

        if not matches:
            resolved = self._resolve_chapter_url(posts)
            if resolved and resolved.rstrip("/") != self.novel_url.rstrip("/"):
                self.novel_url = resolved
                want = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
                for post in posts:
                    name = self.novel_key(post)
                    if not name:
                        continue
                    if want in self._series_slug_candidates(name, post):
                        matches.append((name, post))

        if not matches:
            raise LNException(f"No posts for {self.novel_url}")

        self.novel_title = matches[0][0]
        self.novel_url = _series_url(self.home_url, self.novel_title)

        self._bodies = {}
        seen: set[str] = set()
        locked = 0
        dropped = False
        for _, post in matches:
            url = str(post.get("URL") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            if self._is_locked(post):
                locked += 1
                logger.warning("Skipped locked chapter: %s", url)
                continue
            content = (post.get("content") or "").strip()
            plain = self.make_soup(content).get_text(" ", strip=True) if content else ""
            if not plain:
                logger.warning("Skipped empty chapter post: %s", url)
                continue
            if _DROPPED_RE.search(plain):
                dropped = True
            self._bodies[url] = content
            title = self._chapter_title(post.get("title") or "", self.novel_title)
            title = self._enrich_title_from_body(title, content)
            self.chapters.append(Chapter(id=len(self.chapters) + 1, url=url, title=title, volume=1))

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if not self.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")

        self.volumes = [Volume(id=1)]
        self._order_chapters()
        if dropped:
            self.status = NovelStatus.cancelled
        elif self.chapters:
            last = self.chapters[-1]
            if _COMPLETED_RE.search(last.title or ""):
                self.status = NovelStatus.completed
            else:
                body = (self._bodies or {}).get(last.url, "")
                if body:
                    soup = self.make_soup(body)
                    lines = [
                        " ".join(p.get_text(" ", strip=True).split())
                        for p in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"])
                    ]
                    head = " ".join(x for x in lines[:3] if x)
                    # Only trust a short heading-like "The End" marker.
                    if re.search(r"\bchapter\b[^\n]{0,80}\b(?:the\s+)?end\b", head, re.IGNORECASE):
                        self.status = NovelStatus.completed

    def _chapter_title(self, raw_title: str, novel_title: str) -> str:
        title = _clean_title(raw_title)
        # Strip the series prefix from the displayed title.
        prefix = self._extract_prefix(raw_title)
        if prefix:
            # Remove "<prefix> - " / "<prefix> – " from the start.
            rx = re.compile(
                r"^" + re.escape(prefix) + r"\s*[–—-]\s*",
                re.IGNORECASE,
            )
            stripped = rx.sub("", title).strip()
            if stripped:
                title = stripped
        # Also strip the canonical novel title if it remains as prefix.
        if novel_title:
            rx2 = re.compile(
                r"^" + re.escape(_clean_title(novel_title)) + r"\s*[–—-]\s*",
                re.IGNORECASE,
            )
            stripped = rx2.sub("", title).strip()
            if stripped:
                title = stripped
        return title.strip(" -–—:")

    def _enrich_title_from_body(self, title: str, content: str) -> str:
        # If the post title is just "Chapter N" with no subtitle, prefer the
        # first body line when it carries the same chapter number and a subtitle.
        if not re.fullmatch(r"(?i:chapter\s*\d+(?:\.\d+)?)", (title or "").strip()):
            return title
        if not content:
            return title
        soup = self.make_soup(content)
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"]):
            line = " ".join(el.get_text(" ", strip=True).split())
            if not line:
                continue
            if len(line) > 200:
                return title
            m = re.match(
                r"^(chapter\s*\d+(?:\.\d+)?)\s*[:.–—-]\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if m and m.group(2).strip():
                return f"{m.group(1)}: {m.group(2).strip()}"
            return title
        return title

    def _chapter_sort_key(self, chapter: Chapter) -> tuple[int, float, str]:
        title = chapter.title or ""
        nums = [float(m.group(1)) for m in _CH_NUM_RE.finditer(title)]
        if nums:
            # Use first chapter number; keep decimals (e.g. 1.5) stable.
            return (0, nums[0], title.lower())
        return (1, float(chapter.id), title.lower())

    def _order_chapters(self) -> None:
        if len(self.chapters) < 2:
            return
        # Only reorder when every chapter carries a chapter number.
        keys: list[tuple[int, float, str]] = []
        for ch in self.chapters:
            if not _CH_NUM_RE.search(ch.title or ""):
                return
            keys.append(self._chapter_sort_key(ch))
        # Avoid reordering when chapter numbers are not unique (ambiguous parts).
        nums = [k[1] for k in keys]
        if len(set(nums)) != len(nums):
            # Still keep stable order but ensure ids are sequential.
            for i, ch in enumerate(self.chapters, 1):
                ch.id = i
            return
        self.chapters = [ch for _, ch in sorted(zip(keys, self.chapters), key=lambda x: x[0])]
        for i, ch in enumerate(self.chapters, 1):
            ch.id = i

    def _strip_promo(self, html: str) -> str:
        if not html:
            return html
        soup = self.make_soup(html)
        root = soup.body or soup
        # Remove promo paragraphs/lines (support/discord/project plugs).
        for el in list(root.find_all(["p", "div", "span", "li", "h2", "h3", "h4", "h5", "h6"])):
            if not getattr(el, "parent", None):
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text or not _PROMO_RE.search(text):
                continue
            if len(text) <= 300:
                el.decompose()
                continue
            # Long block mixed with story: remove only promo-matching lines/sentences.
            self._strip_promo_lines(el)
            after = " ".join(el.get_text(" ", strip=True).split())
            if not after:
                el.decompose()
        if root.name == "body":
            return root.inner_html
        return str(root)

    def _strip_promo_lines(self, el: Any) -> None:
        """Remove promo-matching text nodes/lines from a long element in place."""
        for node in list(el.tag.find_all(string=True)):
            if not getattr(node, "parent", None):
                continue
            raw = str(node)
            stripped = " ".join(raw.split())
            if not stripped or not _PROMO_RE.search(stripped):
                continue
            cleaned = self._remove_promo_sentences(raw)
            if cleaned == raw:
                # No sentence-level split helped; drop whole node only if it's short.
                if len(stripped) <= 300:
                    node.extract()
                continue
            if cleaned.strip():
                node.replace_with(cleaned)
            else:
                node.extract()

    def _remove_promo_sentences(self, text: str) -> str:
        """Drop promo sentences/lines from text, keeping non-promo content."""
        if "\n" in text:
            parts = re.split(r"(\n+)", text)
            kept: list[str] = []
            for part in parts:
                if "\n" in part:
                    kept.append(part)
                    continue
                kept.append(self._remove_promo_sentences(part))
            return "".join(kept)
        sentences = re.split(r"(?<=[.!?])\s+", text)
        if len(sentences) == 1:
            st = text.strip()
            if st and _PROMO_RE.search(st) and len(st) <= 300:
                return ""
            return text
        kept = [
            s
            for s in sentences
            if not (s.strip() and _PROMO_RE.search(s) and len(s.strip()) <= 300)
        ]
        return " ".join(kept)

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if html:
            soup2 = self.make_soup(html)
            body = self.cleaner.extract_contents(soup2.body or soup2)
            return self._strip_promo(body)
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if not tag:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re is not None and self.locked_re.search(tag.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        body = self.cleaner.extract_contents(tag)
        return self._strip_promo(body)
