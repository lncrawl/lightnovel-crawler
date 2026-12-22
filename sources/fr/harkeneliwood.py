"""harkeneliwood.wordpress.com (Harken Eliwood) — a WordPress.com blog
of French fan translations of Japanese web and light novels, read
through the public API (``WordPressComBlogTemplate``). Each novel is a
WordPress category of dated posts; the chapter text is the post body
(no per-chapter request).

Chapter posts are told from the blog's reference and illustration
posts by title: a French chapter marker ("Chapitre 12", "Épisode 3",
"Bonus 1", "Interlude 2", "Histoire Secondaire", or a bare
prologue/prélude/épilogue/postface) marks a chapter, so the
illustrations galleries, lexicon, character lists and profile posts
(which carry no marker) never become chapters. Titles carry the
novel's full name before the marker; only the marker onward is kept
as the chapter title. "Volume <n> ―" prefixes become real volumes.
A chapter's title prefix (the name before the marker, with a trailing
"Volume <n> ―" stripped) is learned generically from categorized
chapter posts: when those posts vote a strict majority (at least 2)
for one category, that category is the post's novel — even when the
post itself is uncategorized, filed only in "Non classé", or
misfiled under another novel's category. Such mapped posts are
fetched by slug and join their learned novel in date order.

The API serves no per-novel author, synopsis or cover (category
descriptions are empty and chapters carry no credits page), so those
stay empty rather than guessed from illustration galleries; the
translator credited on every novel is the blog itself.

Nothing on the blog labels a novel machine-translated. The evidence
is limited to what was sampled: the site description presents a
human amateur translator ("Traducteur amateur de novels"), the first
chapter sampled for each of the twelve novels carries no MTL
declaration (a translator note, "NdT", appears in only one of those
first chapters), and the bare "traduction automatique" hits in
sampled bodies are in-story wording, not declarations. A narrow
French/English declaration scan on a direct novel read still sets
``has_mtl`` if a chapter body declares machine translation, but it
does not filter search or browse: the catalog is built from light
posts alone (no bodies, and the blog has no tags), following the
oniichanyamete precedent.

The "<- Chapitre Précédent | Sommaire | Chapitre Suivant ->"
navigation line closing each post is cut from bodies; translator
notes and footnotes stay.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from html import unescape
import logging
import re
from typing import Any
import unicodedata
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Chapter, Novel, SearchResult, Volume
from lncrawl.templates.wordpress_com import DISCLOSURE_RE, WordPressComBlogTemplate
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_LIGHT_FIELDS = "ID,title,URL,slug,date,categories,tags"
_FULL_FIELDS = "ID,title,URL,slug,date,content,categories,tags"
_MAX_LIGHT_PAGES = 25
# Categories that are not novels (the blog's uncategorized bucket).
_NON_NOVEL_RE = re.compile(
    r"^(?:uncategorized|no-category|non-classé|non-classe)$",
    re.IGNORECASE,
)
# Chapter markers in French titles: "Chapitre 117", "Épisode 3",
# "Bonus 1" / "Bonus Extra", "Interlude 2", "Histoire Secondaire",
# a bare prologue/prélude/épilogue/postface. Reference and illustration
# posts carry none of these.
_CHAPTER_RE = re.compile(
    r"\bChapitre\s*\d+"
    r"|\b[ÉE]pisodes?\s*\d+"
    r"|\bBonus\s*(?:\d+|Extra\b)"
    r"|\bInterlude\s*\d+"
    r"|\bHistoire\s+Secondaire\b"
    r"|\bPrologue\b"
    r"|\bPrélude\b|\bPrelude\b"
    r"|\b[ÉE]pilogue\b"
    r"|\bPostface\b",
    re.IGNORECASE,
)
_VOLUME_RE = re.compile(r"\bVolume\s+(\d+)\s*[―—–-]\s*")
_VOLUME_TRAIL_RE = re.compile(r"\s*Volume\s+\d+\s*[―—–-]\s*$", re.IGNORECASE)
# The translator's own declaration that the text is machine translation.
# Narrow and declaration-shaped: a bare "traduction automatique" mention
# is an in-story skill on this blog, not a declaration.
_MTL_DECL_RE = re.compile(
    r"\btraduit(?:e|s)?\s+(?:entièrement\s+)?automatiquement\b"
    r"|\b(?:c['’]est|ceci est)\s+(?:une\s+)?traduction\s+"
    r"(?:entièrement\s+)?automatique\b"
    r"|\btraduit\w*\s+(?:à\s+l['’]aide\s+de\s+|avec\s+)?"
    r"(?:deepl|google\s+traduction|google\s+translate|bing\s+translator)\b",
    re.IGNORECASE,
)
_NAV_WORDS = {
    "bonus",
    "chapitre",
    "chapitres",
    "épisode",
    "épisodes",
    "episode",
    "episodes",
    "partie",
    "parties",
    "précédent",
    "précédente",
    "precedent",
    "precedente",
    "suivant",
    "suivante",
    "sommaire",
    "prochain",
    "prochaine",
}


def _flat(html: str) -> str:
    return " ".join(html_to_lines(html, block_tags=r"p|h\d|li|div|figure|figcaption|tr"))


def _normalized_title(title: str) -> str:
    """Title folded for equality: casefolded, diacritics and punctuation
    stripped, whitespace collapsed ("Kidnappé … !?" == "Kidnappé … ?!")."""
    folded = unicodedata.normalize("NFKD", unescape(title or "").casefold())
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    folded = "".join(c if c.isalnum() or c.isspace() else " " for c in folded)
    return " ".join(folded.split())


def _is_nav_only(text: str) -> bool:
    if len(text) > 160:
        return False
    toks = re.findall(r"[a-zàâäéèêëîïôöùûüÿç]+", text.lower())
    return bool(toks) and all(t in _NAV_WORDS for t in toks)


def _title_prefix(title: str) -> str:
    """Novel name carried by a chapter title, before the chapter marker.

    A trailing "Volume <n> ―" between the name and the marker is
    stripped, so every volume of one novel shares the same prefix.
    """
    text = " ".join(unescape(title or "").split())
    marker = _CHAPTER_RE.search(text)
    if not marker:
        return ""
    prefix = _VOLUME_TRAIL_RE.sub("", text[: marker.start()].strip())
    return prefix.strip().rstrip(" -―—–:").strip()


def _clean_title(title: str) -> tuple[int | None, str]:
    """(volume number, chapter title) from a full post title.

    The novel's name before the chapter marker is dropped; a
    "Volume <n> ―" prefix before the marker becomes the volume.
    """
    text = " ".join(unescape(title or "").split())
    marker = _CHAPTER_RE.search(text)
    volume = _VOLUME_RE.search(text)
    if volume and (marker is None or volume.start() < marker.start()):
        rest = text[volume.end() :].lstrip(" -―—–:")
        return int(volume.group(1)), rest.strip()
    if marker:
        return None, text[marker.start() :].strip()
    return None, text


class HarkenEliwoodCrawler(WordPressComBlogTemplate):
    base_url = ["https://harkeneliwood.wordpress.com/"]
    language = "fr"

    _light_cache: list[dict[str, Any]] | None
    _catalog_cache: list[SearchResult] | None
    _slug_names: dict[str, str] | None
    _prefix_map: dict[str, str] | None
    _dominant_prefix: dict[str, str] | None
    _post_cache: dict[str, dict[str, Any]]

    def initialize(self) -> None:
        super().initialize()
        self._light_cache = None
        self._catalog_cache = None
        self._slug_names = None
        self._prefix_map = None
        self._dominant_prefix = None
        self._post_cache = {}

    # -- posts ------------------------------------------------------------ #

    def _light_posts(self) -> list[dict[str, Any]]:
        """Every post's titles/categories/tags (no bodies), oldest first."""
        if self._light_cache is not None:
            return self._light_cache
        host = urlparse(self.home_url).netloc
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_LIGHT_PAGES):
            url = f"{_API}{host}/posts/?number=100&order=ASC&fields={_LIGHT_FIELDS}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d pages of %s: later posts not read",
                _MAX_LIGHT_PAGES,
                host,
            )
        self._light_cache = out
        return out

    @staticmethod
    def _is_chapter(post: dict[str, Any]) -> bool:
        title = unescape(str(post.get("title") or "")).strip()
        return bool(_CHAPTER_RE.search(title))

    @staticmethod
    def _candidate_cats(post: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            t
            for t in (post.get("categories") or {}).values()
            if isinstance(t, dict)
            and t.get("slug")
            and not _NON_NOVEL_RE.match(str(t.get("slug") or ""))
        ]

    def _ensure_index(self) -> None:
        """Learn title-prefix -> category slug votes from categorized posts.

        A prefix maps to a slug when one slug gets at least 2 votes and
        a strict majority of that prefix's categorized chapter posts.
        Also records each slug's dominant (most-voted) prefix.
        """
        if getattr(self, "_prefix_map", None) is not None:
            return
        slug_names: dict[str, str] = {}
        votes: dict[str, Counter[str]] = defaultdict(Counter)
        prefix_votes: dict[str, Counter[str]] = defaultdict(Counter)
        for post in self._light_posts():
            cats = self._candidate_cats(post)
            for term in cats:
                slug = str(term.get("slug") or "")
                slug_names.setdefault(slug, unescape(str(term.get("name") or "")).strip())
            if not cats or not self._is_chapter(post):
                continue
            prefix = _title_prefix(str(post.get("title") or ""))
            if not prefix:
                continue
            for term in cats:
                slug = str(term.get("slug") or "")
                votes[prefix][slug] += 1
                prefix_votes[slug][prefix] += 1
        self._slug_names = slug_names
        self._prefix_map = {}
        for prefix, counter in votes.items():
            slug, n = counter.most_common(1)[0]
            if n >= 2 and n * 2 > sum(counter.values()):
                self._prefix_map[prefix] = slug
        self._dominant_prefix = {
            slug: counter.most_common(1)[0][0] for slug, counter in prefix_votes.items() if counter
        }

    def _post_by_slug(self, slug: str) -> dict[str, Any]:
        cache = getattr(self, "_post_cache", None)
        if cache is None:
            cache = self._post_cache = {}
        if slug in cache:
            return cache[slug]
        host = urlparse(self.home_url).netloc
        try:
            data = self.get_json(
                f"{_API}{host}/posts/slug:{quote(slug, safe='')}?fields={_FULL_FIELDS}"
            )
        except Exception as exc:  # noqa: BLE001 -- a trashed or raced slug must not abort the whole novel read; the post is skipped instead
            logger.warning("Skipping unreadable post %s: %s", slug, exc)
            cache[slug] = {}
            return {}
        item = data if isinstance(data, dict) else {}
        cache[slug] = item
        return item

    def _posts(self) -> list[dict[str, Any]]:
        posts = super()._posts()
        want = self._url_slug()
        if not want:
            return posts
        self._ensure_index()
        prefix_map = self._prefix_map or {}
        have_urls = {str(p.get("URL") or "") for p in posts}
        have_slugs = {str(p.get("slug") or "") for p in posts}
        # The template's fields carry no slug, so have_slugs is dead there;
        # the post ID (in template, light and full fields alike) still
        # dedupes a post whose URL diverges between the two listings.
        have_ids = {str(p.get("ID")) for p in posts if p.get("ID") not in (None, "")}
        extras: list[dict[str, Any]] = []
        for light in self._light_posts():
            if not self._is_chapter(light):
                continue
            prefix = _title_prefix(str(light.get("title") or ""))
            if prefix_map.get(prefix) != want:
                continue
            pslug = str(light.get("slug") or "")
            url = str(light.get("URL") or "")
            pid = str(light.get("ID") or "")
            if not pslug or pslug in have_slugs or url in have_urls or (pid and pid in have_ids):
                continue
            item = self._post_by_slug(pslug)
            item_url = str(item.get("URL") or url)
            item_slug = str(item.get("slug") or pslug)
            item_id = str(item.get("ID") or pid)
            if (
                not item
                or item_url in have_urls
                or item_slug in have_slugs
                or (item_id and item_id in have_ids)
            ):
                continue
            extras.append(item)
            have_urls.add(item_url)
            have_slugs.add(item_slug)
            if item_id:
                have_ids.add(item_id)
        if extras:
            posts = [*posts, *extras]
            posts.sort(key=lambda p: (str(p.get("date") or ""), str(p.get("slug") or "")))
        return posts

    def _url_slug(self) -> str | None:
        segs = [s for s in urlparse(self.novel_url or "").path.split("/") if s]
        if len(segs) >= 2 and segs[-2] in ("category", "tag"):
            return unquote(segs[-1])
        return None

    # -- catalog ---------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        self._ensure_index()
        names = dict(self._slug_names or {})
        prefix_map = self._prefix_map or {}
        counts: Counter[str] = Counter()
        for post in self._light_posts():
            if not self._is_chapter(post):
                continue
            mapped = prefix_map.get(_title_prefix(str(post.get("title") or "")))
            if mapped:
                counts[mapped] += 1
                continue
            for term in self._candidate_cats(post):
                counts[str(term.get("slug") or "")] += 1
        out = [
            SearchResult(
                title=names.get(slug, slug),
                url=f"{self.home_url}category/{quote(slug, safe='')}/",
                info=f"{counts[slug]} chapitres",
            )
            for slug in sorted(counts, key=lambda s: (names.get(s) or s).lower())
        ]
        self._catalog_cache = out
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        self._ensure_index()
        dominant = self._dominant_prefix or {}
        out: list[SearchResult] = []
        for result in self._catalog():
            slug = unquote(result.url.rstrip("/").rsplit("/", 1)[-1])
            haystack = f"{result.title} {dominant.get(slug, '')}".lower()
            if all(t in haystack for t in terms):
                out.append(result)
        return out[:50]

    # -- novel ------------------------------------------------------------ #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """The novel category name of a chapter post, or None outside chapters.

        A learned title prefix wins over the post's own categories, so
        a chapter misfiled under another novel — or filed nowhere —
        belongs to the novel its prefix overwhelmingly votes for.
        """
        if not self._is_chapter(post):
            return None
        self._ensure_index()
        mapped = (self._prefix_map or {}).get(_title_prefix(str(post.get("title") or "")))
        if mapped:
            name = (self._slug_names or {}).get(mapped)
            if name:
                return name
        cats = self._candidate_cats(post)
        if not cats:
            return None
        want = self._url_slug()
        for term in cats:
            if want and unquote(str(term.get("slug"))) == want:
                return unescape(str(term.get("name") or "")).strip()
        return unescape(str(cats[0].get("name") or "")).strip()

    def _resolve_novel_url(self) -> None:
        """A pasted chapter URL resolves to its post's novel category.

        The learned prefix mapping is preferred, so a pasted misfiled
        or uncategorized chapter resolves to its own novel.
        """
        if self._url_slug():
            return
        self._ensure_index()
        target = (self.novel_url or "").split("?")[0].rstrip("/")
        for post in self._light_posts():
            if str(post.get("URL") or "").split("?")[0].rstrip("/") != target:
                continue
            mapped = (self._prefix_map or {}).get(_title_prefix(str(post.get("title") or "")))
            if mapped:
                self.novel_url = f"{self.home_url}category/{quote(mapped, safe='')}/"
                return
            for term in self._candidate_cats(post):
                self.novel_url = f"{self.home_url}category/{term.get('slug')}/"
                return
            break

    def _read_novel(self, novel: Novel) -> None:
        self._resolve_novel_url()
        super()._read_novel(novel)
        self._apply_titles_volumes()
        self._ensure_index()
        slug = self._url_slug()
        if slug is None and self._slug_names:
            slug = next(
                (s for s, n in self._slug_names.items() if n == self.novel_title),
                None,
            )
        prefix = (self._dominant_prefix or {}).get(slug or "", "")
        if (
            prefix
            and prefix != self.novel_title
            and _normalized_title(prefix) != _normalized_title(self.novel_title)
            and prefix not in self.alternative_titles
        ):
            self.alternative_titles.append(prefix)
        self.translators = ["Harken Eliwood"]
        bodies = getattr(self, "_bodies", {})
        if any(
            _MTL_DECL_RE.search(_flat(b)) or DISCLOSURE_RE.search(_flat(b))
            for b in bodies.values()
            if b
        ):
            novel.has_mtl = True

    def _apply_titles_volumes(self) -> None:
        """Chapter titles from the marker onward; "Volume <n>" prefixes grouped."""
        vol_ids: dict[int, int] = {}
        for ch in self.chapters:
            vol_num, title = _clean_title(ch.title or "")
            ch.title = title
            if vol_num is not None:
                if vol_num not in vol_ids:
                    vol_ids[vol_num] = len(vol_ids) + 1
                ch.volume = vol_ids[vol_num]
        if vol_ids:
            self.volumes = [
                Volume(id=vol_ids[n], title=f"Volume {n}")
                for n in sorted(vol_ids, key=lambda n: vol_ids[n])
            ]

    # -- chapter ---------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        root = soup.body
        for p in list(root.find_all("p")):
            if p.find("img"):
                continue
            text = " ".join(p.get_text(" ", strip=True).split())
            if _is_nav_only(text) or (len(text) < 60 and not re.search(r"[A-Za-z0-9]", text)):
                p.decompose()
        return "".join(str(c) for c in root.contents)
