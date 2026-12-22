"""dreamsyoumakewhenyouareawake.blogspot.com ("Every book is a door to a
whole new world") — English fan translations on Blogger, dormant since 2022.

The blog has no labels and no static pages, so the catalog comes from the
posts themselves: the full-content posts feed is walked once and grouped by
the title prefix before a chapter tail ("<Title> - Chapter N", "CHAPTER N",
"<Title> - Prologue"). A prefix with at least two numbered chapter posts is
a novel. Chapters whose feed body is under 200 words are pointer/image
stubs (a closing post that announces a move off-site), not chapters, and
are dropped; chapters hosted off-site are not read.

Landing posts carry the metadata: an "- Introduction" post, a post titled
exactly like the novel, or a suffix-less post whose title is named in a
cluster's first chapter. Their labelled lines give the English title,
original-language name, original author, publisher and description, and
their first image (else the first chapter's first image) is the cover.
Novels without a landing post have no author or synopsis on the site; only
the cover is taken from their chapters. A novel's URL is its first chapter
(any chapter or landing URL also resolves to it); there is no per-query
request in search/browse, which run over the catalog.

Mixed catalog, judged per novel: the home page says the translator often
uses Google/Papago translation websites as an aid, while two novels say in
their first chapter's translator note that they were MTL'd from the
beginning. Those novels are flagged ``is_mtl`` (from that generic claim,
never a list) and kept out of search/browse but readable by direct URL;
the other novels' chapters carry named translator/proofreader credits and
translator's notes and are kept as human translations. No locked-chapter
signal was found in the full feed: every numbered post but the pointer
stub above is a full free chapter. Chapter bodies drop credit lines,
Discord invite lines and the trailing PREV/TOC/NEXT navigation.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
import time
from typing import Any
import unicodedata
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

DISCLOSURE_RE = re.compile(
    r"\b(?:is|was|will be)\s+(?:an?\s+)?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    r"(?!\s+(?:fans?|readers?|lovers?)\b)"
    r"|(?<!\bnot )(?<!\bno )(?<!\bnot an )\bedited[- ]MTL\b",
    re.IGNORECASE,
)

_MAX_FEED_PAGES = 10
_CACHE_TTL = 12 * 3600  # seconds, mirrors the template cache TTL
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/[^/]+\.html$")
#: "<Prefix> - Chapter 1 Part 2" / "<Prefix> CHAPTER 1" / "<Prefix> - Introduction"
_TAIL_RE = re.compile(
    r"^(?P<prefix>.+?)(?:\s*(?:[-–—:]\s*)?\s+|\s*[-–—:]\s*)"
    r"(?P<suffix>(?:chapter|chap\.?|ch\.?|prologue|epilogue|introduction)\b.*)$",
    re.IGNORECASE,
)
_CHAPTER_SUFFIX_RE = re.compile(r"\b(?:chapter|chap\.?|ch\.?|prologue|epilogue)\b", re.IGNORECASE)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_PART_RE = re.compile(r"\bpart\s*(\d+)", re.IGNORECASE)
#: the shared disclosure regex (with its negation/plural guards) plus
#: first-person claims in a translator's note that this novel was MTL'd
#: ("I started MTL'ng it", "the MTL's I'm doing", "continue MTL'ng")
_MTL_RE = re.compile(
    DISCLOSURE_RE.pattern
    + r"|\bI\b[^.!?\n]{0,40}?\bMTL(?:'s|’s|'ng|’ng)\b"
    + r"|\bMTL(?:'s|’s)\s+I(?:'m| am)\b"
    + r"|\bcontinue\s+MTL['’]ng\b",
    re.IGNORECASE,
)
#: stub text served instead of a locked chapter's body, up front only
_STUB_RE = re.compile(
    r"login to buy access|buy access to this (?:chapter|content)"
    r"|insufficient coins?|not enough coins?|this chapter is locked"
    r"|get instant access"
    r"|\bunlock\b[^.!?\n]{0,50}\b(?:early access|patreon|ko-?fi)\b",
    re.IGNORECASE,
)
#: a whole short credit element; an optional stray leading token merged
#: into the element ("T Translator: Mae") does not defeat it
_CREDIT_RE = re.compile(
    r"^(?:[A-Za-z][\w.'’-]*\s+)?(?:(?:translator|proofreader|pr)\s*:\s*"
    r"(?:[A-Za-z][\w.'’-]*\s*){1,3}){1,3}$",
    re.IGNORECASE,
)
_DISCORD_RE = re.compile(r"discord\.gg|join the discord server", re.IGNORECASE)
_NAV_WORDS = {
    "back",
    "contents",
    "end",
    "main",
    "next",
    "of",
    "page",
    "prev",
    "previous",
    "table",
    "toc",
}
_FIELD_KINDS = {
    "english name": "english",
    "english title": "english",
    "korean name": "alt",
    "korean title": "alt",
    "original name": "alt",
    "other name": "alt",
    "original web novel by": "author",
    "novel by": "author",
    "original author": "author",
    "author": "author",
    "publisher": "publisher",
    "translator": "translator",
    "raw": "ignore",
    "raw link": "ignore",
    "nu link": "ignore",
    "mangadex link": "ignore",
    "year": "ignore",
    "novel uptades": "ignore",
    "novel updates": "ignore",
}
#: a lone chapter-list line at the end of a landing post
_CHAPTER_LIST_RE = re.compile(
    r"(?:prologue|epilogue|chapter\s+\d+(?:\s*[-–]\s*\d+)?(?:\s*[-–]\s*end)?)",
    re.IGNORECASE,
)
_NOTES_RE = re.compile(r"^.+?['’]s\s+(?:notes|corner)\b", re.IGNORECASE)

_POSTS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", (text or "").lower().replace("’", "'"))
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", folded)


def _has_phrase(words: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(words[i : i + n] == phrase for i in range(len(words) - n + 1))


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _split_title(title: str) -> tuple[str, str]:
    """(novel prefix, chapter suffix) of a post title; a landing post
    (exact title or "- Introduction") has an empty chapter suffix."""
    m = _TAIL_RE.match((title or "").strip())
    if not m:
        return (title or "").strip(), ""
    return m.group("prefix").strip(" -–—:"), m.group("suffix").strip()


def _suffix_sort(suffix: str) -> tuple[int, int, int]:
    """Reading-order key: prologue, then numbered chapters by number and
    part, then epilogue."""
    low = suffix.lower()
    if low.startswith("prologue"):
        return (0, 0, 0)
    if low.startswith("epilogue"):
        return (2, 0, 0)
    m = _NUM_RE.search(suffix)
    part = _PART_RE.search(suffix)
    return (
        1,
        int(float(m.group())) if m else 0,
        int(part.group(1)) if part else 0,
    )


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split()).strip(" -–—:")
    if name.isupper() and len(name) > 1:
        name = name.capitalize()
    return name


def _credit_names(lines: list[str], label: str) -> list[str]:
    """Translator/proofreader names credited in a post's lines."""
    out: list[str] = []
    pattern = re.compile(rf"^(?:{label})\s*:\s*(.*)$", re.IGNORECASE)
    for i, line in enumerate(lines):
        m = pattern.match(line)
        if not m:
            continue
        value = m.group(1).strip()
        if not value and i + 1 < len(lines):
            value = lines[i + 1].strip()
        value = re.split(r"\s+(?:Translator|Proofreader|PR)\s*:", value)[0].strip()
        value = value.strip(" -–—:")
        if value and len(value) <= 40 and "http" not in value.lower():
            cleaned = _clean_name(value)
            if cleaned and cleaned.lower() not in {n.lower() for n in out}:
                out.append(cleaned)
    return out


def _is_nav_text(text: str) -> bool:
    words = [w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 1]
    return bool(words) and all(w in _NAV_WORDS for w in words)


def _landing_extras(content: str) -> dict[str, Any]:
    """Labelled fields and description of a landing post: English Name /
    Original Name / Original Web Novel by / Publisher / Translator lines
    before a DESCRIPTION heading, the description prose after it (until
    translator's notes or the chapter list)."""
    soup = BeautifulSoup(content, "html.parser") if content else None
    fields: dict[str, Any] = {"english": "", "alt": [], "author": "", "publisher": ""}
    if soup is None:
        return fields
    for bad in soup.find_all(["script", "style"]):
        bad.decompose()
    lines = [" ".join(line.split()) for line in soup.get_text("\n").split("\n") if line.strip()]
    synopsis: list[str] = []
    current: str | None = None
    buf = ""
    in_desc = False
    pending_translator = False

    def flush() -> None:
        nonlocal buf
        if buf:
            synopsis.append(buf)
            buf = ""

    def store(key: str, value: str) -> None:
        value = " ".join(value.split()).strip()
        if not value:
            return
        if key == "alt":
            if value not in fields["alt"]:
                fields["alt"].append(value)
        elif key == "translator":
            if value and len(value) <= 40 and "http" not in value.lower():
                fields["translator"] = _clean_name(value)
        elif not fields.get(key):
            fields[key] = value

    for line in lines:
        if pending_translator:
            store("translator", line)
            break
        if in_desc and re.fullmatch(r"\(?\s*notes\s*:?", line, re.IGNORECASE):
            buf = buf.rstrip().rstrip("(").strip()
            flush()
            break
        if in_desc and line == "(":
            continue
        notes = re.search(r"\(\s*Notes\s*:", line, re.IGNORECASE)
        if notes and in_desc:
            head = line[: notes.start()].strip()
            if head and head != "(":
                if buf and buf[-1] in '.!?…"”':
                    flush()
                buf = f"{buf} {head}".strip() if buf else head
            flush()
            break
        if _NOTES_RE.match(line) or re.match(r"^translator['’]s notes\b", line, re.IGNORECASE):
            if current:
                store(current, buf)
            flush()
            break
        if line.rstrip(":").strip().lower() == "description":
            if current:
                store(current, buf)
                current, buf = None, ""
            in_desc = True
            continue
        m = re.match(r"^([A-Za-z][A-Za-z ]{1,30}?)\s*:\s*(.*)$", line)
        label_kind: str | None = None
        label_value = ""
        if m:
            label_kind = _FIELD_KINDS.get(m.group(1).strip().lower())
            label_value = m.group(2).strip()
        if in_desc:
            if label_kind == "translator":
                if label_value:
                    store("translator", label_value)
                else:
                    pending_translator = True
                flush()
                if label_value:
                    break
                continue
            if re.match(r"^(?:table of contents|toc)\b", line, re.IGNORECASE):
                break
            if _CHAPTER_LIST_RE.fullmatch(line):
                break
            text = line[1:].strip() if line.startswith(":") else line
            if buf and buf[-1] in '.!?…"”':
                flush()
            buf = f"{buf} {text}".strip() if buf else text
            continue
        if label_kind is not None:
            if current:
                store(current, buf)
            if label_kind == "ignore":
                current, buf = None, ""
            else:
                current, buf = label_kind, label_value
            continue
        if line.lower() == "introduction":
            continue
        if current:
            buf = f"{buf} {line}".strip() if buf else line
    else:
        if current:
            store(current, buf)
    flush()
    if synopsis:
        fields["synopsis"] = "\n".join(synopsis)
    return fields


def _clean_author(author: str) -> str:
    """Original author line: drop a trailing original-script name after a
    dash, and join several authors with ", "."""
    text = re.sub(r"\s+-\s+[^\x00-\x7f]+.*$", "", author or "").strip()
    parts = [p.strip() for p in re.split(r"\s*&\s*", text) if p.strip()]
    return ", ".join(parts)


class DreamsYouMakeWhenYouAreAwakeCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://dreamsyoumakewhenyouareawake.blogspot.com/"]
    language = "en"

    locked_re = re.compile(
        r"get instant access to all chapters|this chapter is locked"
        r"|login to buy access|buy access to this (?:chapter|content)"
        r"|insufficient coins?",
        re.IGNORECASE,
    )

    # -- feed ---------------------------------------------------------- #

    def _canonical_post_url(self, url: str) -> str | None:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if not host.endswith("blogspot.com") and not host.endswith("blogspot.my"):
            return None
        if not _POST_PATH_RE.match(parsed.path):
            return None
        return f"{self.home_url.rstrip('/')}{parsed.path}"

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, normalized (title, canonical URL, published, word
        count, first image, MTL claim, credited names, head words; full
        content only for landing candidates), from the full-content feed
        walked by start-index and cached. A walk that stops at the page
        cap short of the feed total is returned but never cached (never a
        partial catalog)."""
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
                title = e.get("title", {}).get("$t", "").strip()
                content = e.get("content", {}).get("$t", "") or ""
                soup = self.raw_make_soup(content)
                for bad in soup.find_all(["script", "style"]):
                    bad.decompose()
                text = soup.get_text(" ")
                lines = [
                    " ".join(line.split())
                    for line in soup.get_text("\n").split("\n")
                    if line.strip()
                ]
                img = soup.find("img")
                cover = self.image_url(img) if img is not None else None
                _prefix, suffix = _split_title(title)
                is_landing = not suffix or suffix.lower().startswith("introduction")
                posts.append(
                    {
                        "title": title,
                        "url": url,
                        "published": e.get("published", {}).get("$t", ""),
                        "words": len(text.split()),
                        "cover": cover,
                        "mtl": bool(_MTL_RE.search(text)),
                        "translators": _credit_names(lines, r"Translator"),
                        "proofreaders": _credit_names(lines, r"Proofreader|PR"),
                        "head_words": _words(text)[:200],
                        "content": content if is_landing else "",
                    }
                )
            start += len(batch)
            if not batch or (total and len(seen) >= total):
                complete = True
                break
            if new == 0:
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

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[dict[str, Any]]:
        """Catalog entries grouped by title prefix: at least two numbered
        chapter posts, chapters of at least 200 words, a landing post when
        the site has one (introduction, exact title, or a suffix-less post
        named in the first chapter). MTL-claiming novels carry the flag."""
        cached = _CATALOG_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _CACHE_TTL:
            return cached[1]
        posts = self._all_posts()
        cached_posts = _POSTS_CACHE.get(self.home_url)
        complete_posts = cached_posts is not None and time.time() - cached_posts[0] <= _CACHE_TTL
        clusters: dict[tuple[str, ...], dict[str, Any]] = {}
        introductions: dict[tuple[str, ...], dict[str, Any]] = {}
        bare: list[dict[str, Any]] = []
        for post in posts:
            prefix, suffix = _split_title(str(post["title"]))
            key = tuple(_words(prefix))
            if not suffix:
                bare.append(post)
            elif suffix.lower().startswith("introduction"):
                introductions.setdefault(key, post)
            elif _CHAPTER_SUFFIX_RE.search(suffix):
                if int(post["words"]) < 200:
                    continue  # pointer/image stub, not a chapter
                cluster = clusters.setdefault(key, {"prefixes": Counter(), "chapters": []})
                cluster["prefixes"][" ".join(prefix.split()).strip(" -–—:")] += 1
                cluster["chapters"].append({**post, "suffix": suffix})
        entries: list[dict[str, Any]] = []
        claimed_bare: set[str] = set()
        for key, cluster in clusters.items():
            chapters = sorted(
                cluster["chapters"],
                key=lambda p: (_suffix_sort(str(p["suffix"])), str(p["published"])),
            )
            numbered = [p for p in chapters if _NUM_RE.search(str(p["suffix"]))]
            if len(numbered) < 2:
                continue
            landing = introductions.get(key)
            if landing is None:
                landing = next(
                    (p for p in bare if tuple(_words(str(p["title"]))) == key),
                    None,
                )
            if landing is None and chapters:
                head = list(chapters[0]["head_words"])
                landing = next(
                    (
                        p
                        for p in bare
                        if str(p["url"]) not in claimed_bare
                        and _has_phrase(head, _words(str(p["title"])))
                    ),
                    None,
                )
            if landing is not None:
                claimed_bare.add(str(landing["url"]))
            extras = (
                _landing_extras(str(landing["content"]))
                if landing is not None
                else {"english": "", "alt": [], "author": "", "publisher": ""}
            )
            display = cluster["prefixes"].most_common(1)[0][0]
            english = str(extras.get("english") or "")
            title = english if english and tuple(_words(english)) != key else display
            translators: list[str] = []
            proofreaders: list[str] = []
            for post in sorted(
                chapters + ([landing] if landing else []),
                key=lambda p: str(p["published"]),
            ):
                for name in post["translators"]:
                    if name.lower() not in {n.lower() for n in translators}:
                        translators.append(name)
                for name in post["proofreaders"]:
                    if name.lower() not in {n.lower() for n in proofreaders}:
                        proofreaders.append(name)
            if extras.get("translator") and str(extras["translator"]).lower() not in {
                n.lower() for n in translators
            }:
                translators.insert(0, str(extras["translator"]))
            entries.append(
                {
                    "title": title,
                    "prefix": display,
                    "url": str(chapters[0]["url"]),
                    "landing_url": str(landing["url"]) if landing else None,
                    "cover": (landing["cover"] if landing else None) or chapters[0]["cover"],
                    "chapters": chapters,
                    "landing": extras,
                    "mtl": any(bool(p["mtl"]) for p in chapters + ([landing] if landing else [])),
                    "translators": translators,
                    "proofreaders": proofreaders,
                    "published": str(chapters[0]["published"]),
                }
            )
        entries.sort(key=lambda e: (str(e["published"]), str(e["title"])))
        if entries and complete_posts:
            _CATALOG_CACHE[self.home_url] = (time.time(), entries)
        return entries

    def _catalog_entry(self) -> dict[str, Any]:
        path = urlparse(self.novel_url).path.rstrip("/")
        for entry in self._catalog():
            urls = [str(entry["url"]), str(entry["landing_url"] or "")]
            urls.extend(str(p["url"]) for p in entry["chapters"])
            if any(urlparse(u).path.rstrip("/") == path for u in urls if u):
                return entry
        raise LNException(f"Novel not in catalog: {self.novel_url}")

    def search(self, query: str) -> list[SearchResult]:
        """No per-query request: match the catalog on the query,
        MTL-flagged novels filtered out."""
        words = query.lower().split()
        if not words:
            return []
        results = []
        for entry in self._catalog():
            if entry["mtl"]:
                continue
            haystack = " ".join(
                [
                    str(entry["title"]),
                    str(entry.get("prefix") or ""),
                    *(str(alt) for alt in entry["landing"].get("alt") or []),
                ]
            ).lower()
            if all(w in haystack for w in words):
                results.append(
                    SearchResult(title=entry["title"], url=entry["url"], cover=entry["cover"])
                )
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        entry = self._catalog_entry()
        novel.title = str(entry["title"])
        novel.status = NovelStatus.unknown.value  # the site states no status
        if entry["mtl"]:
            novel.is_mtl = True
        if entry["cover"]:
            novel.cover_url = str(entry["cover"])
        novel.translators = list(entry["translators"])
        novel.editors = list(entry["proofreaders"])
        extras = entry["landing"]
        author = _clean_author(str(extras.get("author") or ""))
        if author:
            novel.author = author
        if extras.get("publisher"):
            novel.original_publisher = str(extras["publisher"])
        for alt in extras.get("alt") or []:
            if alt and _words(str(alt)) != _words(novel.title):
                novel.alternative_titles.append(str(alt))
        if extras.get("synopsis"):
            novel.synopsis = str(extras["synopsis"])
        for post in entry["chapters"]:
            suffix = str(post["suffix"]).strip()
            low = suffix.lower()
            kind = "main"
            if low.startswith("prologue"):
                kind = "prologue"
            elif low.startswith("epilogue"):
                kind = "epilogue"
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=suffix,
                    url=str(post["url"]),
                    volume=1,
                    kind=kind,
                )
            )
        if not novel.chapters:
            raise LNException(f"No chapter posts for {self.novel_url}")
        novel.volumes = [Volume(id=1)]
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for bad in body.find_all(["script", "style"]):
            bad.decompose()
        text = body.get_text(" ", strip=True)
        if (self.locked_re and self.locked_re.search(text)) or _STUB_RE.search(text[:500]):
            raise LNException(f"Locked chapter: {chapter.url}")
        blocks = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "div", "span", "li"]
        # A leading chapter heading that repeats the chapter title. Skip
        # wrapper elements holding other blocks (a div/span around the
        # whole post) and examine the first real block inside them:
        # nested spans are inline, wrappers hold p/div/li/h* descendants.
        for el in body.find_all(blocks):
            head = el.get_text(" ", strip=True)
            if not head:
                continue
            if el.find(["p", "h1", "h2", "h3", "h4", "h5", "h6", "div", "li"]):
                continue
            if len(head) <= 80 and (
                head.casefold() == chapter.title.casefold()
                or re.match(
                    r"^(?:[A-Za-z'’.-]+\s+)*"
                    r"(?:chapter|chap\.?|ch\.?)\s+(?:\d+|one|two|three|four"
                    r"|five|six|seven|eight|nine|ten)\b",
                    head,
                    re.IGNORECASE,
                )
            ):
                el.decompose()
            break
        for el in list(body.find_all(blocks)):
            el_text = el.get_text(" ", strip=True)
            if not el_text or len(el_text) > 250:
                continue
            if (
                (len(el_text) <= 120 and _CREDIT_RE.match(el_text))
                or _is_nav_text(el_text)
                or _DISCORD_RE.search(el_text)
            ):
                el.decompose()
        result = self.cleaner.extract_contents(body)
        if not re.sub(r"<[^>]+>", " ", result).strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        chapter.body = result
        return
