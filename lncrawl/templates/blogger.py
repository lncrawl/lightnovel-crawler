from collections import Counter
import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple, cast
from urllib.parse import quote, unquote, unquote_plus

from slugify import slugify

from ..core import Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume
from ..exceptions import LNException

logger = logging.getLogger(__name__)

LABEL_PATH = re.compile(r"/search/label/([^/?#&]+)")
CHAPTER_SPLIT = re.compile(r"\s+[-–—]\s+")
CHAPTER_LEAD = re.compile(r"^\s*(?:chapter|ch\.?|episode|ep\.?|part|vol)\b", re.I)

_MAX_PAGES = 40
_PAGE_LINK = re.compile(r"/p/([^\"'#?<>\s/]+\.html)")
_CHAPTER_PAGE_RE = re.compile(r"\b(?:chapter|ch\.?)\s*\d", re.IGNORECASE)
_DEFAULT_SKIP_TITLE_RE = re.compile(
    r"^\s*(announcement|notice|index|table of contents)\b", re.IGNORECASE
)
_DEFAULT_LOCKED_RE = re.compile(
    r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE
)
_EXCLUDED_LABELS = {
    "announcement",
    "announcements",
    "news",
    "update",
    "updates",
    "latest chapters",
    "chapter",
    "chapters",
    "novel",
    "novels",
    "web novel",
    "light novel",
    "uncategorized",
    "ongoing",
    "completed",
}
_EXCLUDED_PAGE_RE = re.compile(
    r"^(?:home|index|about|contact|privacy|disclaimer|terms|faq|donat|support|ko-?fi"
    r"|patreon|raw-provider|raws?|glossary|novel-list|novels|projects|series|toc"
    r"|table-of-contents)(?:-|$)",
    re.IGNORECASE,
)
_CODE_LABEL_RE = re.compile(r"^(?:(?i:label)\s+\S.*|[A-Z0-9\[\]()&._-]{2,12})$")
_PAGE_TITLE_CUT_RE = re.compile(
    r"\s*[-–—|:~]+\s*(?:table of contents|toc|index|chapter list|chapters)\s*$|\s+~\s+.*$",
    re.IGNORECASE,
)
_POST_TITLE_CHAPTER_RE = re.compile(
    r"\s*(?:[-–—:|~]\s*)?\b(?:chapter|chap\.?|ch\.?|episode|ep\.?|part|prologue"
    r"|epilogue|extra|side story|bonus|book|bab|vol(?:ume)?\.?)\b.*$",
    re.IGNORECASE,
)


def _clean_title(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip(" -–—:|~")
    return re.sub(r"^[^\w\"'“‘「『(\[]+", "", text).strip()


def _publish_order(entry: Dict[str, Any]) -> Tuple[Any, float]:
    title = str((entry.get("title") or {}).get("$t") or "")
    m = re.search(r"\d+(?:\.\d+)?", title)
    published = str((entry.get("published") or {}).get("$t") or "")
    return published, float(m.group()) if m else 0.0


def _alt_link(entry: Dict[str, Any]) -> Optional[str]:
    for link in entry.get("link") or []:
        if link.get("rel") == "alternate" and link.get("href"):
            return str(link["href"])
    return None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _words(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _has_phrase(words: List[str], phrase: List[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(words[i : i + n] == phrase for i in range(len(words) - n + 1))


class BloggerLabelTemplate(SoupTemplate):
    """Blogger-hosted translation sites where a novel is a label and a chapter is a post.

    Blogger renders a handful of posts per page behind an "older posts" link, so scraping
    the archive means walking it blind. The JSON feed avoids that: it reports
    ``openSearch$totalResults`` up front, so the walk has a known length instead of ending
    when a page happens to look empty.

    Posts come back newest first, which is the reverse of reading order, and a blog serves
    fewer entries than asked for whenever its own cap is lower — so the walk advances by
    what actually arrived rather than by the page size it requested. Both are handled here,
    leaving a subclass only the base url.
    """

    is_template = True

    # Blogger answers the first feed call of a burst and challenges the ones behind it, with
    # a Google challenge no Cloudflare-shaped solver can clear. One request a second keeps
    # it answering; the feed is cheap enough that this costs a novel two calls.
    request_rate_limit = 1

    # The summary feed carries everything the list needs. Asking for `default` pulls the
    # full body of every post as well, which is a much larger response for no gain.
    feed_path = "feeds/posts/summary"
    full_feed_path = "feeds/posts/default"
    page_size = 500
    full_page_size = 50

    # A blog usually carries a few housekeeping labels beside its novels ("Chapter",
    # "Project", "Announcement"), which are not novels and should not be offered as such.
    # These are worth naming in the blog's own language: the Turkish blogs put nearly every
    # post under "Bölüm", so leaving it in offers a twelve-thousand-chapter phantom novel
    # ahead of the real ones.
    non_novel_labels: Iterable[str] = (
        "chapter",
        "chapters",
        "bölüm",
        "bolum",
        "project",
        "projects",
        "announcement",
        "announcements",
        "news",
        "update",
        "updates",
        "release",
        "releases",
    )
    excluded_labels = set(_EXCLUDED_LABELS)
    excluded_label_re: Optional[re.Pattern] = None
    require_novel_page = False
    excluded_page_re: re.Pattern[str] = _EXCLUDED_PAGE_RE
    code_label_re: Optional[re.Pattern] = _CODE_LABEL_RE
    skip_title_re: re.Pattern[str] = _DEFAULT_SKIP_TITLE_RE
    page_title_cut_re: re.Pattern[str] = _PAGE_TITLE_CUT_RE
    post_title_chapter_re: re.Pattern[str] = _POST_TITLE_CHAPTER_RE
    locked_re: re.Pattern[str] = _DEFAULT_LOCKED_RE
    skip_locked_in_feed = False
    menu_page_re: Optional[re.Pattern] = None
    chapter_page_re: Optional[re.Pattern] = None
    max_feed_pages = _MAX_PAGES
    auto_novel_extras = True
    sort_by_publish = True

    # Opt in (`extended_features = True`) to the richer label/title, filtering, ordering and
    # locked-post behaviour; the existing upstream subclasses leave it off and keep old behaviour.
    extended_features = False

    chapter_body_selector = ".post-body"
    # Sources that need a wider body selector set this instead of chapter_body_selector.
    body_selector = ""

    _label: str = ""
    _novel_title: str = ""

    def _feed(self, path: str, **params: Any) -> Dict[str, Any]:
        query = "&".join(f"{k}={v}" for k, v in params.items())
        data = self.scraper.get_json(f"{self.scraper.origin}{path}?alt=json&{query}")
        return data.get("feed") or {}

    def novel_label(self, url: str = "") -> str:
        if not url:
            if self.extended_features:
                return self._label
            return unquote_plus(self._label)
        found = LABEL_PATH.search(url)
        if not found:
            raise ValueError(f"Not a novel url: {url}")
        label = found.group(1)
        return unquote_plus(label) if self.extended_features else label

    @property
    def home_url(self) -> str:
        origin = self.scraper.origin
        return origin if origin.endswith("/") else origin + "/"

    def is_novel_label(self, label: str) -> bool:
        return label.strip().lower() not in set(self.non_novel_labels)

    def search(self, query: str) -> Iterable[SearchResult]:
        if self.extended_features:
            words = query.lower().split()
            results = []
            for label in self.list_labels():
                title = self.label_title(label)
                text = f"{label} {title}".lower()
                if all(w in text for w in words):
                    results.append(SearchResult(title=title, url=self.label_url(label)))
            for result in results[:50]:
                yield result
            return

        feed = self._feed(self.feed_path, **{"max-results": 0})
        needle = query.strip().lower()
        for row in feed.get("category") or []:
            label = str(row.get("term") or "")
            if not label or not self.is_novel_label(label) or needle not in label.lower():
                continue
            yield SearchResult(
                title=label,
                url=f"{self.scraper.origin}search/label/{quote(label)}",
            )

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        self._label = self.novel_label(self.absolute_url(novel.url))
        soup = self.scraper.get_soup(novel.url)
        if self.extended_features:
            return cast(PageSoup, self._raw(soup))
        return soup

    def _raw(self, soup: PageSoup) -> Any:
        if soup.tag is None:
            raise LNException("Failed to parse HTML")
        return soup.tag

    def raw_soup(self, url: str, **kwargs: Any) -> Any:
        return self._raw(self.scraper.get_soup(url, **kwargs))

    def raw_make_soup(self, data: Any, encoding: Optional[str] = None) -> Any:
        return self._raw(self.scraper.make_soup(data, encoding))

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        if self.extended_features:
            novel.title = self.label_title(self._label)
        else:
            novel.title = self.label_name()

    def label_name(self) -> str:
        if self.extended_features:
            return self._label.strip()
        return unquote(self._label).replace("+", " ").strip()

    # -- OURS-compatible extended helpers ---------------------------------- #

    def _cache(self) -> Dict[str, Any]:
        cache = getattr(self, "_blogger_cache", None)
        if cache is None:
            cache = {
                "pages": None,
                "slugs": {},
                "titles": {},
                "posts": {},
                "ts": time.time(),
            }
            self._blogger_cache = cache
        return cache

    def list_labels(self) -> List[str]:
        data = self.scraper.get_json(f"{self.home_url}feeds/posts/summary?alt=json&max-results=0")
        terms = [c.get("term", "") for c in data.get("feed", {}).get("category", [])]
        excluded = {x.lower() for x in self.excluded_labels}
        excluded.update(x.lower() for x in self.non_novel_labels)
        labels = [
            t
            for t in terms
            if t
            and t.lower() not in excluded
            and not (self.excluded_label_re and self.excluded_label_re.search(t))
        ]
        if self.require_novel_page:
            labels = [t for t in labels if self.novel_page_slug(t)]
        return labels

    def pages(self) -> Dict[str, str]:
        cache = self._cache()
        if cache["pages"] is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
            )
            pages: Dict[str, str] = {}
            for e in data.get("feed", {}).get("entry") or []:
                link = _alt_link(e) or ""
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    pages[slug] = str((e.get("title") or {}).get("$t") or "").strip()
            if self.chapter_page_re:
                pages = {s: t for s, t in pages.items() if not self.chapter_page_re.search(t or "")}
            cache["pages"] = pages
        return cache["pages"]

    def label_posts(self, label: str) -> List[Dict[str, Any]]:
        posts = self._cache()["posts"]
        if label not in posts:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                "?alt=json&max-results=5"
            )
            posts[label] = (data.get("feed", {}) or {}).get("entry") or []
        return posts[label]

    def novel_page_slug(
        self, label: str, entries: Optional[List[Dict[str, Any]]] = None
    ) -> Optional[str]:
        slugs = self._cache()["slugs"]
        if label in slugs:
            return slugs[label]
        if entries is None:
            entries = self.label_posts(label)
        pages = self.pages()
        counts: Counter = Counter()
        for e in entries:
            counts.update(_PAGE_LINK.findall(str((e.get("content") or {}).get("$t") or "")))
        candidates = [
            (n, s)
            for s, n in counts.items()
            if s in pages and not (self.excluded_page_re and self.excluded_page_re.search(s[:-5]))
        ]
        slugs[label] = max(candidates)[1] if candidates else None
        return slugs[label]

    def menu_pages(self) -> List[Tuple[str, str]]:
        if self.menu_page_re is None:
            return []
        cached = getattr(self, "_menu_pages_cache", None)
        if cached is not None:
            return cached
        soup = self.scraper.get_soup(self.home_url)
        out: List[Tuple[str, str]] = []
        seen = set()
        for a in soup.select("a[href]"):
            m = self.menu_page_re.match(str(a.get("href") or ""))
            text = _clean(a.get_text(separator=" ", strip=True))
            if m and text and m.group(1) not in seen:
                seen.add(m.group(1))
                out.append((m.group(1), text))
        self._menu_pages_cache = out
        return out

    def label_page_slug(self, label: str) -> Optional[str]:
        want = _words(label)
        best = None
        for slug, title in self.pages().items():
            words = _words(title)
            it = iter(words)
            if (
                want
                and all(any(w == x for x in it) for w in want)
                and (best is None or len(words) < best[0])
            ):
                best = (len(words), slug)
        if best is not None:
            return best[1]
        menu = self.menu_pages()
        for slug, text in menu:
            if _words(text) == want:
                return slug
        titles = [
            _words(str((e.get("title") or {}).get("$t") or "")) for e in self.label_posts(label)
        ]
        for slug, text in menu:
            if any(_has_phrase(t, _words(text)) for t in titles):
                return slug
        return self.novel_page_slug(label)

    def _clean_page_title(self, title: Optional[str]) -> str:
        text = title or ""
        if self.page_title_cut_re:
            text = self.page_title_cut_re.sub("", text)
        return _clean_title(text)

    def label_title(self, label: str) -> str:
        titles = self._cache()["titles"]
        if label in titles:
            return titles[label]
        title = ""
        pages = self.pages()
        want = slugify(label)
        if want:
            by_key = {(s[:-5] if s.endswith(".html") else s): s for s in pages}
            for key in (
                want,
                want + "-table-of-contents",
                want + "-toc",
                want + "-index",
            ):
                if key in by_key:
                    title = self._clean_page_title(pages[by_key[key]])
                    break
            if not title:
                for key in sorted(by_key, key=len, reverse=True):
                    if len(key) >= 8 and want.startswith(key + "-"):
                        title = self._clean_page_title(pages[by_key[key]])
                        break
        if not title:
            slug = self.novel_page_slug(label)
            if slug:
                title = self._clean_page_title(pages.get(slug))
        if not title:
            prefixes: Counter = Counter()
            for e in self.label_posts(label):
                raw = str((e.get("title") or {}).get("$t") or "")
                cut = raw
                if self.post_title_chapter_re:
                    cut = self.post_title_chapter_re.sub("", raw)
                prefix = _clean_title(cut)
                if sum(ch.isalnum() for ch in prefix) >= 2 and prefix.lower() != label.lower():
                    prefixes[prefix] += 1
            if prefixes:
                prefix, count = prefixes.most_common(1)[0]
                if count >= 2 or (self.code_label_re and self.code_label_re.match(label.strip())):
                    title = prefix
        if not title:
            if self.code_label_re and self.code_label_re.match(label.strip()):
                logger.warning("No title found for label code %s; using the code", label)
            title = label
        titles[label] = title
        return title

    def label_url(self, label: str) -> str:
        return f"{self.home_url}search/label/{quote(label, safe='')}"

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Hook: fill cover / synopsis / author from a novel index page."""

    def image_url(self, tag: Any, page_url: Optional[str] = None) -> str:
        """Absolute URL of an <img>, lazy-load attributes first."""
        if not tag:
            return ""
        for attr in ("data-lazy-src", "data-src", "data-original", "_src", "src"):
            value = str(tag.get(attr) or "").strip()
            if value and not value.startswith("data:"):
                return self.absolute_url(value, page_url=page_url)
        return ""

    # -- novel reading -------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        if not self.extended_features:
            return super().read_novel(novel)

        soup = self.get_novel_soup(novel)
        if not novel.language:
            novel.language = self.language
        try:
            self.parse_title(soup, novel)
        except Exception as e:
            raise LNException("Failed to parse novel title") from e
        try:
            novel.volumes = []
            novel.chapters = []
            self.parse_toc(soup, novel)
        except Exception as e:
            raise LNException("Failed to parse chapter list") from e
        if self.auto_novel_extras:
            try:
                self.parse_novel_extras(novel, self._label)
            except Exception:
                logger.warning("Failed to parse novel extras", exc_info=True)
        self._novel_title = novel.title

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        wrapped = soup if isinstance(soup, PageSoup) else PageSoup(soup)
        super().parse_toc(wrapped, novel)
        if not self.extended_features:
            return
        if not novel.chapters:
            raise LNException(f"No posts under label {self._label}")
        if not novel.volumes:
            novel.volumes.append(Volume(id=1))
            for chapter in novel.chapters:
                chapter.volume = 1

    # -- chapter list --------------------------------------------------- #

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        entries = self.fetch_label_entries(self._label)
        if self.extended_features:
            if self.sort_by_publish:
                entries = sorted(entries, key=_publish_order)
        else:
            entries = list(reversed(entries))

        skip_re = self.skip_title_re if self.extended_features else None

        anchors = []
        seen = set()
        locked_count = 0
        for entry in entries:
            link = self.entry_link(entry)
            title = str((entry.get("title") or {}).get("$t") or "").strip()
            if not link or not self.is_chapter_entry(entry, title):
                continue
            if skip_re is not None and skip_re.search(title):
                continue
            if self.extended_features:
                if link in seen:
                    continue
                seen.add(link)
                if self.is_locked_entry(entry):
                    locked_count += 1
                    continue
            anchor_title = title if self.extended_features else self.chapter_title(title)
            anchors.append(tag.new_tag("a", attrs={"href": link}, string=anchor_title))
        if locked_count:
            logger.info("Skipped %d locked chapter(s) of %s", locked_count, self._label)
        return anchors

    def fetch_label_entries(self, label: str) -> List[Dict[str, Any]]:
        if self.extended_features and self.skip_locked_in_feed:
            return self._fetch_full_entries(label)
        encoded = quote(label, safe="") if self.extended_features else label
        path = f"{self.feed_path}/-/{encoded}"
        entries: List[Dict[str, Any]] = []
        start = 1
        pages = 0
        while True:
            feed = self._feed(path, **{"max-results": self.page_size, "start-index": start})
            batch = feed.get("entry") or []
            entries.extend(batch)
            total = int((feed.get("openSearch$totalResults") or {}).get("$t") or 0)
            start += len(batch)
            if not batch or (total and len(entries) >= total):
                break
            if not total and not self.extended_features:
                break
            if self.extended_features:
                pages += 1
                if self.max_feed_pages and pages >= self.max_feed_pages:
                    logger.warning(
                        "Stopped after %d pages of label %s: later posts not read",
                        self.max_feed_pages,
                        label,
                    )
                    break
        return entries

    def _fetch_full_entries(
        self, label: str, page_size: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        encoded = quote(label, safe="")
        path = f"{self.full_feed_path}/-/{encoded}"
        size = page_size or self.full_page_size
        entries: List[Dict[str, Any]] = []
        seen = set()
        total: Optional[int] = None
        start = 1
        for _ in range(self.max_feed_pages):
            feed = self._feed(path, **{"max-results": size, "start-index": start})
            if total is None:
                total = int((feed.get("openSearch$totalResults") or {}).get("$t") or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(e)
                    new += 1
            if not batch or new == 0 or (total and len(seen) >= total):
                break
            start += len(batch)
        return entries

    def is_locked_entry(self, entry: Dict[str, Any]) -> bool:
        if not (self.skip_locked_in_feed and self.locked_re):
            return False
        content = str((entry.get("content") or {}).get("$t") or "")
        if not content:
            return False
        soup = self.scraper.make_soup(content)
        return bool(self.locked_re.search(soup.get_text(separator=" ", strip=True)))

    def entry_link(self, entry: Dict[str, Any]) -> str:
        link = _alt_link(entry)
        return link or ""

    def is_chapter_entry(self, entry: Dict[str, Any], title: str) -> bool:
        """Decide whether a post under the label is a chapter. Override to exclude more.

        A post titled exactly the novel's name is the label's info page, and on at least one
        of these themes it renders no body at all — so it would sit at the top of the list
        as a chapter that can never download. The match is deliberately exact: a prefix test
        would also swallow real chapters, which is how a similar filter once cost seventeen
        of them elsewhere.
        """
        return title.strip().casefold() != self.label_name().casefold()

    def chapter_title(self, title: str) -> str:
        """Drop the novel name these blogs prefix onto every post title.

        Matching it against the label is not enough — the same blog writes "I Became a
        Rich..." in the label and "I Became the Rich..." in half the titles. What is stable
        is the separator, so the tail is taken whenever it announces itself as a chapter.
        """
        parts = CHAPTER_SPLIT.split(title, maxsplit=1)
        if len(parts) == 2 and CHAPTER_LEAD.match(parts[1]):
            return parts[1].strip()
        return title

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        # A label archive has no genres of its own. What the inherited default finds is the
        # blog's `keywords` meta, which describes the blog — one of these sites answers with
        # its translation groups and another with "Manga, Manhwa" on every novel it hosts.
        # Blank is the honest answer; a subclass with real genres can override.
        novel.tags = []

    def effective_body_selector(self) -> str:
        if self.body_selector:
            return self.body_selector
        if self.extended_features:
            return "div.post-body.entry-content, div.post-body, .entry-content, .prose"
        return self.chapter_body_selector

    def download_chapter(self, chapter) -> None:
        if not self.extended_features:
            return super().download_chapter(chapter)
        url = self.build_chapter_url(chapter)
        soup = self.scraper.get_soup(url)
        body = soup.select_one(self.effective_body_selector())
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(separator=" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        self.parse_chapter_body(body, chapter)


def _locked_promo(root: PageSoup) -> bool:
    """True if a ``.chapter__promo`` sits outside the translator's footnotes aside."""
    for promo in root.select(".chapter__promo"):
        if not any(promo.parents("aside.chapter__footnotes")):
            return True
    return False


_KOFI_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "complete": NovelStatus.completed.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class BloggerKofiTemplate(BloggerLabelTemplate):
    """Blogger blog with one novel per label, a ``/p/<slug>`` novel page and
    Ko-fi early access.
    """

    is_template = True
    extended_features = True

    body_selector = "div.chapter__body"
    feed_page_size = 50

    def _label_entries(self, label: str) -> List[Dict[str, Any]]:
        cache = getattr(self, "_kofi_label_entries", None)
        if cache is None:
            cache = self._kofi_label_entries = {}
        if label not in cache:
            cache[label] = self._fetch_full_entries(label, self.feed_page_size)
        return cache[label]

    def _scan_entry(self, content: str) -> Tuple[bool, Optional[str]]:
        soup = self.scraper.make_soup(content)
        locked = _locked_promo(soup)
        if not locked and self.locked_re:
            locked = bool(self.locked_re.search(soup.get_text(separator=" ", strip=True)))
        heading = soup.select_one("h2.chapter__title")
        heading_text = (heading.get_text(separator=" ", strip=True) if heading else "") or None
        return locked, heading_text

    def _kofi_page_title(self, label: str, entries: List[Dict[str, Any]]) -> Optional[str]:
        slug = self.novel_page_slug(label, entries)
        if not slug:
            return None
        return self.pages().get(slug)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        entries = self._label_entries(self._label)
        page_title = self._kofi_page_title(self._label, entries)
        novel.title = page_title or self.label_title(self._label)

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        label = self._label
        entries = self._label_entries(label)
        page_title = self._kofi_page_title(label, entries)
        entries = sorted(entries, key=_publish_order)
        prefix = re.compile(
            rf"^\s*(?:{re.escape(label)}|{re.escape(page_title or label)})\s*[-–:]\s*",
            re.IGNORECASE,
        )
        skip_re = self.skip_title_re
        seen = set()
        locked_count = 0
        anchors = []
        for entry in entries:
            title = str((entry.get("title") or {}).get("$t") or "").strip()
            link = self.entry_link(entry)
            if not link or link in seen or skip_re.search(title):
                continue
            seen.add(link)
            content = str((entry.get("content") or {}).get("$t") or "")
            is_locked, heading = self._scan_entry(content)
            if is_locked:
                locked_count += 1
                continue
            title = heading or re.sub(r"\s+", " ", prefix.sub("", title)).strip()
            anchors.append(tag.new_tag("a", attrs={"href": link}, string=title))
        if locked_count:
            logger.info("Skipped %d locked chapter(s) of %s", locked_count, label)
        if not anchors:
            raise LNException(f"No free posts under label {label}")
        return anchors

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        if novel.status is None:
            novel.status = NovelStatus.unknown.value
        slug = self.novel_page_slug(label)
        if not slug:
            logger.warning("No novel page for label %s; title and cover unavailable", label)
            return
        soup = self.scraper.get_soup(f"{self.home_url}p/{slug}")
        root = soup.select_one("#novel-landing-page")
        if not root:
            logger.warning("No novel landing block for %s", label)
            return

        h1 = root.select_one(".nlp__header h1")
        if h1:
            novel.title = h1.get_text(separator=" ", strip=True)

        status = root.select_one(".nlp__status")
        if status:
            novel.status = _KOFI_STATUS.get(
                status.get_text(separator=" ", strip=True).lower(),
                NovelStatus.unknown.value,
            )

        img = root.select_one("img.nlp__cover-img")
        if img:
            for attr in ("data-lazy-src", "data-src", "src"):
                src = img.get(attr)
                if src:
                    novel.cover_url = self.absolute_url(src)
                    break

        syn = root.select_one("section.nlp__synopsis")
        if syn:
            lines = [x.strip() for x in syn.get_text("\n", strip=True).split("\n")]
            if lines and lines[0].lower() == "synopsis":
                lines = lines[1:]
            novel.synopsis = "\n".join(x for x in lines if x)

    def download_chapter(self, chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = soup.select_one(self.body_selector or self.chapter_body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        parent = body.closest(".post-body") or body
        if _locked_promo(parent):
            raise LNException(f"Locked chapter (early access): {chapter.url}")

        for heading in body.select("h2.chapter__title"):
            heading.decompose()
        parts = [self.cleaner.extract_contents(body)]

        notes = soup.select_one("aside.chapter__footnotes")
        if notes:
            for promo in notes.select(".chapter__promo"):
                promo.decompose()
            if notes.get_text(strip=True):
                parts.append(self.cleaner.extract_contents(notes))
        chapter.body = "\n".join(parts)
