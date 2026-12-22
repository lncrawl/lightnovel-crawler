"""Chichi's Dives (chichilations.home.blog) — original and translated wuxia/xianxia by Chichi.

Catalog: the blog's own WordPress.com categories. A category is a novel when its posts mostly link to
a series page of the home page; that page gives the title. A page shared by several categories is
navigation, not a novel. Categories with no series page (poems, notices) are left out.
Chapters are the category's posts (WordPress.com API). Excerpt posts that end with "[…]" link to an
outside copy; they are locked and skipped.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
from typing import Any
from urllib.parse import quote

from slugify import slugify

from lncrawl.core import PageSoup
from lncrawl.core.models import Novel, NovelStatus, SearchResult
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_SITE = "chichilations.home.blog"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
# Site-level: category names and slugs that hold no novel.
_NON_NOVEL = re.compile(r"poem|notice|announcement|quick-links", re.IGNORECASE)
_NOT_PAGE = {"category", "tag", "page", "feed"}
_POST_LINK = re.compile(rf'href="https?://{re.escape(_SITE)}/([^"?#]+)')
_EXCERPT_END = re.compile(r"\[…\]\s*$")
# Site-level boilerplate paragraphs: stolen-copy notice, support and buy links, the nav bar.
_BOILERPLATE = re.compile(
    r"stolen copy|Reposts are not allowed|I see all your likes|ko-?fi|patreon|\bdonations?\b"
    r"|buying guide|to buy the original|See the ToC linked below|^\s*(prev(ious)?|next|toc)\b.*\|",
    re.IGNORECASE,
)

_LABELS = {
    "CH",
    "Author",
    "Pairing",
    "Rating",
    "Genre",
    "Status",
    "Alt Titles",
    "Chapter total",
    "Wordcount",
}
_LABEL_LINE = re.compile(
    r"^({}):\s*(.+)$".format("|".join(re.escape(x) for x in sorted(_LABELS, key=len, reverse=True)))
)
_TOC = re.compile(r"^table of contents:?$", re.IGNORECASE)


def _page_title(soup: PageSoup) -> str:
    """Series name of a page: og:title, else <title>, without the site name."""
    meta = soup.select_one('meta[property="og:title"]')
    raw = str(
        meta.get("content")
        if meta and meta.get("content")
        else (soup.title.get_text(" ", strip=True) if soup.title else "") or ""
    )
    return re.split(r"\s+[|–—]\s+", raw)[0].strip()


def _status_from(text: str) -> NovelStatus | None:
    s = text.lower()
    if "hiatus" in s:
        return NovelStatus.hiatus
    # "incomplete" contains "complete", so it is tested first.
    if "incomplete" in s:
        return NovelStatus.ongoing if "ongoing" in s else NovelStatus.unknown
    if "in progress" in s:
        return NovelStatus.ongoing
    if "complete" in s:
        return NovelStatus.completed
    if "ongoing" in s:
        return NovelStatus.ongoing
    return None


class ChichilationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://chichilations.home.blog/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._series_cache: dict[str, tuple[str, str]] | None = (
            None  # category slug -> (title, page URL)
        )
        self._novel_page: str | None = None

    # -- discovery ----------------------------------------------------- #

    def _series(self) -> dict[str, tuple[str, str]]:
        if self._series_cache is None:
            prefix = f"https://{_SITE}/"
            index: dict[str, str] = {}
            for a in self.get_soup(self.home_url).select("a[href]"):
                href = str(a["href"]).split("?")[0].split("#")[0]
                if href.startswith(prefix):
                    seg = href[len(prefix) :].strip("/")
                    if seg and "/" not in seg and seg not in _NOT_PAGE:
                        index.setdefault(seg, prefix + seg + "/")

            cats = self.get_json(f"{_API}{_SITE}/categories?number=100").get("categories") or []
            totals: dict[str, int] = {}
            shares: dict[
                str, Counter[Any]
            ] = {}  # page slug -> category slug -> posts linking that page
            for c in cats:
                slug = c.get("slug") or ""
                if not c.get("post_count") or _NON_NOVEL.search(f"{slug} {c.get('name') or ''}"):
                    continue
                posts = (
                    self.get_json(
                        f"{_API}{_SITE}/posts/?number=100&fields=URL,content&category={quote(slug)}"
                    ).get("posts")
                    or []
                )
                totals[slug] = len(posts)
                for p in posts:
                    for seg in {
                        m.strip("/").split("/")[-1]
                        for m in _POST_LINK.findall(p.get("content") or "")
                    }:
                        if seg in index:
                            shares.setdefault(seg, Counter())[slug] += 1

            best: dict[str, tuple[int, str]] = {}  # category -> (posts linking its page, page slug)
            for seg, counts in shares.items():
                heavy = [s for s, n in counts.items() if totals.get(s) and 2 * n >= totals[s]]
                if len(heavy) > 1:
                    continue  # linked by most posts of several categories: navigation
                owner, n = counts.most_common(1)[0]
                if owner not in best or n > best[owner][0]:
                    best[owner] = (n, seg)

            self._series_cache = {}
            for owner, (_, seg) in best.items():
                page = index[seg]
                self._series_cache[owner] = (_page_title(self.get_soup(page)), page)
        return self._series_cache

    def _catalog(self) -> list[SearchResult]:
        return [SearchResult(title=title, url=url) for title, url in self._series().values()]

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- template hooks ------------------------------------------------ #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """Series title of the post's category, or None for a post outside the novel categories."""
        series = self._series()
        for term in (
            post.get("categories") or {}
        ).values():  # keyed by name, so read each term's slug
            if term.get("slug") in series:
                return series[term["slug"]][0]
        return None

    def _novel_term(self) -> str | None:
        page = self._novel_page or self.novel_url
        for slug, (_, p) in self._series().items():
            if p == page:
                return f"category={quote(slug)}"
        return super()._novel_term()

    def _posts(self) -> list[dict[str, Any]]:
        posts = super()._posts()
        for post in posts:
            soup = self.make_soup(post.get("content") or "")
            for par in soup.select("p"):
                text = par.get_text(" ", strip=True)
                if len(text) < 500 and _BOILERPLATE.search(text):
                    par.decompose()
            post["content"] = str(soup)
        return posts

    def _is_locked(self, post: dict[str, Any]) -> bool:
        if super()._is_locked(post):
            return True
        return bool(
            _EXCERPT_END.search(self.make_soup(post.get("content") or "").get_text(" ", strip=True))
        )

    # -- novel --------------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        # The template matches a novel by the slug of its title against the URL's last segment. Series
        # titles differ from their page slugs ("Liu Yao: The Six Hexagrams" at /liu-yao/), so the URL is
        # set to the title's slug for that match only; _novel_term still looks up the real page.
        page = self.novel_url
        self._novel_page = page
        title = next((t for t, p in self._series().values() if p == page), None)
        if title is None:
            raise ValueError(f"Not a novel page of this source: {page}")
        self.novel_url = f"{self.home_url}{slugify(title)}/"
        try:
            super()._read_novel(novel)
        finally:
            self.novel_url = page
        ec = self.get_soup(page).select_one("div.entry-content")
        if not ec:
            logger.warning("No entry-content on %s: no synopsis, tags or cover", self.novel_url)
            return
        self._parse_header(ec)

    def _parse_header(self, ec: Any) -> None:
        lines = [x.strip() for x in ec.get_text("\n", strip=True).split("\n") if x.strip()]
        end = next((i for i, ln in enumerate(lines) if _TOC.match(ln)), len(lines))
        fields, blurb = {}, []
        i = 0
        while i < end:
            ln = lines[i]
            inline = _LABEL_LINE.match(ln)
            if inline:
                fields[inline.group(1)] = inline.group(2).strip()
                i += 1
                continue
            if ln in _LABELS:
                nxt = lines[i + 1] if i + 1 < end else ""
                if nxt and nxt not in _LABELS:
                    fields[ln] = nxt.lstrip(": ").strip()
                    i += 2
                else:
                    fields[ln] = ""
                    i += 1
                continue
            if len(ln) > 25 and not ln.startswith("(Note"):
                blurb.append(ln)
            i += 1

        if fields.get("Author"):
            self.novel_author = re.sub(r"\s*\(.*?\)\s*", " ", fields["Author"]).strip()
        self.novel_synopsis = "\n".join(blurb)
        self.novel_tags = [g.strip() for g in fields.get("Genre", "").split("/") if g.strip()]
        alt = fields.get("CH") or fields.get("Alt Titles", "")
        self.alternative_titles = [a.strip() for a in re.split(r"[/,]", alt) if a.strip()]
        self.status = _status_from(fields.get("Status", "")) or NovelStatus.unknown

        img = next(
            (i for i in ec.select("img") if "wp-content/uploads" in (i.get("src") or "")),
            None,
        )
        if img:
            self.novel_cover = (self.image_url(img) or "").split("?")[0]
