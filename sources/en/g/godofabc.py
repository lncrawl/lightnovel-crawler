"""godofabc.blogspot.com (flarewk's translations): English fan translations, Blogger.

Labels are novel titles (the "announcements" label is excluded by the
template). Post titles vary per novel ("RE:Yandere ch24", "Yandere
princesses ch1"): each is rewritten to "Chapter N" (+ subtitle). Non-chapter
posts (character introductions, translation notes, warnings) are dropped.
Each novel with a ``/p/`` page gives author, synopsis, genre, tags,
alternative titles and cover from its header fields. Chapters credit
"TL: flarewk" in a header line: the translator is recorded as metadata and
the repeated line is dropped from bodies (a later "TL: ..." note stays).
Navigation arrow images and the hidden cover block are removed.
"""

from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import logging
import re
from typing import Any

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)
_BLOCK = {"div", "p", "li", "tr", "td", "h1", "h2", "h3", "h4", "h5", "h6", "span", "b"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _drop_block(node: Any, body: Tag) -> None:
    el = getattr(node, "parent", None)
    while el is not None and el is not body and el.name not in _BLOCK:
        el = el.parent
    if el is None or el is body:
        if node.parent is not None:
            node.replace_with("")
    else:
        el.decompose()


def _feed_author(entry: dict[str, Any]) -> str:
    authors = entry.get("author") or []
    name = authors[0].get("name") if authors else None
    return name.get("$t", "") if isinstance(name, dict) else ""


_TAG_END = re.compile(
    r"(?i)^(?:synopsis|sypnosis|tl(?:'s)?\s+synopsis|tl thoughts|tl note"
    r"|translator notes?|tl comments?|table of contents|chapter list|chapters?"
    r"|something hilarious|extra tags|p/n\s*:|author(?:\s|$)|genre\s*:"
    r"|original synopsis|previous synopsis|volume\s+\d+\b|vol\s*\d+\b"
    r"|ch(?:apter)?\.?\s*\d+\s*[:\-]|\*tl)"
)
_ADULT_TOKENS = {"rape", "rpe", "porn", "p*rn", "shotacon", "sexual", "adult"}


def _norm(text: str) -> str:
    return " ".join(_words(text))


def _tags_from(lines: list[str]) -> list[str]:
    """Tags from the page's own tag-list structure: the lines after the
    Tags label up to the next field. Comma-separated lists split on commas
    (multi-word tags kept); a comma-less list is one tag per line, so
    multi-word tags are not shredded."""
    seg: list[str] = []
    for i, line in enumerate(lines):
        m = re.match(r"(?i)^(?:original\s+)?tags?\s*:?\s*(.*)$", line)
        if not m:
            continue
        rest = m.group(1).strip()
        if rest and rest != ":":
            seg.append(rest)
        for nxt in lines[i + 1 :]:
            tl = re.match(r"(?i)^tl tags\s*:?\s*(.*)$", nxt)
            if tl:
                if tl.group(1).strip():
                    seg.append(tl.group(1).strip())
                continue
            if _TAG_END.match(nxt):
                break
            seg.append(nxt)
        break
    clean = [
        s.strip() for s in seg if s.strip() and s.strip() not in {":", ","} and s.strip("—–- ")
    ]
    if any("," in s for s in clean):
        parts = [p.strip() for p in re.split(r"[,;]", " ".join(clean))]
    else:
        parts = clean
    tags: list[str] = []
    for part in parts:
        part = re.sub(
            r"\s+(?:Vol(?:ume)?\s*\d+\b.*|Ch(?:apter)?\.?\s*\d+\s*:.*)$",
            "",
            part.strip().rstrip("*"),
            flags=re.IGNORECASE,
        ).strip(" ,")
        if part:
            tags.append(part)
    # A part ending in '/' was split from its continuation ("OP/" +
    # "Unstoppable/Dense protag"); rejoin it with the next part.
    merged: list[str] = []
    for part in tags:
        if merged and merged[-1].endswith("/"):
            merged[-1] += part
        else:
            merged.append(part)
    return merged[:20]


def _is_adult_tag(tag: str) -> bool:
    # Word-part match only: "reverse-rpe" fires, "grape"/"developer" do not.
    return any(t in _ADULT_TOKENS for t in re.findall(r"[a-z][a-z\*]*", tag.lower()))


def _chapter_title(
    title: str, novel_title: str = "", label: str = ""
) -> tuple[str, int | None, bool]:
    """Any "<prefix> ch24"/"<prefix> Chapter 5: Sub"/"<prefix> v4c76" ->
    ("Chapter 24" (+ ": Sub"), volume, is_new). The novel name as prefix is
    ignored by the marker search; as the whole subtitle it is dropped.
    A "(new)" anywhere in the title (the remake series writes
    "Ch 1(new) - <novel title>") is kept in the title and flagged; a
    "- <novel title>" suffix right after it is dropped."""
    t = re.sub(r"^\[[^\]]+\]\s*", "", title.strip())
    is_new = False
    core = t
    m_new = re.search(r"\(new\)", t, re.IGNORECASE)
    if m_new:
        is_new = True
        after = t[m_new.end() :].strip(" -:–—")
        names = {_norm(n) for n in (novel_title, label) if n}
        if after and _norm(after) in names:
            core = t[: m_new.start()].rstrip()
        else:
            core = t[: m_new.start()] + t[m_new.end() :]
    vol: int | None = None
    m = re.search(
        r"(?i)\bv(?:ol(?:ume)?)?\.?\s*(\d+)\s*[-–—:]?\s*c(?:h(?:apter)?\.?)?"
        r"\s*(\d+(?:\.\d+)*)\b\s*(.*)$",
        core,
    )
    if m:
        vol = int(m.group(1))
        num, rest = m.group(2), m.group(3)
    else:
        m = re.search(
            r"\b(?:chapter|chap\.?|ch\.?)\s*(\d+(?:\.\d+)*)\b\s*(.*)$",
            core,
            re.IGNORECASE,
        )
        if not m:
            # "SS1" is a side story (that post's body opens "Side story
            # 1: ..."): returning that form drops the novel-name prefix
            # and lets the shared numbering parser assign kind=side.
            ss = re.search(r"\bss\s*(\d+(?:\.\d+)*)\s*$", core, re.IGNORECASE)
            if ss:
                side = f"Side Story {ss.group(1)}"
                return (side + " (new)" if is_new else side), None, is_new
            return t, None, is_new
        num, rest = m.group(1), m.group(2)
    new = f"Chapter {num}"
    rest = rest.strip(" -:–—")
    if re.fullmatch(r"\(c\d+\)", rest, re.IGNORECASE):
        rest = ""
    for name in (novel_title, label):
        if not name or not rest:
            continue
        if _norm(rest) == _norm(name):
            rest = ""
            break
        pref = re.match(rf"(?i)^{re.escape(name)}\s*[-–—:]\s*(.*)$", rest)
        if pref:
            rest = pref.group(1).strip(" -:–—")
            if _norm(rest) == _norm(name):
                rest = ""
    if rest:
        new += f": {rest}"
    if is_new:
        new += " (new)"
    return new, vol, is_new


class GodofabcCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://godofabc.blogspot.com/"]
    language = "en"
    skip_title_re = re.compile(
        r"^\s*(?:announcement|notice|index|table of contents|character introductions?"
        r"|character (?:settings|designs)|translation notes?|novel warning|warning"
        r"|disclaimer)\b"
        # Unanchored non-chapter posts ("Zhang Yu: Character Introduction",
        # "(Novel #2) ... sneak peek preview"), guarded so a numbered
        # chapter merely mentioning one of these words is not dropped.
        r"|^(?!.*(?:\b(?:chapter|chap\.?|ch\.?)\s*\d|\bv(?:ol(?:ume)?)?\.?\s*\d+\s*[-–—:]?\s*c(?:h(?:apter)?\.?)?\s*\d)).*(?:character\s+(?:introductions?|settings|designs)"
        r"|sneak\s+peek|preview|teaser|announcements?|novel\s*#\d+)\b"
        # A preview word BEFORE the first chapter marker is a preview post
        # trailing a real chapter number ("... sneak peek preview...
        # Chapter 16"); the tempered dot cannot step over a marker, so a
        # subtitle mentioning one after the marker ("ch6: A preview of
        # doom") is kept.
        r"|^(?:(?!(?:\b(?:chapter|chap\.?|ch\.?)\s*\d|\bv(?:ol(?:ume)?)?\.?\s*\d+\s*[-–—:]?\s*c(?:h(?:apter)?\.?)?\s*\d)).)*\b(?:sneak\s+peek|preview|teaser)\b",
        re.IGNORECASE,
    )

    def _page(self, label: str) -> str | None:
        """The label's ``/p/`` novel page, verified against the label (posts
        also link utility pages such as the site map)."""
        try:
            slug = self.label_page_slug(label)
        except LNException:
            return None
        if not slug:
            return None
        want = " ".join(_words(label))
        title = self.pages().get(slug, "")
        stem = " ".join(_words(slug.removesuffix(".html").replace("-", " ")))
        ratio = max(
            SequenceMatcher(None, want, stem).ratio(),
            SequenceMatcher(None, want, " ".join(_words(title))).ratio(),
        )
        return slug if ratio >= 0.7 else None

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        parsed: list[tuple[Chapter, int | None, bool]] = []
        for c in novel.chapters:
            title, vol, is_new = _chapter_title(c.title, novel.title, label)
            c.title = title
            parsed.append((c, vol, is_new))
        has_main = any(not is_new for _, _, is_new in parsed)
        has_new = any(is_new for _, _, is_new in parsed)
        main_vols = {v for _, v, is_new in parsed if v is not None and not is_new}
        new_vol = (max(main_vols, default=1) + 1) if has_main and has_new else None
        vol_titles: dict[int, str] = {}
        for c, vol, is_new in parsed:
            if is_new and new_vol is not None:
                c.volume = new_vol
                vol_titles[new_vol] = "New Series"
            elif vol is not None:
                c.volume = vol
                vol_titles[vol] = f"Volume {vol}"
            else:
                c.volume = 1
        vol_ids = sorted({c.volume for c in novel.chapters if c.volume})
        if len(vol_ids) > 1 or (vol_ids and vol_ids != [1]):
            novel.volumes = [Volume(id=v, title=vol_titles.get(v, f"Volume {v}")) for v in vol_ids]
        authors: Counter[str] = Counter(
            name
            for name in (_feed_author(e) for e in self.label_posts(label))
            if name and name.lower() != "unknown"
        )
        if authors:
            novel.translators = [authors.most_common(1)[0][0]]
        slug = self._page(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one(self.body_selector)
        if body is None:
            return
        flat = re.sub(r"\s+", " ", body.get_text(" ", strip=True))
        m = re.search(
            r"\bAuthor\s*:\s*(.+?)(?=\s+(?:Artist|Original|Origin|Site of origin"
            r"|Source|Type|Genre|Tags?|Description|Synopsis|Alternative|Alternate)\b|$)",
            flat,
            re.IGNORECASE,
        )
        if m:
            name = re.sub(r"\s*\(.*?\)\s*$", "", m.group(1)).strip(" ,")
            if name:
                novel.author = name
        m = re.search(
            r"\bGenre\s*:\s*(.+?)(?=\s+(?:Tags?\b|Original Tags?\b|Synopsis\b|Author\b"
            r"|Description\b|(?:Alternate|Alternative)\s+(?:Names?|Titles?)\s*:)|$)",
            flat,
            re.IGNORECASE,
        )
        if m:
            novel.genres = [p.strip() for p in re.split(r"[,;]", m.group(1)) if p.strip()]
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        novel.tags = _tags_from(lines)
        if any(_is_adult_tag(t) for t in (*novel.tags, *novel.genres)):
            novel.is_adult = True
        alts: list[str] = []
        m = re.search(
            r"\b(?:Alternative Title|Alternate Names?|Alternative Names?)\s*:\s*(.+?)"
            r"(?=\s+(?:Last updated|Author Synopsis|Synopsis|Genre|Tags?|Type|Origin)\b|$)",
            flat,
            re.IGNORECASE,
        )
        if m:
            for idx, part in enumerate(re.split(r"[;/]", m.group(1))):
                part = re.sub(r"\s*\([^()]*\)\s*$", "", part.strip(" ,<>《》")).strip()
                # Segments after ';' are comma lists; the first segment may
                # be one title containing commas.
                subs = part.split(",") if idx > 0 else [part]
                for sub in subs:
                    sub = re.sub(r"\s*\([^()]*\)\s*$", "", sub.strip(" ,<>《》")).strip()
                    if sub:
                        alts.append(sub)
        m = re.search(
            r"\bName\s*:\s*(.+?)(?=\s+(?:Author|Original|Origin|Type)\b|$)",
            flat,
            re.IGNORECASE,
        )
        if m:
            val = m.group(1).strip()
            inner = re.search(r"\(([^()]*)\)\s*$", val)
            if inner:
                before = val[: inner.start()].strip()
                content = inner.group(1).strip()
                # Only a parenthetical English title following the novel
                # title itself; counts/dates ("580858 words, last updt ...")
                # and non-English original names never qualify.
                names = {_norm(novel.title), _norm(label)}
                if (
                    _norm(before) in names
                    and content
                    and len(content.split()) >= 2
                    and not re.search(r"\d", content)
                    and not re.search(r"(?i)\b(words|updt|updated|last)\b", content)
                ):
                    alts.append(content)
        novel.alternative_titles = [
            a
            for a in dict.fromkeys(alts)
            if a.lower() != novel.title.lower() and a.lower() != label.lower()
        ]
        m = re.search(
            r"\b(?:Original Synopsis(?:\s*\(new\))?|Author'?s Synopsis|Author Synopsis"
            r"|Synopsis|Description)\s*:\s*(.+?)(?=\s+(?:Original Tags?\b|Tags?\b|Genre\b"
            r"|Translator notes?\b|TL comments?\b|Table of Contents\b|Previous Synopsis\b"
            r"|Original Synopsis \d\b|Something hilarious\b|TL Note\s*:|TL Synopsis\s*:"
            r"|TL Thoughts\s*:|TL'?s Synopsis\s*:|P/N\s*:|Extra tags\b|TL Tags\s*:"
            r"|Volume\s+\d+\b)|$)",
            flat,
            re.IGNORECASE,
        )
        if m and m.group(1).strip():
            novel.synopsis = m.group(1).strip()
        img = body.find("img")
        if img:
            novel.cover_url = self.image_url(img)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for el in body.select("div.hidepic"):
            el.decompose()
        for img in body.find_all("img"):
            src = str(img.get("src") or "").lower()
            if "arrow" in src or "toc" in src:
                (img.find_parent("a") or img).decompose()
        for node in list(body.find_all(string=True)):
            if getattr(node, "parent", None) is None:
                continue
            txt = node.strip()
            if not txt:
                continue
            if re.fullmatch(r"TL\s*:\s*\S+", txt, re.IGNORECASE):
                node.replace_with("")
            elif len(txt) < 120 and re.match(
                r"^Chapter\s+\d+(?:\.\d+)?\s*[:\-]", txt, re.IGNORECASE
            ):
                _drop_block(node, body)
        chapter.body = self.cleaner.extract_contents(body)
        return
