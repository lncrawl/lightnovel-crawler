"""royaltywrites.com.ng (Royalty Writes): English translations of Chinese web novels, Blogger.

Novel discovery: the landing posts under the ``Novel`` label (one per novel).
Each landing post carries the novel's metadata as ``Field:`` lines (name,
alternative titles, type, genre, tags, author, translator, status,
description). The novel's chapters are posted under a label that repeats the
novel's title: the chapter label is the landing post's own category whose
normalised text matches the landing title (or the landing ``Name:``) by whole words or prefix,
so truncated titles still match. A novel whose label has no posts is not listed.

Chapters are read from the label's summary feed (``BloggerLabelTemplate``).
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)
_MAX_PAGES = 5
_PAGE_SIZE = 150
_MIN_KEY = 6
_PREFIX_MIN = 20
_SYNOPSIS_MAX_LEN = 4000
# Field lines of the landing post (site-level labels, not novel data).
_FIELD_RE = re.compile(
    r"^(Name|Alternative\(s\)|Language|Type|Genre\(s\)|Tag\(s\)|Author|Translator\(s\)"
    r"|Year|Status in COO|Completely Translated|External Links|Description/Summary):$",
    re.IGNORECASE,
)
# Site-level footer paragraphs (support asks, navigation, notices, dividers).
# Only short paragraphs are dropped, so ordinary prose is never removed.
_FOOTER_RE = re.compile(
    r"read only on|updated on royaltywrites|show support|support (us|this site)|enjoyed this chapter|vote for this novel|novel updates|disabling your ad-?blocker|ko-?fi"
    r"|advance chapters|\[notice\]|table of contents|previous\s+next|next\s*→|←\s*previous"
    r"|^[\s\-–—=*_~|.•]*$",
    re.IGNORECASE,
)
_FOOTER_MAX_LEN = 160
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _key(text: str) -> str:
    """Lowercase letters and digits only (punctuation and spaces dropped)."""
    return re.sub(r"[^0-9a-zÀ-￿]", "", (text or "").lower())


def _words(text: str) -> list[str]:
    return re.findall(r"[0-9a-zÀ-￿]+", (text or "").lower())


def _has_run(outer: list[str], inner: list[str]) -> bool:
    """True if the words of ``inner`` appear in ``outer`` as a whole-word run."""
    n = len(inner)
    return n > 0 and any(outer[i : i + n] == inner for i in range(len(outer) - n + 1))


def _same_title(ck: str, cw: list[str], k: str, nw: list[str]) -> bool:
    """A category and a title name are the same novel when their keys are equal,
    when one key is a prefix of the other (a truncated title or label; needs
    _PREFIX_MIN shared characters, so a short genre label never claims a novel),
    or when one side holds the other's 2+ words as a whole-word run (a label
    inside a longer title, or the reverse). A single word never matches by run."""
    short = min(len(ck), len(k))
    if ck == k or (short >= _PREFIX_MIN and (ck.startswith(k) or k.startswith(ck))):
        return True
    if min(len(cw), len(nw)) < 2:
        return False
    return _has_run(nw, cw) or _has_run(cw, nw)


def _match_label(names: list[str], cats: list[str]) -> str | None:
    """The category that repeats the novel's title (see _same_title). The longest
    matching category wins."""
    best, best_len = None, 0
    pairs: list[Any] = []
    for n in names:
        k = _key(n)
        if len(k) >= _MIN_KEY:
            pairs.append((k, _words(n)))
    for cat in cats:
        ck = _key(cat)
        if len(ck) < _MIN_KEY:
            continue
        cw = _words(cat)
        if any(_same_title(ck, cw, k, nw) for k, nw in pairs) and len(ck) > best_len:
            best, best_len = cat, len(ck)
    return best


class RoyaltyWritesCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.royaltywrites.com.ng/"]
    language = "en"

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[str]:
        """The site's label list (exact spelling: label lookup is case-sensitive)."""
        cache = self._cache()
        if "catalog" not in cache:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary?alt=json&max-results=0"
            )
            cache["catalog"] = [
                c.get("term", "") for c in data.get("feed", {}).get("category", []) if c.get("term")
            ]
        return cast(list[str], cache["catalog"])

    def _landing(self) -> dict[str, dict[str, Any]]:
        """chapter label -> the novel's landing post (one request per host)."""
        cache = self._cache()
        if "landing" not in cache:
            entries: list[dict[str, Any]] = []
            start = 1
            for _ in range(_MAX_PAGES):
                data = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/default/-/Novel?alt=json"
                    f"&max-results={_PAGE_SIZE}&start-index={start}"
                )
                batch = (data.get("feed", {}) or {}).get("entry") or []
                entries.extend(batch)
                if len(batch) < _PAGE_SIZE:
                    break
                start += len(batch)
            novels: dict[str, dict[str, Any]] = {}
            for e in entries:
                title = e.get("title", {}).get("$t", "").strip()
                cats = [c.get("term", "") for c in e.get("category", [])]
                fields = self._fields(e)
                names = [title, re.sub(r"\s*\([^)]*\)\s*", " ", title)]
                names += re.findall(r"\(([^()]*)\)", title)  # the title's acronym, e.g. (TROTDES)
                # the title's segments: "NAME ~ long pitch" names the novel by its first part
                names += [s for s in re.split(r"\s*(?:~|:|\||\s[-–—]\s)\s*", title) if s]
                if fields.get("Name"):
                    names.append(fields["Name"])
                label = _match_label(names, cats + self._catalog())
                if not label:
                    logger.warning("No chapter label for landing post %r", title)
                elif label in novels:
                    logger.warning("Two landing posts map to label %r", label)
                else:
                    novels[label] = e
            cache["landing"] = novels
        return cast(dict[str, dict[str, Any]], cache["landing"])

    def list_labels(self) -> list[str]:
        return list(self._landing().keys())

    def label_title(self, label: str) -> str:
        entry = self._landing().get(label)
        if entry is None:
            return super().label_title(label)
        title = re.sub(r"\s+", " ", entry.get("title", {}).get("$t", "")).strip()
        if title.isupper():
            # str.title() mangles apostrophes (LEAD'S -> Lead'S)
            title = " ".join(w[:1].upper() + w[1:].lower() for w in title.split(" "))
        return title or label

    # -- landing post -------------------------------------------------- #

    def _fields(self, entry: dict[str, Any]) -> dict[str, str]:
        """``Field:`` name -> its value (lines up to the next field), from the
        landing post's text."""
        html = entry.get("content", {}).get("$t", "")
        text = self.raw_make_soup(html).get_text("\n", strip=True)
        fields: dict[str, list[str]] = {}
        current = None
        for raw in text.split("\n"):
            line = raw.strip()
            m = _FIELD_RE.match(line)
            if m:
                current = m.group(1)
                fields[current] = []
            elif current is not None and line:
                fields[current].append(line)
        return {k: "\n".join(v).strip() for k, v in fields.items()}

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # An unnumbered post (a synopsis, a notice) is not a chapter when the
        # novel's other posts are numbered.
        numbered = [c for c in novel.chapters if re.search(r"\d", c.title or "")]
        if numbered and len(numbered) < len(novel.chapters):
            novel.chapters = [
                Chapter(id=i, title=c.title, url=c.url, volume=c.volume)
                for i, c in enumerate(numbered, 1)
            ]

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        entry = self._landing().get(label)
        if entry is None:
            return
        fields = self._fields(entry)

        # an "Adult" tag on the landing post or on the novel's chapter posts
        posts = [entry] + self.label_posts(label)
        tagged = [c.get("term", "") for e in posts for c in e.get("category", [])]
        tagged += re.split(r"[,\n]", fields.get("Tag(s)", ""))
        if any(t.strip().lower() == "adult" for t in tagged):
            novel.is_adult = True

        author = fields.get("Author", "")
        authors = [x.strip() for x in author.split("\n") if x.strip()]
        if authors:
            novel.author = ", ".join(authors)

        translator = fields.get("Translator(s)", "")
        translator = re.sub(r"\s*[-—–]+\s*$", "", translator).strip()
        if translator:
            novel.translators = [translator]

        alt = [x.strip() for x in fields.get("Alternative(s)", "").split("\n") if x.strip()]
        novel.alternative_titles = alt

        genre = fields.get("Genre(s)", "")
        tags = [g.strip() for g in re.split(r"\s+-\s+", genre.replace("\n", " ")) if g.strip()]
        content_tags = fields.get("Tag(s)", "").replace("\n", " ")
        content_tags = re.sub(r"^\s*content tags:\s*", "", content_tags, flags=re.IGNORECASE)
        tags += [t.strip() for t in content_tags.split(",") if t.strip()]
        novel.tags = list(dict.fromkeys(tags))

        kind = fields.get("Type", "").replace("\n", " ").strip()
        if kind:
            novel.edition = kind.title()

        status_text = fields.get("Status in COO", "").replace("\n", " ").lower()
        status_word = re.split(r"[\s(]+", status_text.strip(), maxsplit=1)[0] if status_text else ""
        novel.status = _STATUS.get(status_word, NovelStatus.unknown.value)

        desc = fields.get("Description/Summary", "")
        novel.synopsis = desc[:_SYNOPSIS_MAX_LEN].strip() or ""

        soup = self.raw_make_soup(entry.get("content", {}).get("$t", ""))
        for img in soup.select("img"):
            src = self.image_url(img)
            if src and "88x31" not in src:
                novel.cover_url = src
                break

    def download_chapter(self, chapter: Chapter) -> None:
        """The template's body without the footer paragraphs."""
        super().download_chapter(chapter)
        soup = self.raw_make_soup(chapter.body or "")
        for p in list(soup.find_all("p")):
            text = p.get_text(" ", strip=True)
            if len(text) <= _FOOTER_MAX_LEN and _FOOTER_RE.search(text):
                p.decompose()
        chapter.body = "".join(str(x) for x in (soup.body or soup).contents)
