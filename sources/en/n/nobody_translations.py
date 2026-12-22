"""nobody-translations.blogspot.com (Nobody TL): English translations of
Japanese web novels, Blogger.

No one route enumerates the catalog, so it is the union of three, deduped
by the posts each route claims:

- static novel pages (``/p/<slug>``) whose feed content links dated
  chapter posts. The ``Web Novels`` index page links other ``/p/`` pages
  instead of chapters and is dropped as an index, not a novel;
- hashtag labels (``#Inkya no Boku ni Batsu Game``): a label is a novel
  when a strict majority of its posts share one title prefix, which
  keeps a stray co-labelled foreign chapter out (one Blind Date chapter
  carries the Gloomy label too) and lets the unlabelled later chapters
  of the same prefix in;
- title-prefix clusters from the all-posts summary feed with at least
  two numbered chapter posts (works with neither a label nor a page).

A dated post titled exactly like its novel (no chapter suffix) is the
landing post, never a chapter: it carries Type / Description / Genre /
Status / Associated Names, as a ``/p/`` page does, and both are read for
extras. Illustrations posts are image posts and are dropped generically
(a post only enters a chapter list when its suffix states a chapter).
Chapter titles keep only the suffix ("Chapter 25", "Chapter 4.6",
"Epilogue"); prologue/epilogue/SS/afterward suffixes set the chapter
kind, and a ``[Vol N]`` title prefix groups volumes when a novel uses
several. There is no usable site search; search/browse run over the
union catalog. A novel whose label, titles or landing/page text marks
it machine-translated is flagged ``is_mtl`` and filtered out of
search/browse (generic rule; no current novel triggers it -- the sampled
chapters carry no MTL claim and no lock stub: a body opening with a
buy-access/unlock phrase is refused as locked, story dialogue is not).
Chapters hosted off-site are not read.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
import time
from typing import Any
import unicodedata
from urllib.parse import unquote_plus, urlparse

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_MAX_FEED_PAGES = 10
_CACHE_TTL = 12 * 3600  # seconds, mirrors the template cache TTL
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/[^/]+\.html$")
#: a chapter tail at the end of a post title ("... Chapter 4.6", "prologue")
_CHAPTER_TAIL_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?|prologue|epilogue|afterwords?|afterwards?"
    r"|ss\s+part|side\s+story|l?illustrations)\b.*$",
    re.IGNORECASE,
)
#: a suffix that states a chapter (evidence the post is a chapter, not a stub)
_NUMBERED_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?|prologue|epilogue|afterwords?|afterwards?)\b|\bss\s+part\b",
    re.IGNORECASE,
)
_ILLUSTRATION_RE = re.compile(r"^l?illustrations\b", re.IGNORECASE)
_VOL_PREFIX_RE = re.compile(
    r"^\[\s*vol(?:ume)?\.?\s*\d+\s*\]\s*"
    r"|^vol(?:ume)?\.?\s*\d+\s*[-–—:]?\s*",
    re.IGNORECASE,
)
_VOLUME_MARKER_RE = re.compile(
    r"\[\s*vol(?:ume)?\.?\s*(\d+)\s*\]|\bvol(?:ume)?\.?\s*(\d+)", re.IGNORECASE
)
_NUMBERS_RE = re.compile(r"(\d+)(?:\.(\d+))?")
#: a nav line made only of chapter-navigation link texts
_NAV_RE = re.compile(
    r"(?:(?:previous|next)(?:\s+chapter)?|main page|table of contents?|toc)"
    r"(?:\s*\|{1,2}\s*(?:(?:previous|next)(?:\s+chapter)?|main page"
    r"|table of contents?|toc))*\s*\|{0,2}\s*",
    re.IGNORECASE,
)
#: a novel marked machine-translated (label, title or landing/page text)
_MTL_RE = re.compile(
    r"\bmtl\b|machine[-\s]translated|machine[-\s]translation"
    r"|ai[-\s]translated|auto[-\s]translated|\bdeepl\b|chatgpt",
    re.IGNORECASE,
)
#: stub text served instead of a locked chapter's body, up front only:
#: phrase-specific, so story dialogue ("unlocked the door") stays content
_STUB_RE = re.compile(
    r"login to buy access|buy access to this (?:chapter|content)"
    r"|insufficient coins?|not enough coins?|this chapter is locked"
    r"|get instant access"
    r"|\bunlock\b[^.!?\n]{0,50}\b(?:early access|patreon|ko-?fi)\b",
    re.IGNORECASE,
)
#: multi-word genres, longest first, for greedy segmentation of the
#: space-separated Genre line ("Comedy Drama Romance School Life ...")
_GENRE_PHRASES = (
    "slice of life",
    "school life",
    "science fiction",
    "martial arts",
    "gender bender",
    "virtual reality",
    "post-apocalyptic",
)

_PAGES_CACHE: dict[str, tuple[float, dict[str, str], dict[str, str]]] = {}
_POSTS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", folded)


def _one_is_word_prefix(a: list[str], b: list[str]) -> bool:
    """True when either word list is a word-prefix of the other."""
    if not a or not b:
        return False
    return a[: len(b)] == b or b[: len(a)] == a


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _clean_prefix(prefix: str) -> str:
    """Novel prefix as a display title: volume tag and label mark cut."""
    text = _VOL_PREFIX_RE.sub("", prefix or "")
    text = re.sub(r"\s+", " ", text).strip(" -–—:|")
    return text[1:].strip() if text.startswith("#") else text


def _split_title(title: str) -> tuple[str, str]:
    """(novel prefix, chapter suffix) of a post title: split at "||",
    at " | " before a chapter tail, else at the chapter tail itself.
    A landing post has an empty suffix."""
    text = (title or "").strip()
    if "||" in text:
        left, right = text.split("||", 1)
        return left.strip(), right.strip()
    if " | " in text:
        left, right = text.split(" | ", 1)
        if _CHAPTER_TAIL_RE.search(right):
            return left.strip(), right.strip()
    m = _CHAPTER_TAIL_RE.search(text)
    if m:
        return text[: m.start()].strip(" -–—:|"), text[m.start() :].strip()
    return text, ""


def _post_parts(post: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """(cleaned prefix, suffix, prefix word key) for a summary post."""
    prefix, suffix = _split_title(str(post["title"]))
    cleaned = _clean_prefix(prefix)
    return cleaned, suffix, tuple(_words(cleaned))


def _is_chapter_suffix(suffix: str) -> bool:
    return bool(suffix) and bool(_NUMBERED_RE.search(suffix))


def _suffix_sort(suffix: str) -> tuple[int, int, int]:
    """Reading-order key of a chapter suffix: prologue first, then
    numbered chapters by number (batch uploads share one publish
    timestamp, so the number must lead), then epilogue / side-story /
    afterward suffixes. Publish date breaks ties in the caller."""
    low = suffix.lower()
    if low.startswith("prologue"):
        return (0, 0, 0)
    if low.startswith("epilogue"):
        return (2, 0, 0)
    if low.startswith(("ss ", "side")):
        m = _NUMBERS_RE.search(suffix)
        return (2, 1, int(m.group(1)) if m else 0)
    if low.startswith("afterward"):
        return (2, 2, 0)
    m = _NUMBERS_RE.search(suffix)
    if m:
        return (1, int(m.group(1)), int(m.group(2) or 0))
    return (2, 3, 0)


def _split_genres(text: str) -> list[str]:
    """Genre line to a list: comma parts when commas are used, else a
    greedy longest-match segmentation over the multi-word phrases."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    if "," in text:
        parts = [p.strip() for p in text.split(",") if p.strip()]
    else:
        words = text.split()
        lowered = [w.lower() for w in words]
        parts = []
        i = 0
        while i < len(words):
            matched = ""
            for phrase in _GENRE_PHRASES:
                phrase_words = phrase.split()
                n = len(phrase_words)
                if lowered[i : i + n] == phrase_words:
                    matched = " ".join(words[i : i + n])
                    i += n
                    break
            if not matched:
                matched = words[i]
                i += 1
            parts.append(matched)
    out: list[str] = []
    for part in parts:
        if part and part not in out:
            out.append(part)
    return out


class NobodyTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://nobody-translations.blogspot.com/"]
    language = "en"

    #: whole-label genre/umbrella hashtags are never novels
    excluded_label_re = re.compile(
        r"^#?(?:original|fantasy|gender bender|light novel|web novel|novels?"
        r"|reincarnation|magic|yuri|yaoi|sci-fi|science fiction|transmigration"
        r"|virtual reality|visual novel|japanese|translated|translation|comedy"
        r"|romance|action|adventure|drama|horror|mystery|historical|mature"
        r"|adult|ecchi|harem|school|slice of life|supernatural|detective"
        r"|sports|music|mecha|military|political|psychological|seinen|shounen"
        r"|shojo|isekai|illustrations?|oneshots?|one-shots?)$",
        re.IGNORECASE,
    )
    locked_re = re.compile(
        r"get instant access to all chapters|this chapter is locked"
        r"|login to buy access|buy access to this (?:chapter|content)"
        r"|insufficient coins?",
        re.IGNORECASE,
    )

    # -- feeds --------------------------------------------------------- #

    def pages(self) -> dict[str, str]:
        """Static-pages feed (slug -> title), walked by start-index: one
        large response can truncate before all pages are listed. Feed
        contents are cached alongside for the catalog and extras."""
        cached = _PAGES_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        pages: dict[str, str] = {}
        contents: dict[str, str] = {}
        total: int | None = None
        seen_entries = 0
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
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    if slug not in pages:
                        new += 1
                    pages[slug] = e.get("title", {}).get("$t", "").strip()
                    contents[slug] = e.get("content", {}).get("$t", "") or ""
            seen_entries += len(batch)
            start += len(batch)
            if not batch or new == 0 or (total and seen_entries >= total):
                break
        if pages:
            _PAGES_CACHE[self.home_url] = (time.time(), pages, contents)
        return pages

    def _canonical_post_url(self, url: str) -> str | None:
        """This host's canonical URL for a dated post link, else None."""
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if not host.endswith("blogspot.com") and not host.endswith("blogspot.my"):
            return None
        if not _POST_PATH_RE.match(parsed.path):
            return None
        return f"{self.home_url.rstrip('/')}{parsed.path}"

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, normalized (title, canonical URL, published,
        categories), from the summary feed walked by start-index and
        cached. A walk that stops at the page cap short of the feed
        total is returned but never cached (never a partial catalog)."""
        cached = _POSTS_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        complete = False
        start = 1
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
                complete = True
                break
        else:
            logger.warning(
                "Stopped after %d post-feed pages of %s: later posts not read",
                _MAX_FEED_PAGES,
                self.home_url,
            )
        if not posts:
            raise LNException(f"No posts in the posts feed of {self.home_url}")
        if complete:
            _POSTS_CACHE[self.home_url] = (time.time(), posts)
        return posts

    def _page_links(self, content: str) -> tuple[list[str], dict[str, str], bool]:
        """(dated chapter links, link text by URL, links a /p/ page) of a
        static page's feed content, in link order."""
        soup = self.raw_make_soup(content)
        links: list[str] = []
        texts: dict[str, str] = {}
        links_page = False
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            href = str(a["href"])
            url = self._canonical_post_url(href)
            if url and url not in seen:
                seen.add(url)
                links.append(url)
                texts[url] = a.get_text(" ", strip=True)
                continue
            parsed = urlparse(href)
            if parsed.path.startswith("/p/") and ((parsed.hostname or "").endswith("blogspot.com")):
                links_page = True
        return links, texts, links_page

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[dict[str, Any]]:
        """Union catalog: novel pages with dated chapter links, labels
        whose posts mostly share one title prefix, and title-prefix
        clusters with at least two numbered chapter posts. Each route
        claims its posts so a later route never re-lists a novel."""
        cached = _CATALOG_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        pages = self.pages()
        contents = _PAGES_CACHE.get(self.home_url, (0.0, pages, {}))[2]
        posts = self._all_posts()
        complete_posts = self.home_url in _POSTS_CACHE
        post_by_url = {str(p["url"]): p for p in posts}
        parts_by_url = {str(p["url"]): _post_parts(p) for p in posts}
        entries: list[dict[str, Any]] = []
        claimed: set[str] = set()

        def claim(entry_posts: list[dict[str, Any]]) -> None:
            claimed.update(str(p["url"]) for p in entry_posts)

        # Static novel pages of the pages feed.
        for slug, title in pages.items():
            if self.excluded_page_re.search(slug.removesuffix(".html")):
                continue
            content = contents.get(slug, "")
            links, texts, links_page = self._page_links(content)
            if links_page or not links:
                continue  # index page, teaser or image-only page: no chapters
            page_posts = [post_by_url[u] for u in links if u in post_by_url]
            entries.append(
                {
                    "title": self._clean_page_title(title),
                    "url": f"{self.home_url}p/{slug}",
                    "slug": slug,
                    "label": None,
                    "landing_url": None,
                    "links": links,
                    "link_titles": texts,
                    "posts": page_posts,
                    "mtl": bool(_MTL_RE.search(content)),
                }
            )
            claimed.update(links)

        # Hashtag labels: majority title prefix wins.
        for label in super().list_labels():
            labelled = [p for p in posts if label.lower() in p["categories_lower"]]
            if not labelled:
                continue
            prefix_counts: Counter[tuple[str, ...]] = Counter(
                parts_by_url[str(p["url"])][2] for p in labelled
            )
            majority_key, majority_count = prefix_counts.most_common(1)[0]
            if majority_count < 1 or majority_count * 2 <= len(labelled):
                continue  # umbrella/stray label: no majority prefix
            cluster_posts = [p for p in posts if parts_by_url[str(p["url"])][2] == majority_key]
            if not any(_is_chapter_suffix(parts_by_url[str(p["url"])][1]) for p in cluster_posts):
                continue
            matched: dict[str, Any] | None = None
            for entry in entries:
                entry_urls = {str(p["url"]) for p in entry["posts"]} | set(entry["links"])
                if entry_urls & {str(p["url"]) for p in cluster_posts} or (
                    _one_is_word_prefix(list(majority_key), _words(entry["title"]))
                ):
                    matched = entry
                    break
            prefixes = Counter(parts_by_url[str(p["url"])][0] for p in cluster_posts)
            if matched is not None:
                matched["label"] = label
                if _MTL_RE.search(label):
                    matched["mtl"] = True
                known = {str(p["url"]) for p in matched["posts"]} | set(matched["links"])
                matched["posts"].extend(p for p in cluster_posts if str(p["url"]) not in known)
                continue
            entries.append(
                {
                    "title": prefixes.most_common(1)[0][0] or label,
                    "url": self.label_url(label),
                    "slug": None,
                    "label": label,
                    "landing_url": None,
                    "links": [],
                    "link_titles": {},
                    "posts": cluster_posts,
                    "mtl": bool(_MTL_RE.search(label)),
                }
            )
            claim(cluster_posts)

        # Title-prefix clusters with neither a page nor a label claim.
        clusters: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for post in posts:
            clusters.setdefault(parts_by_url[str(post["url"])][2], []).append(post)
        for key, cluster_posts in clusters.items():
            numbered = [
                p for p in cluster_posts if _is_chapter_suffix(parts_by_url[str(p["url"])][1])
            ]
            if len(numbered) < 2:
                continue
            if any(str(p["url"]) in claimed for p in numbered):
                continue
            if any(
                _one_is_word_prefix(list(key), _words(str(entry["title"]))) for entry in entries
            ):
                continue
            ordered = sorted(
                cluster_posts,
                key=lambda p: (
                    str(p["published"]),
                    _suffix_sort(parts_by_url[str(p["url"])][1]),
                ),
            )
            landing = next(
                (p for p in ordered if parts_by_url[str(p["url"])][1] == ""),
                None,
            )
            prefixes = Counter(parts_by_url[str(p["url"])][0] for p in cluster_posts)
            entries.append(
                {
                    "title": prefixes.most_common(1)[0][0],
                    "url": str(landing["url"]) if landing else str(ordered[0]["url"]),
                    "slug": None,
                    "label": None,
                    "landing_url": str(landing["url"]) if landing else None,
                    "links": [],
                    "link_titles": {},
                    "posts": cluster_posts,
                    "mtl": any(_MTL_RE.search(str(p["title"])) for p in cluster_posts),
                }
            )
            claim(cluster_posts)

        # Landing posts for entries that have none yet: a suffix-less
        # post whose title is the entry title or extends it word-wise.
        # An extending landing title is the fuller novel name.
        for entry in entries:
            if entry["landing_url"] or entry["slug"]:
                continue
            entry_words = _words(str(entry["title"]))
            own = [p for p in entry["posts"] if parts_by_url[str(p["url"])][1] == ""]
            best = next(
                (p for p in own if _one_is_word_prefix(entry_words, _words(str(p["title"])))),
                None,
            )
            if best is None:
                candidates = [
                    p
                    for p in posts
                    if parts_by_url[str(p["url"])][1] == ""
                    and str(p["url"]) not in claimed
                    and _one_is_word_prefix(entry_words, _words(str(p["title"])))
                ]
                if candidates:
                    best = min(
                        candidates,
                        key=lambda p: len(_words(str(p["title"]))),
                    )
                    if len(_words(str(best["title"]))) > len(entry_words):
                        entry["title"] = _clean_prefix(str(best["title"]))
            if best is not None:
                entry["landing_url"] = str(best["url"])

        if entries and complete_posts and pages:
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
        elif "/search/label/" in path:
            label = unquote_plus(path.rsplit("/search/label/", 1)[-1]).lower()
            for entry in entries:
                if entry["label"] and str(entry["label"]).lower() == label:
                    return entry
        else:
            for entry in entries:
                urls = [str(entry["url"]), str(entry["landing_url"] or "")]
                urls.extend(str(p["url"]) for p in entry["posts"])
                if any(urlparse(u).path.rstrip("/") == path.rstrip("/") for u in urls if u):
                    return entry
        raise LNException(f"Novel not in catalog: {self.novel_url}")

    def search(self, query: str) -> list[SearchResult]:
        """No site search for the catalog: match the union catalog on the
        query (titles and their labels), MTL-flagged novels filtered out."""
        words = query.lower().split()
        if not words:
            return []
        results = []
        for entry in self._catalog():
            if entry["mtl"]:
                continue
            text = f"{entry['title']} {entry['label'] or ''}".lower()
            if all(w in text for w in words):
                results.append(SearchResult(title=entry["title"], url=entry["url"]))
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        entry = self._catalog_entry()
        novel.title = str(entry["title"])
        novel.status = NovelStatus.unknown.value  # replaced by the extras parse
        if entry["mtl"]:
            novel.is_mtl = True

        by_url: dict[str, dict[str, Any]] = {str(p["url"]): p for p in entry["posts"]}
        for url in entry["links"]:
            if url not in by_url:
                by_url[url] = {
                    "title": entry["link_titles"].get(url, ""),
                    "url": url,
                    "published": "",
                    "categories": [],
                    "categories_lower": set(),
                }
        page_set = set(entry["links"])
        rows: list[tuple[tuple[int, int, int], str, str, str, str]] = []
        for url, post in by_url.items():
            title = str(post["title"])
            _prefix, suffix = _split_title(title)
            if not suffix or _ILLUSTRATION_RE.match(suffix):
                continue  # landing or image post, never a chapter
            if not _is_chapter_suffix(suffix) and url not in page_set:
                continue
            if self.skip_title_re.search(title):
                continue
            rows.append((_suffix_sort(suffix), str(post["published"]), suffix, title, url))
        rows.sort()
        vol_numbers: list[int | None] = []
        for _sort, _published, suffix, title, url in rows:
            chapter_title = suffix.strip()
            if chapter_title:
                chapter_title = chapter_title[0].upper() + chapter_title[1:]
            low = suffix.lower()
            kind = "main"
            if low.startswith("prologue"):
                kind = "prologue"
            elif low.startswith("epilogue"):
                kind = "epilogue"
            elif low.startswith(("ss ", "afterward", "side")):
                kind = "side"
            m = _VOLUME_MARKER_RE.search(title)
            vol_numbers.append(
                int(m.group(1) or m.group(2)) if m and (m.group(1) or m.group(2)) else None
            )
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=chapter_title,
                    url=url,
                    volume=1,
                    kind=kind,
                )
            )
        if not novel.chapters:
            raise LNException(f"No chapter posts for {self.novel_url}")
        novel.volumes = [Volume(id=1)]
        distinct = {v for v in vol_numbers if v is not None}
        if len(distinct) >= 2:
            volumes: list[Volume] = []
            by_number: dict[int, Volume] = {}
            current = 1
            for chapter, number in zip(novel.chapters, vol_numbers):
                if number is not None:
                    current = number
                if current not in by_number:
                    by_number[current] = Volume(id=len(by_number) + 1, title=f"Volume {current}")
                    volumes.append(by_number[current])
                chapter.volume = by_number[current].id
            novel.volumes = volumes
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)
        self._parse_extras(novel, entry)

    def _parse_extras(self, novel: Novel, entry: dict[str, Any]) -> None:
        """Cover, synopsis, genres, status, edition and alternative
        titles from the novel page or the landing post: h3 sections
        (Type / Description / Genre / Status / Associated Names) with
        one value element each after it."""
        scope = None
        if entry["slug"]:
            contents = _PAGES_CACHE.get(self.home_url, (0.0, {}, {}))[2]
            content = contents.get(str(entry["slug"]))
            if content:
                soup = self.raw_make_soup(content)
                scope = soup.body or soup
            else:
                try:
                    soup = self.raw_soup(f"{self.home_url}p/{entry['slug']}")
                except Exception as e:  # noqa: BLE001 -- novel page is optional metadata: chapters stand without it
                    logger.warning("Novel page unavailable: %s", e)
                    return
                scope = soup.select_one(self.body_selector) or soup
        elif entry["landing_url"]:
            try:
                soup = self.raw_soup(str(entry["landing_url"]))
            except Exception as e:  # noqa: BLE001 -- landing post is optional metadata: chapters stand without it
                logger.warning("Landing post unavailable: %s", e)
                return
            scope = soup.select_one(self.body_selector) or soup
        if scope is None:
            return

        img = scope.find("img")
        if img is not None:
            cover = self.image_url(img)
            if cover and "placeholder" not in cover.lower():
                novel.cover_url = cover

        section = ""
        description: list[str] = []
        genre_text = ""
        status_text = ""
        edition_text = ""
        associated: list[str] = []
        for el in scope.find_all(["h2", "h3", "p", "li"]):
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if not text:
                continue
            if el.name in ("h2", "h3"):
                heading = text.rstrip(":").strip().lower()
                section = (
                    heading
                    if heading in ("type", "description", "genre", "genres", "status")
                    else "associated names"
                    if heading == "associated names"
                    else ""
                )
                continue
            if el.name == "li" and section == "associated names":
                associated.append(text)
            elif el.name == "p" and section == "description":
                description.append(text)
            elif el.name == "p" and section in ("genre", "genres"):
                genre_text = f"{genre_text} {text}".strip()
            elif el.name == "p" and section == "status":
                status_text = f"{status_text} {text}".strip()
            elif el.name == "p" and section == "type" and not edition_text:
                edition_text = text

        if description:
            novel.synopsis = "\n\n".join(description)
        genres = _split_genres(genre_text)
        if genres:
            novel.genres = genres
        low_status = status_text.lower()
        if "ongoing" in low_status:
            novel.status = NovelStatus.ongoing.value
        elif "complet" in low_status:
            novel.status = NovelStatus.completed.value
        if edition_text:
            novel.edition = edition_text
        for alt in associated:
            if alt and alt != novel.title and alt not in novel.alternative_titles:
                novel.alternative_titles.append(alt)
        meta_text = " ".join([edition_text, status_text, *description, *associated])
        if _MTL_RE.search(meta_text):
            novel.is_mtl = True

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        text = body.get_text(" ", strip=True)
        if (self.locked_re and self.locked_re.search(text)) or _STUB_RE.search(text[:500]):
            raise LNException(f"Locked chapter: {chapter.url}")
        blocks = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "div", "span", "li"]
        for el in reversed(list(body.find_all(blocks))):
            if el.find(blocks) is not None:
                continue  # wrapper: its leaf children are handled instead
            el_text = el.get_text(" ", strip=True)
            if el_text and len(el_text) <= 80 and _NAV_RE.fullmatch(el_text):
                el.decompose()
        result = self.cleaner.extract_contents(body)
        if not re.sub(r"<[^>]+>", " ", result).strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        chapter.body = result
        return
