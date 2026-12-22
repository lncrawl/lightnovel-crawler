"""otakutl.blogspot.com (Otaku Translation): English fan translations, Blogger.

One label per novel. Genre/tag labels and site miscellany ("Romance", "BL",
"glossary", "Translation FAQs", translator labels) are excluded from the
catalog. Titles are the label, or the post-title prefix. Opaque code labels
("WIWUIBCB", "ECLTD") take the sibling title label their posts carry, else
the title of their non-chapter intro post. Post titles repeat the novel
title or code ("<Title> Chapter 450", "<CODE> CH 44: ..."); the prefix is
dropped. Bodies open with a support banner and a repeated chapter heading
and close with upsell blocks (advance-chapter tiers, donation links, the
Previous/TOC/Next table and an anti-copy tail); those are removed and the
translator's note (TLN) is kept. Novels with a ``/p/`` page get author,
synopsis and cover from it; genre tags, completion and the translator come
from the label feed entries.
"""

from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import logging
import re
from typing import Any
from urllib.parse import quote

from bs4 import Tag

from lncrawl.core import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)


def _words_ascii(text: str | None) -> list[str]:
    """Lowercase ASCII alphanumeric words; accented or non-Latin letters split words."""
    return re.findall(r"[a-z0-9]+", (text or "").lower())


# Genre/tag taxonomy of the blog: labels that are never novels on their own.
_GENRE_LABELS = {
    "action",
    "adventure",
    "animal companion",
    "anti-hero",
    "bl",
    "comedy",
    "cunning",
    "danmei",
    "disciples",
    "eastern fantasy",
    "entertainment",
    "fanfiction",
    "fantasy",
    "food porn",
    "gender bender",
    "genius",
    "genius fundamentals",
    "horror",
    "livestreaming",
    "male protagonist",
    "military",
    "mystery",
    "other world",
    "psychological",
    "quickly transmigration",
    "romance",
    "school life",
    "sci-fi",
    "sect",
    "shounen ai",
    "shounenai",
    "slice of life",
    "space-time traveler",
    "supernatural",
    "thriller",
    "time skip",
    "transmigrated",
    "transmigration",
    "urban",
    "villain",
    "western fantasy",
    "yuri",
}
_MISC_LABELS = {
    "glossary",
    "koko",
    "koko's translations",
    "translation faqs",
    "translation questions",
}
# Labels that never become tags either (a post's categories minus these and
# minus title labels are the novel's tags).
_NON_TAG_LABELS = BloggerLabelTemplate.excluded_labels | _MISC_LABELS
_HEADER = [
    re.compile(r"^Please support the translation by reading\b", re.IGNORECASE),
    re.compile(r"^Everyone from Otaku Translation$"),
    re.compile(r"^Thank you\.$"),
]
_DROP = [
    re.compile(r"^Tier\s+\d+\s*:\s*.*advance chapters", re.IGNORECASE),
    re.compile(r"^Link$"),
    re.compile(r"^(?:Paypal/Card Donation|Ko-fi|Patreon)$", re.IGNORECASE),
    re.compile(r"^Please join the discord\b", re.IGNORECASE),
    re.compile(r"^Access will be granted\b", re.IGNORECASE),
    re.compile(r"^All the tiers provide\b", re.IGNORECASE),
    re.compile(r"^Previous$|^TOC$|^Next$", re.IGNORECASE),
    re.compile(r"^https?://\S+$"),
]
# First upsell block: everything from there to the end of the body is boilerplate.
_FOOTER_START = re.compile(
    r"^(?:Please rate or leave a review|If you would like to support this translation"
    r"|There are advance chapters available|Please do not delete this"
    r"|How to find a list of chapters|Join Us on Discord"
    r"|Help us by leaving a comment or review|Donate Us|Please join the discord"
    r"|Raw Link\b|ADVANCE CHAPTERS ON\s*:)",
    re.IGNORECASE,
)
# Header credit lines ("Translator: Moonlight_Revolt", "Editor: ...", the
# "Traslator:" typo included), possibly several packed into one text node
# with no separator between the name and the next credit label.
_CREDIT_ROLES = ("translator", "traslator", "editor", "proofreader", "pr")
_CREDIT_RE = re.compile(
    r"(?i)\b(translator|traslator|editor|proofreader|pr)\s*:\s*"
    r"([A-Za-z0-9_][A-Za-z0-9_.\-]*?)"
    r"(?=\s*(?:(?:translator|traslator|editor|proofreader|pr)\s*:|[-–—]{2,}|\.\.\.)|\s*$)",
)
_CREDIT_AT_START = re.compile(r"(?i)^(translator|traslator|editor|proofreader|pr)\s*:")
_HEADING = re.compile(r"^Chapter\s+\d+(?:\.\d+)?\s*[:\-].*$", re.DOTALL)
_BLOCK = {"div", "p", "li", "tr", "td", "h1", "h2", "h3", "h4", "h5", "h6", "a", "span"}


def _block_of(node: Any, body: Tag) -> Any:
    """The block element holding a boilerplate string node (never the body)."""
    ancestors = [a for a in node.parents if a is not body]
    for anc in ancestors:
        if anc.name == "tr":
            return anc
    for anc in ancestors:
        if anc.name in _BLOCK:
            return anc
    return node.parent


def _drop_block(node: Any, body: Tag) -> None:
    el = _block_of(node, body)
    if el is None or el is body:
        if node.parent is not None:
            node.replace_with("")
    else:
        el.decompose()


def _feed_author(entry: dict[str, Any]) -> str:
    authors = entry.get("author") or []
    name = authors[0].get("name") if authors else None
    return name.get("$t", "") if isinstance(name, dict) else ""


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _credits_from_text(text: str) -> tuple[list[str], list[str]]:
    """(translators, editors) from header credit labels in a text fragment."""
    translators: list[str] = []
    editors: list[str] = []
    for role, name in _CREDIT_RE.findall(text or ""):
        name = name.strip(" .,-")
        if not name:
            continue
        target = translators if role.lower() in {"translator", "traslator"} else editors
        if name not in target:
            target.append(name)
    return translators, editors


def _author_from_flat(flat: str) -> str:
    m = re.search(
        r"\bAuthor(?!\s+Synopsis)(?:\s*:\s*|\s+)(.+?)(?=\s*(?:Author|Synopsis|Sypnosis"
        r"|Other Name|Alternate|Alternative|Genre|Tags|Translator"
        r"|Raw Link|NU Link|Raw Address|Status)\b|$)",
        flat,
        re.IGNORECASE,
    )
    if not m:
        return ""
    name = m.group(1).strip(" ,")
    # "Lin Yin [林音]" -> "Lin Yin": a trailing bracketed name is not kept
    # when an alphabetic name precedes it.
    name = re.sub(r"\s*\[[^\]]*\]\s*$", "", name).strip(" ,")
    return name


def _synopsis_from(lines: list[str], flat: str) -> str:
    for i, line in enumerate(lines):
        head = re.match(r"(?i)^(synopsis|sypnosis)\s*:?\s*(.*)$", line)
        if not head:
            continue
        syn = [head.group(2).strip()] if head.group(2).strip() else []
        for nxt in lines[i + 1 : i + 31]:
            if re.match(
                r"(?i)^(author|other name|alternate|genre|tags|translator"
                r"|chapter list|table of contents|raw link|nu link|status"
                r"|update|disclaimer|advance chapters on"
                r"|if you would like to support)\b",
                nxt,
            ):
                break
            # A "SYNOPSIS\n: value" intro puts the colon on its own line,
            # and dot/dash-only lines are separators: punctuation of the
            # label/page, not synopsis text.
            if re.fullmatch(r"[:：.\-–—]+\s*", nxt):
                continue
            syn.append(nxt)
        text = "\n".join(x for x in syn if x).strip()
        if text:
            return text
    m = re.search(
        r"(?:synopsis|sypnosis)\s*:\s*(.+?)(?=\s+(?:Author|Other Name"
        r"|Alternate|Genre|Tags|Translator|Raw Link|NU Link|Status"
        r"|Table of Contents|Chapter List|Update|Disclaimer"
        r"|Advance Chapters On|If you would like to support)\b|$)",
        flat,
        re.IGNORECASE,
    )
    return m.group(1).strip() if m else ""


class OtakuTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://otakutl.blogspot.com/"]
    language = "en"
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content, .prose"
    excluded_labels = BloggerLabelTemplate.excluded_labels | _GENRE_LABELS | _MISC_LABELS

    def initialize(self) -> None:
        super().initialize()
        self._kept_labels: list[str] | None = None
        self._raw_labels: list[str] | None = None
        self._summary_cache: dict[str, list[dict[str, Any]]] = {}

    def _raw_label_list(self) -> list[str]:
        if self._raw_labels is None:
            self._raw_labels = super().list_labels()
        return self._raw_labels

    def list_labels(self) -> list[str]:
        """Kept labels minus duplicate code aliases: a code label whose posts
        also carry a kept title label is the same novel as that label
        ("ECLTD" posts carry "EVERY CONFESSION LEADS TO DEATH")."""
        if self._kept_labels is None:
            raw = list(self._raw_label_list())
            self._kept_labels = [
                lab
                for lab in raw
                if not (
                    self.code_label_re
                    and self.code_label_re.match(lab.strip())
                    and self._sibling_title(lab, raw)
                )
            ]
        return list(self._kept_labels)

    # -- titles for opaque code labels --------------------------------- #

    def _sibling_title(self, label: str, candidates: list[str] | None = None) -> str:
        """A (non-code) title label carried by the code label's posts
        ("ECLTD" posts also carry "EVERY CONFESSION LEADS TO DEATH")."""
        kept = set(candidates if candidates is not None else self._raw_label_list())
        counts: Counter[str] = Counter()
        try:
            posts = self.label_posts(label)
        except Exception:
            return ""
        for e in posts:
            for c in e.get("category", []) or []:
                term = c.get("term", "")
                if (
                    term
                    and term != label
                    and term in kept
                    and not (self.code_label_re and self.code_label_re.match(term.strip()))
                ):
                    counts[term] += 1
        if not counts:
            return ""
        return max(counts, key=lambda t: (counts[t], len(t)))

    def _summary_entries(self, label: str) -> list[dict[str, Any]]:
        """All summary-feed entries for a label (cached per instance),
        stopping when a page adds no new links."""
        if label in self._summary_cache:
            return self._summary_cache[label]
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        start = 1
        try:
            for _ in range(10):
                data = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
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
                    if link and link not in seen:
                        seen.add(link)
                        entries.append(e)
                        new += 1
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
                start += len(batch)
                if not batch or new == 0 or (total and start > total):
                    break
        except Exception:
            entries = []
        self._summary_cache[label] = entries
        return entries

    @staticmethod
    def _entry_link(entry: dict[str, Any]) -> str:
        return next(
            (x["href"] for x in entry.get("link", []) or [] if x.get("rel") == "alternate"),
            "",
        )

    def _intro_entry(self, label: str, url: str | None = None) -> dict[str, Any] | None:
        """The label's intro-post feed entry: the one at ``url`` (a dropped
        chapter whose title is the novel's), else the oldest non-chapter
        entry (the ``_intro_title`` criteria)."""
        entries = self._summary_entries(label)
        if url:
            return next((e for e in entries if self._entry_link(e) == url), None)
        for e in entries[::-1]:
            raw = (e.get("title", {}).get("$t", "") or "").strip()
            clean = re.sub(r"^\[[^\]]+\]\s*", "", raw).strip()
            clean = re.sub(r"^\[[^\]]+\]\s*", "", clean).strip()
            if (
                len(clean.split()) < 3
                or clean.lower() == label.lower()
                or clean.lower() in _NON_TAG_LABELS
                or self.skip_title_re.search(raw)
                or re.search(r"\b(?:chapter|chap\.?|ch\.?)\s*\d", clean, re.IGNORECASE)
                or re.fullmatch(rf"{re.escape(label)}\s*\d+(?:\.\d+)?", clean, re.IGNORECASE)
            ):
                continue
            return e
        return None

    def _intro_title(self, label: str) -> str:
        """Title of the label's intro post (bracket tags such as "[BL]"
        stripped); "" when no intro entry qualifies."""
        entry = self._intro_entry(label)
        if entry is None:
            return ""
        raw = (entry.get("title", {}).get("$t", "") or "").strip()
        clean = re.sub(r"^\[[^\]]+\]\s*", "", raw).strip()
        return re.sub(r"^\[[^\]]+\]\s*", "", clean).strip()

    def label_title(self, label: str) -> str:
        if not (self.code_label_re and self.code_label_re.match(label.strip())):
            return super().label_title(label)
        # Sibling first: the template's post-title prefix for a code label
        # can be mangled ("Cannon Fodder Cheat System c179"), while the
        # title label the posts also carry is exact.
        sibling = self._sibling_title(label)
        if sibling:
            self._cache()["titles"][label] = sibling
            return sibling
        title = super().label_title(label)
        # The template's prefix for a code label may also be the code itself
        # (or a typo of it, or the code plus a number): not a real title.
        first_word = title.strip().split()[0] if title.strip() else ""
        bad = (
            title.lower() == label.lower()
            or first_word.lower() == label.lower()
            or (self.code_label_re and self.code_label_re.match(title.strip()))
            or re.search(r"\s+[cC]\d+(?:\.\d+)?\s*$", title.strip())
        )
        if not bad:
            return title
        found = self._intro_title(label)
        if found:
            self._cache()["titles"][label] = found
            return found
        cleaned = re.sub(r"\s+[cC]\d+(?:\.\d+)?\s*$", "", title.strip()).strip()
        if cleaned and cleaned.lower() != label.lower():
            self._cache()["titles"][label] = cleaned
            return cleaned
        return title

    # -- novel --------------------------------------------------------- #

    def _verified_page(self, label: str) -> str | None:
        """The label's ``/p/`` novel page, only when its slug or page title
        really matches the label (posts also link utility pages)."""
        try:
            slug = self.label_page_slug(label)
        except Exception:
            return None
        if not slug:
            return None
        want = " ".join(_words_ascii(label))
        title = self.pages().get(slug, "")
        stem = " ".join(_words_ascii(slug.removesuffix(".html").replace("-", " ")))
        if max(_ratio(want, stem), _ratio(want, " ".join(_words_ascii(title)))) >= 0.75:
            return slug
        return None

    def _apply_intro_post(
        self, novel: Novel, label: str, url: str, entry: dict[str, Any] | None
    ) -> None:
        """Author / synopsis / cover / status from the dropped intro post,
        filling only fields still empty (a verified ``/p/`` page below wins).
        Falls back to the feed entry's summary and thumbnail when the post
        page itself cannot be fetched."""
        body = None
        try:
            soup = self.raw_soup(url)
            body = soup.select_one(self.body_selector)
        except Exception:
            body = None
        if body is not None:
            flat = re.sub(r"\s+", " ", body.get_text(" ", strip=True))
            lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
            for img in body.find_all("img"):
                if (img.get("width") or "") == "32" or "google-drive" in (img.get("src") or ""):
                    continue
                if not novel.cover_url:
                    novel.cover_url = self.image_url(img)
                break
        elif entry is not None:
            summary = entry.get("summary", {}).get("$t", "") or ""
            frag = self.raw_make_soup(summary)
            flat = re.sub(r"\s+", " ", frag.get_text(" ", strip=True))
            lines = [x.strip() for x in frag.get_text("\n", strip=True).split("\n") if x.strip()]
            thumb = (entry.get("media$thumbnail") or {}).get("url") or ""
            if thumb and not novel.cover_url:
                novel.cover_url = re.sub(r"/s\d+(?:-[^/]+)?/", "/s1600/", thumb)
        else:
            return
        if not novel.author:
            author = _author_from_flat(flat)
            if author:
                novel.author = author
        if not novel.synopsis:
            synopsis = _synopsis_from(lines, flat)
            if synopsis:
                novel.synopsis = synopsis
        if novel.status is None:
            m = re.search(
                r"\bStatus\s*:\s*(ongoing|completed|complete|hiatus)\b",
                flat,
                re.IGNORECASE,
            )
            if m:
                word = m.group(1).lower()
                novel.status = (
                    NovelStatus.completed.value
                    if word.startswith("complet")
                    else NovelStatus.hiatus.value
                    if word == "hiatus"
                    else NovelStatus.ongoing.value
                )

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        prefixes = [p for p in (novel.title, label) if p]
        kept: list[Chapter] = []
        intro_url: str | None = None
        for c in novel.chapters:
            title = c.title.strip()
            for prefix in prefixes:
                m = re.match(
                    rf"(?i)^{re.escape(prefix)}(?=$|[\s:\-–—])\s*[-–—:]?\s*",
                    title,
                )
                if m and m.end() < len(title):
                    title = title[m.end() :].strip()
                    break
            # A typo'd code prefix ("ECLD CH 5: ...") matches neither the
            # title nor the label; strip any code-like token before a
            # chapter marker generically.
            title = re.sub(
                r"^[A-Z][A-Z0-9]{1,11}\s+(?=(?:CH|Chapter|Chap\.?|C\d)\b)",
                "",
                title.strip(),
            )
            c.title = re.sub(r"\s+", " ", title).strip()
            clean = re.sub(r"^\[[^\]]+\]\s*", "", c.title).strip()
            if clean.lower() in {novel.title.lower(), label.lower()}:
                intro_url = intro_url or c.url  # intro post, not a chapter
                continue
            kept.append(c)
        novel.chapters = kept
        for i, c in enumerate(novel.chapters, 1):
            c.id = i

        posts = self.label_posts(label)
        intro_entry = self._intro_entry(label, intro_url) if intro_url else None
        kept_labels = set(self.list_labels())
        cats: Counter[str] = Counter()
        for e in posts:
            for cat in e.get("category", []) or []:
                term = cat.get("term", "")
                if term:
                    cats[term] += 1
        if intro_entry is not None:
            for cat in intro_entry.get("category", []) or []:
                term = cat.get("term", "")
                if term:
                    cats[term] += 1
        # Raw labels (not just kept ones) are never tags: after dedup a code
        # alias such as "ECLTD" is no longer kept but is still not a tag.
        raw_labels = set(self._raw_label_list()) | {label, novel.title}
        novel.tags = [
            term
            for term, _ in cats.most_common()
            if term not in kept_labels
            and term not in raw_labels
            and term.lower() not in _NON_TAG_LABELS
        ]
        if "completed" in {t.lower() for t in cats}:
            novel.status = NovelStatus.completed.value
        authors: Counter[str] = Counter(
            name for name in (_feed_author(e) for e in posts) if name and name.lower() != "unknown"
        )
        # Header credits in the newest posts ("Translator: X", "Editor: Y").
        credit_translators: list[str] = []
        credit_editors: list[str] = []
        for e in posts:
            content = e.get("content", {}).get("$t", "") or ""
            if not content:
                continue
            head = self.raw_make_soup(content).get_text(" ", strip=True)[:800]
            trs, eds = _credits_from_text(head)
            for name in trs:
                if name.lower() not in {n.lower() for n in credit_translators}:
                    credit_translators.append(name)
            for name in eds:
                if name.lower() not in {n.lower() for n in credit_editors}:
                    credit_editors.append(name)
        novel.translators = [
            name for name in ([n for n, _ in authors.most_common()] + credit_translators) if name
        ]
        # Dedupe preserving order (feed author may repeat a credit name,
        # credits vary in case between chapters).
        seen_names: set[str] = set()
        deduped: list[str] = []
        for name in novel.translators:
            if name.lower() not in seen_names:
                seen_names.add(name.lower())
                deduped.append(name)
        novel.translators = deduped
        novel.editors = credit_editors

        if intro_url:
            self._apply_intro_post(novel, label, intro_url, intro_entry)

        slug = self._verified_page(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one(self.body_selector)
        if body is None:
            return
        flat = re.sub(r"\s+", " ", body.get_text(" ", strip=True))
        author = _author_from_flat(flat)
        if author:
            novel.author = author
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        synopsis = _synopsis_from(lines, flat)
        if synopsis:
            novel.synopsis = synopsis
        for img in body.find_all("img"):
            if (img.get("width") or "") == "32" or "google-drive" in (img.get("src") or ""):
                continue
            novel.cover_url = self.image_url(img)
            break

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for node in list(body.find_all(string=True)):
            if getattr(node, "parent", None) is None:
                continue
            txt = node.strip()
            if not txt:
                continue
            if _CREDIT_AT_START.match(txt):
                # Header credits packed at the start of the node; credits
                # sharing the node with the story are cut off at the last
                # credit, the remainder (after "----------") is kept.
                # Iterate: a credit packed against the previous name
                # ("Moonlight_revoltPR: ...") has no word boundary before it.
                remainder = txt
                while _CREDIT_AT_START.match(remainder):
                    credits = list(_CREDIT_RE.finditer(remainder))
                    if not credits:
                        break
                    remainder = remainder[credits[-1].end() :].lstrip(" \t-–—.…")
                if remainder != txt:
                    if remainder:
                        node.replace_with(remainder)
                    else:
                        node.replace_with("")
                    continue
            if any(p.match(txt) for p in _HEADER) or any(p.match(txt) for p in _DROP):
                _drop_block(node, body)
        for node in body.find_all(string=True):
            if getattr(node, "parent", None) is not None and _HEADING.match(node.strip() or ""):
                _drop_block(node, body)
                break
        # Footer truncation, but only in the body's later portion: the
        # support line also opens some chapters as a header banner, and
        # truncating there would empty the body. An early match is dropped
        # as a single block and the scan continues.
        nodes = [
            node for node in body.find_all(string=True) if getattr(node, "parent", None) is not None
        ]
        total = sum(len(node.strip() or "") for node in nodes)
        before = 0
        for node in nodes:
            if getattr(node, "parent", None) is None:
                continue
            txt = node.strip() or ""
            if _FOOTER_START.match(txt):
                block = _block_of(node, body)
                if before * 2 >= total and block is not None and block is not body:
                    elems = body.find_all(True)
                    try:
                        idx = elems.index(block)
                    except ValueError:
                        idx = -1
                    if idx >= 0:
                        for el in reversed(elems[idx:]):
                            el.decompose()
                        break
                _drop_block(node, body)
                continue
            before += len(txt)
        # A leading "----------" separator -- its own text node here, packed
        # after the credit line in the feed -- is not story text: strip it
        # from the first story node (later scene breaks stay).
        for node in body.find_all(string=True):
            if getattr(node, "parent", None) is None:
                continue
            txt = node.strip() or ""
            if not txt or _HEADING.match(txt):
                continue
            cleaned = re.sub(r"^[-–—]{2,}\s*", "", txt)
            if cleaned != txt:
                node.replace_with(cleaned)
            break
        chapter.body = self.cleaner.extract_contents(body)
