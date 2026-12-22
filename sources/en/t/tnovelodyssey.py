"""tnovelodyssey.blogspot.com (T-Novel Odyssey): English translations of
Asian (mostly Japanese/Chinese) novels and short stories, Blogger.

Labels are genres only, so novels are grouped from post titles instead:
"<Title> Chapter N [Part P]" posts are chapters of one novel, static pages
titled "<Title> C<N>" are chapters of the same novel, and every other post
is a one-shot novel. A no-marker post that is a novel's index (its title
expands the group's acronym, or matches the group title up to spelling
variants) titles that group instead of becoming a second record. The whole
catalog is two feed requests (posts summary + pages). Bodies drop the site watermark lines ("Read … On
T-novelodyssey.") and the Previous/TOC/Next navigation paragraph.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MARKER = re.compile(
    r"^(?P<title>.+?)\s*[-–—:]?\s*Chapter\s*-?\s*(?P<num>\d+)"
    r"(?:\s*[-–—]?\s*Part\s*(?P<part>\d+|One|Two|Three|Four|Five|Six|Seven"
    r"|Eight|Nine|Ten))?\s*$",
    re.IGNORECASE,
)
_PAGE_MARKER = re.compile(r"^(?P<title>.+?)\s+[Cc](?P<num>\d+)\s*$")
_PART_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_LOCKED_RE = re.compile(r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE)
_WATERMARK_RE = re.compile(r"^Read\b.*\bOn\s+T-novelodyssey\s*\.?$", re.IGNORECASE)
_NAV_RE = re.compile(
    r"^(?:Previous Chapter|Next Chapter|TOC)"
    r"(?:\s+(?:Previous Chapter|Next Chapter|TOC))*\s*\.?$",
    re.IGNORECASE,
)
_FORMAT_LABELS = {"oneshot", "short story"}
#: British -our- stems whose American spelling drops the u; matching on the
#: stem keeps four/your/flour/hour/tour (no such stem) untouched.
_OUR_STEMS = (
    "behaviour",
    "neighbour",
    "endeavour",
    "splendour",
    "armour",
    "clamour",
    "colour",
    "favour",
    "fervour",
    "flavour",
    "glamour",
    "honour",
    "humour",
    "labour",
    "rigour",
    "rumour",
    "savour",
    "succour",
    "valour",
    "vigour",
    "ardour",
)
#: function words skipped when taking an expansion title's initials
_INITIAL_STOPWORDS = {"a", "an", "the", "and", "been", "being", "by", "of", "to"}
_MAX_POST_PAGES = 10
_MAX_PAGE_PAGES = 4


def _canon_word(word: str) -> str:
    """American spelling of a British -our- word, else the word unchanged."""
    for stem in _OUR_STEMS:
        if word.startswith(stem):
            return stem[:-3] + "or" + word[len(stem) :]
    return word


def _canon(title: str) -> tuple[str, ...]:
    """Grouping key: title words, articles dropped, -our-/-or- unified."""
    words = []
    for word in re.findall(r"[a-z0-9]+", (title or "").lower()):
        if word in ("a", "an", "the"):
            continue
        words.append(_canon_word(word))
    return tuple(words)


def _alt_link(entry: dict[str, Any]) -> str:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        "",
    )


def _chapter_title(num: int, part: int) -> str:
    title = f"Chapter {num}"
    return f"{title} Part {part}" if part else title


class TNovelOdysseyCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://tnovelodyssey.blogspot.com/"]
    language = "en"
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content, .prose"

    # -- catalog ------------------------------------------------------- #

    def _feed_entries(self, kind: str, per_page: int, max_pages: int) -> list[dict[str, Any]]:
        """One Blogger feed kind, paginated until it stops adding entries."""
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        start = 1
        for _ in range(max_pages):
            data = self.scraper.get_json(
                f"{self.base_url[0]}feeds/{kind}?alt=json"
                f"&max-results={per_page}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            batch = feed.get("entry") or []
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            new = 0
            for entry in batch:
                link = _alt_link(entry)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(entry)
                    new += 1
            start += len(batch)
            if not batch or new == 0 or (total and len(seen) >= total):
                break
        return entries

    def _catalog(self) -> list[dict[str, Any]]:
        """Novel groups built from the posts and pages feeds (cached)."""
        cached: list[dict[str, Any]] | None = getattr(self, "_groups", None)
        if cached is not None:
            return cached

        groups: dict[tuple[str, ...], dict[str, Any]] = {}

        def group_for(title: str) -> dict[str, Any]:
            key = _canon(title)
            group = groups.get(key)
            if group is None:
                new_group: dict[str, Any] = {
                    "key": key,
                    "titles": Counter(),
                    "chapters": [],
                    "title": None,
                    "index_urls": [],
                }
                group = groups[key] = new_group
            group["titles"][title.strip()] += 1
            return group

        def add_chapter(
            group: dict[str, Any],
            num: int,
            part: int,
            url: str,
            published: str,
            cats: list[str],
        ) -> None:
            if url and all(
                c["url"] != url and (c["num"], c["part"]) != (num, part) for c in group["chapters"]
            ):
                group["chapters"].append(
                    {
                        "num": num,
                        "part": part,
                        "url": url,
                        "pub": published,
                        "cats": cats,
                        "title": _chapter_title(num, part),
                    }
                )

        index_posts: list[dict[str, Any]] = []
        for entry in self._feed_entries("posts/summary", 150, _MAX_POST_PAGES):
            title = entry.get("title", {}).get("$t", "").strip()
            url = _alt_link(entry)
            if not title or not url:
                continue
            record = {
                "title": title,
                "url": url,
                "pub": entry.get("published", {}).get("$t", ""),
                "cats": [c.get("term", "") for c in entry.get("category", [])],
            }
            m = _MARKER.match(title)
            if m:
                part = m.group("part")
                pv = (
                    int(part)
                    if part and part.isdigit()
                    else _PART_WORDS.get((part or "").lower(), 0)
                )
                add_chapter(
                    group_for(m.group("title")),
                    int(m.group("num")),
                    pv,
                    url,
                    record["pub"],
                    record["cats"],
                )
            else:
                index_posts.append(record)

        for entry in self._feed_entries("pages/default", 500, _MAX_PAGE_PAGES):
            title = entry.get("title", {}).get("$t", "").strip()
            url = _alt_link(entry)
            if not title or not url:
                continue
            m = _PAGE_MARKER.match(title) or _MARKER.match(title)
            if m:
                add_chapter(
                    group_for(m.group("title")),
                    int(m.group("num")),
                    0,
                    url,
                    entry.get("published", {}).get("$t", ""),
                    [],
                )

        # An index post of a multi-chapter novel: its title expands the
        # group's acronym (the initials of its content words start with
        # the acronym) or matches the group title up to a word or two of
        # spelling variation. It titles the group and is not a chapter or
        # a separate novel.
        multi = [g for g in groups.values() if len(g["chapters"]) >= 2]
        leftovers: list[dict[str, Any]] = []
        for post in index_posts:
            post_key = _canon(post["title"])
            post_words = set(post_key)
            acronym_owner = None
            near_owner = None
            for group in multi:
                display = group["titles"].most_common(1)[0][0]
                first = display.split()[0] if display.split() else ""
                initials = "".join(
                    w[0] for w in post_key if w not in _INITIAL_STOPWORDS
                ) or "".join(w[:1] for w in re.findall(r"[a-z0-9]+", post["title"].lower()))
                if len(first) >= 5 and first.isupper() and initials.startswith(first.lower()):
                    acronym_owner = group
                    break
                group_words = set(group["key"])
                if post_words == group_words or (
                    len(post_words & group_words) >= 3 and len(post_words ^ group_words) <= 2
                ):
                    near_owner = group
            owner = acronym_owner or near_owner
            if owner is not None:
                owner["index_urls"].append(post["url"])
                if acronym_owner is not None:
                    owner["title"] = post["title"].rstrip(".").strip()
            else:
                leftovers.append(post)

        for post in leftovers:
            group = group_for(post["title"])
            group["chapters"].append(
                {
                    "num": 0,
                    "part": 0,
                    "url": post["url"],
                    "pub": post["pub"],
                    "cats": post["cats"],
                    "title": "",
                }
            )

        novels: list[dict[str, Any]] = []
        for group in groups.values():
            if not group["chapters"]:
                continue
            group["chapters"].sort(key=lambda c: (c["num"], c["part"], c["pub"], c["url"]))
            if not group["title"]:
                group["title"] = group["titles"].most_common(1)[0][0]
            tags: list[str] = []
            seen_tags: set[str] = set()
            for chapter in group["chapters"]:
                for cat in chapter["cats"]:
                    cat = cat.strip()
                    if cat and cat.lower() not in _FORMAT_LABELS and cat.lower() not in seen_tags:
                        seen_tags.add(cat.lower())
                        tags.append(cat)
            group["tags"] = tags
            group["url"] = group["chapters"][0]["url"]
            group["latest"] = max(c["pub"] for c in group["chapters"])
            novels.append(group)
        novels.sort(key=lambda g: (g["latest"], g["title"]), reverse=True)
        self._groups = novels
        return novels

    def _find_group(self) -> dict[str, Any]:
        url = self._novel_url or ""
        for group in self._catalog():
            if url == group["url"] or url in group["index_urls"]:
                return group
            if any(url == c["url"] for c in group["chapters"]):
                return group
        query = dict(parse_qsl(urlparse(url).query)).get("q", "")
        if query:
            target = _canon(query)
            for group in self._catalog():
                if target == group["key"] or target == _canon(group["title"]):
                    return group
        raise LNException(f"No novel group for URL: {url}")

    # -- listings ------------------------------------------------------ #

    def search(self, query: str) -> Iterable[SearchResult]:
        """Feed catalog matched on the query (Blogger /search is loose)."""
        words = query.lower().split()
        results = []
        for group in self._catalog():
            haystacks = [group["title"], *group["titles"]]
            if any(all(word in text.lower() for word in words) for text in haystacks):
                results.append(SearchResult(title=group["title"], url=group["url"]))
        return results[:50]

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        group = self._find_group()
        self._novel.title = group["title"]
        self._novel.tags = group["tags"]
        self._novel.status = NovelStatus.unknown  # the site states no status
        self._novel.volumes = [Volume(id=1)]
        for chapter in group["chapters"]:
            title = chapter["title"] or self._novel.title
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    title=title,
                    url=chapter["url"],
                    volume=1,
                )
            )
        if not self._novel.chapters:
            raise LNException(f"No chapters for novel {group['title']}")

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_RE.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        # Drop the leading chapter heading when it stands before any
        # paragraph of prose: a heading element, or a short first paragraph
        # that opens with the novel title and a chapter marker (the static
        # chapter pages open that way).
        # Compare through _canon on both sides, so spelling variants of
        # the title (favouring/favoring) still match the leading heading.
        novel_canon = _canon(self._novel.title or "")
        for el in body.find_all(True):
            if el.name in ("h1", "h2", "h3"):
                text = el.get_text(" ", strip=True)
                if text and "chapter" in text.lower():
                    el.decompose()
                break
            if el.name == "p":
                text = el.get_text(" ", strip=True)
                if not text:
                    continue
                if len(text) > 80:
                    break
                text_canon = _canon(text)
                head_len = len(novel_canon)
                if (
                    novel_canon
                    and len(text_canon) > head_len + 1
                    and text_canon[:head_len] == novel_canon
                    and text_canon[head_len] == "chapter"
                    and text_canon[head_len + 1].isdigit()
                ):
                    if text_canon[head_len + 2 :]:
                        # Subtitle after "Chapter N": strip only the novel
                        # title, keeping "Chapter N <subtitle>" as the
                        # heading line (e.g. "Chapter 1 Betrayal").
                        matches = [
                            m
                            for m in re.finditer(r"[a-z0-9]+", text.lower())
                            if m.group(0) not in ("a", "an", "the")
                        ]
                        remainder = (
                            text[matches[head_len - 1].end() :].strip(" -\u2013\u2014:").strip()
                        )
                        if remainder:
                            el_tag = el.tag
                            if el_tag:
                                el_tag.clear()
                                el_tag.append(remainder)
                        else:
                            el.decompose()
                    else:
                        el.decompose()
                break
        for p in list(body.find_all("p")):
            text = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            nav = re.sub(r"\s*[\s|]+\s*", " ", text).strip(" .")
            if _WATERMARK_RE.match(text) or _NAV_RE.match(nav):
                p.decompose()
        return self.cleaner.extract_contents(body)
