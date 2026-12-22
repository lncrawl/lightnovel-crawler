"""fourseasonsforest.wordpress.com — Four Seasons Forest, WordPress.com blog (API route).

Novel = a WordPress category that a page in the site menu links to. Each menu entry is a novel
page whose table of contents links to chapter posts: those posts' category is the novel, and
the entry's link text is its title. "(A)" in the link text marks an adult novel. Synopsis: the
novel page text before its table of contents. A chapter posted twice (same "[N]" tag) is kept
once, the story post rather than the translator notice. A key with only notices is dropped.
Locked posts (password forms) are skipped by the template.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from html import unescape
import logging
import re
from typing import Any, Optional, cast
from urllib.parse import quote, unquote, urljoin, urlparse

from lncrawl.core.models import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import drop_blocks

logger = logging.getLogger(__name__)
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_PAGES = 120
# Part of the catalog cache key: bump it when the catalog rules change, so old rows are not reused.
_CATALOG_VERSION = 2
_UNCATEGORISED = "uncategorized"
# A title made only of capitals, digits and punctuation is a novel code ("HT", "IHMH", "MM").
_CODE = re.compile(r"[A-Z0-9 .&'\-]{1,8}")
# Site markers (not novel facts): the "(A)" suffix of adult menu entries, the dated permalink
# of a chapter, the table-of-contents heading, the field labels of a novel page, and the
# rule line and footer that follow the synopsis.
_ADULT = re.compile(r"\s*\(A\)\s*$")
_CHAPTER_LINK = re.compile(r"/\d{4}/\d{2}/\d{2}/")
_TOC = re.compile(r"^\W*table of contents\b", re.IGNORECASE)
_LABEL = re.compile(r"^(?:synopsis|summary|description)\s*(?::\s*|$)", re.IGNORECASE)
_SEPARATOR = re.compile(r"^[^\w\s]{5,}$")
_NOTICE = re.compile(r"Chapter here")
# Chapter-end block of the site: a "Back" / "Next" button pair, and the sponsor line above it.
_NAV = re.compile(r"^(?:back|next)(?:\s+(?:back|next))*$", re.IGNORECASE)
_SPONSOR = re.compile(r"\bsponsor(?:ing)?\b.{0,20}\bchapters?\b", re.IGNORECASE)


def _base(title: str) -> str:
    """Post title without its trailing "[N]" tag."""
    return re.sub(r"\s*\[[^\]]*\]\s*$", "", unescape(title or "")).strip()


def _bracket_key(title: str) -> str | None:
    """Chapter key from the trailing "[N]" tag: "Side Story" is "ss", "Part N Episode N" and
    "PN EN" are one key, and numbers lose their leading zeros."""
    m = re.search(r"\[([^\]]*)\]\s*$", unescape(title or "").replace("\xa0", " "))
    if not m:
        return None
    s = m.group(1).lower()
    s = re.sub(r"side\s*story", "ss", s)
    s = re.sub(r"\b(?:part|p)\s*(\d+)\s*(?:episode|ep|e)\s*(\d+)\b", r"p\1e\2", s)
    return "_".join(str(int(t)) if t.isdigit() else t for t in re.findall(r"[a-z]+|\d+", s)) or None


def _strip_nav(body: str) -> str:
    """Drop the chapter-end Back/Next buttons and sponsor line; translator notes stay."""
    return drop_blocks(
        body,
        lambda text, tag: (
            bool(_NAV.match(text)) or (len(text) <= 200 and bool(_SPONSOR.search(text)))
        ),
    )


def _slug_of(url: str) -> str:
    """Permalink slug of a post URL: the last path segment, without the date that a re-publish changes."""
    segs = [s for s in unquote(urlparse(url).path).split("/") if s]
    return segs[-1].lower() if segs else ""


def _title_of(posts: list[dict[str, Any]], fallback: str) -> str:
    """Most frequent non-code title of a category (longest on a tie)."""
    counts: Counter[Any] = Counter()
    shown: dict[str, str] = {}
    for post in posts:
        base = _base(str(post.get("title") or ""))
        if not base or _CODE.fullmatch(base):
            continue
        key = base.lower()
        counts[key] += 1
        shown.setdefault(key, base)
    if not counts:
        return fallback
    return shown[max(counts, key=lambda k: (counts[k], len(k)))]


class FourSeasonsForestCrawler(WordPressComBlogTemplate):
    base_url = ["https://fourseasonsforest.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._rows_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None

    # ---- post lists ----------------------------------------------------

    def _pages(self, query: str, fields: str) -> list[dict[str, Any]]:
        """Every post matching ``query``, oldest first. Raises rather than return part of them."""
        host = urlparse(self.home_url).netloc
        posts: list[dict[str, Any]] = []
        handle = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = f"{_API}{host}/posts/?number=100&order=ASC&fields={fields}&{query}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle:
                return posts
            # An empty page or a repeated handle means the list ended early: fail, do not cache part of it.
            if not batch or handle in seen:
                raise LNException(f"Post list of {host} ends early after {len(posts)} posts")
            seen.add(handle)
        raise LNException(f"More than {_MAX_PAGES} pages of posts on {host}: not read in full")

    def _scan(self) -> list[dict[str, Any]]:
        """Metadata of every post (no bodies), oldest first."""
        return self._pages("", "ID,title,URL,categories,date")

    # ---- catalog -------------------------------------------------------

    def _menu(self) -> list[tuple[Any, ...]]:
        """(link text, URL) of each entry in the site's main menu."""
        soup = self.get_soup(self.home_url)
        out: list[tuple[Any, ...]] = []
        seen: set[str] = set()
        for a in soup.select("#site-navigation ul.sub-menu a[href]"):
            href = urljoin(self.home_url, str(a["href"]))
            if href in seen:
                continue
            seen.add(str(href))
            out.append((" ".join(a.get_text(" ").split()), href))
        return out

    def _build_rows(self) -> list[dict[str, Any]]:
        posts = self._scan()
        if len(posts) < 100:
            raise LNException(f"Too few posts on {self.home_url} ({len(posts)})")
        by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
        names: dict[str, str] = {}
        for post in posts:
            for term in (post.get("categories") or {}).values():
                slug = term.get("slug")
                if not slug or slug == _UNCATEGORISED:
                    continue
                by_cat[slug].append(post)
                names[slug] = term.get("name") or slug
        # One row per title: a title split over several categories is one novel.
        groups: dict[str, dict[str, Any]] = {}
        for slug, cat_posts in by_cat.items():
            title = _title_of(cat_posts, names[slug])
            group = groups.setdefault(title.lower(), {"title": title, "count": 0, "cats": []})
            group["count"] += len(cat_posts)
            group["cats"].append((len(cat_posts), slug))
        rows: list[Any] = []
        for group in groups.values():
            cats = [slug for _, slug in sorted(group["cats"], reverse=True)]
            rows.append(
                {
                    "title": group["title"],
                    "slug": cats[0],
                    "cats": cats,
                    "count": group["count"],
                }
            )
        rows.sort(key=lambda r: -r["count"])

        # Chapter posts keyed by permalink slug (the date part changes on re-publish).
        url_cats = {
            _slug_of(p["URL"]): [
                t["slug"] for t in (p.get("categories") or {}).values() if t.get("slug")
            ]
            for p in posts
            if p.get("URL")
        }
        owner = {slug: i for i, row in enumerate(rows) for slug in row["cats"]}
        for text, href in self._menu():
            entry = self._entry(href)
            if entry is None:
                continue
            votes: Counter[Any] = Counter()
            for a in entry.select("a[href]"):
                for slug in url_cats.get(_slug_of(urljoin(href, a["href"])), []):
                    if slug in owner:
                        votes[owner[slug]] += 1
            if not votes:
                logger.info("No chapters linked from menu entry %s", text)
                continue
            row = rows[votes.most_common(1)[0][0]]
            if "page" in row:
                continue
            name = _ADULT.sub("", text).strip()
            row["page"] = href
            row["adult"] = bool(_ADULT.search(text))
            if name and not _CODE.fullmatch(name):
                row["title"] = name
        listed = [r for r in rows if "page" in r]
        if len(listed) < 5:
            raise LNException(f"Only {len(listed)} novels in the menu of {self.home_url}")
        return listed

    def _rows(self, build: bool = False) -> list[dict[str, Any]]:
        if self._rows_cache is None:
            self._rows_cache = self._build_rows()
        return self._rows_cache

    def _row(self) -> dict[str, Any]:
        want = self.novel_url.rstrip("/").split("/")[-1]
        for row in self._rows(build=True):
            if row["slug"] == want:
                return row
        raise LNException(f"Not a novel of this site: {self.novel_url}")

    # ---- template hooks ------------------------------------------------

    def _is_notice(self, post: dict[str, Any]) -> bool:
        return bool(
            _NOTICE.search(self.make_soup(post.get("content") or "").get_text(" ", strip=True))
        )

    def _posts(self) -> list[dict[str, Any]]:
        """The novel's chapters: one post per chapter key, the story post. A key with only notices is dropped."""
        if self._posts_cache is None:
            row = self._row()
            found: dict[str, dict[str, Any]] = {}
            for slug in row["cats"]:
                for post in self._pages(
                    f"category={quote(slug, safe='')}",
                    "ID,title,URL,content,categories,tags,date",
                ):
                    found.setdefault(post.get("URL") or str(post.get("ID")), post)
            self._posts_cache = sorted(found.values(), key=lambda p: p.get("date") or "")
        story: dict[str, dict[str, Any]] = {}
        for post in self._posts_cache:
            key = _bracket_key(str(post.get("title") or ""))
            if key and key not in story and not self._is_notice(post):
                story[key] = post
        kept: list[dict[str, Any]] = []
        done: set[str] = set()
        for post in self._posts_cache:
            key = _bracket_key(str(post.get("title") or ""))
            if key is None:
                if not self._is_notice(post):
                    kept.append(post)
            elif key not in done:
                done.add(key)
                if key in story:
                    kept.append(story[key])
        if len(done) > len(story):
            logger.info(
                "Dropped %d chapter(s) that have only a translator notice",
                len(done) - len(story),
            )
        return kept

    def _download_chapter_body(self, chapter: Chapter) -> str:
        return _strip_nav(super()._download_chapter_body(chapter))

    def novel_key(self, post: dict[str, Any]) -> str | None:
        # _posts() only returns posts of this novel's categories.
        return cast(Optional[str], self._row()["slug"])

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        row = self._row()
        self.novel_title = row["title"]
        novel.is_adult = row["adult"]
        self.novel_synopsis = self._synopsis(row["page"])

    def _entry(self, url: str) -> Any:
        return self.get_soup(url).select_one("div.entry-content")

    def _synopsis(self, page: str) -> str:
        """Text of the novel page before its table of contents, teaser and footer."""
        try:
            entry = self._entry(page)
        except Exception as e:  # the novel page is optional  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.info("No novel page %s: %s", page, e)
            return ""
        if entry is None:
            return ""
        lines: list[str] = []
        for el in entry.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"]):
            text = " ".join(el.get_text(" ").split())
            if _TOC.match(text) or _SEPARATOR.match(text) or el.find("a", href=_CHAPTER_LINK):
                break
            text = _LABEL.sub("", text).strip()
            if text:
                lines.append(text)
        return "\n\n".join(lines)
