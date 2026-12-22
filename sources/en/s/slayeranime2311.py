"""slayeranime2311.blogspot.com ("Novel Nest") — English fan translations of
Japanese light/web novels on Blogger.

Route: post titles alone carry the catalog. The summary posts feed
(``/feeds/posts/summary?alt=json``) is walked once and grouped by the part
before a chapter tail ("<Title> - V3 Chapter 2", "<Title> V1 Ch 15",
"<Title> Ch - 6"); the static-pages feed
(``/feeds/pages/default?alt=json``) supplies each novel page's real title
(feed title, else its first heading), cover and chapter links, matched to a
group when the page title holds the post-title prefix words. The catalog is
built once per crawler instance and kept in memory; search reads it, and a
direct novel URL whose entry is missing resolves against a live feed walk.

Volumes: a ``V<n>``/``Volume <n>`` marker in a post title is a volume (the
novel pages group chapters under "Volume 1/2/3" headings with the same
numbering, chapter numbers restarting per volume). Chapters before the
first marker belong to Volume 1; volumes are only modelled when at least
two distinct numbers occur, and the marker is then dropped from the
chapter title. "Illustrations" posts are ``kind="illustration"`` chapters;
"Prologue"/"Epilogue" and "Afterword" posts keep their own kinds,
"Interlude" posts are side chapters. A
non-illustration chapter whose body carries no text (an image-only post)
is refused as locked instead of being saved empty.

Status comes from the parenthetical on the site's project-list pages
("(Completed)", "(Hiatus)", "(Dropped)" → cancelled); the novel pages
themselves state no author, synopsis or translator, so those stay empty.
Tags are the posts' labels minus format labels ("LN", "Web novel",
"Oneshot"); an "Adult" label also sets ``is_adult``. Chapter bodies drop
the trailing "< Previous | Index | Next >" navigation line; translator
notes (TN/TL) at the end of a chapter are content and stay. No MTL
disclosure, translator-credit or paywall signal was found in the sampled
bodies — every non-illustration post is a full free text chapter.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
import logging
import re
from typing import Any, Iterable
import unicodedata
from urllib.parse import urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_MAX_FEED_PAGES = 10
_FEED_PAGE_SIZE = 150
_CATALOG_TTL = timedelta(hours=12)
#: post labels that name the format, not a genre/tag of the work
_TYPE_LABELS = {"ln", "light novel", "web novel", "oneshot"}
_STATUS_MAP = {
    "completed": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
    # a dropped translation is a cancelled one; "Not started" projects have
    # no chapters and never reach a catalog entry
    "dropped": NovelStatus.cancelled,
}
_STATUS_TAIL_RE = re.compile(r"\((Completed|Ongoing|Hiatus|Dropped|Not started)\)", re.IGNORECASE)
#: "<Title> - V3 Chapter 2" / "<Title> V1 Ch3.5" / "<Title> Ch - 6". The
#: lookbehind keeps the "Ch" of a word like "Rich" from starting the tail.
_TAIL_RE = re.compile(
    r"^(?P<prefix>.+?)\s*(?:[-–—:]\s*)?"
    r"(?:(?:V|Vol(?:ume)?\.?)\s*(?P<vol>\d+)\s*(?:[-–—:]\s*)?)?"
    r"(?P<suffix>(?<![A-Za-z])(?:Chapter\b|Ch\.?(?=[\s\d\-–—]|$)"
    r"|Prologue\b|Epilogue\b|Afterword\b|Afterward\b|Illustrations?\b"
    r"|Interlude\b).*)$",
    re.IGNORECASE,
)
#: "Chapter Afterword" / "Chapter Epilogue" is an afterword/epilogue post
_CHAPTER_NOUN_RE = re.compile(
    r"^Chapter\s+(?=(?:Afterword|Afterward|Epilogue|Prologue)\b)", re.IGNORECASE
)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
#: paywall stub text served instead of a chapter body (story text that
#: merely contains the word "locked" must not match)
_LOCKED_RE = re.compile(
    r"this chapter is locked|login to buy access|buy access to this (?:chapter|content)"
    r"|insufficient coins?|not enough coins?|get instant access"
    r"|\bunlock\b[^.!?\n]{0,50}\b(?:early access|patreon|ko-?fi)\b",
    re.IGNORECASE,
)
#: the "< Previous | Index | Next >" navigation line closing a post
_NAV_LINE_RE = re.compile(r"^<.*\bIndex\b.*>$")


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", (text or "").lower().replace("’", "'"))
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", folded)


def _contains_words(haystack: list[str], needle: list[str]) -> bool:
    it = iter(haystack)
    return bool(needle) and all(w in it for w in needle)


def _path(url: str) -> str:
    return (urlparse(url).path or "").rstrip("/")


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _parse_title(title: str) -> tuple[str, int | None, str]:
    """(title prefix, volume marker, chapter suffix) of a post title; a
    bare title (a one-shot post) has an empty suffix."""
    m = _TAIL_RE.match((title or "").strip())
    if not m:
        return (title or "").strip(), None, ""
    suffix = _CHAPTER_NOUN_RE.sub("", m.group("suffix").strip())
    vol = int(m.group("vol")) if m.group("vol") else None
    return m.group("prefix").strip(" -–—:"), vol, suffix.strip(" -–—:")


def _kind_of(suffix: str) -> str:
    low = suffix.lower()
    if low.startswith("illustration"):
        return "illustration"
    if low.startswith("prologue"):
        return "prologue"
    if low.startswith("epilogue"):
        return "epilogue"
    if re.search(r"\binterlude\b", low):
        return "side"
    if re.search(r"\bafter(?:word|ward)\b", low):
        return "side"
    return "main"


def _rank_of(suffix: str, kind: str) -> int:
    if kind == "illustration":
        return 0
    if kind == "prologue":
        return 1
    if kind == "epilogue":
        return 3
    if kind == "side" and re.search(r"\binterlude\b", suffix.lower()):
        # an interlude is numbered after the chapter it follows, so it
        # sorts with the main chapters, not after the epilogue
        return 2
    if kind == "side":
        return 4
    return 2


def _numbers_of(suffix: str) -> tuple[float, ...]:
    """Chapter numbers in reading order; an interlude numbered by the
    chapter it follows ("Interlude 1" after "Chapter 1-5") sorts after
    that chapter's parts but before the next chapter."""
    nums = tuple(float(x) for x in _NUM_RE.findall(suffix))
    if nums and suffix.lower().startswith("interlude"):
        return (nums[0], 999.0)
    return nums


def _status_of(text_after_link: str) -> NovelStatus | None:
    m = _STATUS_TAIL_RE.search(text_after_link or "")
    if not m:
        return None
    return _STATUS_MAP.get(m.group(1).lower())


def _strip_nav(body: Any) -> None:
    """Drop "< Previous | Index | Next >" navigation lines. The line may
    be wrapped in nested spans inside a block that also holds story text,
    so decompose the outermost element whose whole text is the nav line
    -- never the inner links, which would leave orphan "|" separators.
    An element that also carries images is not the nav line: its text can
    be only the nav line because image alt text is empty (an illustrations
    post wrapped in one outer div), and decomposing it would drop them."""
    matches = [
        el
        for el in body.find_all(["p", "div", "span"])
        if not el.find("img") and _NAV_LINE_RE.match(" ".join(el.get_text(" ", strip=True).split()))
    ]
    matched = {id(el.tag) for el in matches}
    body_tag = body.tag
    for el in matches:
        ancestor = el.tag.parent
        while ancestor is not None and ancestor is not body_tag:
            if id(ancestor) in matched:
                break
            ancestor = ancestor.parent
        else:
            el.decompose()


class SlayerAnime2311Crawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://slayeranime2311.blogspot.com/"]
    language = "en"
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content"
    locked_re = _LOCKED_RE

    # -- feeds --------------------------------------------------------- #

    def _feed_entries(self, kind: str) -> list[dict[str, Any]]:
        """One Blogger feed walked by start-index (``posts`` summary or
        ``pages``); raises rather than returning a partial walk."""
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        start = 1
        for _page in range(_MAX_FEED_PAGES):
            if kind == "posts":
                url = (
                    f"{self.base_url[0]}feeds/posts/summary?alt=json"
                    f"&max-results={_FEED_PAGE_SIZE}&start-index={start}"
                )
            else:
                url = f"{self.base_url[0]}feeds/pages/default?alt=json&max-results=500"
            data = self.scraper.get_json(url)
            # the summary feed carries no content; the pages feed is one page
            feed = data.get("feed", {})
            if kind == "posts" and total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                if link and _path(link) not in seen:
                    seen.add(_path(link))
                    entries.append(e)
                    new += 1
            if kind == "pages":
                break
            start += len(batch)
            if not batch or new == 0 or (total and start > total):
                break
        else:
            raise LNException(f"{kind} feed exceeds {_MAX_FEED_PAGES} pages")
        if kind == "posts" and total and len(entries) < total:
            raise LNException(f"Post feed incomplete: {len(entries)} of {total} posts")
        if not entries:
            raise LNException(f"No entries in the {kind} feed of {self.base_url[0]}")
        return entries

    def _all_pages(self) -> tuple[list[dict[str, Any]], dict[str, NovelStatus]]:
        """Static pages (title, heading, cover, images, linked paths) plus
        the status a project-list page states after a link to a novel."""
        pages: list[dict[str, Any]] = []
        statuses: dict[str, NovelStatus] = {}
        for e in self._feed_entries("pages"):
            link = _alt_link(e) or ""
            soup = self.scraper.make_soup(e.get("content", {}).get("$t", "") or "")
            for bad in soup.find_all(["script", "style"]):
                bad.decompose()
            heading = soup.select_one("h2")
            heading_text = " ".join(heading.get_text(" ", strip=True).split()) if heading else ""
            title = (e.get("title", {}).get("$t", "") or "").strip() or heading_text
            images: list[str] = []
            for img in soup.find_all("img"):
                url = image_url(self, img)
                if url and url not in images:
                    images.append(url)
            link_paths: list[str] = []
            for a in soup.find_all("a", href=True):
                href = str(a["href"])
                link_paths.append(_path(href))
                status = _status_of(self._text_after(a))
                if status is not None:
                    statuses.setdefault(_path(href), status)
            pages.append(
                {
                    "url": link,
                    "path": _path(link),
                    "title": " ".join(title.split()),
                    "cover": images[0] if images else None,
                    "images": images,
                    "link_paths": link_paths,
                }
            )
        return pages, statuses

    @staticmethod
    def _text_after(a: Any) -> str:
        """Text following a link inside its block ("Title (Completed)")."""
        block = a.parent
        if not block:
            return ""
        text = " ".join(block.get_text(" ", strip=True).split())
        link_text = " ".join(a.get_text(" ", strip=True).split())
        idx = text.find(link_text) if link_text else -1
        return text[idx + len(link_text) :] if idx >= 0 else text

    def _all_posts(self) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        for e in self._feed_entries("posts"):
            link = _alt_link(e)
            if not link:
                continue
            posts.append(
                {
                    "title": (e.get("title", {}).get("$t", "") or "").strip(),
                    "url": link,
                    "path": _path(link),
                    "published": e.get("published", {}).get("$t", ""),
                    "labels": [
                        str(c.get("term", "")).strip()
                        for c in e.get("category", [])
                        if str(c.get("term", "")).strip()
                    ],
                }
            )
        return posts

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        """Novels grouped by post-title prefix. A group is a novel when it
        holds a text chapter (a chapter-suffixed post, or a bare post the
        site labels a one-shot); its page is the static page whose title
        holds the prefix words. Volumes come from the ``V<n>`` title
        markers, chapters before the first marker counting as Volume 1."""
        pages, statuses = self._all_pages()
        posts = self._all_posts()

        groups: dict[tuple[str, ...], dict[str, Any]] = {}
        for post in posts:
            prefix, vol, suffix = _parse_title(post["title"])
            key = tuple(_words(prefix))
            if not key:
                continue
            group = groups.setdefault(key, {"prefixes": Counter(), "posts": []})
            group["prefixes"][prefix] += 1
            kind = _kind_of(suffix) if suffix else "main"
            is_oneshot = not suffix and any(label.lower() == "oneshot" for label in post["labels"])
            group["posts"].append(
                {
                    **post,
                    "vol": vol,
                    "suffix": suffix,
                    "kind": kind,
                    "rank": _rank_of(suffix, kind),
                    "nums": _numbers_of(suffix),
                    "text": bool(suffix) and kind != "illustration",
                    "oneshot": is_oneshot,
                }
            )

        entries: list[dict[str, Any]] = []
        for key, group in groups.items():
            if not any(p["text"] or p["oneshot"] for p in group["posts"]):
                continue  # announcement / download post / illustrations only
            prefix = group["prefixes"].most_common(1)[0][0]

            # reading order first (for volume forward-fill), then by volume
            ordered = sorted(
                group["posts"],
                key=lambda p: (p["published"], p["rank"], p["nums"]),
            )
            current = 1
            for post in ordered:
                if post["vol"] is not None:
                    current = int(post["vol"])
                post["volume_num"] = current
            ordered.sort(key=lambda p: (p["volume_num"], p["rank"], p["nums"], p["published"]))
            distinct_vols: list[int] = []
            for post in ordered:
                if post["volume_num"] not in distinct_vols:
                    distinct_vols.append(post["volume_num"])
            multi = len(distinct_vols) >= 2
            vol_ids = {num: i + 1 for i, num in enumerate(distinct_vols)}

            page = self._match_page(pages, key, {p["path"] for p in ordered})
            title = page["title"] if page else prefix
            if not title:
                title = prefix
            alt_titles = [prefix] if page and _words(prefix) != _words(title) and prefix else []

            volumes = [
                {
                    "id": vol_ids[num],
                    "title": f"Volume {num}" if multi else "",
                    "cover": None,
                }
                for num in distinct_vols
            ]
            if page and multi and len(page["images"]) == len(volumes) + 1:
                # novel cover first, then one cover image per volume
                for vol_entry, cover in zip(volumes, page["images"][1:], strict=True):
                    vol_entry["cover"] = cover

            labels: list[str] = []
            for post in sorted(group["posts"], key=lambda p: p["published"]):
                for label in post["labels"]:
                    if label.lower() not in _TYPE_LABELS and label not in labels:
                        labels.append(label)

            chapters = [
                {
                    "title": post["suffix"],
                    "url": post["url"],
                    "volume": vol_ids[post["volume_num"]] if multi else 1,
                    "kind": post["kind"],
                }
                for post in ordered
            ]
            status = statuses.get(page["path"]) if page else None
            if status is None and not page:
                status = statuses.get(ordered[0]["path"])
            entries.append(
                {
                    "title": title,
                    "alt_titles": alt_titles,
                    "url": page["url"] if page else ordered[0]["url"],
                    "cover": page["cover"] if page else None,
                    "has_page": page is not None,
                    "status": status.value if status else "",
                    "tags": labels,
                    "is_adult": any(label.lower() == "adult" for label in labels),
                    "volumes": volumes,
                    "chapters": chapters,
                }
            )
        entries.sort(key=lambda e: str(e["title"]).lower())
        if len(entries) < 5:
            raise LNException(
                f"Implausibly small catalog from {self.base_url[0]}: {len(entries)} novels"
            )
        logger.info(
            "Catalog: %d novels, %d chapters",
            len(entries),
            sum(len(e["chapters"]) for e in entries),
        )
        return entries

    @staticmethod
    def _match_page(
        pages: list[dict[str, Any]], prefix_words: tuple[str, ...], post_paths: set[str]
    ) -> dict[str, Any] | None:
        """The static page whose title holds the prefix words, preferring
        the one linking to most of the group's posts; index pages (whose
        titles hold no novel prefix) never match."""
        best: dict[str, Any] | None = None
        best_score: tuple[int, int] | None = None
        for page in pages:
            if not _contains_words(_words(str(page["title"])), list(prefix_words)):
                continue
            overlap = len(set(page["link_paths"]) & post_paths)
            score = (overlap, -len(_words(str(page["title"]))))
            if best_score is None or score > best_score:
                best, best_score = page, score
        return best

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _entry_for_url(self, url: str) -> dict[str, Any]:
        path = _path(url)
        live = False
        try:
            entries = self._catalog()
        except LNException:
            entries = self._build_catalog()
            live = True
        for entry in entries:
            if _path(str(entry["url"])) == path or any(
                _path(str(c["url"])) == path for c in entry["chapters"]
            ):
                return entry
        if live:
            raise LNException(f"Novel not in catalog: {url}")
        # the cache may predate a newly posted novel: one live walk
        for entry in self._build_catalog():
            if _path(str(entry["url"])) == path or any(
                _path(str(c["url"])) == path for c in entry["chapters"]
            ):
                return entry
        raise LNException(f"Novel not in catalog: {url}")

    # -- search / browse ----------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        """No per-query request: match the cached catalog on the query."""
        words = query.lower().split()
        if not words:
            return []
        results: list[SearchResult] = []
        for entry in self._catalog():
            haystack = " ".join(
                [str(entry["title"]), *(str(a) for a in entry["alt_titles"])]
            ).lower()
            if all(w in haystack for w in words):
                results.append(
                    SearchResult(
                        title=str(entry["title"]),
                        url=str(entry["url"]),
                        cover=entry["cover"],
                    )
                )
        return results[:50]

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        entry = self._entry_for_url(self._novel_url)
        self._novel.title = str(entry["title"])
        if entry["status"]:
            self._novel.status = NovelStatus(str(entry["status"]))
        self._novel.tags = list(entry["tags"])
        self._novel.is_adult = bool(entry["is_adult"])
        for alt in entry["alt_titles"]:
            if _words(str(alt)) != _words(self._novel.title):
                self._novel.alternative_titles.append(str(alt))
        if entry["cover"]:
            self._novel.cover_url = str(entry["cover"])
        elif not entry["has_page"]:
            self._cover_from_post()
        self._novel.volumes = [
            Volume(
                id=int(v["id"]),
                title=str(v["title"]),
                cover_url=v["cover"],
            )
            for v in entry["volumes"]
        ]
        for chapter in entry["chapters"]:
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    title=str(chapter["title"]),
                    url=str(chapter["url"]),
                    volume=int(chapter["volume"]),
                    kind=str(chapter["kind"]),
                )
            )
        if not self._novel.chapters:
            raise LNException(f"No chapters for {self._novel.title}")
        logger.info("Found %d chapters for %s", len(self._novel.chapters), self._novel.title)

    def _cover_from_post(self) -> None:
        """A novel with no static page (a one-shot post): its cover is the
        first image of the post body."""
        try:
            soup = self.scraper.get_soup(self._novel_url)
        except Exception as e:  # noqa: BLE001 -- cover is optional metadata; chapters still stand without it
            logger.warning("Cover post unavailable for %s: %s", self._novel_url, e)
            return
        body = soup.select_one(self.body_selector)
        img = body.find("img") if body else None
        if img:
            cover = image_url(self, img)
            if cover:
                self._novel.cover_url = cover

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        for bad in body.find_all(["script", "style", "iframe", "form", "ins"]):
            bad.decompose()
        text = body.get_text(" ", strip=True)
        if self.locked_re.search(text[:2000]):
            raise LNException(f"Locked chapter: {chapter.url}")
        # drop the trailing "< Previous | Index | Next >" navigation line
        _strip_nav(body)
        kind = getattr(chapter, "kind", "main")
        words = len(body.get_text(" ").split())
        if kind != "illustration" and words < 50:
            raise LNException(f"Image-only chapter without a text body: {chapter.url}")
        result = self.cleaner.extract_contents(body)
        if not re.sub(r"<[^>]+>", " ", result).strip() and "<img" not in result:
            raise LNException(f"Empty chapter body at {chapter.url}")
        return result
