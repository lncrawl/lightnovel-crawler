"""novel178.wordpress.com (Tateshina Translation) — human translations of Japanese novels.

WordPress.com blog read through the public API (``WordPressComBlogTemplate``). Each novel
is a category; a category's index/announcement posts (an empty-titled contents post, a
link-list post, or a short announcement) are not chapters — they are stashed and mined for
the title, author, status and cover. One novel (the RokuAka side story) is labelled a rough
MTL version by the site itself: it stays readable by URL with ``has_mtl`` set and is kept
out of search.

Metadata the posts do not carry (synopsis, author, status) is read, when the home menu
links a novel page for the category, from that page. Chapter bodies drop the leading
translator-credit / Discord lines and separator-only header rows.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urlparse

from slugify import slugify

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

_MTL_RE = re.compile(r"\bMTL\b", re.IGNORECASE)
# Post tags that describe the translation, not the novel (language / format labels).
_TAG_STOPLIST = {"japanese", "translation", "light-novel", "fiction"}
# A post with fewer words than this, or a list of links, is an index/announcement.
_INDEX_MAX_WORDS = 100
_INDEX_MIN_LINKS = 5
_SEPARATOR_RE = re.compile(r"^[\s◇◆\*•·\-—_=~]+$")
_CREDIT_RE = re.compile(r"^Translat(?:ed|or)\b", re.IGNORECASE)
_DATE_LINE_RE = re.compile(r"^\d{1,2}-[A-Za-z]+-\d{4}\.\s*\[Started\]\.?$")
_NOTICE_RE = re.compile(r"^IMPORTANT NOTICE\b")
_CHAPTER_PREFIX_RE = re.compile(r"^(.+?)\s+Chapter\s+\d+(?:\s*[–\-—]\s*\d+)?\b")
_TRANSLATOR_RES = (
    re.compile(r"Translated\s+By\s*[–-]\s*([^\n\.\[]{2,60})"),
    re.compile(r"Translated\s+by\s*:\s*([^\n\.\[]{2,60})"),
    re.compile(r"Translator\s*:\s*([^\n\.\[]{2,60})"),
)
_JOIN_DISCORD_RE = re.compile(r"^Join discord\b", re.IGNORECASE)
_ILLUSTRATION_RE = re.compile(r"\bIllustrations?\b", re.IGNORECASE)
# Generic site pages, not a novel's menu page (the contents page lists every novel).
_GENERIC_PAGE_RE = re.compile(r"^(about|contents|home|index)$", re.IGNORECASE)
_MENU_STOP_TOKENS = {
    "chapter",
    "prologue",
    "interlude",
    "part",
    "volume",
    "the",
    "and",
    "this",
    "that",
    "with",
    "from",
    "was",
    "were",
    "after",
    "before",
    "those",
    "who",
    "into",
}
_MENU_SEQ_STOP_TOKENS = {"the", "a", "an", "and", "of", "to", "in", "is", "my", "so"}


def _text_of(html: str) -> str:
    return " ".join(html.split())


_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file.

    Non-WordPress URLs keep their query (signed cover URLs need it).
    """
    m = _WP_UPLOADS_RE.match(url.split("?")[0])
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _menu_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in slugify(unescape(text or "")).split("-")
        if len(tok) >= 3 and tok not in _MENU_STOP_TOKENS
    }


def _menu_seq(text: str) -> list[str]:
    return [
        tok
        for tok in slugify(unescape(text or "")).split("-")
        if tok and tok not in _MENU_SEQ_STOP_TOKENS
    ]


def _num_key(title: str) -> tuple[int, ...] | None:
    """Reading-order key from a chapter title, or None when the title carries no number."""
    t = unescape(title or "")
    m = re.search(r"\bChapter\s+(\d+)\s*[–\-—]\s*(\d+)", t, re.IGNORECASE)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    m = re.search(r"\bCh\s*(\d+)\s*[–\-—]\s*Part\s*(\d+)", t, re.IGNORECASE)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    m = re.search(r"\bChapter\s+(\d+)\b", t, re.IGNORECASE)
    if m:
        return (int(m.group(1)),)
    m = re.search(r"\bInterlude\s+(\d+)", t, re.IGNORECASE)
    if m:
        return (int(m.group(1)),)
    if re.search(r"\bPrologue\b", t, re.IGNORECASE):
        return (0,)
    m = re.search(r"[–\-—]\s*(\d+)\s*:", t)
    return (int(m.group(1)),) if m else None


class Novel178Crawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://novel178.wordpress.com/"]
    language = "en"
    non_novel_re = re.compile(r"^(uncategorized|no-category)$")
    # Search comes from WordPressComCatalogMixin; the home menu links
    # novel pages whose slugs rarely match the categories, so novels are listed
    # at their category URLs.
    category_fallback = True
    catalog_info = NovelStatus.unknown.value

    _all: list[dict[str, Any]] | None
    _index_by_slug: dict[str, list[dict[str, Any]]]
    _tags_by_slug: dict[str, list[str]]

    def initialize(self) -> None:
        self._all = None
        self._index_by_slug = {}
        self._tags_by_slug = {}

    def _menu_pages(self) -> dict[str, str]:
        # The blog HTML sits behind a bot wall that rejects the scraper while the
        # public API answers; the catalog falls back to category URLs and the
        # menu-page metadata stays best-effort.
        try:
            return super()._menu_pages()
        except Exception as e:  # noqa: BLE001 -- catalog falls back to category URLs when the home page cannot be read
            logger.info("No home menu pages: %s", e)
            return {}

    # -- classification --------------------------------------------------- #

    def _classify(self, post: dict[str, Any]) -> tuple[list[dict[str, Any]], bool, str]:
        """(novel category terms, is_index_post, plain text) for a post."""
        terms = [
            t
            for t in (post.get("categories") or {}).values()
            if not self.non_novel_re.match(t.get("slug") or "")
        ]
        soup = self.make_soup(post.get("content") or "")
        text = soup.get_text(" ", strip=True)
        is_index = (
            not unescape(post.get("title") or "").strip()
            or len(text.split()) < _INDEX_MAX_WORDS
            or len(soup.select("a[href]")) >= _INDEX_MIN_LINKS
        )
        return terms, is_index, text

    def novel_key(self, post: dict[str, Any]) -> str | None:
        terms, is_index, _text = self._classify(post)
        if not terms:
            return None
        if is_index:
            for t in terms:
                stashed = self._index_by_slug.setdefault(t["slug"], [])
                if all(p.get("ID") != post.get("ID") for p in stashed):
                    stashed.append(post)
            return None
        for t in terms:
            tags = self._tags_by_slug.setdefault(t["slug"], [])
            for tag in (post.get("tags") or {}).values():
                name = unescape(tag.get("name") or "").strip()
                if name and (tag.get("slug") or "") not in _TAG_STOPLIST and name not in tags:
                    tags.append(name)
        return unescape(terms[0]["name"]).strip()

    def _all_posts(self) -> list[dict[str, Any]]:
        if self._all is None:
            saved = self.novel_url
            self.novel_url = self.home_url
            try:
                self._all = self._posts()
            finally:
                self.novel_url = saved
        return self._all

    def _categories(self) -> list[dict[str, Any]]:
        """Categories with at least one readable chapter, minus MTL-labelled novels."""
        readable: set[str] = set()
        mtl: set[str] = set()
        for post in self._all_posts():
            terms, is_index, text = self._classify(post)
            slugs = [t["slug"] for t in terms]
            if is_index:
                if _MTL_RE.search(text):
                    mtl.update(slugs)
            elif not self._is_locked(post):
                readable.update(slugs)
        return [
            c
            for c in super()._categories()
            if c.get("slug") in readable and c.get("slug") not in mtl
        ]

    # -- novel ------------------------------------------------------------ #

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        slug = unquote(self.novel_url.rstrip("/").rsplit("/", 1)[-1])
        title_from_index = self._parse_index_posts(slug)
        self._order_chapters()
        self._title_from_chapters()
        self._strip_chapter_title_prefixes()
        self._mark_illustration_chapters()
        self._parse_first_chapter()
        if slug in self._tags_by_slug:
            self.novel_tags = self._tags_by_slug[slug]
        self._parse_menu_page(slug, title_from_index)
        if not self.novel_cover:
            self._cover_from_chapters()

    def _order_chapters(self) -> None:
        """Reading order by the number in the chapter title, when every title has a distinct one."""
        keys: list[tuple[int, ...]] = []
        for ch in self.chapters:
            key = _num_key(ch.title or "")
            if key is None:
                return
            keys.append(key)
        if len(set(keys)) != len(keys):
            return
        self.chapters = [ch for _, ch in sorted(zip(keys, self.chapters, strict=True))]
        for i, ch in enumerate(self.chapters, 1):
            ch.id = i

    def _parse_index_posts(self, slug: str) -> bool:
        """Title/author/status/cover/has_mtl from the category's index posts.

        Returns True when a title was taken from an index post.
        """
        candidates = self._index_by_slug.get(slug) or []
        if not candidates:
            return False
        soups = [self.make_soup(post.get("content") or "") for post in candidates]
        texts = [soup.get_text("\n", strip=True) for soup in soups]
        flat = "\n".join(texts)
        if _MTL_RE.search(flat):
            self._n.has_mtl = True
        if re.search(r"\bis completed\b|completed with \d+ episodes", flat, re.IGNORECASE):
            self.status = NovelStatus.completed
        if not self.novel_author:
            m = re.search(r",\s*by\s+([A-Z][^,\n]{2,50}?)(?:,|\.|$)", flat)
            if m and len(m.group(1).split()) <= 4:
                self.novel_author = m.group(1).strip()

        # An announcement titled with the novel's name beats a contents post:
        # the right candidate is the one sharing words with the chapter titles.
        freq: Counter[str] = Counter()
        for ch in self.chapters:
            freq.update(
                {
                    tok
                    for tok in slugify(unescape(ch.title or "")).split("-")
                    if len(tok) >= 3
                    and tok not in {"chapter", "prologue", "interlude", "part", "volume"}
                }
            )
        common = {tok for tok, n in freq.items() if n >= max(2, len(self.chapters) // 5)}
        best: tuple[int, int, str, int] | None = None
        for idx, post in enumerate(candidates):
            raw = unescape(post.get("title") or "").strip()
            if (
                not raw
                or len(raw) > 120
                or re.search(r"\bchapter\b|\bprologue\b|\d+\s*:", raw, re.IGNORECASE)
            ):
                continue
            score = len(common & set(slugify(raw).split("-")))
            if best is None or (score, -idx) > (best[0], best[1]):
                best = (score, -idx, raw, idx)
        chosen = best[3] if best is not None else None
        if best is not None:
            self.novel_title = best[2]
        else:
            for idx, text in enumerate(texts):
                lines = [x.strip() for x in text.split("\n") if x.strip()]
                if not lines:
                    continue
                head = re.sub(r"\s*\[(WN|LN)\]\s*$", "", lines[0]).strip()
                if len(head) >= 10:
                    self.novel_title = head
                    chosen = idx
                    break
        if chosen is not None:
            img = soups[chosen].select_one("img")
            if img:
                url = _photon(self.image_url(img) or "")
                if url and "blank.jpg" not in url:
                    self.novel_cover = url
            return True
        return False

    def _title_from_chapters(self) -> bool:
        """The shared "<Novel> Chapter N" prefix of the chapter titles, if there is one."""
        prefixes: list[str] = []
        for ch in self.chapters:
            m = _CHAPTER_PREFIX_RE.match(unescape(ch.title or ""))
            if m:
                prefixes.append(m.group(1).strip().rstrip("~").strip())
        if not prefixes:
            return False
        counts = Counter(prefixes)
        # A fuller form of the title already found (index posts carry short titles).
        cur = slugify(self.novel_title)
        fuller = [
            p for p in counts if slugify(p).startswith(cur) and len(p) > len(self.novel_title)
        ]
        if fuller:
            best = max(fuller, key=lambda p: counts[p])
        else:
            best, count = counts.most_common(1)[0]
            if count < max(2, int(len(self.chapters) * 0.6)) or len(best) < 8:
                return False
        self.novel_title = re.sub(r"\s*\[(WN|LN)\]\s*$", "", best).strip()
        return True

    def _strip_chapter_title_prefixes(self) -> None:
        """Drop this novel's name prefix _CHAPTER_PREFIX_RE captures, leaving "Chapter N …".

        A prefix that is not the novel title ("Volume 1, Chapter 6") stays.
        """
        novel_slug = slugify(self.novel_title)
        if not novel_slug:
            return
        for ch in self.chapters:
            title = unescape(ch.title or "")
            m = _CHAPTER_PREFIX_RE.match(title)
            if not m:
                continue
            prefix_slug = slugify(m.group(1))
            if (
                prefix_slug == novel_slug
                or prefix_slug.startswith(novel_slug)
                or novel_slug.startswith(prefix_slug)
            ):
                ch.title = title[m.end(1) :].lstrip()

    def _mark_illustration_chapters(self) -> None:
        for ch in self.chapters:
            if _ILLUSTRATION_RE.search(ch.title or ""):
                ch["kind"] = "illustration"

    def _parse_first_chapter(self) -> None:
        """Translator credit and started/completed marker from the first chapter's header."""
        if not self.chapters:
            return
        html = getattr(self, "_bodies", {}).get(self.chapters[0].url, "")
        if not html:
            return
        head = _text_of(self.make_soup(html).get_text(" ", strip=True)[:600])
        for pattern in _TRANSLATOR_RES:
            m = pattern.search(head)
            if m:
                proper = re.match(
                    r"([A-Z][A-Za-z'’]+(?:\s+[A-Z][A-Za-z'’]+){0,3})",
                    m.group(1).strip(),
                )
                name = proper.group(1).strip() if proper else ""
                if name and len(name) <= 60:
                    self.translators = [name]
                break
        if self.status is None and "[Started]" in head:
            self.status = NovelStatus.ongoing

    def _cover_from_chapters(self) -> None:
        for ch in self.chapters:
            html = getattr(self, "_bodies", {}).get(ch.url, "")
            if not html:
                continue
            img = self.make_soup(html).select_one("img")
            if img:
                raw = self.image_url(img) or ""
                url = _photon(raw)
                if url and "blank.jpg" not in url and "gravatar" not in raw:
                    self.novel_cover = url
                    return

    def _parse_menu_page(self, slug: str, title_from_index: bool) -> None:
        """Fill missing fields from the novel page the home menu links for this category.

        The menu is matched by link-text/path slug containing every token of the
        category slug; dated post URLs (the index posts) are already mined above.
        When no menu slug contains the category tokens (a romanized page slug
        shares none of them), candidate pages are scored by overlap with the
        chapter titles and the clear winner is used instead.
        """
        try:
            pages = self._menu_pages()
        except Exception as e:  # noqa: BLE001 -- best-effort metadata: scoring the API pages below needs no menu
            logger.info("No menu pages: %s", e)
            pages = {}
        want = set(slug.split("-")) - {""}
        page_url = next(
            (
                url
                for key, url in pages.items()
                if want <= set(key.split("-"))
                and not re.search(r"/20\d\d/\d\d/\d\d/", url)
                and url.rstrip("/") != self.home_url.rstrip("/")
            ),
            None,
        )
        if page_url:
            try:
                soup = self.get_soup(page_url)
            except Exception as e:  # noqa: BLE001 -- best-effort metadata: fall through to the scored API pages
                logger.info("No novel page at %s: %s", page_url, e)
                soup = None
            if soup is not None:
                content = soup.select_one("div.entry-content") or soup.select_one("article")
                if content:
                    og = soup.select_one('meta[property="og:image"]')
                    title = _text_of(soup.title.get_text(" ", strip=True)) if soup.title else ""
                    self._apply_menu_page(
                        content,
                        title,
                        title_from_index,
                        og_image=str(og["content"]) if og and og.get("content") else None,
                    )
                    return
        self._parse_menu_page_by_overlap(title_from_index, pages)

    def _parse_menu_page_by_overlap(
        self, title_from_index: bool, menu_pages: dict[str, str]
    ) -> None:
        candidates = self._api_menu_candidates()
        from_api = True
        if not candidates:
            candidates = self._html_menu_candidates(menu_pages)
            from_api = False
        chosen = self._best_menu_candidate(candidates)
        if chosen is None:
            return
        content, page_title = chosen
        self._apply_menu_page(
            content,
            page_title,
            title_from_index,
            cover_from_content=from_api,
        )

    def _api_menu_candidates(self) -> list[tuple[PageSoup, str]]:
        """(content soup, page title) for every site page, via the wp/v2 API."""
        host = urlparse(self.home_url).netloc
        try:
            data = self.get_json(
                f"https://public-api.wordpress.com/wp/v2/sites/{host}/pages"
                "?per_page=100&_fields=slug,link,title,content.rendered"
            )
        except Exception as e:  # noqa: BLE001 -- best-effort metadata: the caller falls back to the menu pages in HTML
            logger.info("No pages via API: %s", e)
            return []
        if not isinstance(data, list):
            return []
        out: list[tuple[PageSoup, str]] = []
        for page in data:
            if not isinstance(page, dict):
                continue
            if _GENERIC_PAGE_RE.match(str(page.get("slug") or "")):
                continue
            content = page.get("content") or {}
            rendered = content.get("rendered") if isinstance(content, dict) else content
            if not rendered:
                continue
            title = page.get("title") or {}
            title_text = title.get("rendered") if isinstance(title, dict) else title
            out.append((self.make_soup(str(rendered)), unescape(str(title_text or ""))))
        return out

    def _html_menu_candidates(self, menu_pages: dict[str, str]) -> list[tuple[PageSoup, str]]:
        out: list[tuple[PageSoup, str]] = []
        seen: set[str] = set()
        for url in menu_pages.values():
            if url in seen:
                continue
            seen.add(url)
            if re.search(r"/20\d\d/\d\d/\d\d/", url):
                continue
            if url.rstrip("/") == self.home_url.rstrip("/"):
                continue
            slug = url.rstrip("/").rsplit("/", 1)[-1]
            if _GENERIC_PAGE_RE.match(slug):
                continue
            try:
                soup = self.get_soup(url)
            except Exception as e:  # noqa: BLE001 -- best-effort metadata: skip the pages that cannot be read
                logger.info("No novel page at %s: %s", url, e)
                continue
            content = soup.select_one("div.entry-content") or soup.select_one("article")
            if not content:
                continue
            title = _text_of(soup.title.get_text(" ", strip=True)) if soup.title else ""
            out.append((content, title))
        return out

    def _best_menu_candidate(
        self, candidates: list[tuple[PageSoup, str]]
    ) -> tuple[PageSoup, str] | None:
        """The candidate page overlapping the chapter titles, if one wins clearly.

        A page wins by sharing a 3-token run with a chapter title (a novel page
        lists its chapters), or by a clear token-overlap margin that includes
        tokens of the novel title itself -- generic words shared with another
        novel's page ("magic", "time") must not pick a page.
        """
        if not candidates:
            return None
        chapter_seqs = [_menu_seq(ch.title or "") for ch in self.chapters]
        token_want: set[str] = set()
        for ch in self.chapters:
            token_want.update(_menu_tokens(ch.title or ""))
        novel_tokens = _menu_tokens(self.novel_title)
        token_want.update(novel_tokens)
        scored: list[tuple[int, int, int, PageSoup, str]] = []
        for content, page_title in candidates:
            page_text = content.get_text(" ", strip=True) + " " + page_title
            page_tokens = _menu_tokens(page_text)
            page_seq = _menu_seq(page_text)
            trigrams = {tuple(page_seq[i : i + 3]) for i in range(len(page_seq) - 2)}
            phrase_hits = sum(
                1
                for seq in chapter_seqs
                if any(tuple(seq[i : i + 3]) in trigrams for i in range(len(seq) - 2))
            )
            scored.append(
                (
                    phrase_hits,
                    len(token_want & page_tokens),
                    len(novel_tokens & page_tokens),
                    content,
                    page_title,
                )
            )
        by_phrase = sorted(scored, key=lambda s: (s[0], s[1], s[2]), reverse=True)
        if by_phrase[0][0] >= 1 and (len(by_phrase) == 1 or by_phrase[0][0] > by_phrase[1][0]):
            return by_phrase[0][3], by_phrase[0][4]
        by_token = sorted(scored, key=lambda s: (s[1], s[2], s[0]), reverse=True)
        best = by_token[0]
        second = by_token[1][1] if len(by_token) > 1 else 0
        if best[1] >= 4 and best[1] - second >= 2 and best[2] >= 2:
            return best[3], best[4]
        return None

    def _apply_menu_page(
        self,
        content: PageSoup,
        page_title: str,
        title_from_index: bool,
        og_image: str | None = None,
        cover_from_content: bool = False,
    ) -> None:
        if not title_from_index and page_title:
            raw = _text_of(page_title)
            cleaned = re.split(r"\s+[–-]\s+", raw)[0]
            cleaned = re.sub(r"\s*[\[(](?:WN|LN)[\])]?\s*$", "", cleaned).strip()
            if cleaned and slugify(cleaned) != slugify(self.novel_title):
                self.novel_title = cleaned

        if not self.novel_cover:
            cover = og_image or ""
            if not cover and cover_from_content:
                img = content.select_one("img")
                if img:
                    cover = self.image_url(img) or ""
            cover = _photon(cover) if cover else ""
            if cover and "blank.jpg" not in cover and "gravatar" not in cover:
                self.novel_cover = cover

        blurb: list[str] = []
        for p in content.find_all("p"):
            text = _text_of(p.get_text(" ", strip=True))
            if not text:
                continue
            author = re.match(r"^Author\s*[:：]\s*(.+)$", text)
            if author:
                if not self.novel_author:
                    self.novel_author = re.split(r"\s+Artist\s*[:：]", author.group(1))[0].strip()
                continue
            status = re.match(r"^(?:Series Status|Translation Status)\s*[:：]\s*(.+)$", text)
            if status:
                if self.status is None:
                    low = status.group(1).lower()
                    if "ongoing" in low or "active" in low:
                        self.status = NovelStatus.ongoing
                    elif "complete" in low:
                        self.status = NovelStatus.completed
                continue
            if re.match(
                r"^(Read The Chapters|Contents on|Leave a Reply"
                r"|Turn on JavaScript to leave a comment)",
                text,
            ):
                break
            # These lines can precede the Author/Status block on a novel page.
            if re.match(r"^(Buy the book|RAW Contributor)", text):
                continue
            if text == self.novel_title or len(text) < 30 and not text.endswith("."):
                continue
            if re.search(r"fully translated in the past|DMCA|taken down", text):
                continue
            blurb.append(text)
        if blurb and len(blurb) >= 2:
            self.novel_synopsis = "\n".join(blurb)

    # -- chapter ---------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        paras = [p for p in soup.body.find_all("p") if p.get_text(strip=True)]
        for p in list(soup.body.find_all("p")):
            text = _text_of(p.get_text(" ", strip=True))
            if not text:
                continue
            if "discord.gg/" in text and len(text) < 200 or _DATE_LINE_RE.match(text):
                p.extract()
        for p in paras[:4]:
            if not p.parent:
                continue
            text = _text_of(p.get_text(" ", strip=True))
            if (
                (len(text) < 120 and _CREDIT_RE.match(text))
                or (len(text) < 120 and _JOIN_DISCORD_RE.match(text))
                or _NOTICE_RE.match(text)
                or (len(text) >= 3 and _SEPARATOR_RE.match(text))
            ):
                p.extract()
        return "".join(str(c) for c in soup.body.contents)
