"""imoutoliciouslnt.blogspot.com (Imoutolicious LNT): a dormant (last post
2017) Blogger translation blog for Korean (and a few Japanese) light novels.

Catalog route: the site's volume index pages. Every work has one "Volume N:
Main" page per volume — a static page (pages feed) or, for a few volumes, a
dated post carrying the functional ``volume main`` label. Grouping those
titles by the part before "Volume N: Main" yields the works (no novel is
named in code); a volume main is the table of contents of its volume and
links the released chapter posts of that volume (unreleased chapters stay
unlinked). Chapters are the union, per work, of the posts its volume mains
link (in volume, then link, order) and the posts under the work's label
that carry the functional ``release`` label (a main can omit a released
part; later posts follow in publication order). Drama-CD posts — an audio
adaptation whose posts only offer .mkv downloads — are dropped by the
generic drama-CD marker in their title/category, never read as chapters.

The label list is messy (43 labels: ``release`` on most chapters, plus
review/preview/teaser/pdf/epub/announcement and one-off tags riding on
other novels' posts). ``excluded_label_re`` drops the functional labels as
anchored whole-label words. Anything else becomes a catalog entry only
with generic chapter evidence: at least two numbered release posts under
the label, at least one of them not already a chapter of a volume-main
work, and not pointer-only (every sampled full post short and unnumbered,
the skythewood pattern). A work's label is the most common non-functional
category among its linked chapter posts.

Cover, author and synopsis come from the first volume main that has
chapters (the Author/Illustration lines, then the blurb before the
chapter list); the site states no status. Translators/editors are the
credit lines of the newest chapter (the first is the fallback). Chapter
bodies open with intro lines, credit lines, an optional PDF pointer and a
underscore separator before the story text; that head block (credits,
PDF pointer, separator) is stripped at download time, the intro lines
stay. PDF/EPUB download links on the volume mains are off-site bonuses,
not chapters.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
import time
from typing import Any
import unicodedata
from urllib.parse import unquote_plus, urlparse

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_MAX_FEED_PAGES = 12
_CACHE_TTL = 12 * 3600  # seconds, mirrors the template cache TTL
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/[^/]+\.html$")
#: "<Work> Volume <N>: Main" volume index pages/posts, one work per prefix
_VOLUME_MAIN_TITLE_RE = re.compile(
    r"^(?P<work>.+?)\s+Volume\s+(?P<num>\d+)\s*:\s*Main\b", re.IGNORECASE
)
#: an audio adaptation offered as media downloads, never novel chapters
_DRAMA_CD_RE = re.compile(r"drama\s*[- ]?cd", re.IGNORECASE)
#: a title that states a chapter or volume number (chapter evidence)
_NUMBERED_TITLE_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?|capitolo|volume|vol\.?)\s*\d+"
    r"|\bv\s*\d+\b|\b\d+\s*[\.)]",
    re.IGNORECASE,
)
#: a volume number in a post title ("[Work v2] ...", "Volume 3 ...")
_VOLUME_IN_TITLE_RE = re.compile(r"\bvol(?:ume)?\.?\s*0*(\d+)\b|\bv\s*0*(\d+)\b", re.IGNORECASE)
#: leading "[<Work> v<N>]" tag on a chapter post title
_BRACKET_TAG_RE = re.compile(r"^\s*\[[^\]]*\]\s*")
_CREDIT_ROLE = r"(?:Translators?|Editors?|Proofreaders?|Typesetters?)"
_CREDIT_RE = re.compile(rf"^{_CREDIT_ROLE}\s*:\s*(.*)$", re.IGNORECASE)
_TRANSLATOR_CREDIT_RE = re.compile(
    rf"\bTranslators?\s*:\s*([^\n]{{1,79}}?)"
    rf"(?=\s+{_CREDIT_ROLE}\s*:|$)",
    re.IGNORECASE | re.MULTILINE,
)
_EDITOR_CREDIT_RE = re.compile(
    rf"\b(?:Editors?|Proofreaders?)\s*:\s*([^\n]{{1,79}}?)"
    rf"(?=\s+{_CREDIT_ROLE}\s*:|$)",
    re.IGNORECASE | re.MULTILINE,
)
#: head-of-body junk lines: a credit block, off-site download pointer,
#: "Please enjoy" and the underscore separator before the story text
_SEPARATOR_RE = re.compile(r"^_+$")
_DOWNLOAD_LINE_RE = re.compile(r"^(?:PDF|EPUB)\s*[:\-]", re.IGNORECASE)
_PLEASE_ENJOY_RE = re.compile(r"^Please enjoy[.~…]*$", re.IGNORECASE)
_NAV_RE = re.compile(
    r"(?:(?:previous|next)(?:\s+chapter)?|main page|table of contents?|toc)"
    r"(?:\s*\|\s*(?:(?:previous|next)(?:\s+chapter)?|main page"
    r"|table of contents?|toc))*\s*\|?\s*",
    re.IGNORECASE,
)
_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.*)$", re.IGNORECASE)
#: novel-page header lines before the synopsis prose
_META_RE = re.compile(r"^(?:Author|Illustration|Illustrations?|Illustrator)\b", re.IGNORECASE)
_STOP_RE = re.compile(r"^(?:chapters?|contents?|table of contents?)\b", re.IGNORECASE)

_PAGES_CACHE: dict[str, tuple[float, dict[str, str], dict[str, str]]] = {}
_POSTS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", folded)


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _first_number(title: str) -> float:
    m = re.search(r"\d+(?:\.\d+)?", title or "")
    return float(m.group()) if m else 0.0


def _feed_words(content: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", content or "").split())


def _author_from_lines(lines: list[str]) -> str:
    """Author value after "Author:", dropping a trailing parenthetical
    (the author's name in the original script). A value split across
    table-cell lines is rejoined while it still reads as a fragment."""
    for i, line in enumerate(lines):
        m = _AUTHOR_RE.match(line)
        if not m:
            continue
        value = m.group(1).strip()
        j = i
        while j + 1 < len(lines):
            nxt = lines[j + 1]
            if _META_RE.match(nxt) or _STOP_RE.match(nxt):
                break
            words = len(re.sub(r"\s*\(.*$", "", value).split())
            first = (nxt.split() or [""])[0]
            # A following line continues the name while the value is still
            # a fragment, or when it opens with a name fragment (a split
            # word); a full second name (the illustrator) does not.
            if words >= 2 and len(first) > 2:
                break
            # A fragment opening (a split word) rejoins without a space.
            value = f"{value}{nxt}" if words >= 2 else f"{value} {nxt}".strip()
            j += 1
        author = re.sub(r"\s*\(.*$", "", value)
        return author.rstrip(" ,").strip()
    return ""


def _synopsis_from_lines(lines: list[str]) -> list[str]:
    """Blurb prose: after the Author/Illustration header block, up to the
    chapter-list heading. Wrapped fragments are rejoined into paragraphs
    (a paragraph ends at a sentence-final fragment)."""
    start: int | None = None
    meta_at = -1
    for i, line in enumerate(lines):
        if _STOP_RE.match(line):
            break
        if _META_RE.match(line):
            meta_at = i
            continue
        if meta_at >= 0 and len(line) >= 30 and len(line.split()) >= 4:
            start = i
            break
    if start is None:
        return []
    synopsis: list[str] = []
    current = ""
    for line in lines[start:]:
        if _STOP_RE.match(line):
            break
        if not re.search(r"[A-Za-z0-9]", line):
            continue  # pure punctuation/symbol fragment between quotes
        if current and current[-1] in '.!?…"”':
            synopsis.append(current)
            current = ""
        current = f"{current} {line}".strip() if current else line
    if current:
        synopsis.append(current)
    return synopsis


class ImoutoliciouslntCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://imoutoliciouslnt.blogspot.com/"]
    language = "en"

    #: functional labels that are never novels (anchored whole-label words,
    #: on top of the template's exact-match set)
    excluded_label_re = re.compile(
        r"^(?:release|review|preview|teaser|announcement|announcements|news"
        r"|notice|updates?|status updates?|staff|projects?|volume mains?"
        r"|pdf|epub|promotions?|wallpapers?|recruitment|anniversary"
        r"|drama\s*[- ]?cd)$",
        re.IGNORECASE,
    )
    skip_title_re = re.compile(
        r"^\s*(?:announcement|notice|index|table of contents|review|teaser"
        r"|preview|news|status)\b"
        r"|volume\s*\d+\s*:\s*main\b|drama\s*[- ]?cd\b",
        re.IGNORECASE,
    )

    # -- feeds --------------------------------------------------------- #

    def _canonical_post_url(self, url: str) -> str | None:
        """This host's canonical URL for a dated post link, else None (the
        blog also answers on its other blogspot.* hosts; paths match)."""
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if ".blogspot." not in host and host != "blogspot.com":
            return None
        if not _POST_PATH_RE.match(parsed.path):
            return None
        return f"{self.home_url.rstrip('/')}{parsed.path}"

    def pages(self) -> dict[str, str]:
        """Static-pages feed (slug -> title), walked by start-index like
        skythewood; contents are cached alongside. Only a complete walk
        (every page the feed reports) is cached."""
        cached = _PAGES_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        pages: dict[str, str] = {}
        contents: dict[str, str] = {}
        total: int | None = None
        seen_entries = 0
        start = 1
        complete = False
        for page_no in range(_MAX_FEED_PAGES):
            suffix = f"&start-index={start}" if page_no else ""
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500{suffix}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            for e in batch:
                link = _alt_link(e) or ""
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    pages[slug] = e.get("title", {}).get("$t", "").strip()
                    contents[slug] = e.get("content", {}).get("$t", "") or ""
            seen_entries += len(batch)
            start += len(batch)
            if not batch or (total and seen_entries >= total):
                complete = bool(total) and seen_entries >= total
                break
        if complete and pages:
            _PAGES_CACHE[self.home_url] = (time.time(), pages, contents)
        return pages

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post from the summary feed, normalized (title, canonical
        URL, published, categories), walked by start-index and cached.
        Only a complete walk is cached."""
        cached = _POSTS_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        start = 1
        complete = False
        for _ in range(_MAX_FEED_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary?alt=json&max-results=150&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                url = self._canonical_post_url(link) if link else None
                if not url or url in seen:
                    continue
                seen.add(url)
                new += 1
                categories = [
                    str(c.get("term", "")).strip()
                    for c in e.get("category", [])
                    if str(c.get("term", "")).strip()
                ]
                posts.append(
                    {
                        "title": e.get("title", {}).get("$t", "").strip(),
                        "url": url,
                        "published": e.get("published", {}).get("$t", ""),
                        "categories": categories,
                        "categories_lower": {c.lower() for c in categories},
                    }
                )
            start += len(batch)
            if not batch or new == 0 or (total and len(seen) >= total):
                complete = bool(total) and len(seen) >= total
                break
        else:
            logger.warning(
                "Stopped after %d post-feed pages of %s: later posts not read",
                _MAX_FEED_PAGES,
                self.home_url,
            )
        if complete and posts:
            _POSTS_CACHE[self.home_url] = (time.time(), posts)
        return posts

    def _dated_links(self, content: str) -> list[tuple[str, str]]:
        """Canonical dated-post links of a volume main, as (URL, link
        text) in link order, duplicates removed."""
        soup = self.raw_make_soup(content)
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            url = self._canonical_post_url(str(a["href"]))
            if url and url not in seen:
                seen.add(url)
                out.append((url, a.get_text(" ", strip=True)))
        return out

    # -- catalog ------------------------------------------------------- #

    def _is_pointer_only(self, label: str) -> bool:
        """Every sampled post is a short pointer (<200 words in the feed)
        and none carries a numbered chapter title: an archive/announcement
        label, not a novel (the skythewood pattern)."""
        entries = self.label_posts(label)
        if not entries:
            return False
        if any(_NUMBERED_TITLE_RE.search(e.get("title", {}).get("$t", "") or "") for e in entries):
            return False
        return all(_feed_words(e.get("content", {}).get("$t", "") or "") < 200 for e in entries)

    def _is_functional_label(self, label: str) -> bool:
        return label.lower() in self.excluded_labels or bool(
            self.excluded_label_re and self.excluded_label_re.search(label)
        )

    def _catalog(self) -> list[dict[str, Any]]:
        """Works grouped from their volume mains (static pages plus dated
        ``volume main`` posts), plus label-only works with generic chapter
        evidence. Cached in-process; a partial feed walk is never cached
        (the pages/posts walks cache only complete results, and the
        catalog is cached only when both were complete)."""
        cached = _CATALOG_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        pages = self.pages()
        contents = _PAGES_CACHE.get(self.home_url, (0.0, pages, {}))[2]
        posts = self._all_posts()
        posts_by_url = {str(p["url"]): p for p in posts}

        entries: list[dict[str, Any]] = []
        by_key: dict[tuple[str, ...], dict[str, Any]] = {}

        def work_entry(work: str) -> dict[str, Any]:
            key = tuple(_words(work))
            entry: dict[str, Any] | None = by_key.get(key)
            if entry is None:
                entry = {
                    "title": self._clean_page_title(work),
                    "url": "",
                    "label": None,
                    "volumes": [],
                    "main_posts": [],
                }
                by_key[key] = entry
                entries.append(entry)
            return entry

        for slug, title in pages.items():
            m = _VOLUME_MAIN_TITLE_RE.match(title)
            if not m or _DRAMA_CD_RE.search(m.group("work")):
                continue
            entry = work_entry(m.group("work"))
            entry["volumes"].append(
                {
                    "num": int(m.group("num")),
                    "main_url": f"{self.home_url}p/{slug}",
                    "slug": slug,
                    "links": self._dated_links(contents.get(slug, "")),
                }
            )
        for post in posts:
            m = _VOLUME_MAIN_TITLE_RE.match(str(post["title"]))
            if not m or _DRAMA_CD_RE.search(m.group("work")):
                continue
            entry = work_entry(m.group("work"))
            entry["main_posts"].append(post)
            links: list[tuple[str, str]] = []
            try:
                soup = self.raw_soup(str(post["url"]))
                body = soup.select_one(self.body_selector)
                if body is not None:
                    links = self._dated_links(str(body))
            except Exception as e:  # noqa: BLE001 -- one dead volume main must not lose the work: its label feed still yields the chapters
                logger.warning("Volume main unavailable for %s: %s", post["url"], e)
            entry["volumes"].append(
                {
                    "num": int(m.group("num")),
                    "main_url": str(post["url"]),
                    "slug": None,
                    "links": links,
                }
            )
        for entry in entries:
            entry["volumes"].sort(key=lambda v: int(v["num"]))

        # A work's label: the most common non-functional category among
        # its linked chapter posts and its dated volume mains.
        linked_urls: set[str] = set()
        for entry in entries:
            counts: Counter[str] = Counter()
            original: dict[str, str] = {}
            sources: list[dict[str, Any]] = list(entry["main_posts"])
            for vol in entry["volumes"]:
                for url, _text in vol["links"]:
                    linked_urls.add(url)
                    linked_post = posts_by_url.get(url)
                    if linked_post is not None:
                        sources.append(linked_post)
            for post in sources:
                for cat in post["categories"]:
                    if not self._is_functional_label(cat):
                        counts[cat] += 1
                        original[cat.lower()] = cat
            if counts:
                label = counts.most_common(1)[0][0]
                entry["label"] = label
                entry["url"] = self.label_url(label)
            elif entry["volumes"]:
                entry["url"] = str(entry["volumes"][0]["main_url"])

        # Label-only works: generic chapter evidence from the full walk
        # (at least two numbered release posts, at least one not already a
        # chapter of a volume-main work), then the pointer-only check on
        # sampled full posts. One-off tags on other novels' posts fail
        # both (single post, already linked) without being named here.
        known_labels = {str(e["label"]).lower() for e in entries if e["label"]}
        for label in super().list_labels():
            if label.lower() in known_labels:
                continue
            label_posts_all = [
                p
                for p in posts
                if label.lower() in p["categories_lower"]
                and "release" in p["categories_lower"]
                and _NUMBERED_TITLE_RE.search(str(p["title"]))
                and not self.skip_title_re.search(str(p["title"]))
            ]
            if len(label_posts_all) < 2:
                continue
            if all(str(p["url"]) in linked_urls for p in label_posts_all):
                continue
            if self._is_pointer_only(label):
                continue
            entries.append(
                {
                    "title": self.label_title(label),
                    "url": self.label_url(label),
                    "label": label,
                    "volumes": [],
                    "main_posts": [],
                }
            )
            known_labels.add(label.lower())

        if self.home_url in _PAGES_CACHE and self.home_url in _POSTS_CACHE and entries:
            _CATALOG_CACHE[self.home_url] = (time.time(), entries)
        return entries

    def _catalog_entry(self) -> dict[str, Any]:
        path = urlparse(self.novel_url).path
        entries = self._catalog()
        if "/search/label/" in path:
            label = unquote_plus(path.rsplit("/search/label/", 1)[-1]).lower()
            for entry in entries:
                if entry["label"] and str(entry["label"]).lower() == label:
                    return entry
        if "/p/" in path:
            slug = path.rsplit("/p/", 1)[-1]
            for entry in entries:
                for vol in entry["volumes"]:
                    if vol["slug"] == slug:
                        return entry
        for entry in entries:
            main_urls = [str(v["main_url"]) for v in entry["volumes"]]
            if any(urlparse(u).path.rstrip("/") == path.rstrip("/") for u in main_urls):
                return entry
        raise LNException(f"Novel not in catalog: {self.novel_url}")

    def search(self, query: str) -> list[SearchResult]:
        """No site search for the catalog: match the discovered works on
        the query (titles and their labels)."""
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

    def _chapter_title(self, post_title: str) -> str:
        return _BRACKET_TAG_RE.sub("", post_title).strip()

    def _is_non_chapter(self, post: dict[str, Any]) -> bool:
        """A post that is never a chapter: a volume main, an announcement
        or review by title, or a drama-CD (audio) post by title/category."""
        title = str(post["title"])
        if self.skip_title_re.search(title):
            return True
        return any(_DRAMA_CD_RE.fullmatch(cat.strip()) for cat in post["categories"])

    def _volume_num_from_title(self, title: str) -> int | None:
        m = _VOLUME_IN_TITLE_RE.search(title)
        if m:
            return int(m.group(1) or m.group(2))
        return None

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        entry = self._catalog_entry()
        novel.title = str(entry["title"])
        logger.info("Novel title: %s", novel.title)
        novel.status = NovelStatus.unknown.value  # the site states no status

        posts = self._all_posts()
        posts_by_url = {str(p["url"]): p for p in posts}
        label = entry["label"]

        # (title, url, volume number, published) in reading order:
        # volume-main links first (volume order, then link order), then
        # this label's release posts the mains did not link, merged into
        # their volume at their publication position (a main can omit a
        # released part).
        ordered: list[tuple[str, str, int, str]] = []
        seen: set[str] = set()
        for vol in entry["volumes"]:
            num = int(vol["num"])
            for url, link_text in vol["links"]:
                if url in seen:
                    continue
                post = posts_by_url.get(url)
                if post is not None and self._is_non_chapter(post):
                    continue
                seen.add(url)
                title = self._chapter_title(str(post["title"])) if post is not None else link_text
                published = str(post["published"]) if post is not None else ""
                ordered.append((title, url, num, published))
        if label:
            rest = [
                p
                for p in posts
                if str(label).lower() in p["categories_lower"]
                and "release" in p["categories_lower"]
                and str(p["url"]) not in seen
                and not self._is_non_chapter(p)
            ]
            rest.sort(key=lambda p: (str(p["published"]), _first_number(str(p["title"]))))
            for post in rest:
                url = str(post["url"])
                seen.add(url)
                published = str(post["published"])
                found = self._volume_num_from_title(str(post["title"]))
                if found is None:
                    num = 1
                    for _t, _u, n, pub in ordered:
                        if pub <= published:
                            num = n
                else:
                    num = found
                item = (
                    self._chapter_title(str(post["title"])),
                    url,
                    num,
                    published,
                )
                # Insert into its volume segment (segments stay in volume
                # order), after the last chapter published no later.
                seg_start = next(
                    (i for i, it in enumerate(ordered) if it[2] >= num),
                    len(ordered),
                )
                if seg_start < len(ordered) and ordered[seg_start][2] == num:
                    pos = seg_start
                    for i in range(seg_start, len(ordered)):
                        if ordered[i][2] != num or ordered[i][3] > published:
                            break
                        pos = i + 1
                else:
                    pos = seg_start
                ordered.insert(pos, item)
        if not ordered:
            raise LNException(f"No chapter posts for {self.novel_url}")

        volumes: list[Volume] = []
        by_num: dict[int, Volume] = {}
        for title, url, num, _published in ordered:
            if num not in by_num:
                by_num[num] = Volume(id=len(by_num) + 1, title=f"Volume {num}")
                volumes.append(by_num[num])
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title,
                    url=url,
                    volume=by_num[num].id,
                )
            )
        novel.volumes = volumes
        logger.info("Found %d chapters", len(novel.chapters))

        self._parse_main_extras(novel, entry)
        self._parse_credits(novel, entry)

    def _parse_main_extras(self, novel: Novel, entry: dict[str, Any]) -> None:
        """Cover, author and synopsis from the first volume main that has
        chapters: the Author/Illustration header and blurb before its
        chapter list. Static mains come from the cached pages feed; a
        dated main is fetched once."""
        body = None
        for vol in entry["volumes"]:
            if not vol["links"]:
                continue
            if vol["slug"]:
                contents = _PAGES_CACHE.get(self.home_url)
                if contents is None:
                    break
                frag = self.raw_make_soup(contents[2].get(str(vol["slug"]), ""))
                body = frag.body or frag
            else:
                try:
                    soup = self.raw_soup(str(vol["main_url"]))
                except Exception as e:  # noqa: BLE001 -- novel page is optional metadata: chapters stand without it
                    logger.warning("Volume main unavailable for %s: %s", vol["main_url"], e)
                    continue
                body = soup.select_one(self.body_selector)
            break
        if body is None:
            return
        for img in body.find_all("img"):
            cover = self.image_url(img)
            if cover and "googleusercontent.com" in cover:
                novel.cover_url = cover
                break
        lines = [
            " ".join(line.split())
            for line in body.get_text("\n").split("\n")
            if line.strip() and not line.strip().startswith("expr:data")
        ]
        author = _author_from_lines(lines)
        if author:
            novel.author = author
        synopsis = _synopsis_from_lines(lines)
        if synopsis:
            novel.synopsis = "\n".join(synopsis)

    def _parse_credits(self, novel: Novel, entry: dict[str, Any]) -> None:
        """Translator/editor credits from the newest chapter body (the
        first chapter is the fallback), searched within the body only."""
        if not novel.chapters:
            return
        translator = ""
        editor = ""
        urls = dict.fromkeys([novel.chapters[-1].url, novel.chapters[0].url])
        for url in urls:
            try:
                soup = self.raw_soup(url)
            except Exception as e:  # noqa: BLE001 -- credit lines are best-effort metadata: a dead chapter page must not fail the novel
                logger.warning("Chapter credits unavailable for %s: %s", url, e)
                continue
            body = soup.select_one(self.body_selector)
            if body is None:
                continue
            text = body.get_text("\n", strip=True)
            if not translator:
                m = _TRANSLATOR_CREDIT_RE.search(text)
                if m:
                    translator = m.group(1).strip().strip(".,;")
            if not editor:
                m = _EDITOR_CREDIT_RE.search(text)
                if m:
                    editor = m.group(1).strip().strip(".,;")
            if translator and editor:
                break
        if translator:
            novel.translators = [translator]
        if editor:
            novel.editors = [editor]

    # -- chapter ------------------------------------------------------- #

    def _strip_head(self, body: Tag) -> None:
        """Drop the credit block at the head of a chapter body: direct
        children of the body (elements or bare text) before the story
        starts whose whole text is a credit line (a role label split
        from its value in the next child counts), an off-site PDF/EPUB
        pointer, a "Please enjoy" line, a nav line, or the underscore
        separator (which ends the head block). Intro lines and
        everything from the first long child on stay."""
        expect_value = False
        checked = 0
        for child in list(body.children):
            if isinstance(child, NavigableString):
                text = child.strip()
            elif isinstance(child, Tag):
                if child.name in ("br", "img", "hr"):
                    continue
                text = child.get_text(" ", strip=True)
            else:
                continue
            if not text:
                continue
            checked += 1
            if checked > 25 or len(text) > 200:
                break
            if expect_value:
                expect_value = False
                if len(text) <= 60:
                    child.extract()
                    continue
            if _SEPARATOR_RE.fullmatch(text):
                child.extract()
                break
            m = _CREDIT_RE.match(text)
            if m:
                expect_value = not m.group(1).strip()
                child.extract()
                continue
            if (
                _DOWNLOAD_LINE_RE.match(text)
                or _PLEASE_ENJOY_RE.match(text)
                or (len(text) <= 80 and _NAV_RE.fullmatch(text))
            ):
                child.extract()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        self._strip_head(body)
        chapter.body = self.cleaner.extract_contents(body)
        return
