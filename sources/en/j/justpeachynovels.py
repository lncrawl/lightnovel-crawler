"""JustPeachyNovels (justpeachynovels.com) — English fan translations of Korean web/light novels.

WordPress.com blog read through the public API. Each novel is a category;
chapter posts live in that category and are titled "<Series> – Episode N".
The intro post (no chapter marker) carries the synopsis, cover and a manual
TOC; TOC links give reading order and catch untitled prologues. Subscriber-
only (paid) chapters are WP.com gated stubs and are skipped; the count is
logged. Off-site links in TOC/intro are not followed.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import unquote, urlparse

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_SITE = "justpeachynovels.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _SITE
_MIN_CHAPTERS = 2  # exclude 0-resolvable novels and 1-chapter lone teasers

# Category slugs that are not novels.
_NON_NOVEL_CAT = re.compile(r"^(novels|uncategorized|no-category)$", re.IGNORECASE)

# Chapter/part marker in a post title.
_CHAPTER_RE = re.compile(
    r"\b(?:episode|chapter|ch\.?\s*\d|prologue|epilogue|finale|interlude"
    r"|extra|side\s+story|special|bonus|part\s*\d)\b",
    re.IGNORECASE,
)

# Locked (WP.com subscriber-only) content stub.
_LOCKED_RE = re.compile(
    r"subscribe\s+(?:to\s+\S+\s+)?to\s+get\s+access|"
    r"this\s+content\s+is\s+for\s+subscribers|"
    r"this\s+content\s+is\s+password\s+protected|"
    r"become\s+a\s+paid\s+subscriber",
    re.IGNORECASE,
)

# TOC / navigation / promo lines to strip from synopsis.
_TOC_LINE_RE = re.compile(
    r"^(?:to\s+read\s+the\s+episodes\b|episodes?\s+\d|read\s+more\b|"
    r"subscribe\b|submitting\b|become\s+a\s+paid\s+subscriber\b)",
    re.IGNORECASE,
)
_SEPARATOR_RE = re.compile(r"^[~*\-_=.\s]+$")
_WARNING_RE = re.compile(
    r"^\*?\s*warning\b.*\b(?:mature\s+content|18\+|reader'?s?\s+discretion)\b",
    re.IGNORECASE,
)
_META_NOTE_RE = re.compile(
    r"^(?:\*?\s*(?:image|photo|art|cover)\s+(?:taken|from)\b"
    r"|\*?\s*took\s+this\s+(?:image|photo|art|cover)\b"
    r"|please\s+be\s+advised\b|disclaimer\s*:|note\s*:|credits?\s*:)",
    re.IGNORECASE,
)
_STATUS_LINE_RE = re.compile(
    r"^(?:novel\s+status|translation\s+status|status)\s*:",
    re.IGNORECASE,
)
_SPOILER_LINE_RE = re.compile(r"^spoilers?\b", re.IGNORECASE)
_TN_LINE_RE = re.compile(r"^(?:translator'?s?\s+notes?|t/n|tn)\s*:", re.IGNORECASE)
_SPINOFF_LINE_RE = re.compile(r"^(?:sequel|prequel|spin-?off)\s*:", re.IGNORECASE)

# Status/adult markers on the category name.
_CANCELLED_NAME_RE = re.compile(
    r"\b(?:discontinued|dropped|cancelled|canceled|will\s+not\s+be\s+continued)\b",
    re.IGNORECASE,
)
_DISCONTINUED_RE = re.compile(
    r"^\s*!*\s*(?:discontinued|dropped|cancelled|canceled)\s*!*\s*",
    re.IGNORECASE,
)
_COMPLETED_NAME_RE = re.compile(r"\b(?:completed|finished|ended)\b", re.IGNORECASE)
_ADULT_RE = re.compile(r"(?:\b18\+|\bR\s*[-_]?\s*1[89]\b)", re.IGNORECASE)
_TRAILING_18_RE = re.compile(r"\s*\(?\s*18\+\s*\)?\s*$", re.IGNORECASE)

# Promo / nav text inside chapter bodies.
_PROMO_RE = re.compile(
    r"patreon\.com|mypatreon|\bpatreon\b|ko-?fi\.com|buymeacoffee\.com"
    r"|discord\.gg|discord\.com/invite|discord\s+channel"
    r"|join\s+(?:our|the|my)\s+discord"
    r"|become\s+a\s+paid\s+subscriber|subscribe\s+to\s+get\s+access"
    r"|check\s+out\s+my\s+other"
    r"|read\s+more\s+than\s+\d+\s+(?:translated\s+)?chapters?"
    r"|if\s+you(?:'re| are)\s+reading\s+this\s+(?:on|at|somewhere)"
    r"|read\s+(?:this|it)\s+(?:at|on)\s+\S+\.(?:com|net|org|site|me|io)"
    r"|originally\s+(?:posted|translated)\s+(?:at|on)\s+"
    r"|we(?:'re| are)\s+recruiting\s+(?:translators?|editors?|proofreaders?)",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|toc|"
    r"table\s+of\s+contents?|home|index|episodes?)\s*$",
    re.IGNORECASE,
)


def _norm_url(url: str) -> str:
    url = (url or "").split("?")[0].split("#")[0]
    if url and not url.endswith("/"):
        url += "/"
    return unquote(url).lower()


def _slug_from_url(url: str) -> str | None:
    segs = [s for s in urlparse(url).path.split("/") if s]
    if not segs:
        return None
    if len(segs) >= 2 and segs[-2] == "category":
        return unquote(segs[-1]).lower()
    return unquote(segs[-1]).lower()


def _is_category_url(url: str) -> bool:
    segs = [s for s in urlparse(url).path.split("/") if s]
    return len(segs) >= 2 and segs[-2] == "category"


def _normalize_site_url(url: str) -> str | None:
    """Normalize a same-site URL (handles malformed // and /domain/ links)."""
    url = unescape(url or "").strip()
    if not url:
        return None
    # Malformed: /justpeachynovels.com/2024/... (missing scheme).
    m = re.match(
        r"^/(justpeachynovels\.com|www\.justpeachynovels\.com"
        r"|xoxolaffytaffy\.com|www\.xoxolaffytaffy\.com)/",
        url,
        re.IGNORECASE,
    )
    if m:
        url = "https://" + url.lstrip("/")
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("http://"):
        url = "https://" + url[len("http://") :]
    host = urlparse(url).netloc.lower()
    allowed = {
        _SITE,
        "www." + _SITE,
        "xoxolaffytaffy.com",
        "www.xoxolaffytaffy.com",
    }
    if host not in allowed:
        return None
    return url


def _text_of(html: str) -> str:
    """Plain text of an HTML fragment (for detection, not for body extraction)."""
    if not html:
        return ""
    # cheap strip; good enough for locked/marker detection
    text = re.sub(r"<br\s*/?>", "\n", html, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return " ".join(text.split()).strip()


def _clean_cat_name(name: str) -> str:
    name = unescape(name or "")
    name = _DISCONTINUED_RE.sub("", name)
    name = _TRAILING_18_RE.sub("", name)
    return " ".join(name.split()).strip(" -–—:")


def _is_adult_name(name: str) -> bool:
    return bool(_ADULT_RE.search(name or ""))


def _is_cancelled_name(name: str) -> bool:
    return bool(_CANCELLED_NAME_RE.search(name or ""))


def _is_completed_name(name: str) -> bool:
    return bool(_COMPLETED_NAME_RE.search(name or ""))


class JustPeachyNovelsCrawler(WordPressComBlogTemplate):
    base_url = [
        "https://justpeachynovels.com/",
        "https://xoxolaffytaffy.com/",
    ]
    language = "en"
    has_mtl = False

    # WP.com subscribe stub is the lock marker for this site.
    locked_re = _LOCKED_RE

    def initialize(self) -> None:
        super().initialize()
        self._cat_cache: list[dict[str, Any]] | None = None

    # -- categories / catalog ------------------------------------------ #

    def _categories(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_cat_cache", None)
        if cached is not None:
            return list(cached)
        data = self.get_json(f"{_API}/categories?number=100")
        cats = [
            c
            for c in (data.get("categories") or [])
            if isinstance(c, dict)
            and c.get("slug")
            and c.get("post_count", 0) > 0
            and not _NON_NOVEL_CAT.match(str(c.get("slug") or ""))
        ]
        self._cat_cache = cats
        return list(cats)

    def _build_catalog(self) -> list[dict[str, Any]]:
        cats = self._categories()
        out: list[dict[str, Any]] = []
        for c in cats:
            name = str(c.get("name") or "").strip()
            slug = str(c.get("slug") or "").strip()
            post_count = int(c.get("post_count") or 0)
            # Skip obvious lone-teaser buckets; real novels have intro + >=2 chapters.
            if post_count < _MIN_CHAPTERS + 1:
                continue
            title = _clean_cat_name(name)
            if not title:
                continue
            out.append(
                {
                    "title": title,
                    "url": f"{self.home_url}category/{slug}/",
                    "slug": slug,
                    "post_count": post_count,
                    "adult": _is_adult_name(name),
                }
            )
        if len(out) < 3:
            raise LNException(
                f"JustPeachyNovels catalog too small or unavailable ({len(out)} novels)"
            )
        return out

    def _catalog(self) -> list[dict[str, Any]]:
        return self._build_catalog()

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        rows = self._catalog()
        return [
            SearchResult(title=r["title"], url=r["url"])
            for r in rows
            if all(t in (r["title"] + " " + r.get("slug", "")).lower() for t in terms)
        ][:50]

    # -- post fetching ------------------------------------------------- #

    def _fetch_posts_for_category(self, slug: str) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        page = 1
        while True:
            url = (
                f"{_API}/posts/?category={slug}"
                "&number=100&fields=ID,title,URL,content,slug,categories,date,type"
                "&order=ASC"
                f"&page={page}"
            )
            data = self.get_json(url)
            batch = data.get("posts") or []
            if not batch:
                break
            posts.extend(batch)
            if len(batch) < 100:
                break
            page += 1
            if page > 20:
                logger.warning("Stopped after %d pages for category %s", page, slug)
                break
        return posts

    def _fetch_post_by_slug(self, slug: str) -> dict[str, Any] | None:
        try:
            data = self.get_json(
                f"{_API}/posts/slug:{slug}?fields=ID,title,URL,content,slug,categories,date,type"
            )
        except Exception:
            logger.debug("Could not fetch post slug %s", slug, exc_info=True)
            return None
        if not isinstance(data, dict) or not data.get("ID"):
            return None
        return data

    # -- novel resolution ---------------------------------------------- #

    def _category_for_url(self, url: str) -> dict[str, Any] | None:
        """Resolve the novel category for a category URL or an intro/chapter post URL."""
        if _is_category_url(url):
            cat_slug = _slug_from_url(url)
            if not cat_slug:
                return None
            return self._find_category(cat_slug)

        post_slug = _slug_from_url(url)
        if not post_slug:
            return None
        post = self._fetch_post_by_slug(post_slug)
        if not post:
            return None
        cats = post.get("categories") or {}
        # Prefer a non-generic novel category.
        candidates: list[dict[str, Any]] = []
        for c in cats.values():
            if not isinstance(c, dict):
                continue
            slug = str(c.get("slug") or "")
            if not slug or _NON_NOVEL_CAT.match(slug):
                continue
            candidates.append(c)
        if not candidates:
            return None
        # If multiple, prefer the one with the largest post_count (the real novel).
        candidates.sort(key=lambda c: int(c.get("post_count") or 0), reverse=True)
        chosen = candidates[0]
        # Enrich with full category info if available.
        return self._find_category(str(chosen.get("slug") or "")) or chosen

    def _find_category(self, slug: str) -> dict[str, Any] | None:
        slug = (slug or "").lower()
        for c in self._categories():
            if str(c.get("slug") or "").lower() == slug:
                return c
        # Not in cached list (maybe small/teaser) - fetch directly.
        try:
            data = self.get_json(f"{_API}/categories/slug:{slug}")
        except Exception:  # noqa: BLE001 -- slug lookup is best-effort; missing/404 -> None
            return None
        if isinstance(data, dict) and data.get("slug"):
            return data
        return None

    # -- intro / chapter classification -------------------------------- #

    def _is_chapter_title(self, title: str) -> bool:
        return bool(_CHAPTER_RE.search(title or ""))

    def _is_locked_stub(self, content_html: str) -> bool:
        """True when the post is only a subscriber/paywall CTA (no chapter text)."""
        if not content_html:
            return True
        if "post-password-form" in content_html:
            return True
        soup = self.make_soup(content_html)
        # Remove WP.com premium-content CTA blocks.
        for sel in (
            ".wp-block-premium-content-buttons",
            ".wp-block-jetpack-recurring-payments",
            ".wp-block-premium-content-login-button",
            ".wp-block-premium-content-logged-out-view",
            ".wp-block-jetpack-subscriptions",
            ".wp-block-premium-content-subscriber-view .wp-block-buttons",
        ):
            for tag in soup.select(sel):
                tag.decompose()
        # Remove short CTA paragraphs/divs.
        for tag in list(soup.find_all(["p", "div", "section", "span"])):
            text = " ".join(tag.get_text(" ", strip=True).split())
            if not text:
                continue
            if _LOCKED_RE.search(text) and len(text) < 500:
                tag.decompose()
        remaining = " ".join(soup.get_text(" ", strip=True).split())
        # Strip common CTA residue.
        remaining = re.sub(
            r"\bSubscribe\s+Submitting\s+form\s+Log\s+in\b",
            "",
            remaining,
            flags=re.IGNORECASE,
        ).strip()
        remaining = re.sub(r"\bLog\s+in\b", "", remaining, flags=re.IGNORECASE).strip()
        remaining = re.sub(r"\bSubscribe\b", "", remaining, flags=re.IGNORECASE).strip()
        return len(remaining) < 400

    def _is_locked_post(self, post: dict[str, Any]) -> bool:
        content = post.get("content") or ""
        return self._is_locked_stub(content)

    def _extract_toc_links(self, content_html: str) -> list[str]:
        """Episode/chapter links from the intro post TOC, in order."""
        if not content_html:
            return []
        links: list[str] = []
        seen: set[str] = set()
        for raw_href in re.findall(r'href="([^"]+)"', content_html):
            href = _normalize_site_url(raw_href)
            if not href:
                continue
            path = urlparse(href).path.strip("/")
            if not path:
                continue
            parts = path.split("/")
            if parts[0] in {"category", "tag", "author", "feed", "wp-content"}:
                continue
            # Skip obvious non-chapter pages (e.g. /about-me/).
            if len(parts) < 2:
                continue
            norm = _norm_url(href)
            if norm in seen:
                continue
            seen.add(norm)
            links.append(href)
        return links

    def _pick_intro_post(self, posts: list[dict[str, Any]], cat_name: str) -> dict[str, Any] | None:
        """Pick the main intro/TOC post (not a chapter)."""
        best: dict[str, Any] | None = None
        best_score = -1
        cat_title = _clean_cat_name(cat_name).lower()
        for post in posts:
            title = unescape(post.get("title") or "")
            if self._is_chapter_title(title):
                continue
            content = post.get("content") or ""
            text = _text_of(content)
            # Score: TOC markers + episode links.
            score = 0
            lower = text.lower()
            if "to read the episodes" in lower or "episodes" in lower:
                score += 3
            ep_links = len(
                re.findall(
                    r'href="[^"]*(?:episode|chapter|prologue|epilogue|part-\d)[^"]*"',
                    content,
                    re.IGNORECASE,
                )
            )
            score += min(ep_links, 20)
            # Prefer titles that resemble the category name.
            plain_title = " ".join(re.sub(r"<[^>]+>", " ", unescape(title)).split()).lower()
            if cat_title and (cat_title in plain_title or plain_title in cat_title):
                score += 2
            # Prefer shorter / synopsis-like over long story bodies.
            if len(text) < 4000:
                score += 1
            if score > best_score:
                best_score = score
                best = post
        # Only accept if it looks like an intro (has some score).
        if best is not None and best_score >= 2:
            return best
        # Fallback: first post with no chapter marker.
        for post in posts:
            title = unescape(post.get("title") or "")
            if not self._is_chapter_title(title):
                return post
        return None

    # -- metadata ------------------------------------------------------ #

    def _clean_post_title(self, title: str) -> str:
        text = unescape(re.sub(r"<[^>]+>", " ", title or ""))
        text = " ".join(text.split()).strip()
        return text

    def _split_alt_title(self, title: str) -> tuple[str, list[str]]:
        """Split a trailing parenthesized alt name from a title."""
        m = re.match(r"^(?P<main>.+?)\s*\((?P<alt>[^)]+)\)\s*$", title)
        if not m:
            return title, []
        main = m.group("main").strip()
        alt = m.group("alt").strip()
        if not main or not alt:
            return title, []
        # Don't split when the paren is just an 18+ marker.
        if re.fullmatch(r"(?i:18\+|r\s*[-_]?\s*1[89])", alt):
            return main, []
        return main, [alt]

    def _extract_cover(self, content_html: str) -> str | None:
        if not content_html:
            return None
        soup = self.make_soup(content_html)
        for img in soup.select("img"):
            # Prefer original upload URL over resized CDN URL.
            src = (
                img.get("data-orig-file")
                or img.get("data-large-file")
                or img.get("src")
                or img.get("data-src")
                or ""
            )
            src = unescape(str(src)).strip()
            if not src:
                continue
            if src.startswith("data:"):
                continue
            # Skip common non-cover images.
            lower = src.lower()
            if any(
                token in lower
                for token in (
                    "gravatar.com",
                    "pixel.wp.com",
                    "stats.wp.com",
                    "ko-fi.com",
                    "buymeacoffee",
                    "paypal",
                    "donate",
                    "discord",
                    "firework",
                    "/emoji/",
                    "wp-content/plugins/",
                )
            ):
                continue
            # Skip tiny tracking pixels.
            width = str(img.get("width") or "").strip()
            height = str(img.get("height") or "").strip()
            if width == "1" or height == "1":
                continue
            return self.absolute_url(src)
        return None

    def _extract_synopsis(self, content_html: str, novel_title: str = "") -> str:
        if not content_html:
            return ""
        soup = self.make_soup(content_html)
        # Remove images/figures so figcaption warnings don't leak in awkwardly.
        for tag in soup.select("figure, img, script, style, noscript, iframe"):
            tag.decompose()

        title_norm = " ".join((novel_title or "").casefold().split())
        lines: list[str] = []
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            lower = text.lower()
            # Stop at TOC / subscribe / navigation section.
            if _TOC_LINE_RE.match(text):
                break
            if re.match(r"^episodes?\b", lower):
                break
            if "subscribe" in lower and ("get access" in lower or "paid" in lower):
                break
            if _SPOILER_LINE_RE.match(text):
                break
            if _TN_LINE_RE.match(text):
                break
            if _STATUS_LINE_RE.match(text):
                continue
            if _SPINOFF_LINE_RE.match(text):
                continue
            # Skip separators.
            if _SEPARATOR_RE.match(text):
                # If we've already collected synopsis and hit a separator,
                # the TOC usually follows; stop.
                if lines:
                    # Peek ahead: if this is the "~~~~" before TOC, stop.
                    # But some intros use ~~~~ between paragraphs; be conservative.
                    # Stop only when it looks like the TOC separator.
                    nxt = el.next_sibling
                    if nxt:
                        nxt_text = " ".join(nxt.get_text(" ", strip=True).split()).lower()
                        if nxt_text.startswith(("to read the episodes", "episode")) or re.match(
                            r"^episodes?\s+\d", nxt_text
                        ):
                            break
                    # Also stop if we've seen real synopsis already and this is a long separator.
                    if len(text) >= 4 and set(text.replace(" ", "")) <= {
                        "~",
                        "*",
                        "-",
                        "_",
                    }:
                        # Could be mid-synopsis or before TOC. Look further ahead.
                        ahead = cast(Tag, el.tag).find_all_next(["p", "h1", "h2", "h3", "h4"])
                        ahead_text = " ".join(
                            " ".join(a.get_text(" ", strip=True).split()).lower() for a in ahead[:2]
                        )
                        if "to read the episodes" in ahead_text or re.search(
                            r"\bepisodes?\s+\d", ahead_text
                        ):
                            break
                continue
            if _WARNING_RE.match(text):
                continue
            if _META_NOTE_RE.match(text):
                continue
            # Skip lone "SUBSCRIBE" / "Submitting..." artifacts.
            if lower in {"subscribe", "submitting...", "submitting…"}:
                continue
            if title_norm and " ".join(text.casefold().split()) == title_norm:
                continue
            lines.append(text)

        # Trim trailing promo/subscribe remnants.
        while lines:
            last = lines[-1].lower()
            if "subscribe" in last or "paid subscriber" in last or _SEPARATOR_RE.match(lines[-1]):
                lines.pop()
                continue
            break

        # Deduplicate consecutive identical lines.
        deduped: list[str] = []
        for line in lines:
            if not deduped or deduped[-1] != line:
                deduped.append(line)
        return "\n\n".join(deduped).strip()

    # -- novel info ----------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        cat = self._category_for_url(self.novel_url)
        if not cat:
            raise LNException(f"No novel category found for {self.novel_url}")

        cat_slug = str(cat.get("slug") or "").strip()
        cat_name = str(cat.get("name") or "").strip()
        if not cat_slug:
            raise LNException(f"Could not resolve category slug for {self.novel_url}")

        posts = self._fetch_posts_for_category(cat_slug)
        if not posts:
            raise LNException(f"No posts found for category {cat_slug}")

        intro = self._pick_intro_post(posts, cat_name)

        # -- title / alt titles --
        display_name = _clean_cat_name(cat_name)
        alt_titles: list[str] = []
        if intro:
            intro_title = self._clean_post_title(intro.get("title") or "")
            main, alts = self._split_alt_title(intro_title)
            # Use the intro title's main part when it matches the category name.
            if main and display_name:
                if main.lower() == display_name.lower():
                    alt_titles.extend(alts)
                elif display_name.lower() in main.lower() or main.lower() in display_name.lower():
                    # Prefer the cleaner/longer form without 18+/discontinued markers.
                    # Category name is already cleaned.
                    alt_titles.extend(alts)
                    # If intro gives a cleaner main title that is essentially the same, keep category.
                else:
                    # Intro title differs; keep category as canonical.
                    alt_titles.extend(alts)
            elif main and not display_name:
                display_name = main
                alt_titles.extend(alts)

        if not display_name:
            display_name = cat_slug.replace("-", " ").title()
        self.novel_title = display_name
        if alt_titles:
            seen: set[str] = set()
            out: list[str] = []
            for a in alt_titles:
                k = a.lower()
                if k and k not in seen and k != self.novel_title.lower():
                    seen.add(k)
                    out.append(a)
            self.alternative_titles = out

        # -- status / adult --
        if _is_cancelled_name(cat_name):
            self.status = NovelStatus.cancelled
        elif _is_completed_name(cat_name):
            self.status = NovelStatus.completed
        else:
            self.status = NovelStatus.unknown

        if _is_adult_name(cat_name):
            novel.is_adult = True

        # -- cover / synopsis from intro post --
        if intro:
            intro_content = intro.get("content") or ""
            self.novel_cover = self._extract_cover(intro_content)
            self.novel_synopsis = self._extract_synopsis(intro_content, self.novel_title)
        else:
            self.novel_cover = None
            self.novel_synopsis = ""

        # -- chapters --
        toc_links = self._extract_toc_links(intro.get("content") or "") if intro else []
        toc_norms = [_norm_url(u) for u in toc_links]
        toc_index = {u: i for i, u in enumerate(toc_norms)}

        intro_id = str(intro.get("ID")) if intro else None

        # Map normalized URL -> post for quick lookup.
        posts_by_norm: dict[str, dict[str, Any]] = {}
        for post in posts:
            url = str(post.get("URL") or post.get("url") or "")
            if not url:
                continue
            posts_by_norm[_norm_url(url)] = post

        # Build ordered chapter candidates: TOC order first, then any chapter-marker
        # posts not in the TOC (appended in API order).
        ordered: list[dict[str, Any]] = []
        seen_norms: set[str] = set()

        def _add_post(post: dict[str, Any]) -> None:
            url = str(post.get("URL") or post.get("url") or "")
            norm = _norm_url(url)
            if not norm or norm in seen_norms:
                return
            seen_norms.add(norm)
            ordered.append(post)

        for norm in toc_norms:
            toc_post = posts_by_norm.get(norm)
            if toc_post:
                _add_post(toc_post)
            else:
                # TOC links to a post not returned by category listing (rare) -
                # fetch it by slug.
                slug = _slug_from_url(norm)
                if not slug:
                    continue
                fetched = self._fetch_post_by_slug(slug)
                if not fetched:
                    continue
                # Only accept if it belongs to this category or has a chapter marker.
                fetched_cats = (fetched.get("categories") or {}).values()
                same_cat = any(
                    str(c.get("slug") or "").lower() == cat_slug.lower()
                    for c in fetched_cats
                    if isinstance(c, dict)
                )
                fetched_title = self._clean_post_title(fetched.get("title") or "")
                if same_cat or self._is_chapter_title(fetched_title):
                    _add_post(fetched)

        # Append chapter-marker posts missing from TOC (e.g. TOC not updated).
        for post in posts:
            if intro_id and str(post.get("ID")) == intro_id:
                continue
            title = self._clean_post_title(post.get("title") or "")
            if not self._is_chapter_title(title):
                # Also accept posts linked from TOC (already added) - others skip.
                continue
            _add_post(post)

        # Also accept TOC-linked posts that have no chapter marker in title but
        # were in the TOC (e.g. In the Doghouse prologue titled same as series).
        # These were already added in the TOC loop above; nothing to do.

        self._bodies = {}
        locked = 0
        for post in ordered:
            if intro_id and str(post.get("ID")) == intro_id:
                continue
            url = str(post.get("URL") or post.get("url") or "")
            if not url:
                continue
            title = self._clean_post_title(post.get("title") or "")
            # Skip if this is the intro post (by URL) even if IDs didn't match.
            if intro and _norm_url(url) == _norm_url(str(intro.get("URL") or "")):
                continue

            # Skip obvious non-chapter posts that slipped in (no marker and not in TOC).
            norm = _norm_url(url)
            if not self._is_chapter_title(title) and norm not in toc_index:
                continue

            if self._is_locked_post(post):
                locked += 1
                continue

            content = (post.get("content") or "").strip()
            if not content:
                # Empty content on a chapter post is suspicious; skip.
                locked += 1
                continue

            # Clean title: strip series prefix.
            chapter_title = self._clean_chapter_title(title, display_name)
            self._bodies[url] = content
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=chapter_title,
                    volume=1,
                )
            )

        if locked:
            logger.info(
                "Skipped %d locked/empty chapter(s) of %s",
                locked,
                self.novel_url,
            )
        if not self.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")
        self.volumes = [Volume(id=1)]

    def _clean_chapter_title(self, title: str, series_name: str) -> str:
        """Strip the series-name prefix from a chapter title."""
        text = " ".join((title or "").split()).strip()
        if not text:
            return ""

        def _nq(value: str) -> str:
            return (
                value.replace("\u2019", "'")
                .replace("\u2018", "'")
                .replace("\u2032", "'")
                .replace("\uff07", "'")
            )

        if series_name:
            t_norm = _nq(text)
            s_norm = _nq(series_name)
            if t_norm.lower().startswith(s_norm.lower()):
                stripped = text[len(series_name) :].strip()
                stripped = re.sub(r"^[–—\-:|]+\s*", "", stripped).strip()
                if stripped:
                    return stripped
                # Title was just the series name (e.g. untitled prologue post).
                return ""
            pattern = re.compile(
                r"^" + re.escape(series_name) + r"\s*[–—\-:|]*\s*",
                re.IGNORECASE,
            )
            stripped = pattern.sub("", text).strip()
            if stripped and stripped != text:
                return stripped

        text = re.sub(r"^[–—\-:|]+\s*", "", text).strip()
        return text or ""

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if html:
            if self._is_locked_stub(html):
                raise LNException(f"Locked chapter: {chapter.url}")
            soup2 = self.make_soup(html)
            body = soup2.body or soup2
            self._clean_body(body)
            return self.cleaner.extract_contents(body)

        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if not tag:
            raise LNException(f"No chapter body at {chapter.url}")
        tag_html = str(tag)
        if self._is_locked_stub(tag_html):
            raise LNException(f"Locked chapter: {chapter.url}")
        self._clean_body(tag)
        return self.cleaner.extract_contents(tag)

    def _clean_body(self, root: Any) -> None:
        """Remove promo/nav junk from a chapter body in place."""
        for bad in root.select(
            "script, style, noscript, iframe, form, .sharedaddy, .wpcnt, "
            ".jp-relatedposts, .wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-premium-content-login-button, "
            ".wp-block-premium-content-logged-out-view"
        ):
            bad.decompose()

        # Remove subscribe/paywall blocks and obvious promo widgets.
        for block in list(root.find_all(["div", "section", "aside"])):
            text = " ".join(block.get_text(" ", strip=True).split())
            if not text:
                # Empty container; harmless, let cleaner handle.
                continue
            if _PROMO_RE.search(text) and len(text) < 500:
                block.decompose()
                continue
            if _LOCKED_RE.search(text) and len(text) < 800:
                block.decompose()
                continue

        # Remove nav/promo paragraphs and short promo lines.
        for p in list(root.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"])):
            text = " ".join(p.get_text(" ", strip=True).split())
            if not text:
                # Keep images; drop empty text-only nodes.
                if p.find("img"):
                    # Drop promo images (subscribe buttons etc.) by alt/src clues.
                    for img in list(p.find_all("img")):
                        src = str(img.get("src") or img.get("data-src") or "").lower()
                        alt = str(img.get("alt") or "").lower()
                        if any(
                            k in src or k in alt
                            for k in (
                                "subscribe",
                                "patreon",
                                "ko-fi",
                                "kofi",
                                "discord",
                                "paypal",
                                "donat",
                            )
                        ):
                            img.decompose()
                    if not p.get_text(" ", strip=True) and not p.find("img"):
                        p.decompose()
                continue
            if _NAV_TEXT_RE.match(text):
                p.decompose()
                continue
            if _PROMO_RE.search(text) and len(text) < 300:
                p.decompose()
                continue
            # Drop "Episode N" nav-only headings/links at the very end/start.
            # (keep real content)

        # Remove links that are pure nav labels.
        for a in list(root.find_all("a")):
            text = " ".join(a.get_text(" ", strip=True).split())
            if _NAV_TEXT_RE.match(text):
                parent = a.parent
                a.decompose()
                if (
                    parent
                    and parent.name in {"p", "div", "span"}
                    and not parent.get_text(" ", strip=True)
                    and not parent.find("img")
                ):
                    parent.decompose()
                continue

            # Chapter-nav links like "Episode 2" / "Chapter 10" / "← Previous".
            if re.fullmatch(
                r"(?i:(?:prev(?:ious)?|next|episode|chapter|ch\.?)\s*\.?\s*\d*|"
                r"(?:episode|chapter|ch\.?)\s*\.?\s*\d+\s*(?:→|->)?|"
                r"(?:←|<-)?\s*(?:episode|chapter|ch\.?)\s*\.?\s*\d+)",
                text,
            ):
                href = str(a.get("href") or "")
                host = urlparse(href).netloc.lower()
                if not href or host in {
                    "",
                    _SITE,
                    "www." + _SITE,
                    "xoxolaffytaffy.com",
                    "www.xoxolaffytaffy.com",
                }:
                    parent = a.parent
                    a.decompose()
                    if parent and parent.name in {"p", "div", "span"}:
                        leftover = " ".join(parent.get_text(" ", strip=True).split())
                        if (
                            not leftover
                            and not parent.find("img")
                            or re.fullmatch(
                                r"(?i:[\s|«»<>\-–—←→\[\]]*(?:prev(?:ious)?|next|episode|chapter|ch\.?)\s*\.?\s*\d*[\s|«»<>\-–—←→\[\]]*)+",
                                leftover,
                            )
                        ):
                            parent.decompose()
