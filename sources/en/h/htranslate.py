"""htranslate.blogspot.com (HB Translations): a Blogger blog of fan
translations from Chinese and Japanese, built on BloggerLabelTemplate.

One label is one novel, but the labels are opaque codes (``LWMS``,
``AWC``, ``6Y``...), so titles come from the novel's static page
(``/p/<slug>``) where the site has one. The catalog is therefore built
from the pages feed and the full posts feed together (the hugginglove
union pattern, cached in memory):

- A label is matched to a novel page when the page's chapter list links
  the label's posts, when the label's posts link the page, when the
  label's slug is the page's slug, or when a post title is the page
  title. Several labels can match one page (an old alias label carrying
  a single stray chapter); the label with the most posts is kept.
- The site label spread over many novels is an umbrella, not a novel:
  it is dropped generically, when most of its posts also carry another
  label and those co-labels span at least three other labels. Posts
  carrying only that umbrella label (no page, no label of their own)
  are not catalogued.
- A static page with no dated chapter links and no label mapping is a
  teaser/image page and is left out, as is a page-less label with a
  single post and no numbered chapter evidence (a lone prologue
  teaser). Labels whose sampled posts are all short pointers with no
  numbered chapter title are left out too (the skythewood rule).
- A page whose chapter list links posts under no kept label still
  enters the catalog on its own, addressed by its ``/p/`` URL.
  Chapters are the union of the page-linked posts (in page order) and
  the label's posts (in publication order).

There is no usable site search; search/browse run over this catalog.
Synopsis, author and cover come from the novel page's feed content;
the site states no status. Post titles that are just the novel's name
carry their real chapter heading (an ``<h2>``) in the body, which
becomes the chapter title; a leading novel-name prefix is stripped
from the other titles. Volumes come from the novel page's chapter
index (``Volume N ...`` headings over chapter numbers) when it
lists several, else from a ``<h1>Volume N ...</h1>`` heading at the
head of chapter bodies.

The site has no per-novel MTL label or tag and no MTL declaration in
any sampled body or page (checked against ``DISCLOSURE_RE``): a few
chapters in individual novels read garbled and one keeps a Chinese
technique name untranslated, but that uneven quality is not confined
to one novel and is not a site declaration, so no novel is filtered
out on quality. ``is_mtl`` is set only when a chapter body itself
carries a disclosure (the sleepchaser body scan, over the bodies the
posts feed already returned); the novel then stays in the catalog.
Bodies are full text on the post page; the trailing
"Previous | Index | Next" nav line and the Patreon/Discord support
lines are cut.

Chapters hosted off-site (a Patreon early-access post and the like)
are not read; only posts on this host are catalogued.
"""

from __future__ import annotations

from html import unescape
import logging
import re
import time
from typing import Any
from urllib.parse import unquote_plus, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _clean_title

logger = logging.getLogger(__name__)

DISCLOSURE_RE = re.compile(
    r"\b(?:is|was|will be)\s+(?:an?\s+)?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    r"(?!\s+(?:fans?|readers?|lovers?)\b)"
    r"|(?<!\bnot )(?<!\bno )(?<!\bnot an )\bedited[- ]MTL\b",
    re.IGNORECASE,
)

_MAX_FEED_PAGES = 10
_CACHE_TTL = 12 * 3600  # seconds, mirrors the template cache TTL
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/[^/]+\.html$")
_PAGE_HREF_RE = re.compile(r"/p/([^\"'#?<>\s/]+\.html)")
_NUMBERED_TITLE_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?|part|volume|book|prologue)\b[^.\n]{0,40}?\d|\b\d+\s*$",
    re.IGNORECASE,
)
_VOLUME_HEADING_RE = re.compile(r"^volume\s+(\d+)\b\s*:?\s*(.*)$", re.IGNORECASE)
_CHAPTER_NUM_RE = re.compile(r"\b(?:chapter|chap\.?|ch\.?)\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_VC_HEADING_RE = re.compile(r"^v\d+\s*c\s*(\d+(?:\.\d+)?)\s*[-–—:]\s*(.+)$", re.IGNORECASE)
_HEADING_MARKER_RE = re.compile(
    r"^(?:chapter|chap\.?|ch\.?|prologue|epilogue|part|extra|side story)\b",
    re.IGNORECASE,
)
#: a nav line made only of chapter-navigation link texts
_NAV_RE = re.compile(
    r"(?:(?:previous|prev|next)(?:\s+chapter)?|index|main page|table of contents?|toc)"
    r"(?:\s*\|\s*(?:(?:previous|prev|next)(?:\s+chapter)?|index|main page"
    r"|table of contents?|toc))*\s*\|?\s*\.?\s*",
    re.IGNORECASE,
)
#: a support/early-access footer line (Patreon, Discord, coffee), never story text
_SUPPORT_RE = re.compile(
    r"patreon\.com|discord\.gg|coff\.ee"
    r"|(?:join|become|follow|support)[^.!?\n]{0,60}?"
    r"(?:patreon|discord|ko-?fi|buy (?:me )?a coffee)",
    re.IGNORECASE,
)
_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_GENRE_RE = re.compile(r"^Genre\s*:\s*(.+)$", re.IGNORECASE)
_STOP_LINE_RE = re.compile(
    r"^index\b|^volume\s+\d+\b\s*:|^chapter\s+[\d.]+\b\s*(?:[-–—:]|$)",
    re.IGNORECASE,
)
_COVER_SKIP_RE = re.compile(r"no[-_+]?image|avatar|blank\.gif|1x1", re.IGNORECASE)

_PAGES_CACHE: dict[str, tuple[float, dict[str, str], dict[str, str]]] = {}
_POSTS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(text or "")).strip()


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _feed_text(content: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", content or "")).strip()


def _first_number(title: str) -> float:
    m = _CHAPTER_NUM_RE.search(title or "") or re.search(r"\d+(?:\.\d+)?", title or "")
    return float(m.group(1)) if m else 0.0


class HtranslateCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://htranslate.blogspot.com/"]
    language = "en"

    # Completeness of this instance's latest feed walks: only a walk that
    # reached the feed total counts as complete. A catalog built from an
    # incomplete walk is returned for that call but never cached.
    _pages_complete: bool = False
    _posts_complete: bool = False
    _page_contents: dict[str, str] | None = None

    # -- feeds --------------------------------------------------------- #

    def pages(self) -> dict[str, str]:
        """Static-pages feed (slug -> title), walked by start-index like
        skythewood: one large response can truncate before all pages are
        listed. Feed contents are cached alongside for the catalog. A
        walk that stops short of the feed total (a repeated page, an
        empty batch, or the page cap) is returned uncached."""
        cached = _PAGES_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            self._pages_complete = True
            self._page_contents = cached[2]
            return cached[1]
        pages: dict[str, str] = {}
        contents: dict[str, str] = {}
        total: int | None = None
        seen_entries = 0
        unique_entries: set[tuple[str, str, str, str]] = set()
        complete = False
        start = 1
        for page_no in range(_MAX_FEED_PAGES):
            suffix = f"&start-index={start}" if page_no else ""
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500{suffix}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e) or ""
                unique_entries.add(
                    (
                        str(e.get("id", {}).get("$t", "")),
                        link,
                        str(e.get("title", {}).get("$t", "")),
                        str(e.get("published", {}).get("$t", "")),
                    )
                )
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    if slug not in pages:
                        new += 1
                    pages[slug] = _clean(e.get("title", {}).get("$t", ""))
                    contents[slug] = e.get("content", {}).get("$t", "") or ""
            seen_entries += len(batch)
            start += len(batch)
            if total is not None and seen_entries >= total and len(unique_entries) >= total:
                complete = True
                break
            if not batch or new == 0:
                break
        else:
            logger.warning(
                "Stopped after %d page-feed pages of %s: later pages not read",
                _MAX_FEED_PAGES,
                self.home_url,
            )
        if self.chapter_page_re:
            pages = {s: t for s, t in pages.items() if not self.chapter_page_re.search(t or "")}
            contents = {s: contents.get(s, "") for s in pages}
        self._page_contents = contents
        self._pages_complete = complete
        if complete and pages:
            _PAGES_CACHE[self.home_url] = (time.time(), pages, contents)
        return pages

    def _contents_by_slug(self) -> dict[str, str]:
        """Feed contents by slug from this instance's latest pages walk
        (kept in-process when that walk was incomplete and so uncached),
        else from the cached complete walk."""
        if self._page_contents is not None:
            return self._page_contents
        cached = _PAGES_CACHE.get(self.home_url)
        return cached[2] if cached is not None else {}

    def _canonical_post_url(self, url: str) -> str | None:
        """This host's canonical URL for a dated post link, else None."""
        path = urlparse(url or "").path
        if not _POST_PATH_RE.match(path):
            return None
        return f"{self.home_url.rstrip('/')}{path}"

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, normalized (title, canonical URL, published,
        categories, word count, feed content), walked by start-index and
        cached. A walk that stops short of the feed total is returned
        uncached, never served later as a complete catalog."""
        cached = _POSTS_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            self._posts_complete = True
            return cached[1]
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        start = 1
        complete = False
        for _ in range(_MAX_FEED_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default?alt=json&max-results=150&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            for e in batch:
                link = _alt_link(e)
                url = self._canonical_post_url(link) if link else None
                if not url or url in seen:
                    continue
                seen.add(url)
                content = e.get("content", {}).get("$t", "") or ""
                categories = [
                    str(c.get("term", "")).strip()
                    for c in e.get("category", [])
                    if str(c.get("term", "")).strip()
                ]
                posts.append(
                    {
                        "title": _clean(e.get("title", {}).get("$t", "")),
                        "url": url,
                        "published": e.get("published", {}).get("$t", ""),
                        "categories": categories,
                        "categories_lower": {c.lower() for c in categories},
                        "words": len(_feed_text(content).split()),
                        "content": content,
                    }
                )
            start += len(batch)
            if not batch:
                complete = total is not None and len(seen) >= total
                break
            if total and len(seen) >= total:
                complete = True
                break
        else:
            logger.warning(
                "Stopped after %d post-feed pages of %s: later posts not read",
                _MAX_FEED_PAGES,
                self.home_url,
            )
        self._posts_complete = complete
        if complete and posts:
            _POSTS_CACHE[self.home_url] = (time.time(), posts)
        return posts

    def _dated_links(self, content: str) -> list[str]:
        """Canonical dated-post URLs linked from a page's feed content,
        in link order, duplicates removed."""
        soup = self.raw_make_soup(content)
        out: list[str] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            url = self._canonical_post_url(str(a["href"]))
            if url and url not in seen:
                seen.add(url)
                out.append(url)
        return out

    # -- catalog ------------------------------------------------------- #

    @staticmethod
    def _umbrella_labels(posts: list[dict[str, Any]]) -> set[str]:
        """Labels spread over many novels: most of their posts also carry
        another label, and those co-labels span at least three labels."""
        by_label: dict[str, list[dict[str, Any]]] = {}
        for post in posts:
            for cat in post["categories"]:
                by_label.setdefault(cat, []).append(post)
        out: set[str] = set()
        for label, labelled in by_label.items():
            co: set[str] = set()
            co_labelled = 0
            for post in labelled:
                others = [c for c in post["categories"] if c != label]
                if others:
                    co_labelled += 1
                    co.update(others)
            if len(co) >= 3 and co_labelled * 2 > len(labelled):
                out.add(label)
        return out

    @staticmethod
    def _is_pointer_only(label_posts: list[dict[str, Any]]) -> bool:
        """Every sampled post is a short pointer (<200 words) and none
        carries a numbered chapter title: an archive/announcement
        label, not a novel (the skythewood rule, on the cached posts)."""
        if not label_posts:
            return False
        if any(_NUMBERED_TITLE_RE.search(str(p["title"])) for p in label_posts):
            return False
        return all(int(p["words"]) < 200 for p in label_posts)

    def _linked_page_slug(self, label_posts: list[dict[str, Any]]) -> str | None:
        """The /p/ slug most linked from a label's posts, when that page
        is in the pages feed and is not a template-excluded page."""
        pages = self.pages()
        counts: dict[str, int] = {}
        for post in label_posts:
            for slug in _PAGE_HREF_RE.findall(str(post["content"])):
                if slug in pages and not self.excluded_page_re.search(slug.removesuffix(".html")):
                    counts[slug] = counts.get(slug, 0) + 1
        if not counts:
            return None
        return max(sorted(counts), key=lambda s: counts[s])

    def _label_page_slug(self, label: str, label_posts: list[dict[str, Any]]) -> str | None:
        """Novel page for a label, in order of evidence: a page whose
        chapter list links the label's posts, a page the label's posts
        link, the page whose slug is the label's slug, then a page
        whose title is one of the label's post titles."""
        pages = self.pages()
        contents = self._contents_by_slug()
        urls = {str(p["url"]) for p in label_posts}
        best_slug: str | None = None
        best_hits = 0
        for slug, content in contents.items():
            if self.excluded_page_re.search(slug.removesuffix(".html")):
                continue
            hits = len(set(self._dated_links(content)) & urls)
            if hits > best_hits:
                best_slug, best_hits = slug, hits
        if best_slug:
            return best_slug
        linked = self._linked_page_slug(label_posts)
        if linked:
            return linked
        want = slugify(label) + ".html"
        if want in pages and not self.excluded_page_re.search(want.removesuffix(".html")):
            return want
        post_titles = {_norm(str(p["title"])) for p in label_posts}
        for slug, title in pages.items():
            if _norm(title) in post_titles and not self.excluded_page_re.search(
                slug.removesuffix(".html")
            ):
                return slug
        return None

    def _catalog(self) -> list[dict[str, Any]]:
        """Label entries matched to novel pages, plus page-only entries
        for pages whose chapter links no kept label claims. One label
        per novel page: the label with the most posts wins."""
        cached = _CATALOG_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        pages = self.pages()
        contents = self._contents_by_slug()
        posts = self._all_posts()
        walks_complete = self._pages_complete and self._posts_complete
        umbrellas = self._umbrella_labels(posts)
        by_label: dict[str, list[dict[str, Any]]] = {}
        for post in posts:
            for cat in post["categories"]:
                by_label.setdefault(cat, []).append(post)
        entries: list[dict[str, Any]] = []
        by_slug: dict[str, dict[str, Any]] = {}
        for label in super().list_labels():
            if label in umbrellas:
                continue
            label_posts = by_label.get(label, [])
            if self._is_pointer_only(label_posts):
                continue
            slug = self._label_page_slug(label, label_posts)
            if slug:
                existing = by_slug.get(slug)
                if existing is not None:
                    if len(label_posts) > len(by_label.get(str(existing["label"]), [])):
                        existing["label"] = label
                        existing["url"] = self.label_url(label)
                    continue
            elif len(label_posts) < 2:
                continue  # a lone post with no page: a teaser, not a novel
            entry = {
                "title": (self._clean_page_title(pages[slug]) if slug else self.label_title(label)),
                "url": self.label_url(label),
                "slug": slug,
                "label": label,
            }
            entries.append(entry)
            if slug:
                by_slug[slug] = entry
        post_urls = {str(p["url"]) for p in posts}
        for slug, title in pages.items():
            if slug in by_slug or self.excluded_page_re.search(slug.removesuffix(".html")):
                continue
            if set(self._dated_links(contents.get(slug, ""))) & post_urls:
                entry = {
                    "title": self._clean_page_title(title),
                    "url": f"{self.home_url}p/{slug}",
                    "slug": slug,
                    "label": None,
                }
                entries.append(entry)
                by_slug[slug] = entry
        if entries and pages and posts and walks_complete:
            _CATALOG_CACHE[self.home_url] = (time.time(), entries)
        return entries

    def _catalog_entry(self) -> dict[str, Any]:
        path = urlparse(self.novel_url).path
        entries = self._catalog()
        if "/p/" in path:
            slug = path.rsplit("/p/", 1)[-1]
            for entry in entries:
                if entry["slug"] == slug:
                    return entry
            # A post footer can link a /p/ slug the pages feed does not
            # list; the label whose posts link it identifies the novel.
            posts = self._all_posts()
            labels: set[str] = set()
            for post in posts:
                if f"/p/{slug}" in str(post["content"]):
                    labels.update(post["categories"])
            for entry in entries:
                if entry["label"] in labels:
                    return entry
        elif "/search/label/" in path:
            label = unquote_plus(path.rsplit("/search/label/", 1)[-1]).lower()
            for entry in entries:
                if entry["label"] and str(entry["label"]).lower() == label:
                    return entry
        raise LNException(f"Novel not in catalog: {self.novel_url}")

    def search(self, query: str) -> list[SearchResult]:
        """No site search for the catalog: match the catalog on the query
        (titles and their labels)."""
        words = query.lower().split()
        if not words:
            return []
        results = []
        for entry in self._catalog():
            text = f"{entry['title']} {entry['label'] or ''}".lower()
            if all(w in text for w in words):
                results.append(SearchResult(title=entry["title"], url=entry["url"]))
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def _body_heading(self, content: str) -> str:
        """Chapter heading from a post body: its first chapter-marker
        h1/h2/h3 text (volume headings are skipped), a ``v1c1 - ...``
        heading normalized to a chapter title."""
        soup = self.raw_make_soup(content)
        for tag in soup.find_all(["h1", "h2", "h3"]):
            text = _clean(tag.get_text(" "))
            if not text or _VOLUME_HEADING_RE.match(text):
                continue
            m = _VC_HEADING_RE.match(text)
            if m:
                return f"Chapter {m.group(1)} - {m.group(2).strip()}"
            if _HEADING_MARKER_RE.match(text):
                return text
        return ""

    def _chapter_title(self, post: dict[str, Any], novel_title: str) -> str:
        raw = str(post["title"])
        title = raw
        if novel_title and title.lower().startswith(novel_title.lower()):
            title = title[len(novel_title) :].strip(" \t-–—:|~")
        elif title and not _HEADING_MARKER_RE.match(title):
            # A novel-name prefix that only roughly matches the page
            # title (a spelling variant in the post title) is still a
            # prefix: strip it when its words mostly overlap the
            # novel's words.
            m = re.match(
                r"^(?P<prefix>.+?)\s*[-–—:|~]\s*"
                r"(?P<rest>(?:chapter|chap\.?|ch\.?|prologue|epilogue)\b.*)$",
                title,
                re.IGNORECASE,
            )
            if m:
                pw = set(re.findall(r"[a-z0-9]+", m.group("prefix").lower()))
                nw = set(re.findall(r"[a-z0-9]+", novel_title.lower()))
                if pw and nw and len(pw & nw) >= (min(len(pw), len(nw)) + 1) // 2:
                    title = m.group("rest").strip()
        bare = re.fullmatch(
            r"(?:chapter|chap\.?|ch\.?)\s*[\d.]+\s*|epilogue\s*:?\s*|prologue\s*:?\s*",
            title or "",
            re.IGNORECASE,
        )
        if not title or _norm(title) == _norm(novel_title) or bare:
            heading = self._body_heading(str(post["content"]))
            if heading and not _VOLUME_HEADING_RE.match(heading):
                # A bare "Chapter N" keeps the body's fuller heading
                # when it names the same chapter.
                tnum = _CHAPTER_NUM_RE.search(title or "")
                hnum = _CHAPTER_NUM_RE.search(heading)
                if not tnum or (hnum and hnum.group(1) == tnum.group(1)):
                    title = heading
            if not title or _norm(title) == _norm(novel_title):
                title = raw
        return _clean_title(_clean(title))

    def _volume_heading(self, content: str) -> str:
        """The ``Volume N ...`` h1 heading at the head of a post body."""
        soup = self.raw_make_soup(content or "")
        h1 = soup.find("h1")
        if h1 is None:
            return ""
        text = _clean(h1.get_text(" "))
        if not _VOLUME_HEADING_RE.match(text):
            return ""
        return re.sub(r"\s*:\s*", ": ", text).strip()

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        entry = self._catalog_entry()
        title = str(entry["title"])
        label = entry["label"]
        slug = entry["slug"]
        novel.title = title
        novel.status = NovelStatus.unknown.value  # the site states no status

        posts = self._all_posts()
        by_url = {str(p["url"]): p for p in posts}
        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        if slug:
            contents = self._contents_by_slug()
            for url in self._dated_links(contents.get(slug, "")):
                if url in by_url and url not in seen:
                    seen.add(url)
                    ordered.append(by_url[url])
        if label:
            rest = [p for p in posts if label in p["categories"] and str(p["url"]) not in seen]
            titles = {str(p["url"]): self._chapter_title(p, title) for p in rest}
            rest.sort(
                key=lambda p: (
                    str(p["published"]),
                    _first_number(titles[str(p["url"])]),
                    str(p["title"]),
                )
            )
            ordered.extend(rest)
        volume_keys: list[str] = []
        for post in ordered:
            raw_title = str(post["title"])
            if self.skip_title_re.search(raw_title):
                continue
            chapter_title = self._chapter_title(post, title)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=chapter_title,
                    url=str(post["url"]),
                    volume=1,
                )
            )
            volume_keys.append(self._volume_heading(str(post["content"])))
            # The site's own disclosure in a body flags this novel as
            # MTL; quality alone never filters a novel out (see module
            # docstring). Bodies come from the cached posts feed.
            if DISCLOSURE_RE.search(_feed_text(str(post["content"]))):
                novel.is_mtl = True
        if not novel.chapters:
            raise LNException(f"No chapter posts for {self.novel_url}")
        if not (slug and self._apply_page_volumes(novel, slug)):
            self._apply_volumes(novel, volume_keys)
        if slug:
            self._parse_page_extras(novel, slug)

    def _apply_page_volumes(self, novel: Novel, slug: str) -> bool:
        """Volumes from the novel page's chapter index: "Volume N ..."
        headings in order, each starting at the first chapter number
        listed under it (a trailing heading with no listed chapters
        starts after the last listed chapter). Applies only when the
        index yields at least two volumes starting at chapter 1;
        volumes no chapter falls in are dropped."""
        contents = self._contents_by_slug()
        content = contents.get(slug, "")
        if not content:
            return False
        soup = self.raw_make_soup(content)
        lines = [" ".join(line.split()) for line in soup.get_text("\n").split("\n") if line.strip()]
        starts: list[tuple[int, str, int | None]] = []  # (number, title, start)
        last = 0
        for line in lines:
            vol = _VOLUME_HEADING_RE.match(line)
            if vol:
                subtitle = vol.group(2).strip(" :")
                num = int(vol.group(1))
                title = f"Volume {num}: {subtitle}" if subtitle else f"Volume {num}"
                starts.append((num, title, None))
                continue
            chap = _CHAPTER_NUM_RE.search(line)
            if chap:
                num = int(float(chap.group(1)))
                last = max(last, num)
                if starts and starts[-1][2] is None:
                    starts[-1] = (starts[-1][0], starts[-1][1], num)
        resolved: list[tuple[str, int]] = []
        for _num, title, start in starts:
            resolved.append((title, start if start is not None else last + 1))
        bounds: list[tuple[int, str]] = [(s, t) for t, s in resolved]
        if len(bounds) < 2 or bounds[0][0] != 1:
            return False
        if any(bounds[i][0] >= bounds[i + 1][0] for i in range(len(bounds) - 1)):
            return False
        volumes: list[Volume] = []
        ids: dict[int, int] = {}
        last_numbered = 0
        for chapter in novel.chapters:
            m = _CHAPTER_NUM_RE.search(chapter.title or "")
            cnum = int(float(m.group(1))) if m else None
            # An unnumbered chapter (an epilogue) belongs to the last
            # volume started by the numbered chapters before it.
            upto = cnum if cnum is not None else last_numbered
            started = [b for b in bounds if b[0] <= upto]
            current = started[-1] if started else bounds[0]
            if current[0] not in ids:
                ids[current[0]] = len(volumes) + 1
                volumes.append(Volume(id=ids[current[0]], title=current[1]))
            chapter.volume = ids[current[0]]
            if cnum is not None:
                last_numbered = max(last_numbered, cnum)
        if len(volumes) < 2:
            for chapter in novel.chapters:
                chapter.volume = 1
            return False
        novel.volumes = volumes
        return True

    def _apply_volumes(self, novel: Novel, volume_keys: list[str]) -> None:
        """Fallback volumes from the chapters' ``Volume N`` body headings,
        in order of appearance; a chapter without one keeps the previous
        chapter's volume. One volume heading alone stays a single
        unlabelled volume."""
        titled = [k for k in volume_keys if k]
        distinct: list[str] = []
        for key in titled:
            if _norm(key) not in {_norm(k) for k in distinct}:
                distinct.append(key)
        if len(distinct) < 2:
            novel.volumes = [Volume(id=1)]
            return
        by_norm = {_norm(k): Volume(id=i + 1, title=k) for i, k in enumerate(distinct)}
        volumes = [by_norm[_norm(k)] for k in distinct]
        current: str | None = distinct[0]
        for chapter, key in zip(novel.chapters, volume_keys):
            if key:
                current = key
            chapter.volume = by_norm[_norm(current or distinct[0])].id
        novel.volumes = volumes

    def _parse_page_extras(self, novel: Novel, slug: str) -> None:
        """Cover, synopsis, author and genres from the novel page's feed
        content. The synopsis is the prose before the page's chapter
        index starts."""
        contents = self._contents_by_slug()
        content = contents.get(slug, "")
        if not content:
            return
        soup = self.raw_make_soup(content)
        for img in soup.find_all("img"):
            cover = self.image_url(img)
            if cover and not _COVER_SKIP_RE.search(cover):
                novel.cover_url = cover
                break
        lines = [
            " ".join(line.split())
            for line in soup.get_text("\n").split("\n")
            if line.strip() and not line.strip().startswith("expr:data")
        ]
        synopsis: list[str] = []
        for line in lines:
            author = _AUTHOR_RE.match(line)
            if author and not synopsis:
                novel.author = author.group(1).strip()
                continue
            genre = _GENRE_RE.match(line)
            if genre and not synopsis:
                novel.genres = [g.strip() for g in genre.group(1).split(",") if g.strip()]
                continue
            if _STOP_LINE_RE.match(line):
                break
            synopsis.append(line)
        if synopsis:
            novel.synopsis = "\n".join(synopsis)

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for ad in body.select(".contentadv"):
            ad.decompose()
        title_norm = _norm(chapter.title or "")
        blocks = ["p", "div", "span", "h1", "h2", "h3"]
        for el in list(body.find_all(blocks)):
            if el.find(blocks) is not None:
                continue  # wrapper: its leaf children are handled instead
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if title_norm and len(text) <= 160 and _norm(text) == title_norm:
                # A standalone leaf repeating the chapter title (the
                # body's own heading, sometimes repeated at the foot).
                el.decompose()
                continue
            if el.name == "h1" and _VOLUME_HEADING_RE.match(text):
                el.decompose()  # the volume is named in the record
                continue
            if len(text) <= 260 and (
                _NAV_RE.fullmatch(text)
                or (
                    _SUPPORT_RE.search(text)
                    and (
                        re.match(
                            r"(?:join|become|follow|support|buy|prev|previous|next|index)\b",
                            text,
                            re.IGNORECASE,
                        )
                        or re.search(
                            r"patreon\.com|discord\.gg|coff\.ee|paypal",
                            text,
                            re.IGNORECASE,
                        )
                    )
                )
            ):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
