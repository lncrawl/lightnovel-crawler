"""hugginglove.blogspot.com (Hugs & Love): the author's own English
originals plus a few human translations from Japanese, Blogger, dormant
since 2016.

No one route enumerates the catalog: some novels have only a label
(``/search/label/<label>``), others only a static novel page (``/p/<slug>``),
and several have both, with the page's chapter list frozen long before the
label feed ends. The catalog is therefore the union of the two, deduped by
novel page: a label whose words appear in a novel page's title is that
page's label, a page linked from no label stands on its own, and a label
matching no page stands on its own when its posts carry numbered chapters.
A work with neither a page nor a usable label — its posts carry only
genre labels — is found from the posts themselves: titles sharing the
prefix before a numbered marker form an entry titled by that prefix when
at least two such posts are substantial (>=200 words, neither announcement
nor oneshot), unless the prefix already matches a page/label entry; its
first chapter post is its URL.

A static page is a novel page only when its feed content links dated
chapter posts on this host. That evidence drops the image-only, forum-game,
supplemental and hijacked pages, and the teaser page that announces a
translation whose chapters were never posted. The umbrella page that
collects standalone oneshot stories is excluded by its slug: oneshots are
single-post stories, not chapterised novels, and are not read. Chapters
are the union, per novel, of the posts the page links, the posts under its
label, and the posts whose titles start with the novel's title; posts
carrying an announcement/rant label are dropped (news posts sit under the
novel's label too). Page-linked order wins (the page is the table of
contents); later posts follow in publication order.

There is no usable site search; search/browse run over the union catalog
(pages feed + label list, the union cached here in ``_CATALOG_CACHE``; the
template's label list itself is uncached). Synopsis, author,
editor, genres and cover come from the novel page when there is one; the
site states no status. Chapter bodies are full text on the post page; a
trailing "Previous | Next" nav line is removed.

"""

from __future__ import annotations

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
#: a title that states a chapter (used to keep short real chapters)
_CHAPTER_MARKER_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?|prologue|epilogue|part|book)\b|\b\d+\s*$",
    re.IGNORECASE,
)
#: a numbered chapter title (evidence that a page-less label is a novel)
_NUMBERED_TITLE_RE = re.compile(
    r"\b(?:chapter|chap\.?|ch\.?|part|volume|book)\s*\d+|\b\d+\s*$", re.IGNORECASE
)
#: novel-title prefix before a numbered marker ("AGO Chapter 1" -> "AGO")
_NUMBERED_PREFIX_RE = re.compile(
    r"^(?P<prefix>.+?)\s*(?:[-–—:]\s*)?"
    r"(?:\b(?:chapter|chap\.?|ch\.?|part|volume|book)\s*\d+(?:\.\d+)?"
    r"|\b\d+(?:\.\d+)?)"
    r"\s*(?:(?:[-–—:]|part\s+\d+).*)?$",
    re.IGNORECASE,
)
#: a nav line made only of chapter-navigation link texts
_NAV_RE = re.compile(
    r"(?:(?:previous|next)(?:\s+chapter)?|main page|table of contents?|toc)"
    r"(?:\s*\|\s*(?:(?:previous|next)(?:\s+chapter)?|main page"
    r"|table of contents?|toc))*\s*\|?\s*",
    re.IGNORECASE,
)
#: Word-paste artifact line at the head of a pasted chapter body
_WORD_JUNK_RE = re.compile(r"^Normal\s+0\s+false\s+false\s+\S+\s+\S+\s+\S+\s*$")
#: post categories that mark a post as site news, never a chapter
_ANNOUNCEMENT_LABELS = {
    "announcement",
    "announcements",
    "news",
    "notice",
    "rant",
    "rants",
    "update",
    "updates",
}
#: post categories that mark a standalone story, never a chapterised novel
_ONESHOT_LABELS = {"oneshot", "oneshots", "one-shot", "one-shots"}
_META_RE = re.compile(
    r"^(Author|Editor|Genre|Illustrator|Original Japanese|Translator)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_NOTE_RE = re.compile(r"^.+?'s\s+Note\b|^Author's\s+Note\b", re.IGNORECASE)
_STOP_RE = re.compile(r"^(?:Contents|Table of Contents?)\b", re.IGNORECASE)
_TOC_RE = re.compile(
    r"^(?:Chapter|Ch\.?|Prologue|Epilogue|Part|Book)\b\s*[:\-]?\s*(?:\d|$)",
    re.IGNORECASE,
)

_PAGES_CACHE: dict[str, tuple[float, dict[str, str], dict[str, str]]] = {}
_POSTS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", folded)


def _has_phrase(words: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(words[i : i + n] == phrase for i in range(len(words) - n + 1))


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


def _first_number(title: str) -> float:
    m = re.search(r"\d+(?:\.\d+)?", title or "")
    return float(m.group()) if m else 0.0


class HuggingloveCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://hugginglove.blogspot.com/"]
    language = "en"

    excluded_labels = BloggerLabelTemplate.excluded_labels | _ANNOUNCEMENT_LABELS
    #: genre/umbrella labels, never novels (whole-label match)
    excluded_label_re = re.compile(
        r"^(?:original|fantasy|gender bender|light novel|web novel|novels?"
        r"|reincarnation|magic|yuri|yaoi|sci-fi|science fiction|games?|oneshots?"
        r"|one-shots?|transmigration|becoming a god|space|virtual reality"
        r"|visual novel|choose your own adventure|drawing|event|japanese"
        r"|translated|translation|comedy|romance|action|adventure|drama|horror"
        r"|mystery|historical|mature|adult|ecchi|harem|school|slice of life"
        r"|supernatural|detective|sports|music|mecha|military|political"
        r"|psychological|seinen|shounen|shojo|isekai)$",
        re.IGNORECASE,
    )
    #: static pages that are never novel pages (slug without ".html", .search);
    #: the oneshot umbrella page is not a chapterised novel
    excluded_page_re = re.compile(
        r"^(?:home|index|about|contact|privacy|disclaimer|terms|faq|donat|support"
        r"|ko-?fi|patreon|raw-provider|raws?|glossary|novel-list|novels|projects"
        r"|series|toc|table-of-contents|oneshots?|original-oneshots?)(?:-|$)",
        re.IGNORECASE,
    )
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents|rants?)\b",
        re.IGNORECASE,
    )

    # -- feeds --------------------------------------------------------- #

    def _canonical_post_url(self, url: str) -> str | None:
        """This host's canonical URL for a dated post link, else None
        (the blog also answers on its .my alias; paths are identical)."""
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if not host.endswith("blogspot.com") and not host.endswith("blogspot.my"):
            return None
        if not _POST_PATH_RE.match(parsed.path):
            return None
        return f"{self.home_url.rstrip('/')}{parsed.path}"

    def pages(self) -> dict[str, str]:
        """Static-pages feed (slug -> title), walked by start-index like
        skythewood: one large response can truncate before all pages are
        listed. Feed contents are cached alongside for the catalog."""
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

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, normalized (title, canonical URL, published,
        categories, word count), walked by start-index and cached."""
        cached = _POSTS_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        start = 1
        for _ in range(_MAX_FEED_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default?alt=json&max-results=150&start-index={start}"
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
                content = e.get("content", {}).get("$t", "") or ""
                words = len(self.raw_make_soup(content).get_text(" ").split())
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
                        "words": words,
                    }
                )
            start += len(batch)
            if not batch or new == 0 or (total and len(seen) >= total):
                break
        else:
            logger.warning(
                "Stopped after %d post-feed pages of %s: later posts not read",
                _MAX_FEED_PAGES,
                self.home_url,
            )
        if posts:
            _POSTS_CACHE[self.home_url] = (time.time(), posts)
        return posts

    # -- catalog ------------------------------------------------------- #

    def _label_is_novel(self, label: str) -> bool:
        """Evidence for a page-less label: a numbered chapter title among
        its newest posts, or the label's words in a post title."""
        entries = self.label_posts(label)
        if not entries:
            return False
        want = _words(label)
        for e in entries:
            title = e.get("title", {}).get("$t", "") or ""
            if _NUMBERED_TITLE_RE.search(title) or _has_phrase(_words(title), want):
                return True
        return False

    def _catalog(self) -> list[dict[str, Any]]:
        """Union catalog: novel pages with dated chapter links, plus
        page-less labels with chapter evidence, plus numbered-title
        prefix clusters with neither. A label matching a novel page's
        title becomes that page's label instead of a second entry."""
        cached = _CATALOG_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        pages = self.pages()
        contents = _PAGES_CACHE.get(self.home_url, (0.0, pages, {}))[2]
        entries: list[dict[str, Any]] = []
        for slug, title in pages.items():
            if self.excluded_page_re.search(slug.removesuffix(".html")):
                continue
            links = self._dated_links(contents.get(slug, ""))
            if not links:
                continue  # teaser/image/supplemental page: no chapters here
            entries.append(
                {
                    "title": self._clean_page_title(title),
                    "url": f"{self.home_url}p/{slug}",
                    "slug": slug,
                    "label": None,
                    "links": links,
                }
            )
        labels = super().list_labels()
        for label in labels:
            want = _words(label)
            best: dict[str, Any] | None = None
            best_key: tuple[int, int] | None = None
            for entry in entries:
                entry_words = _words(entry["title"])
                it = iter(entry_words)
                if want and all(any(w == x for x in it) for w in want):
                    key = (len(entry_words), 0 if entry_words == want else 1)
                    if best_key is None or key < best_key:
                        best, best_key = entry, key
            if best is not None:
                if not best["label"] or _words(str(best["label"])) != _words(str(best["title"])):
                    best["label"] = label
                continue
            if not self._label_is_novel(label):
                continue
            entries.append(
                {
                    "title": label,
                    "url": self.label_url(label),
                    "slug": None,
                    "label": label,
                    "links": [],
                }
            )
        # Works with neither a page nor a usable label: numbered post
        # titles sharing a prefix (their posts carry only genre labels).
        posts = self._all_posts()
        clusters: dict[tuple[str, ...], dict[str, Any]] = {}
        for post in posts:
            if int(post["words"]) < 200:
                continue
            if post["categories_lower"] & (_ANNOUNCEMENT_LABELS | _ONESHOT_LABELS):
                continue
            m = _NUMBERED_PREFIX_RE.match(str(post["title"]))
            if not m:
                continue
            prefix = " ".join(m.group("prefix").split()).strip(" -–—:")
            cluster_key = tuple(_words(prefix))
            if not cluster_key:
                continue
            cluster = clusters.setdefault(cluster_key, {"prefix": prefix, "posts": []})
            cluster["posts"].append(post)
        ranked: list[tuple[str, tuple[str, ...], str, list[dict[str, Any]]]] = []
        for cluster_key, cluster in clusters.items():
            cluster_posts = sorted(
                cluster["posts"],
                key=lambda p: (str(p["published"]), _first_number(str(p["title"]))),
            )
            if len(cluster_posts) >= 2:
                ranked.append(
                    (
                        str(cluster_posts[0]["published"]),
                        cluster_key,
                        str(cluster["prefix"]),
                        cluster_posts,
                    )
                )
        for _published, prefix_key, prefix, cluster_posts in sorted(
            ranked, key=lambda item: (item[0], item[1])
        ):
            prefix_words = list(prefix_key)
            known = False
            for entry in entries:
                seqs = [_words(str(entry["title"]))]
                if entry["label"]:
                    seqs.append(_words(str(entry["label"])))
                if any(_one_is_word_prefix(prefix_words, seq) for seq in seqs):
                    known = True
                    break
            if known:
                continue
            entries.append(
                {
                    "title": prefix,
                    "url": str(cluster_posts[0]["url"]),
                    "slug": None,
                    "label": None,
                    "links": [],
                }
            )
        if entries and pages and labels and posts:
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
            # A prefix-cluster entry is addressed by its first chapter.
            for entry in entries:
                if urlparse(str(entry["url"])).path.rstrip("/") == path.rstrip("/"):
                    return entry
        raise LNException(f"Novel not in catalog: {self.novel_url}")

    def search(self, query: str) -> list[SearchResult]:
        """No site search for the catalog: match the union catalog on the
        query (titles and their labels)."""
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

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        entry = self._catalog_entry()
        title = str(entry["title"])
        label = entry["label"]
        novel.title = title
        logger.info("Novel title: %s", title)
        novel.status = NovelStatus.unknown.value  # the site states no status

        page_links: list[str] = list(entry["links"])
        page_index = {url: i for i, url in enumerate(page_links)}
        title_words = _words(title)
        label_lower = str(label).lower() if label else ""

        linked: list[dict[str, Any]] = []
        rest: list[dict[str, Any]] = []
        seen: set[str] = set()
        for post in self._all_posts():
            url = str(post["url"])
            post_title = str(post["title"])
            on_page = url in page_index
            if url in seen:
                continue
            if (
                not on_page
                and label_lower not in post["categories_lower"]
                and _words(post_title)[: len(title_words)] != title_words
            ):
                continue
            seen.add(url)
            if post["categories_lower"] & _ANNOUNCEMENT_LABELS:
                continue
            if self.skip_title_re.search(post_title):
                continue
            # A short post with no chapter marker is a pointer/news stub,
            # unless the novel page itself links it as a chapter.
            if (
                not on_page
                and int(post["words"]) < 200
                and not _CHAPTER_MARKER_RE.search(post_title)
            ):
                continue
            (linked if on_page else rest).append(post)

        linked.sort(key=lambda p: page_index[str(p["url"])])
        rest.sort(key=lambda p: (str(p["published"]), _first_number(str(p["title"]))))
        for post in linked + rest:
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=str(post["title"]),
                    url=str(post["url"]),
                    volume=1,
                )
            )
        if not novel.chapters:
            raise LNException(f"No chapter posts for {self.novel_url}")
        novel.volumes = [Volume(id=1)]
        logger.info("Found %d chapters", len(novel.chapters))

        if entry["slug"]:
            self._parse_page_extras(novel, str(entry["slug"]), title)

    def _parse_page_extras(self, novel: Novel, slug: str, title: str) -> None:
        """Cover, synopsis, author, editor, genres and the original title
        from the novel page body. The synopsis is the prose before the
        meta lines (Author:/Genre:/...), the author's note, or the
        chapter list; wrapped lines are rejoined into paragraphs."""
        try:
            soup = self.raw_soup(f"{self.home_url}p/{slug}")
        except Exception as e:  # noqa: BLE001 -- novel page is optional metadata: chapters stand without it
            logger.warning("Novel page unavailable for %s: %s", slug, e)
            return
        body = soup.select_one(self.body_selector)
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
        title_words = _words(title)
        synopsis: list[str] = []
        current = ""
        started = False

        def flush() -> None:
            nonlocal current
            if current:
                synopsis.append(current)
                current = ""

        for line in lines:
            if not started and _words(line) == title_words:
                continue  # the page's own title heading
            if not started:
                letters = [c for c in line if c.isalpha()]
                non_ascii = sum(1 for c in letters if ord(c) > 127)
                if letters and non_ascii / len(letters) > 0.5:
                    # a leading original-language title line
                    novel.alternative_titles.append(line)
                    continue
            if not started and line.lower() == "synopsis":
                continue
            meta = _META_RE.match(line)
            if meta:
                flush()
                started = True
                key = meta.group(1).lower()
                value = meta.group(2).strip()
                if key == "author" and value:
                    novel.author = value
                elif key == "editor" and value:
                    novel.editors = [value]
                elif key == "genre" and value:
                    novel.genres = [g.strip() for g in value.split(",") if g.strip()]
                continue
            if _NOTE_RE.match(line) or _STOP_RE.match(line) or _TOC_RE.match(line):
                break
            if started and _words(line) == title_words:
                break  # the chapter list repeats the title
            started = True
            if current and current[-1] in '.!?…"”':
                flush()
            current = f"{current} {line}".strip() if current else line
        flush()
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
        blocks = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "div", "span", "li"]
        for el in list(body.find_all(blocks)):
            if el.find(blocks) is not None:
                continue  # wrapper: its leaf children are handled instead
            text = el.get_text(" ", strip=True)
            if not text:
                continue
            if _WORD_JUNK_RE.match(text) or len(text) <= 80 and _NAV_RE.fullmatch(text):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
