"""novellatte.blogspot.com (Novellatte): English fan translations, Blogger.

Labels are real novel titles; post titles use an opaque code ("TYNV -
Chapter 227"), so the code prefix is dropped from chapter titles.
Intro posts ("<Title> ... Novel", linked from the Novel List page) are not
chapters: the Novel List page gives each novel's intro link and its
[Ongoing]/[Completed]/[Dropped] status, and the intro post gives the
synopsis, author, tags and cover. Intro posts are excluded from chapters.
Bodies end with a Previous/Next nav and sometimes a "Support Novellate!"
button; both are removed.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import logging
import re
import time
from typing import Any, TypedDict
from urllib.parse import quote

from bs4 import Tag

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)
_LIST_TTL = 12 * 3600  # seconds, as in the template cache


def _words_ascii(text: str | None) -> list[str]:
    """Lowercase ASCII alphanumeric words; accented or non-Latin letters split words."""
    return re.findall(r"[a-z0-9]+", (text or "").lower())


class _ListEntry(TypedDict):
    words: list[str]
    status: str | None
    url: str
    adult: bool


# {home_url: (timestamp, entries)}
_LIST_CACHE: dict[str, tuple[float, list[_ListEntry]]] = {}
_STATUS = {
    "completed": NovelStatus.completed.value,
    "ongoing": NovelStatus.ongoing.value,
    "new": NovelStatus.ongoing.value,
    "dropped": NovelStatus.cancelled.value,
}
_KIND_WORDS = {
    "side story": "side",
    "side stories": "side",
    "prologue": "prologue",
    "epilogue": "epilogue",
}
_KIND_RE = re.compile(
    r"^(?:chapter\s*\d+(?:\.\d+)?\s*[:\-–—]?\s*)?"
    r"(side stories|side story|prologue|epilogue)\b",
    re.IGNORECASE,
)
_FIELDS = {"author", "artists", "artist", "year", "tags", "genre", "genres"}
_META_LABELS = _FIELDS | {"country", "published", "status", "type"}
# Support buttons and placeholders in an intro post are not covers.
_BAD_COVER = re.compile(
    r"buymeacoffee|ko-fi|kofi|patreon|paypal|discord|no[-_ ]?(?:cover|image)"
    r"|placeholder|default[-_]?(?:cover|image|avatar|blue)|site[-_ ]?logo",
    re.IGNORECASE,
)
_NAV = re.compile(
    r"^\W*(?:previous|next|table of contents|toc)(?:\s*(?:chapter|ch\.?))?\W*$",
    re.IGNORECASE,
)
_SUPPORT = re.compile(r"^support\s+novellate!?\s*$", re.IGNORECASE)
_BLOCK = {"div", "p", "li", "tr", "td", "h1", "h2", "h3", "h4", "h5", "h6"}


def _drop_block(node: Any, body: Tag) -> None:
    """Remove the block holding a boilerplate string node (never the body itself)."""
    el = getattr(node, "parent", None)
    while el is not None and el is not body and el.name not in _BLOCK:
        el = el.parent
    if el is None or el is body:
        if node.parent is not None:
            node.replace_with("")
    else:
        el.decompose()


def _field_value(lines: list[str], key: str) -> str:
    """Value of an intro-post field: on the label line after ':'/space, or on
    the next line when it is not another field label."""
    for i, line in enumerate(lines):
        m = re.match(rf"(?i)^{re.escape(key)}(?:\s*:\s*|\s+)(\S.*)$", line)
        if m and m.group(1).strip().strip(":"):
            return m.group(1).strip()
        if line.lower() == key and i + 1 < len(lines):
            nxt = lines[i + 1]
            if nxt.lower() not in _FIELDS and not nxt.lower().startswith("chapter"):
                return nxt.strip()
    return ""


def _chapter_kind(title: str) -> str | None:
    m = _KIND_RE.match(title.strip())
    return _KIND_WORDS[m.group(1).lower()] if m else None


def _chapter_title(title: str) -> str:
    """ "TYNV - Chapter 227" / "<CODE> Chapter 227" -> "Chapter 227"."""
    t = title.strip()
    t = re.sub(
        r"^.*?\s+-\s+(?=(?:chapter|chap\.?|ch\.?|side story|prologue|epilogue)\b)",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"^\S+\s+(?=(?:chapter|chap\.?|ch\.?)\s*\d)", "", t, flags=re.IGNORECASE)
    return t.strip()


class NovellatteCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://novellatte.blogspot.com/"]
    language = "en"
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content, .prose"
    excluded_labels = BloggerLabelTemplate.excluded_labels | {"project", "series"}
    # Intro posts are titled "<Title> ... Novel" and are landing pages, not chapters.
    skip_title_re = re.compile(
        r"^\s*(?:announcement|notice|index|table of contents)\b|.*\sNovel\s*$",
        re.IGNORECASE,
    )

    def label_title(self, label: str) -> str:
        # Labels are the real titles; the template's post-title prefix is the
        # opaque code ("TYNV"), which must not replace a real label title.
        title = super().label_title(label)
        if (
            title.lower() != label.lower()
            and self.code_label_re
            and self.code_label_re.match(title.strip())
            and not self.code_label_re.match(label.strip())
        ):
            self._cache()["titles"][label] = label
            return label
        return title

    def _safe_title(self, label: str) -> str:
        try:
            return self.label_title(label)
        except Exception:
            logger.warning("No title for label %s; using the label", label)
            return label

    def search(self, query: str) -> list[SearchResult]:
        try:
            labels = self.list_labels()
        except Exception:
            logger.warning("Label list unavailable for %s", self.home_url)
            return []
        words = query.lower().split()
        results = []
        for label in labels:
            title = self._safe_title(label)
            if all(w in f"{label} {title}".lower() for w in words):
                results.append(SearchResult(title=title, url=self.label_url(label)))
        return results[:50]

    def _novel_list(self) -> list[_ListEntry]:
        """Novel List page entries, one per ``<li>``: title words, status and
        intro link per novel. Status and 🔞 are read from the whole ``<li>``
        text (the bracket is usually a sibling span of the title anchor, or
        split across anchors), and the intro link is the ``<li>``'s first
        dated anchor (a later 🔞 anchor may point at another novel). A fetch
        failure degrades to no entries instead of aborting the novel."""
        cached = _LIST_CACHE.get(self.home_url)
        if cached and time.time() - cached[0] < _LIST_TTL:
            return cached[1]
        entries: list[_ListEntry] = []
        try:
            slug = next(
                (s for s, t in self.pages().items() if t.strip().lower() == "novel list"),
                None,
            )
            if slug:
                soup = self.raw_soup(f"{self.home_url}p/{slug}")
                root = soup.select_one("div.post-body") or soup
                for li in root.select("li"):
                    text = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
                    if not text:
                        continue
                    anchor = li.find("a", href=re.compile(r"/\d{4}/"))
                    if anchor is None or not anchor.get("href"):
                        continue
                    m = re.search(r"\[(.*?)\]", text)
                    status = None
                    if m:
                        word = re.sub(r"[^a-z]", "", m.group(1).lower())
                        status = _STATUS.get(word)
                    title = text[: m.start()] if m else text
                    entries.append(
                        _ListEntry(
                            words=list(dict.fromkeys(_words_ascii(title))),
                            status=status,
                            url=str(anchor["href"]),
                            adult="🔞" in text,
                        )
                    )
        except Exception:
            logger.warning("Novel List page unreachable; continuing without it")
            return []
        _LIST_CACHE[self.home_url] = (time.time(), entries)
        return entries

    def _list_entry(self, label: str) -> _ListEntry | None:
        want = " ".join(_words_ascii(label))
        best: tuple[float, _ListEntry] | None = None
        for entry in self._novel_list():
            cand = " ".join(entry["words"])
            if cand == want:
                return entry
            ratio = SequenceMatcher(None, want, cand).ratio()
            if best is None or ratio > best[0]:
                best = (ratio, entry)
        return best[1] if best and best[0] >= 0.8 else None

    def _intro_entry(self, label: str) -> dict[str, Any] | None:
        """The label feed entry the template skipped as an intro post
        ("<Title> ... Novel"), best matching the label. Paginates the summary
        feed and stops when a page adds no new links."""
        best: tuple[float, str] | None = None
        seen: set[str] = set()
        want = " ".join(_words_ascii(label))
        start = 1
        try:
            for _ in range(40):
                data = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/summary/-/"
                    f"{quote(label, safe='')}"
                    f"?alt=json&max-results=150&start-index={start}"
                )
                feed = data.get("feed", {})
                batch = feed.get("entry") or []
                new = 0
                for e in batch:
                    link = next(
                        (x["href"] for x in e.get("link", []) or [] if x.get("rel") == "alternate"),
                        "",
                    )
                    if not link or link in seen:
                        continue
                    seen.add(link)
                    new += 1
                    title = (e.get("title", {}).get("$t", "") or "").strip()
                    if not re.search(r"\sNovel\s*$", title, re.IGNORECASE):
                        continue
                    cand = " ".join(_words_ascii(re.sub(r"\sNovel\s*$", "", title)))
                    ratio = SequenceMatcher(None, want, cand).ratio()
                    if best is None or ratio > best[0]:
                        best = (ratio, link)
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
                start += len(batch)
                if not batch or new == 0 or (total and start > total):
                    break
        except Exception:
            logger.warning("Label feed unreachable for intro post of %s", label)
            return None
        return {"url": best[1]} if best is not None else None

    def _apply_intro(self, novel: Novel, body: Tag, label: str) -> None:
        for img in body.find_all("img"):
            src = str(img.get("src") or "")
            if not src or _BAD_COVER.search(src) or _BAD_COVER.search(str(img.get("alt") or "")):
                continue
            dims = []
            for v in (
                img.get("data-original-width") or img.get("width"),
                img.get("data-original-height") or img.get("height"),
            ):
                try:
                    dims.append(int(float(str(v))))
                except (TypeError, ValueError):
                    pass
            if dims and max(dims) < 100:
                continue
            novel.cover_url = self.image_url(img)
            break
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        if novel.status is None:
            raw = _field_value(lines, "status")
            word = re.sub(r"[^a-z]", "", raw.lower())
            if word in _STATUS:
                novel.status = _STATUS[word]
            else:
                for line in lines:
                    m = re.search(r"\[([^\]]+)\]", line)
                    if m:
                        word = re.sub(r"[^a-z]", "", m.group(1).lower())
                        if word in _STATUS:
                            novel.status = _STATUS[word]
                            break
        author_idx = next((i for i, x in enumerate(lines) if x.lower() == "author"), None)
        author = _field_value(lines, "author")
        if author:
            novel.author = author
        tags = _field_value(lines, "tags") or _field_value(lines, "genre")
        if tags:
            if re.search(r"[,;]", tags):
                novel.tags = [p.strip() for p in re.split(r"[,;]", tags) if p.strip()] or [tags]
            else:
                # "Romance Fantasy" with no separator is two tags.
                novel.tags = tags.split() or [tags]
        syn_div = body.select_one("#synopsis")
        if syn_div is not None:
            syn_lines = [
                x.strip() for x in syn_div.get_text("\n", strip=True).split("\n") if x.strip()
            ]
            if syn_lines:
                novel.synopsis = "\n".join(syn_lines)
            return
        if author_idx is None:
            # No Author block: the synopsis runs to the first metadata
            # label or the Chapter List heading, whichever comes first.
            meta = next(
                (
                    i
                    for i, x in enumerate(lines)
                    if x.lower().rstrip(":").strip() in _META_LABELS
                    or x.lower().startswith("chapter list")
                    or (
                        x.lower() == "chapter"
                        and i + 1 < len(lines)
                        and lines[i + 1].lower() == "list"
                    )
                ),
                len(lines),
            )
            before = lines[:meta]
            while before and before[-1].lower().rstrip(":").strip() in _META_LABELS:
                before.pop()
            synopsis = "\n".join(before).strip()
            if synopsis:
                novel.synopsis = synopsis
            return
        if author_idx == 0:
            return
        before = lines[:author_idx]
        alt_line = before[-1]
        alt_words = _words_ascii(alt_line)
        if "," in alt_line and all(w in alt_words for w in _words_ascii(label)[:2]):
            parts = [p.strip() for p in alt_line.split(",")]
            novel.alternative_titles = [
                p for p in parts[1:] if p and not re.fullmatch(r"[A-Z0-9]{2,6}", p)
            ]
            before = before[:-1]
        if novel.title and novel.title.lower() == label.lower():
            novel.alternative_titles = [
                t for t in novel.alternative_titles if t.lower() != label.lower()
            ]
        while before:
            last = before[-1]
            low = last.lower().rstrip(":").strip()
            if (
                low in _META_LABELS
                or low == label.lower()
                or (novel.title and low == novel.title.lower())
                or (len(before) >= 2 and before[-2].lower() == "country" and len(last) <= 3)
            ):
                before.pop()
                continue
            break
        synopsis = "\n".join(before).strip()
        if synopsis:
            novel.synopsis = synopsis

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        for c in novel.chapters:
            c.title = _chapter_title(c.title)
            kind = _chapter_kind(c.title)
            if kind:
                c.update(kind=kind)
        entry = self._list_entry(label)
        intro_url: str | None = None
        if entry is not None:
            if entry["status"] is not None:
                novel.status = entry["status"]
            if entry["adult"]:
                novel.is_adult = True
            intro_url = entry["url"]
        else:
            # No (fuzzy) Novel List entry: mine the intro post the template
            # skipped in the label feed instead of lowering the threshold.
            intro = self._intro_entry(label)
            if intro is not None:
                intro_url = intro["url"]
        if not intro_url:
            return
        try:
            soup = self.raw_soup(intro_url)
        except Exception:
            logger.warning("No intro post reachable for %s", label)
            return
        body = soup.select_one("div.post-body")
        if body is not None:
            self._apply_intro(novel, body, label)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for img in body.find_all("img"):
            if "buymeacoffee" in (img.get("src") or ""):
                (img.find_parent("a") or img).decompose()
        # Leading cover image before the first text (the same cover repeated
        # at the head of every chapter); drop its separator block only.
        for node in body.descendants:
            if isinstance(node, str):
                if node.strip():
                    break
            elif getattr(node, "name", None) == "img":
                target = node.find_parent("div") or node.find_parent("a") or node
                if target is not body:
                    target.decompose()
                else:
                    node.decompose()
                break
        for node in list(body.find_all(string=True)):
            if getattr(node, "parent", None) is None:
                continue
            txt = node.strip()
            if txt and (_NAV.match(txt) or _SUPPORT.match(txt)):
                _drop_block(node, body)
        chapter.body = self.cleaner.extract_contents(body)
