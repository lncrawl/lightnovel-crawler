"""www.lupus-sensei.com (Lupus-sensei Translations) — English fan
translations, Blogger.

Hosts: the blog lives on the Blogger blog ``isekaimynoghra.blogspot.com``
behind the custom domain ``www.lupus-sensei.com``. Through the crawler
scraper all three hosts (blogspot, ``www`` apex, bare apex) answer 200,
redirect to ``www.lupus-sensei.com`` and serve the full page; the
canonical link tags point at the ``www`` host. ``base_url`` therefore
leads with the canonical host and ``initialize`` forces it, so a pasted
blogspot/apex URL never steers feed requests to a redirect host.

Catalog: the static-pages feed. A novel page is a page whose feed title
ends in "Chapter List" (title kept without the suffix) and whose content
links at least one dated chapter post — the master "Chapter List" page
and the utility/character pages fall out on those two rules. Novel
metadata is read from the novel page itself (cover from the feed
content, an optional parenthetical original title, synopsis prose
before the TOC; two novels keep their synopsis in a linked "Synopsis"
post). The pages name no original author and carry no status or tags,
so those stay empty/unknown; the feed author ("Lupus-sensei") is the
translator.

Chapter list: the novel pages' TOCs are stale — several novels stopped
linking new posts (Infinite Gacha's TOC ends at vol. 5 ep. 15 while its
posts run to ep. 30; the Female Knight TOC lists 4 of 28 episodes) and
one TOC links another novel's posts. The posts summary feed is the
complete, current list, so chapters come from it, assigned to novels
without hardcoding any slug: templates are learned from the TOCs
(slug digit runs generalized, each template owned by the novel whose
TOC uses it most; a post linked from exactly one TOC belongs to that
novel — this also resolves a slug template shared by two novels).
Within a volume, chapters sort by the number their title states, then
publication date. "Chapter N: ..." TOC headings (Infinite Gacha,
Mynoghra) become volumes; a feed-only post joins a volume by its TOC
heading, by an unlinked TOC episode entry, by the digit in its slug
that tracks the heading number in the TOC, or by a "Ch N" title
segment. Chapter titles are the post titles with the series prefix
stripped generically (the novel's own title, or any "<prefix>:" before
a chapter marker; a "Ch N –" volume segment before an "Ep" number is
dropped so the episode number parses).

Bodies are ``div.post-body``. The late-2023 posts end with a long
donation-promotion block (price list, Ko-Fi/PayPal/Patreon appeals,
social links) which is cut from the first promo block in the latter
part of the post on; earlier and
2026 posts have no such tail. Chapters beyond the posted ones
(Mynoghra ep. 58+, sold as donation PDFs) are not published on the
site — no chapter URL exists for them, so nothing locked is listed.
Every posted chapter sampled (2020-2026, several novels, first and
last) is free full text from the human translator, with no MTL
markers; ``has_mtl`` stays False. Chapters hosted off-site are not
read (none seen: every post is on this blog).
"""

from collections import Counter, defaultdict
from decimal import Decimal
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
import unicodedata
from urllib.parse import urljoin, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

_SITE = "https://www.lupus-sensei.com/"


def _collapse_spaces(text: Optional[str]) -> str:
    return " ".join((text or "").split())


def _title_number(title: Optional[str]) -> Optional[Decimal]:
    text = unicodedata.normalize("NFKC", title or "").strip()
    if re.match(r"(?i)^(?:prologue|epilogue|extra|side\s*story|interlude|afterword)\b", text):
        return None
    m = re.search(r"\d+(?:\.\d+)?", text)
    return Decimal(m.group(0)) if m else None


logger = logging.getLogger(__name__)

_FEED_PAGE_SIZE = 150
_MAX_PAGES_FEED_PAGES = 10
_MAX_POSTS_FEED_PAGES = 30

_PAGE_TITLE_RE = re.compile(r"^(.*?)\s*-?\s*Chapter List$", re.IGNORECASE)
_DATE_PATH_RE = re.compile(r"^/\d{4}/\d{2}/[^/]+\.html$")
_HEADING_RE = re.compile(r"^chapter\s+(\d+)\s*(?::\s*(.*))?$", re.IGNORECASE)
_EP_TEXT_RE = re.compile(r"^(?:ep|episode|c)\s*\.?\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
# TOC anchors/post titles that are site furniture, never chapters.
_EXCLUDED_ANCHOR_RE = re.compile(r"^(?:synopsis|spoilers?)\b", re.IGNORECASE)
_EXCLUDED_POST_RE = re.compile(
    r"\b(?:spoilers?|synopsis|gallery|announcement)\b"
    r"|\b(?:chapter|video) list\b|\bnow available\b",
    re.IGNORECASE,
)
# Titles that look like numbered chapters (for the orphan warning).
_CHAPTER_LIKE_RE = re.compile(r"\b(?:episode|ep|chapter)\s*\.?\s*\d|\bC\s?\d", re.IGNORECASE)
# The donation-promotion tail of the late-2023 posts.
_PROMO_RE = re.compile(
    r"\*\*\*NEW\b.*\bIMAGE GALLERY\b"
    r"|is having a promotion"
    r"|ways to support my work"
    r"|disable adblock",
    re.IGNORECASE,
)
_LOCKED_RE = re.compile(
    r"this chapter is locked|share to (?:unlock|read)"
    r"|get instant access to all chapters",
    re.IGNORECASE,
)
_SEPARATOR_RE = re.compile(r"^[-=—–_*~#\s]{3,}$")


def _alt_link(entry: Dict[str, Any]) -> Optional[str]:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _slug(url: str) -> str:
    """Post/page slug filename without ``.html`` (and without stray dots)."""
    name = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    return name.removesuffix(".html").rstrip(".")


def _template(slug: str) -> str:
    """Slug with every digit run generalized ("ig-c5e30" -> "ig-c#e#")."""
    return re.sub(r"\d+", "#", slug)


def _clean_heading(text: str) -> str:
    cleaned = re.sub(r"\s+:\s*", ": ", _collapse_spaces(text))
    cleaned = re.sub(r":\s*$", "", cleaned)
    if ":" in cleaned:
        cleaned = re.sub(r"\s+Chapter$", "", cleaned, flags=re.IGNORECASE)
    return cleaned


def _clean_chapter_title(title: str, novel_title: str) -> str:
    """Post title reduced to the chapter's own title (see module docstring)."""
    text = _collapse_spaces(title)
    name = _collapse_spaces(novel_title)
    if name:
        lowered, wanted = text.lower(), name.lower()
        if lowered.endswith(wanted) and len(text) > len(name):
            text = text[: len(text) - len(name)].rstrip(" :：-–—.").strip()
        lowered = text.lower()
        if lowered.startswith(wanted):
            rest = text[len(name) :].lstrip(" :：-–—~").strip()
            if rest:
                text = rest
    match = re.match(
        r"^[^:：]{1,80}[:：]\s*((?:episode|ep|chapter|ch)\b|C\s?\d)",
        text,
        re.IGNORECASE,
    )
    if match:
        text = text[match.start(1) :]
    match = re.match(r"^.+?\s*~\s*C\s*(\d+(?:\.\d+)?)(?:\s*[:：-]?\s*(.+))?$", text, re.IGNORECASE)
    if match:
        suffix = f": {match.group(2)}" if match.group(2) else ""
        return f"Chapter {match.group(1)}{suffix}"
    match = re.match(r"^.+?\s+C\s*(\d+(?:\.\d+)?)\s*[:：]\s*(.+)$", text)
    if match and not re.match(r"^(?:episode|ep|chapter|ch)\b", text, re.IGNORECASE):
        return f"Chapter {match.group(1)}: {match.group(2)}"
    match = re.match(r"^C\s*(\d+(?:\.\d+)?)(?:\s*[:：-]\s*(.+))?$", text, re.IGNORECASE)
    if match:
        suffix = f": {match.group(2)}" if match.group(2) else ""
        return f"Chapter {match.group(1)}{suffix}"
    return re.sub(
        r"^(?:Ch|Chapter)\s*\d+\s*[-–—]\s*(?=Ep|Episode\b)",
        "",
        text,
        flags=re.IGNORECASE,
    )


def _episode_number(title: str) -> Optional[str]:
    match = re.search(r"\b(?:episode|ep)\s*\.?\s*(\d+(?:\.\d+)?)", title, re.IGNORECASE)
    return match.group(1) if match else None


class LupusSenseiCrawler(CrawlerTemplate):
    base_url = [
        "https://www.lupus-sensei.com/",
        "https://isekaimynoghra.blogspot.com/",
        "https://lupus-sensei.com/",
    ]
    language = "en"
    # No MTL markers anywhere sampled; the posts are the named
    # translator's own work (see module docstring).
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: Optional[List[Dict[str, Any]]] = None
        self._posts_cache: Optional[List[Dict[str, str]]] = None

    # -- helpers ------------------------------------------------------- #

    def _canon(self, href: str) -> str:
        """Any host's URL for this blog (or a relative href) on home_url."""
        joined = urljoin(_SITE, (href or "").strip())
        parts = urlparse(joined)
        url = _SITE + parts.path.lstrip("/")
        return f"{url}?{parts.query}" if parts.query else url

    def _parse_toc(self, soup: Any) -> Dict[str, Any]:
        """Headings, linked chapters and unlinked episode entries of a TOC.

        Walks the novel page body in document order. A block (heading
        tag or paragraph) without links matching "Chapter N..." starts
        a volume; an unlinked block stating an episode ("Ep 49") is
        remembered under the current heading, because several TOCs list
        episodes as plain text while their posts exist in the feed.
        """
        headings: List[Tuple[int, str]] = []
        heading_by_num: Dict[int, str] = {}
        linked: Dict[str, Dict[str, Any]] = {}
        unlinked_ep: Dict[str, int] = {}
        current_num: Optional[int] = None
        current_title: Optional[str] = None
        for el in soup.find_all(True):
            if el.name == "a":
                url = self._canon(str(el.get("href") or ""))
                if not _DATE_PATH_RE.match(urlparse(url).path):
                    continue
                text = _collapse_spaces(el.get_text(" ", strip=True))
                if _EXCLUDED_ANCHOR_RE.match(text) or url in linked:
                    continue
                linked[url] = {
                    "anchor": text,
                    "heading_num": current_num,
                    "heading_title": current_title,
                    "slug": _slug(url),
                }
                continue
            if el.name not in ("h1", "h2", "h3", "h4", "h5", "h6", "p"):
                continue
            if el.find("a"):
                continue
            text = _collapse_spaces(el.get_text(" ", strip=True))
            if not text or len(text) > 160:
                continue
            heading = _HEADING_RE.match(text)
            if heading:
                number = int(heading.group(1))
                title = _clean_heading(text)
                if number not in heading_by_num:
                    heading_by_num[number] = title
                    headings.append((number, title))
                current_num, current_title = number, heading_by_num[number]
                continue
            episode = _EP_TEXT_RE.match(text)
            if episode and current_num is not None and len(text) <= 60:
                unlinked_ep.setdefault(episode.group(1), current_num)
        return {
            "headings": headings,
            "heading_by_num": heading_by_num,
            "linked": linked,
            "unlinked_ep": unlinked_ep,
        }

    # -- feeds (cached per host, like the Blogger template) ------------ #

    def _novel_pages(self) -> List[Dict[str, Any]]:
        """Catalog from the static-pages feed: '... Chapter List' pages."""
        if self._pages_cache is not None:
            return self._pages_cache
        pages: List[Dict[str, Any]] = []
        total: Optional[int] = None
        start = 1
        for _ in range(_MAX_PAGES_FEED_PAGES):
            data = self.scraper.get_json(
                f"{_SITE}feeds/pages/default"
                f"?alt=json&max-results={_FEED_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            batch = feed.get("entry") or []
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            for entry in batch:
                link = _alt_link(entry) or ""
                url = self._canon(link) if link else ""
                if "/p/" not in urlparse(url).path:
                    continue
                feed_title = _collapse_spaces(entry.get("title", {}).get("$t", ""))
                match = _PAGE_TITLE_RE.match(feed_title)
                if not match or not match.group(1).strip():
                    continue
                content = entry.get("content", {}).get("$t", "") or ""
                fragment = self.scraper.make_soup(content)
                toc = self._parse_toc(fragment)
                if not toc["linked"]:
                    continue
                img = fragment.find("img")
                author = ""
                for item in entry.get("author") or []:
                    if item.get("name", {}).get("$t"):
                        author = item["name"]["$t"].strip()
                        break
                pages.append(
                    {
                        "title": match.group(1).strip(),
                        "url": url,
                        "slug": _slug(url),
                        "cover": str(img["src"]) if img is not None and img.get("src") else None,
                        "author": author,
                        "toc": toc,
                    }
                )
            start += len(batch)
            if not batch or (total and start > total):
                break
        self._pages_cache = pages
        return pages

    def _posts(self) -> List[Dict[str, str]]:
        """Posts summary feed as {title, url, published}, paged.

        Blogger answers far fewer entries per request than the
        requested page size, so paging follows the returned counts
        (stopping when a page adds nothing new).
        """
        if self._posts_cache is not None:
            return self._posts_cache
        posts: List[Dict[str, str]] = []
        seen: Set[str] = set()
        total: Optional[int] = None
        start = 1
        for _ in range(_MAX_POSTS_FEED_PAGES):
            data = self.scraper.get_json(
                f"{_SITE}feeds/posts/summary"
                f"?alt=json&max-results={_FEED_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for entry in batch:
                link = _alt_link(entry)
                if not link:
                    continue
                url = self._canon(link)
                if url in seen:
                    continue
                seen.add(url)
                posts.append(
                    {
                        "title": _collapse_spaces(entry.get("title", {}).get("$t", "")),
                        "url": url,
                        "published": entry.get("published", {}).get("$t", ""),
                    }
                )
                new += 1
            start += len(batch)
            if not batch or new == 0 or (total and start > total):
                break
        self._posts_cache = posts
        return posts

    def _template_owners(self, pages: List[Dict[str, Any]]) -> Dict[str, str]:
        """Slug template -> novel url, by majority of TOC links (strict)."""
        counts: Dict[str, Counter[str]] = defaultdict(Counter)
        for page in pages:
            for info in page["toc"]["linked"].values():
                counts[_template(info["slug"])][page["url"]] += 1
        owners: Dict[str, str] = {}
        for template_name, counter in counts.items():
            if "#" not in template_name:
                continue
            ranked = counter.most_common(2)
            if len(ranked) == 1 or ranked[0][1] > ranked[1][1]:
                owners[template_name] = ranked[0][0]
        return owners

    def _assigned_posts(
        self, pages: List[Dict[str, Any]], current_url: str
    ) -> List[Dict[str, str]]:
        """Feed posts belonging to one novel (see module docstring)."""
        owners = self._template_owners(pages)
        toc_novels: Dict[str, List[str]] = defaultdict(list)
        for page in pages:
            for url in page["toc"]["linked"]:
                toc_novels[url].append(page["url"])
        assigned: List[Dict[str, str]] = []
        unassigned: List[str] = []
        for post in self._posts():
            if _EXCLUDED_POST_RE.search(post["title"]):
                continue
            candidates = toc_novels.get(post["url"], [])
            owner: Optional[str] = None
            if len(candidates) == 1:
                owner = candidates[0]
            elif len(candidates) > 1:
                majority = owners.get(_template(_slug(post["url"])))
                owner = majority if majority in candidates else candidates[0]
            else:
                # No TOC link and no owned slug template: not a chapter
                # of any novel (list, gallery, article and announcement
                # posts all land here), whatever its title starts with.
                owner = owners.get(_template(_slug(post["url"])))
            if owner is None and _CHAPTER_LIKE_RE.search(post["title"]):
                unassigned.append(f"{post['title']} <{post['url']}>")
            if owner == current_url:
                assigned.append(post)
        if unassigned:
            logger.warning(
                "Unassigned chapter-like posts (no novel owns them): %s",
                "; ".join(unassigned),
            )
        return assigned

    @staticmethod
    def _vol_placeholder(linked: Dict[str, Any]) -> Dict[str, int]:
        """Slug template -> digit-run index that tracks the TOC heading no.

        Learned from linked chapters under numbered headings: the index
        whose value equals the heading number for every such chapter
        (preferring an index that actually varies between headings).
        """
        by_template: Dict[str, Dict[int, List[str]]] = defaultdict(lambda: defaultdict(list))
        for info in linked.values():
            if info["heading_num"] is not None:
                by_template[_template(info["slug"])][info["heading_num"]].append(info["slug"])
        result: Dict[str, int] = {}
        for template_name, heading_map in by_template.items():
            candidates: List[Tuple[bool, int, int]] = []
            for idx in range(template_name.count("#")):
                values: Set[int] = set()
                matches = True
                for heading_num, slugs in heading_map.items():
                    for slug in slugs:
                        digits = re.findall(r"\d+", slug)
                        if idx >= len(digits) or int(digits[idx]) != heading_num:
                            matches = False
                            break
                        values.add(int(digits[idx]))
                    if not matches:
                        break
                if matches:
                    candidates.append((len(values) > 1, -idx, idx))
            if candidates:
                candidates.sort(reverse=True)
                result[template_name] = candidates[0][2]
        return result

    def _volume_for(
        self, post: Dict[str, str], toc: Dict[str, Any], placeholders: Dict[str, int]
    ) -> Optional[int]:
        info = toc["linked"].get(post["url"])
        if info and info["heading_num"] is not None:
            heading_num: int = info["heading_num"]
            return heading_num
        episode = _episode_number(post["title"])
        if episode is not None and episode in toc["unlinked_ep"]:
            volume_num: int = toc["unlinked_ep"][episode]
            return volume_num
        idx = placeholders.get(_template(_slug(post["url"])))
        if idx is not None:
            digits = re.findall(r"\d+", _slug(post["url"]))
            if idx < len(digits):
                return int(digits[idx])
        match = re.search(r"\bCh(?:apter)?\s*(\d+)\s*[-–—]\s*Ep", post["title"], re.IGNORECASE)
        return int(match.group(1)) if match else None

    # -- search / browse ----------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        words = query.lower().split()
        return [
            SearchResult(title=p["title"], url=p["url"], cover=p["cover"])
            for p in self._novel_pages()
            if all(w in f"{p['title']} {p['slug']}".lower() for w in words)
        ][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = _slug(novel.url)
        pages = {p["slug"]: p for p in self._novel_pages()}
        page = pages.get(slug)
        if page is None:
            raise LNException(f"No novel page for {novel.url}")

        soup = self.scraper.get_soup(page["url"])
        body = soup.select_one("div.post-body")
        if not body:
            raise LNException(f"No novel page body at {novel.url}")
        toc = self._parse_toc(body)

        novel.title = page["title"]
        if page["author"]:
            novel.translators = [page["author"]]
        novel.cover_url = page["cover"] or ""
        if not novel.cover_url:
            img = body.find("img")
            if img:
                novel.cover_url = image_url(self, img, page["url"])

        # Header blocks before the TOC starts: title display, the
        # parenthetical original title, prose synopsis. The TOC starts
        # at the first block linking a dated chapter post (after the
        # optional "Synopsis" link, whose post is fetched only when no
        # inline synopsis was found) or at a volume heading.
        alt_titles: List[str] = []
        synopsis_parts: List[str] = []
        synopsis_url: Optional[str] = None
        for el in body.find_all(["h1", "h2", "h3", "h4", "p", "li"]):
            anchors = [a for a in el.find_all("a") if a.get("href")]
            dated = [
                a
                for a in anchors
                if _DATE_PATH_RE.match(urlparse(self._canon(str(a["href"]))).path)
            ]
            if dated:
                link = next(
                    (
                        a
                        for a in dated
                        if _collapse_spaces(a.get_text(" ", strip=True)).lower() == "synopsis"
                    ),
                    None,
                )
                if link and synopsis_url is None:
                    synopsis_url = self._canon(str(link["href"]))
                    continue
                if any(
                    not _EXCLUDED_ANCHOR_RE.match(_collapse_spaces(a.get_text(" ", strip=True)))
                    for a in dated
                ):
                    break
                continue
            text = _collapse_spaces(el.get_text(" ", strip=True))
            if not text:
                continue
            if _HEADING_RE.match(text):
                break
            if text.lower().startswith(novel.title.lower()):
                continue
            if text.startswith("(") and text.endswith(")"):
                inside = text[1:-1].strip()
                if inside and inside.lower() != novel.title.lower():
                    alt_titles.append(inside)
                continue
            if _EXCLUDED_ANCHOR_RE.match(text):
                continue
            if len(text) < 80 and re.search(r"\bchapters\b$", text, re.IGNORECASE):
                continue
            synopsis_parts.append(text)

        novel.alternative_titles = [t for t in dict.fromkeys(alt_titles) if t != novel.title]
        synopsis = "\n\n".join(synopsis_parts)
        if not synopsis and synopsis_url:
            try:
                synopsis = self._fetch_synopsis(synopsis_url, novel)
            except LNException:
                logger.warning("Synopsis post unavailable: %s", synopsis_url)
        novel.synopsis = synopsis
        # The pages state no status; never guess one.
        novel.status = NovelStatus.unknown.value

        records: List[Dict[str, Any]] = []
        try:
            posts = self._assigned_posts(self._novel_pages(), page["url"])
        except LNException:
            logger.warning("Posts feed unavailable for %s; trusting the TOC", slug)
            posts = []
        if posts:
            placeholders = self._vol_placeholder(toc["linked"])
            for post in posts:
                records.append(
                    {
                        "title": _clean_chapter_title(post["title"], novel.title),
                        "url": post["url"],
                        "published": post["published"],
                        "volume_num": self._volume_for(post, toc, placeholders),
                    }
                )
        else:
            for url, info in toc["linked"].items():
                records.append(
                    {
                        "title": _clean_chapter_title(info["anchor"], novel.title),
                        "url": url,
                        "published": "",
                        "volume_num": info["heading_num"],
                    }
                )
        if not records:
            raise LNException(f"No chapters for {novel.url}")

        # Volumes in TOC heading order (unnumbered/extra last, by
        # number); chapters inside a volume by stated number, then date.
        heading_order = [num for num, _ in toc["headings"]]
        extra = sorted(
            {
                r["volume_num"]
                for r in records
                if r["volume_num"] is not None and r["volume_num"] not in heading_order
            }
        )
        volume_keys: List[Optional[int]] = [
            num for num in heading_order + extra if any(r["volume_num"] == num for r in records)
        ]
        if any(r["volume_num"] is None for r in records):
            volume_keys.insert(0, None)
        for key in volume_keys:
            volume_id = len(novel.volumes) + 1
            title = ""
            if key is not None:
                title = toc["heading_by_num"].get(key, f"Chapter {key}")
            novel.add_volume(id=volume_id, title=title)
            group = [r for r in records if r["volume_num"] == key]

            def _order(record: Dict[str, Any]) -> Tuple[bool, Decimal, Any, str]:
                number = _title_number(record["title"])
                return (
                    number is None,
                    number or Decimal(0),
                    record["published"],
                    record["url"],
                )

            group.sort(key=_order)
            for record in group:
                novel.add_chapter(
                    title=record["title"],
                    url=record["url"],
                    volume=volume_id,
                )

    def _fetch_synopsis(self, url: str, novel: Novel) -> str:
        soup = self.scraper.get_soup(url)
        body = soup.select_one("div.post-body")
        if not body:
            raise LNException(f"No synopsis body at {url}")
        self._cut_promo(body)
        paragraphs = [
            text
            for text in (_collapse_spaces(p.get_text(" ", strip=True)) for p in body.find_all("p"))
            if text
        ]
        # A synopsis post may open with the romaji title and a
        # "Synopsis :" label line; the blurb is what follows the label.
        for index, text in enumerate(paragraphs[:4]):
            if re.match(r"^synopsis\s*:?$", text, re.IGNORECASE):
                paragraphs = paragraphs[index + 1 :]
                break
        # Or the post may open with the titles before the blurb: drop
        # everything through a leading original-title paragraph.
        for index, text in enumerate(paragraphs[:3]):
            if text in novel.alternative_titles:
                paragraphs = paragraphs[index + 1 :]
                break
        # The preface may instead carry a title with the label
        # ("Synopsis : <title>") or stack the English and romaji
        # titles; drop the consecutive leading run (among the
        # first three paragraphs) starting with the label or a
        # title, stopping at the first paragraph that does not.
        prefixes = [
            "synopsis",
            novel.title.lower(),
            *(title.lower() for title in novel.alternative_titles),
        ]
        cut = 0
        for index, text in enumerate(paragraphs[:3]):
            if not any(text.lower().startswith(p) for p in prefixes if p):
                break
            cut = index + 1
        paragraphs = paragraphs[cut:]
        return "\n\n".join(paragraphs)

    # -- chapter ------------------------------------------------------- #

    @staticmethod
    def _cut_promo(body: Any) -> None:
        """Drop the donation-promotion tail (and trailing separators).

        Only a match in the latter part of the body counts: the
        generic phrases in ``_PROMO_RE`` ("is having a promotion",
        "disable adblock") can appear mid-story, so the cut point
        must start at >= 60% of the body's leaf-block text.
        """
        leaf_blocks: List[Tuple[Any, str]] = []
        for el in body.find_all(["p", "h1", "h2", "h3", "h4", "div", "li"]):
            # Leaf blocks only: an ancestor's text repeats its
            # children's, which would skew the offsets below.
            if el.find(["p", "h1", "h2", "h3", "h4", "div", "li"]):
                continue
            text = _collapse_spaces(el.get_text(" ", strip=True))
            if text:
                leaf_blocks.append((el, text))
        total = sum(len(text) for _, text in leaf_blocks)
        offset = 0
        for el, text in leaf_blocks:
            if len(text) <= 500 and total:
                match = _PROMO_RE.search(text)
                if match and offset + match.start() >= 0.6 * total:
                    node = el
                    while (
                        node.parent
                        and node.parent.tag is not body.tag
                        and node.parent.name in ("div", "span", "li", "blockquote")
                    ):
                        node = node.parent
                    for sibling in list(node.next_siblings):
                        if hasattr(sibling, "decompose"):
                            sibling.decompose()
                    node.decompose()
                    break
            offset += len(text)
        while True:
            blocks = [
                child
                for child in body.children
                if getattr(child, "name", None) in ("p", "div", "h1", "h2", "h3", "h4", "li", "hr")
            ]
            if not blocks:
                break
            last = blocks[-1]
            text = _collapse_spaces(last.get_text(" ", strip=True))
            if last.name == "hr" or _SEPARATOR_RE.match(text):
                last.decompose()
            else:
                break

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.post-body")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        self._cut_promo(body)
        if _LOCKED_RE.search(_collapse_spaces(body.get_text(" ", strip=True))):
            raise LNException(f"Locked chapter: {chapter.url}")
        result = self.cleaner.extract_contents(body)
        if len(result.split()) < 20:
            raise LNException(f"Stub chapter (no prose body): {chapter.url}")
        chapter.body = result
