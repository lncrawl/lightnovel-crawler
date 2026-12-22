"""shallotnoodle.wordpress.com (Flavourtown) - human translations of Chinese and
Japanese BL novels.

WordPress.com blog read through the public API (``WpCategoryTemplate`` on
``public-api.wordpress.com/wp/v2/sites/<host>/``); the blog host answers
browsers with a checking challenge. Each novel is a post category and its
chapters the posts, titled "<ACRONYM> Chapter N". A few chapters were posted
into Uncategorized instead of their category: they rejoin the novel whose
categorized posts taught us their title prefix, and a bare "Epilogue" joins
the novel whose uncategorized chapters it follows within a month.

A novel whose own posts disclose a machine translation in the translator's
first person ("this is a mlt translation", "I've found a better machine
translator") is left out of search/browse and flagged ``is_mtl`` when opened
directly: the first posts of each category are scanned for that disclosure
(see ``_MTL_DISCLOSURE_RE``). "SFW Versions" holds alternate edits of
already-published chapters, not a novel. Chapters end with a translator note,
a donation appeal and a Prev/TOC/Next line; the appeal and nav are dropped.

The novel page (its slug is a short code, its title the novel's) carries the
cover, an "Author: ..., <characters> Raws" line and a Description synopsis.
"""

import difflib
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set
from urllib.parse import unquote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_MAX_PAGES = 20
# First-person MTL disclosure in a novel's own posts. Deliberately tight so a
# plot mention of a machine translator cannot fire it: the translator must be
# talking about their own translation/use of one. Applied to the first posts
# of a category (the template does not retain bodies at catalog time), so a
# disclosure in chapter 1 — where this site puts it — flags the whole novel.
_MTL_DISCLOSURE_RE = re.compile(
    r"\bthis is (?:a|an) (?:mlt|mtl|machine)[-\s]?translat"
    r"|\bmachine translat(?:or|ion) (?:i|[’']ve|i have) (?:use|used|found)\b"
    r"|\bi(?:[’']ve| have)? found a better machine translat",
    re.IGNORECASE,
)
_STATUS_RE = re.compile(r"^(?:Dropped|Ongoing|Completed|Hiatus|Fully Translated)$", re.IGNORECASE)
_STATUS_PREFIX_RE = re.compile(r"^(?:Schedule|Status)\s*:\s*(.+)$", re.IGNORECASE)
_STATUS_MAP = {
    "dropped": NovelStatus.cancelled,
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "fully translated": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_ADULT_TERMS = {"nsfw", "18+", "adult", "r18"}
_PREFIX_RE = re.compile(r"^(.+?)\s+(?:Chapter|Epilogue|Prologue)\b", re.IGNORECASE)
_BARE_END_RE = re.compile(r"^(?:epilogue|prologue)$", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_RAWS_TAIL_RE = re.compile(
    r"\s*(?:Please support the author by buying the raws\.?|Raws?)\s*$", re.IGNORECASE
)
_DESC_STOP_RE = re.compile(r"^(?:table of contents|schedule)\b", re.IGNORECASE)
_PROMO_RE = re.compile(
    r"ko-?fi|send me noodles|please support the author by buying the raws"
    r"|consider supporting me|consider donating|donations? reach a certain amount"
    r"|giveaway",
    re.IGNORECASE,
)
_NAV_WORDS_RE = re.compile(r"\b(?:previous|prev|next|toc|table|of|contents)\b", re.IGNORECASE)
_BONUS_RE = re.compile(r"\s*Bonus ko-fi chapter\s*$", re.IGNORECASE)
_FAQ_RE = re.compile(r"^(?:FAQ|Q|A)\s*:", re.IGNORECASE)
_SIGNATURE_RE = re.compile(r"^(?:shallotnoodle|Rei|I[’']m a Malicious Meatloaf)$", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"no[-_]?image|placeholder", re.IGNORECASE)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return clean
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unescape(text).lower().replace("-", " "))


def _clean(title: Any) -> str:
    return " ".join(unescape(str(title or "")).split())


def _prefix(title: str) -> Optional[str]:
    m = _PREFIX_RE.match(title)
    return _norm(m.group(1) or "") if m else None


def _is_nav_only(text: str) -> bool:
    if len(text) > 200:
        return False
    rest = re.sub(r"[^a-z0-9]", "", _NAV_WORDS_RE.sub(" ", text.lower()))
    return not rest


class ShallotnoodleCrawler(WpCategoryTemplate):
    base_url = ["https://shallotnoodle.wordpress.com/"]
    language = "en"
    excluded_categories = {
        "uncategorized",
        "sfw-versions",
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    @property
    def api(self) -> str:
        return "https://public-api.wordpress.com/wp/v2/sites/shallotnoodle.wordpress.com/"

    def initialize(self) -> None:
        super().initialize()
        self._stubs: Optional[List[Dict[str, Any]]] = None
        self._cat_slugs: Dict[int, str] = {}
        self._mtl_cache: Dict[int, bool] = {}

    # -- catalog (MTL disclosure scan) ----------------------------------- #

    def _category_is_mtl(self, cat_id: int) -> bool:
        """True when the category's first posts disclose a machine translation."""
        cache = self._mtl_cache
        if cat_id in cache:
            return cache[cat_id]
        result = False
        data = self._api(
            f"posts?categories={cat_id}&per_page=2&orderby=date&order=asc&_fields=content.rendered"
        )
        if isinstance(data, list):
            for post in data:
                text = self.scraper.make_soup(
                    str((post.get("content") or {}).get("rendered") or "")
                ).get_text(" ", strip=True)
                if _MTL_DISCLOSURE_RE.search(unescape(text)):
                    result = True
                    break
        cache[cat_id] = result
        return result

    def _categories(self, query: str, pages: int) -> List[Dict[str, Any]]:
        cats = super()._categories(query, pages)
        return [
            c for c in cats if not (c.get("id") is not None and self._category_is_mtl(int(c["id"])))
        ]

    # -- all-posts stubs (id/date/title/categories), for the merge ------- #

    def _all_stubs(self) -> List[Dict[str, Any]]:
        if self._stubs is not None:
            return self._stubs
        cats = self._api("categories?per_page=100&_fields=id,slug")
        if isinstance(cats, list):
            self._cat_slugs = {
                int(c["id"]): str(c["slug"]) for c in cats if c.get("id") is not None
            }
        posts: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self._api(
                f"posts?per_page=100&page={page}&orderby=date&order=asc"
                "&_fields=id,date,title,categories,link"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break
        self._stubs = posts
        return posts

    def _uncategorized_extras(self, cat_slug: str) -> List[Dict[str, Any]]:
        """Uncategorized stubs that belong to this novel (see module docstring)."""
        stubs = self._all_stubs()
        if not stubs or not self._cat_slugs:
            return []
        # Title prefix -> novel category slug, learned from categorized posts.
        prefix_map: Dict[str, str] = {}
        for post in stubs:
            cats = [
                self._cat_slugs.get(int(c))
                for c in (post.get("categories") or [])
                if int(c) in self._cat_slugs
            ]
            novel = next(
                (s for s in cats if s not in (None, "uncategorized", "sfw-versions")),
                None,
            )
            pfx = _prefix(_clean((post.get("title") or {}).get("rendered", "")))
            if novel and pfx:
                prefix_map.setdefault(pfx, novel)

        def target_of(post: Dict[str, Any]) -> Optional[str]:
            title = _clean((post.get("title") or {}).get("rendered", ""))
            pfx = _prefix(title)
            if pfx and pfx in prefix_map:
                return prefix_map[pfx]
            if _BARE_END_RE.match(title):
                # A bare Epilogue/Prologue: the novel whose uncategorized
                # chapters it follows within a month.
                best: Optional[tuple] = None
                for other in stubs:
                    if other is post:
                        continue
                    ocats = [self._cat_slugs.get(int(c)) for c in (other.get("categories") or [])]
                    if ocats != ["uncategorized"]:
                        continue
                    opfx = _prefix(_clean((other.get("title") or {}).get("rendered", "")))
                    target = prefix_map.get(opfx) if opfx else None
                    date = str(other.get("date") or "")
                    if (
                        target
                        and date < str(post.get("date") or "")
                        and (best is None or date > best[0])
                    ):
                        best = (date, target)
                if best and str(post.get("date") or "")[:7] == best[0][:7]:
                    return best[1]
            return None

        extras: List[Dict[str, Any]] = []
        for post in stubs:
            cats = [self._cat_slugs.get(int(c)) for c in (post.get("categories") or [])]
            if cats != ["uncategorized"]:
                continue
            if target_of(post) == cat_slug:
                extras.append(post)
        return extras

    # -- novel ---------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        cat_slug = unquote(str(novel.url).rstrip("/").split("/")[-1])
        self._all_stubs()
        cat_id = next(
            (cid for cid, slug in self._cat_slugs.items() if slug == cat_slug),
            None,
        )
        if cat_id is not None and self._category_is_mtl(cat_id):
            self.has_mtl = True
            novel.is_mtl = True
        terms = set(re.split(r"[^a-z0-9+]+", f"{cat_slug} {novel.title}".lower()))
        if terms & _ADULT_TERMS:
            novel.is_adult = True
        extras = self._uncategorized_extras(cat_slug)
        if extras:
            dates = {int(p["id"]): str(p.get("date") or "") for p in self._all_stubs()}
            merged = [
                (
                    dates.get(int(self.chapter_post_id(ch) or -1), "9999"),
                    ch,
                )
                for ch in novel.chapters
            ]
            for post in extras:
                merged.append(
                    (
                        str(post.get("date") or "9999"),
                        Chapter(
                            id=0,
                            url=str(post.get("link") or ""),
                            title=_clean((post.get("title") or {}).get("rendered", "")),
                            volume=1,
                            post_id=post["id"],
                        ),
                    )
                )
            merged.sort(key=lambda dc: dc[0])
            novel.chapters = [ch for _, ch in merged]
            for n, ch in enumerate(novel.chapters, 1):
                ch.id = n
        if extras:
            logger.info(
                "Added %d uncategorized chapter(s) to %s",
                len(extras),
                novel.url,
            )
        for ch in novel.chapters:
            ch.title = re.sub(
                r"^.+?\s+(?=(?:Chapter|Epilogue|Prologue)\b)", "", ch.title or ""
            ).strip()
        if novel.cover_url:
            novel.cover_url = _photon(novel.cover_url)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        content = self._novel_page(cat)
        if content is None:
            return
        page = self.scraper.make_soup(content)
        img = page.select_one("img")
        if img:
            orig = img.get("data-orig-file") or self.image_url(img)
            if orig and not _PLACEHOLDER_RE.search(str(orig)):
                novel.cover_url = str(orig).split("?")[0]

        synopsis: List[str] = []
        in_desc = False
        for el in page.find_all(["p", "h1", "h2", "h3", "h4"]):
            lines = [" ".join(x.split()) for x in el.get_text("\n").split("\n")]
            lines = [x for x in lines if x]
            if not lines:
                continue
            text = " ".join(lines)
            m = _AUTHOR_RE.match(lines[0]) if el.name == "p" else None
            if m:
                author = _RAWS_TAIL_RE.sub("", (m.group(1) or "").strip()).strip()
                if author and len(author) < 80:
                    novel.author = author
                in_desc = False
                continue
            if el.name != "p":
                if text.lower() == "description":
                    in_desc = True
                elif in_desc:
                    break
                continue
            if in_desc:
                if _STATUS_RE.match(text):
                    status = _STATUS_MAP.get(text.lower())
                    if status is not None:
                        novel.status = status.value
                    break
                m_status = _STATUS_PREFIX_RE.match(text)
                if m_status:
                    rest = (m_status.group(1) or "").lower()
                    for word, status in _STATUS_MAP.items():
                        if word in rest:
                            novel.status = status.value
                            break
                    break
                if len(text) < 40 and text.lower().startswith("discontinued"):
                    novel.status = NovelStatus.cancelled.value
                    break
                if _DESC_STOP_RE.match(text):
                    break
                synopsis.append(text)
        if synopsis:
            novel.synopsis = "\n\n".join(synopsis).strip()

    def _novel_page(self, cat: Dict[str, Any]) -> Optional[str]:
        pages = self._api("pages?per_page=100&_fields=slug,title,content.rendered")
        if not isinstance(pages, list) or not pages:
            return None
        want_slug = str(cat.get("slug", ""))
        want_title = _norm(str(cat.get("name", "")))
        # Title prefixes of this novel's posts ("ATBFTWF", ...): a page slug
        # may be exactly that acronym while its title differs from the category.
        acronyms = {
            pfx
            for post in self._all_stubs()
            if want_slug in {self._cat_slugs.get(int(c)) for c in (post.get("categories") or [])}
            and (pfx := _prefix(_clean((post.get("title") or {}).get("rendered", ""))))
        }

        def score(pg: Dict[str, Any]) -> float:
            slug = str(pg.get("slug", ""))
            title = _norm(str((pg.get("title") or {}).get("rendered", "")))
            if slug == want_slug or title == want_title or _norm(slug) in acronyms:
                return 1.0
            return difflib.SequenceMatcher(None, title, want_title).ratio()

        best = max(pages, key=score)
        if score(best) >= 0.8:
            rendered = str((best.get("content") or {}).get("rendered") or "")
            return rendered or None
        return None

    # -- chapter -------------------------------------------------------- #

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        for el in list(soup.find_all(["details"])):
            el.decompose()
        # Signature card: an element whose own text is a whole signature line
        # ("Rei", "I'm a Malicious Meatloaf") sits nested in a columns block
        # in the raw HTML, but the cleaner has already flattened that block
        # into top-level paragraphs (signature, bio, ko-fi line). Remove the
        # top-level block holding the signature plus the short following
        # siblings that form the card, stopping at the first substantial
        # paragraph so story text can never be eaten by the run.
        remove: List[PageSoup] = []
        seen_ids: Set[int] = set()
        for el in soup.find_all(True):
            own = " ".join(el.get_text(" ", strip=True).split())
            if not own or not _SIGNATURE_RE.match(own):
                continue
            top = el
            while top.parent and top.parent.tag is not soup.tag:
                top = top.parent
            if top.parent.tag is not soup.tag or id(top.tag) in seen_ids:
                continue
            seen_ids.add(id(top.tag))
            remove.append(top)
            sib = top.next_sibling
            while sib:
                sib_text = " ".join(sib.get_text(" ", strip=True).split())
                if len(sib_text) >= 250:
                    break
                if sib.tag is not None and id(sib.tag) not in seen_ids:
                    seen_ids.add(id(sib.tag))
                    remove.append(sib)
                sib = sib.next_sibling
        for el in remove:
            if el.parent:
                el.decompose()
        # A retranslate-permission FAQ stands at the head of the first chapter.
        for p in list(soup.find_all("p"))[:6]:
            if not p.parent:
                continue
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and _FAQ_RE.match(text):
                p.decompose()
            else:
                break
        for img in list(soup.select("img[src*='ko-fi']")):
            block = img.closest("p, div, figure")
            if block and block.tag is not soup.tag:
                block.decompose()
            elif img.parent:
                img.extract()
        # Decorative signature banners after the last long paragraph.
        blocks = [el for el in soup.find_all(["p", "figure", "div"], recursive=False) if el]
        last_long = -1
        for i, el in enumerate(blocks):
            if len(" ".join(el.get_text(" ", strip=True).split())) > 500:
                last_long = i
        for el in blocks[last_long + 1 :]:
            imgs = el.find_all("img")
            if imgs and not el.get_text(" ", strip=True):
                el.decompose()
        for el in list(soup.find_all(["p", "div", "h1", "h2", "h3"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if el.name in ("h1", "h2", "h3"):
                new = _BONUS_RE.sub("", text)
                if new != text and el.tag is not None and len(list(el.tag.strings)) == 1:
                    el.tag.string = new
                continue
            if len(text) < 250 and (
                _PROMO_RE.search(text) or _SIGNATURE_RE.match(text) or _is_nav_only(text)
            ):
                el.decompose()
        super().parse_chapter_body(soup, chapter)
