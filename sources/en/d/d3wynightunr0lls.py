"""d3wynightunr0lls.wordpress.com (xia0xiao1mei) — human fan translations of
Chinese novels (c-novels), read through the WordPress.com public API.

Novels are discovered from the "Translation Projects" page; each novel's info
post carries the description, author and the table-of-contents links that define
the chapter list and reading order. Chapter bodies come from the post content.
Character-list and other non-chapter posts linked from a TOC are skipped, and
chapter links that point off-site are not followed (logged and skipped).
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/d3wynightunr0lls.wordpress.com"
_POST_FIELDS = "ID,title,URL,slug,date,content,categories,tags,featured_image,status"
_MAX_POST_PAGES = 5

# Category buckets that are not novels.
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|no-category|chinese-novels|english-translations?"
    r"|classic-poems|classic-texts|songs|illustration-artist)$",
    re.IGNORECASE,
)

# Info-post title: "<Chinese> : <English> (by <Author>)"
_INFO_TITLE_RE = re.compile(
    r"^(?P<zh>.+?)\s*[:：]\s*(?P<en>.+?)\s*\(by\s+(?P<author>.+?)\)\s*$",
    re.IGNORECASE,
)

# A TOC link label that points at a chapter body (not a meta page).
_TOC_LINK_TEXT_RE = re.compile(
    r"^(?:Full|Part\s*\d+|Parts?\s*\d+\s*(?:[,&]\s*\d+)*|Recap|\(Recap\))$",
    re.IGNORECASE,
)

# TOC line that marks a chapter entry (used to delimit synopsis/metadata).
_TOC_ENTRY_RE = re.compile(
    r"^(?:chapter\b|prologue\b|introduction\b|epilogue\b|special\s+chapter\b"
    r"|extra\s+side\b|side\s+chapter\b)",
    re.IGNORECASE,
)

_COMPLETED_RE = re.compile(r"translations?\s+completed", re.IGNORECASE)
_FINAL_MARKER_RE = re.compile(r"\b(?:final|ending)\b", re.IGNORECASE)
_SECTION_RE = re.compile(r"[○●]\s*(.+?)\s*[○●]")

# Non-chapter posts linked from a TOC or present in a category.
_META_TITLE_RE = re.compile(
    r"\b(?:character\s+list|illustration\s+artist|announcements?|update\b|notice\b)\b",
    re.IGNORECASE,
)

_DATE_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/")
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z .'-]+")


def _norm_path(url: str) -> str:
    path = urlparse(url or "").path.rstrip("/")
    return unquote(path).lower()


def _same_host(url: str, home: str) -> bool:
    host = urlparse(url).netloc.lower()
    if not host:
        return True
    home_host = urlparse(home).netloc.lower()
    return host == home_host or host.endswith("." + home_host)


def _slug_of(url: str) -> str:
    return unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])


def _text_lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|tr|td|blockquote|figcaption)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def _clean_author(raw: str) -> str:
    """Prefer the Latin/romanized name when both scripts are present."""
    raw = " ".join(raw.split())
    latin = [m.group(0).strip() for m in _LATIN_RE.finditer(raw)]
    # Pick the longest Latin token sequence (the romanized name).
    best = max(latin, key=len, default="").strip(" .'-")
    if best and len(best) >= 2:
        return best
    return raw


_BAD_COVER_RE = re.compile(
    r"gravatar|pixel\.wp\.com|blank\.gif|placeholder|"
    r"wpcom-smileys|emoji|fireworks|ko-fi|buymeacoffee|"
    r"wp-block-cover__image-background|/w\.gif\?",
    re.IGNORECASE,
)


def _is_bad_cover(url: str) -> bool:
    if not url:
        return True
    return bool(_BAD_COVER_RE.search(url))


class D3wynightunr0llsCrawler(CrawlerTemplate):
    base_url = [
        "https://d3wynightunr0lls.wordpress.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _posts_cache: dict[str, list[dict[str, Any]]]
    _post_by_slug_cache: dict[str, dict[str, Any] | None]
    _bodies: dict[str, str]

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._posts_cache = {}
        self._post_by_slug_cache = {}
        self._bodies = {}

    # -- API ------------------------------------------------------------ #

    def _api_get(self, path: str, params: dict[str, str] | None = None) -> Any:
        url = f"{_API}{path}"
        if params:
            qs = "&".join(
                f"{k}={quote(str(v), safe=':,')}" for k, v in params.items() if v is not None
            )
            if qs:
                url = f"{url}?{qs}"
        return self.scraper.get_json(url)

    def _fetch_posts(self, *, category: str | None = None) -> list[dict[str, Any]]:
        key = category or "__all__"
        cached = self._posts_cache.get(key)
        if cached is not None:
            return cached

        posts: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for page_no in range(_MAX_POST_PAGES):
            params: dict[str, str] = {
                "number": "100",
                "fields": _POST_FIELDS,
                "order": "ASC",
            }
            if category:
                params["category"] = category
            if handle:
                params["page_handle"] = handle
            data = self._api_get("/posts/", params)
            batch = data.get("posts") or []
            posts.extend(batch)
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d pages of posts%s: later posts not read",
                _MAX_POST_PAGES,
                f" (category={category})" if category else "",
            )

        if not posts:
            scope = f"category={category!r}" if category else "site"
            raise LNException(f"No posts returned for {scope}")

        self._posts_cache[key] = posts
        return posts

    def _fetch_post_by_slug(self, slug: str) -> dict[str, Any] | None:
        if slug in self._post_by_slug_cache:
            return self._post_by_slug_cache[slug]
        try:
            data = self._api_get(
                f"/posts/slug:{quote(slug, safe='')}",
                {"fields": _POST_FIELDS},
            )
        except Exception as e:
            msg = str(e)
            if "403" in msg:
                raise LNException(f"Password-protected chapter (slug={slug})") from e
            logger.warning("Could not fetch post slug=%s: %s", slug, e)
            self._post_by_slug_cache[slug] = None
            return None
        if not isinstance(data, dict) or not data.get("ID"):
            self._post_by_slug_cache[slug] = None
            return None
        self._post_by_slug_cache[slug] = data
        return data

    def _fetch_page(self, slug: str) -> dict[str, Any]:
        data = self._api_get(
            f"/posts/slug:{quote(slug, safe='')}",
            {"type": "page", "fields": "ID,title,URL,slug,content,type"},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Could not fetch page {slug!r}")
        return data

    # -- catalog -------------------------------------------------------- #

    def _all_posts_index(self) -> dict[str, dict[str, Any]]:
        """All posts indexed by normalized path."""
        posts = self._fetch_posts()
        index: dict[str, dict[str, Any]] = {}
        for post in posts:
            index[_norm_path(post.get("URL", ""))] = post
        return index

    def _projects_page_links(self) -> list[str]:
        """Info-post URLs listed on the Translation Projects page."""
        page = self._fetch_page("translation-projects")
        soup = self.scraper.make_soup(page.get("content") or "")
        links: list[str] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            href_val = a.get("href")
            href = href_val.strip() if isinstance(href_val, str) else ""
            if not href:
                continue
            if not _same_host(href, self.scraper.origin):
                continue
            path = _norm_path(href)
            if not _DATE_PATH_RE.match(path + "/"):
                continue
            if path in seen:
                continue
            seen.add(path)
            links.append(href)
        return links

    def _is_meta_post(self, post: dict[str, Any]) -> bool:
        title = unescape(post.get("title") or "")
        return bool(_META_TITLE_RE.search(title))

    def _is_info_post(self, post: dict[str, Any], index: dict[str, dict[str, Any]]) -> bool:
        """A novel index/TOC post (not a chapter)."""
        title = unescape(post.get("title") or "")
        if not _INFO_TITLE_RE.search(title):
            return False
        # Must have at least one TOC-like chapter link to another post.
        chapter_links = self._extract_toc_chapter_links(post, index, log=False)
        return len(chapter_links) >= 2

    def _extract_toc_chapter_links(
        self,
        info_post: dict[str, Any],
        index: dict[str, dict[str, Any]],
        *,
        log: bool = True,
    ) -> list[dict[str, Any]]:
        """Chapter links from the info post TOC, in reading order.

        Returns list of dicts with keys: url, text, post, volume.
        Off-site and unresolved TOC links are logged and skipped.
        """
        soup = self.scraper.make_soup(info_post.get("content") or "")
        self_url = _norm_path(info_post.get("URL", ""))
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        current_volume: str | None = None

        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue

            # Section/volume heading like "○ Book of ... ○" or "○ Extra Side Chapters ○".
            sec = _SECTION_RE.search(text)
            if sec and not el.find("a", href=True, string=_TOC_LINK_TEXT_RE):
                name = " ".join(sec.group(1).split()).strip()
                if name and not _META_TITLE_RE.search(name):
                    current_volume = name
                # Don't skip link extraction only if it's a pure heading.
                # (Character list headings are meta but also not chapter links.)
                if not _TOC_LINK_TEXT_RE.search(text):
                    # Still allow links inside non-toc-text links to be ignored.
                    pass

            for a in el.find_all("a", href=True):
                link_text = " ".join(a.get_text(" ", strip=True).split())
                href_val = a.get("href")
                href = href_val.strip() if isinstance(href_val, str) else ""
                if not href or not link_text:
                    continue
                if not _TOC_LINK_TEXT_RE.match(link_text):
                    continue

                abs_url = self.absolute_url(href)
                if not _same_host(abs_url, self.scraper.origin):
                    if log:
                        logger.warning(
                            "Skipping off-site TOC link for %s: %s -> %s",
                            unescape(info_post.get("title") or ""),
                            link_text,
                            abs_url,
                        )
                    continue

                path = _norm_path(abs_url)
                if path == self_url:
                    continue
                if path in seen:
                    continue

                post = index.get(path)
                if post is None:
                    slug = _slug_of(abs_url)
                    try:
                        post = self._fetch_post_by_slug(slug) if slug else None
                    except LNException:
                        if log:
                            logger.warning(
                                "Skipping locked TOC chapter for %s: %s -> %s",
                                unescape(info_post.get("title") or ""),
                                link_text,
                                abs_url,
                            )
                        continue
                    if post is not None:
                        index[_norm_path(post.get("URL", ""))] = post

                if post is None:
                    if log:
                        logger.warning(
                            "Skipping unresolved TOC link for %s: %s -> %s",
                            unescape(info_post.get("title") or ""),
                            link_text,
                            abs_url,
                        )
                    continue

                post_path = _norm_path(post.get("URL", ""))
                if post_path in seen:
                    continue
                seen.add(path)
                seen.add(post_path)

                if self._is_meta_post(post):
                    if log:
                        logger.info(
                            "Skipping non-chapter TOC post for %s: %s",
                            unescape(info_post.get("title") or ""),
                            unescape(post.get("title") or ""),
                        )
                    continue

                out.append(
                    {
                        "url": post.get("URL") or abs_url,
                        "text": link_text,
                        "post": post,
                        "volume": current_volume,
                    }
                )

        return out

    def _parse_info_post(
        self,
        info_post: dict[str, Any],
        index: dict[str, dict[str, Any]],
        *,
        log: bool = True,
    ) -> dict[str, Any] | None:
        """Parse a novel info post into catalog/metadata dict."""
        title_raw = unescape(info_post.get("title") or "").strip()
        m = _INFO_TITLE_RE.search(title_raw)
        if not m:
            return None

        chapter_links = self._extract_toc_chapter_links(info_post, index, log=log)
        if len(chapter_links) < 2:
            if log:
                logger.info(
                    "Skipping novel with <2 resolvable chapters: %s (%d)",
                    title_raw,
                    len(chapter_links),
                )
            return None

        zh_title = m.group("zh").strip()
        en_title = m.group("en").strip()
        author_raw = m.group("author").strip()
        author = _clean_author(author_raw)

        # Novel category: non-bucket category whose name appears in the title.
        novel_cat = None
        author_cat = None
        for cat in (info_post.get("categories") or {}).values():
            slug = cat.get("slug") or ""
            name = unescape(cat.get("name") or "").strip()
            if not slug or _NON_NOVEL_CAT_RE.match(slug):
                continue
            if name and name.lower() in title_raw.lower():
                # Distinguish author vs novel by position relative to "(by".
                by_pos = title_raw.lower().find("(by")
                name_pos = title_raw.lower().find(name.lower())
                if by_pos != -1 and name_pos >= by_pos:
                    author_cat = cat
                else:
                    novel_cat = cat
            elif novel_cat is None:
                # Fallback: first non-bucket category.
                novel_cat = cat

        if novel_cat is None:
            novel_cat = author_cat
        if novel_cat is None:
            return None

        # Synopsis.
        synopsis = self._extract_synopsis(info_post)

        # Status.
        status = self._extract_status(info_post, chapter_links)

        # Cover.
        cover = self._extract_cover(info_post)

        # Tags.
        tags = self._extract_tags(info_post)

        return {
            "title": en_title,
            "zh_title": zh_title,
            "author": author,
            "novel_url": f"{self.scraper.origin}category/{novel_cat['slug']}/",
            "info_post_url": info_post.get("URL") or "",
            "info_post_slug": info_post.get("slug") or "",
            "category_slug": novel_cat["slug"],
            "category_name": unescape(novel_cat.get("name") or "").strip(),
            "synopsis": synopsis,
            "status": status.value if isinstance(status, NovelStatus) else str(status),
            "cover": cover,
            "tags": tags,
            "chapter_count": len(chapter_links),
        }

    def _extract_synopsis(self, info_post: dict[str, Any]) -> str:
        soup = self.scraper.make_soup(info_post.get("content") or "")
        for bad in soup.select("script, style"):
            bad.decompose()

        lines: list[str] = []
        started = False
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                if started and lines and lines[-1] != "":
                    lines.append("")
                continue

            low = text.lower()

            if not started:
                if low == "description:" or low.startswith("description:"):
                    started = True
                    rest = text.split(":", 1)[1].strip() if ":" in text else ""
                    if rest:
                        lines.append(rest)
                continue

            if _COMPLETED_RE.search(text):
                break
            if _TOC_ENTRY_RE.match(text):
                break
            if text.startswith(("○", "●")):
                break
            if re.match(r"^(?:introduction|prologue|epilogue)\s*:", low):
                break
            if re.match(
                r"^(?:thai|indonesian|vietnamese|korean|spanish)\s+translation\s+link\s*:",
                low,
            ):
                break
            if re.match(r"^(?:wattpad\s+link|pdf\s+download|download)\s*:", low):
                break
            if re.match(r"^(?:translated by|posted by|re-?translated from)\b", low):
                break
            if re.match(
                r"^(?:illustrator|status|title|translator|editor|synopsis|alternative names?|associated names?|genre|tags?)\s*:",
                low,
            ):
                break
            if re.match(r"^https?://\S+$", text):
                break
            if re.match(
                r"^\[(?:note\b|tn\b|translator'?s?\s+note\b|the title\b)",
                text,
                re.IGNORECASE,
            ):
                continue
            if re.match(r"^[\-–—=*_~\s]+$", text):
                if lines and lines[-1] != "":
                    lines.append("")
                continue
            if el.find("img") and not el.get_text(strip=True):
                continue

            lines.append(text)

        while lines and lines[-1] == "":
            lines.pop()
        # Collapse multiple blank lines.
        result: list[str] = []
        for line in lines:
            if line == "" and (not result or result[-1] == ""):
                continue
            result.append(line)
        return "\n".join(result).strip()

    def _extract_status(
        self,
        info_post: dict[str, Any],
        chapter_links: list[dict[str, Any]],
    ) -> NovelStatus:
        text = " ".join(_text_lines(info_post.get("content") or ""))
        if _COMPLETED_RE.search(text):
            return NovelStatus.completed
        # Explicit "(Final)" chapter marker in the TOC/info text.
        if re.search(r"chapter\s+[\w\s'-]+\s*\(\s*finale?\s*\)", text, re.IGNORECASE):
            return NovelStatus.completed
        for item in chapter_links:
            post = item["post"]
            title = unescape(post.get("title") or "")
            if _FINAL_MARKER_RE.search(title):
                return NovelStatus.completed
        return NovelStatus.unknown

    def _extract_cover(self, info_post: dict[str, Any]) -> str | None:
        # Featured image first.
        featured = (info_post.get("featured_image") or "").strip()
        if featured and not _is_bad_cover(featured):
            return featured

        soup = self.scraper.make_soup(info_post.get("content") or "")
        for img in soup.select("img[src], img[data-src], img[data-orig-file]"):
            src = ""
            for attr in ("data-orig-file", "data-src", "data-lazy-src", "src"):
                val = img.get(attr)
                if isinstance(val, str) and val.strip():
                    src = val.strip()
                    break
            if not src or src.startswith("data:"):
                continue
            abs_src = self.absolute_url(src)
            if _is_bad_cover(abs_src):
                continue
            return abs_src
        return None

    def _extract_tags(self, info_post: dict[str, Any]) -> list[str]:
        tags: list[str] = []
        for t in (info_post.get("tags") or {}).values():
            name = unescape(t.get("name") or "").strip()
            if not name:
                continue
            if name.lower() in {"chinese novels", "english translations"}:
                continue
            tags.append(name)
        # Deduplicate preserving order.
        seen: set[str] = set()
        out: list[str] = []
        for t in tags:
            key = t.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(t)
        return out

    def _build_catalog(self) -> list[dict[str, Any]]:
        index = self._all_posts_index()
        links = self._projects_page_links()
        if not links:
            raise LNException("No project links found on Translation Projects page")

        catalog: list[dict[str, Any]] = []
        seen_info: set[str] = set()
        for href in links:
            path = _norm_path(href)
            post = index.get(path)
            if post is None:
                slug = _slug_of(href)
                post = self._fetch_post_by_slug(slug) if slug else None
            if post is None:
                # Try to match by normalized path more loosely.
                for p in index.values():
                    if _norm_path(p.get("URL", "")) == path:
                        post = p
                        break
            if post is None:
                raise LNException(f"Could not resolve project info post: {href}")

            info_path = _norm_path(post.get("URL", ""))
            if info_path in seen_info:
                continue
            seen_info.add(info_path)

            parsed = self._parse_info_post(post, index, log=True)
            if parsed is None:
                logger.info("Skipping non-novel project: %s", href)
                continue
            catalog.append(parsed)

        if not catalog:
            raise LNException("No novels discovered from Translation Projects page")
        return catalog

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        catalog = self._catalog()
        out: list[SearchResult] = []
        for item in catalog:
            hay = " ".join(
                [
                    item.get("title") or "",
                    item.get("zh_title") or "",
                    item.get("author") or "",
                ]
            ).lower()
            if all(t in hay for t in terms):
                out.append(
                    SearchResult(
                        title=item["title"],
                        url=item["novel_url"],
                        info=f"{item.get('chapter_count', 0)} chapters",
                        cover=item.get("cover") or None,
                    )
                )
        return out[:50]

    # -- novel ---------------------------------------------------------- #

    def _category_slug_from_url(self, url: str) -> str | None:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) >= 2 and parts[0] in {"category", "tag"}:
            return unquote(parts[-1])
        return None

    def _find_info_post(
        self,
        posts: list[dict[str, Any]],
        index: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Pick the novel info/TOC post from a set of posts."""
        # Prefer posts whose title matches the info-post pattern and that have a TOC.
        candidates: list[tuple[int, dict[str, Any]]] = []
        for post in posts:
            title = unescape(post.get("title") or "")
            if not _INFO_TITLE_RE.search(title):
                continue
            toc = self._extract_toc_chapter_links(post, index, log=False)
            if len(toc) >= 2:
                candidates.append((len(toc), post))
        if candidates:
            candidates.sort(key=lambda x: (-x[0], x[1].get("date") or ""))
            return candidates[0][1]

        # Fallback: any post with many chapter links.
        for post in posts:
            toc = self._extract_toc_chapter_links(post, index, log=False)
            if len(toc) >= 2:
                return post
        return None

    def _resolve_info_and_posts(
        self,
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """Resolve self.novel_url to (info_post, posts_index)."""
        category_slug = self._category_slug_from_url(self.novel_url)

        if category_slug:
            posts = self._fetch_posts(category=category_slug)
            index = {_norm_path(p.get("URL", "")): p for p in posts}
            info_post = self._find_info_post(posts, index)
            if info_post is None:
                raise LNException(f"No novel info/TOC post found in category {category_slug!r}")
            return info_post, index

        # Post URL (info post or chapter post).
        slug = _slug_of(self.novel_url)
        if not slug:
            raise LNException(f"Could not resolve novel URL: {self.novel_url}")

        post = self._fetch_post_by_slug(slug)
        if post is None:
            # Maybe it's a page-like URL or an odd slug; try fetching all posts and matching.
            all_posts = self._fetch_posts()
            index = {_norm_path(p.get("URL", "")): p for p in all_posts}
            post = index.get(_norm_path(self.novel_url))
            if post is None:
                raise LNException(f"Could not fetch post for URL: {self.novel_url}")
        else:
            # We have the post; we still need sibling posts for body lookup.
            # Determine its novel category.
            pass

        # If this post is an info post, use it.
        # We need an index to confirm. Build from its category.
        info_post = post
        cat_slug = self._novel_category_slug_from_post(post)
        if cat_slug:
            posts = self._fetch_posts(category=cat_slug)
            index = {_norm_path(p.get("URL", "")): p for p in posts}
        else:
            # Fall back to all posts.
            posts = self._fetch_posts()
            index = {_norm_path(p.get("URL", "")): p for p in posts}

        # Check if the resolved post is an info post.
        title = unescape(post.get("title") or "")
        if _INFO_TITLE_RE.search(title):
            toc = self._extract_toc_chapter_links(post, index, log=False)
            if len(toc) >= 2:
                return post, index

        # Not an info post - maybe a chapter URL. Find info post in same category.
        found = self._find_info_post(posts, index)
        if found is None:
            raise LNException(f"No novel info/TOC post found for {self.novel_url}")
        return found, index

    def _novel_category_slug_from_post(self, post: dict[str, Any]) -> str | None:
        """Best-effort novel category slug from a post's categories."""
        title = unescape(post.get("title") or "")
        m = _INFO_TITLE_RE.search(title)
        candidates: list[dict[str, Any]] = []
        for cat in (post.get("categories") or {}).values():
            slug = cat.get("slug") or ""
            name = unescape(cat.get("name") or "").strip()
            if not slug or _NON_NOVEL_CAT_RE.match(slug):
                continue
            candidates.append(cat)
            if m and name and name.lower() in title.lower():
                by_pos = title.lower().find("(by")
                name_pos = title.lower().find(name.lower())
                if by_pos != -1 and name_pos >= by_pos:
                    continue
                return slug

        # If not an info post title, prefer a non-author-looking category.
        # Heuristic: category name that appears in the post title (before colon) is likely the novel.
        if not m:
            for cat in candidates:
                name = unescape(cat.get("name") or "").strip()
                if name and name.lower() in title.lower():
                    return str(cat.get("slug") or "")

        # Fallback: first non-bucket category.
        if candidates:
            return str(candidates[0].get("slug") or "")
        return None

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        info_post, index = self._resolve_info_and_posts()
        title_raw = unescape(info_post.get("title") or "").strip()
        m = _INFO_TITLE_RE.search(title_raw)

        alt_title = ""
        if m:
            novel.title = m.group("en").strip()
            zh_title = m.group("zh").strip()
            if zh_title:
                novel.title = novel.title or zh_title
            author = _clean_author(m.group("author").strip())
            if author:
                novel.author = author
            alt_title = zh_title
            if alt_title and alt_title.lower() != (novel.title or "").lower():
                novel.alternative_titles = [alt_title]
        else:
            # Fallback: use post title as-is.
            novel.title = title_raw

        synopsis = self._extract_synopsis(info_post)
        if synopsis:
            novel.synopsis = synopsis

        cover = self._extract_cover(info_post)
        if cover:
            novel.cover_url = self.absolute_url(cover)

        tags = self._extract_tags(info_post)
        if tags:
            title_keys = {
                (novel.title or "").strip().lower(),
                alt_title.strip().lower(),
            }
            tags = [t for t in tags if t.strip().lower() not in title_keys]
        if tags:
            novel.tags = tags

        chapter_links = self._extract_toc_chapter_links(info_post, index, log=True)
        if not chapter_links:
            raise LNException(f"No chapters found for {self.novel_url}")

        self._bodies = {}
        seen_urls: set[str] = set()
        vol_name_to_id: dict[str, int] = {}
        volumes: list[Volume] = []
        locked = 0

        def _vol_id(name: str | None) -> int:
            key = name or "__default__"
            if key in vol_name_to_id:
                return vol_name_to_id[key]
            vid = len(volumes) + 1
            title = name if name else "Chapters"
            volumes.append(Volume(id=vid, title=title))
            vol_name_to_id[key] = vid
            return vid

        for item in chapter_links:
            post = item["post"]
            url = post.get("URL") or item["url"]
            norm = _norm_path(url)
            if norm in seen_urls:
                continue
            seen_urls.add(norm)

            content = post.get("content") or ""
            if "post-password-form" in content:
                locked += 1
                logger.warning("Skipping locked/password-protected chapter: %s", url)
                continue

            ch_title = unescape(post.get("title") or "").strip()
            ch_title = self._clean_chapter_title(ch_title, novel.title)
            chap = Chapter(
                id=len(novel.chapters) + 1,
                url=url,
                title=ch_title,
                volume=_vol_id(item.get("volume")),
            )
            self._bodies[url] = content
            # Also store by normalized path for lookup flexibility.
            self._bodies[norm] = content
            novel.chapters.append(chap)

        novel.volumes = volumes

        if locked:
            logger.warning("Skipped %d locked chapter(s) for %s", locked, self.novel_url)

        if not novel.chapters:
            raise LNException(f"No unlocked chapters found for {self.novel_url}")

        status = self._extract_status(info_post, chapter_links)
        if status != NovelStatus.unknown:
            novel.status = status.value if isinstance(status, NovelStatus) else str(status)

        logger.info(
            "Discovered %d chapters for %s",
            len(novel.chapters),
            novel.title,
        )

    def _clean_chapter_title(self, title: str, novel_title: str) -> str:
        """Strip common novel-prefix patterns from chapter titles."""
        t = " ".join(title.split())
        if not t:
            return t

        # Pattern: "<Chinese> : <English Novel Title> Chapter ..." -> keep from Chapter...
        # Also "桑歌 : Mulberry Song Chapter 1" -> "Chapter 1"
        # Also "红颜乱: Chaos Of Beauty (Epilogue)" -> "(Epilogue)" / "Epilogue"
        # Use a generic approach: if there's a colon, try to take the part after it
        # that contains the chapter marker.
        m = re.match(r"^.+?\s*[:：]\s*(.+)$", t)
        if m:
            after = m.group(1).strip()
            # If the remainder starts with the novel title, strip it.
            if novel_title:
                nt = novel_title.strip().lower()
                after_low = after.lower()
                if after_low.startswith(nt):
                    rest = after[len(novel_title) :].strip(" -–—:：")
                    if rest:
                        after = rest
            # If the remainder still looks like a chapter title, use it.
            if after and (
                re.search(
                    r"\b(?:chapter|prologue|introduction|epilogue|special|finale?|extra|side|part)\b",
                    after,
                    re.IGNORECASE,
                )
                or len(after) < len(t)
            ):
                t = after

        m = re.match(r"^\(([^()]+)\)$", t)
        if m:
            t = m.group(1).strip()
        return t.strip()

    def _clean_body_soup(self, body: Any) -> None:
        for bad in body.select(
            "div.sharedaddy, div.jp-relatedposts, nav.post-navigation, "
            "form, .wpcnt, #jp-post-flair, script, style"
        ):
            bad.decompose()

        # Strip obvious translator-credit / navigation meta paragraphs.
        for el in list(body.find_all(["p", "div", "h6", "h5", "h4", "sub", "sup"])):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            low = text.lower()
            if len(text) < 160 and re.match(
                r"^[\(\s]*(?:(?:translated|edited|proofread|cleaned)\s+by\s+[^()]+[\)\s]*)+$",
                low,
            ):
                el.decompose()
                continue
            if (
                len(text) < 220
                and re.search(
                    r"\b(?:read|refer to|check out)\s+the\s+previous\s+(?:chapter|post)\b",
                    low,
                )
                and (len(text) < 120 or low.startswith("double update"))
            ):
                el.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        html = self._bodies.pop(chapter.url, None)
        if html is None:
            html = self._bodies.pop(_norm_path(chapter.url), None)

        soup = None
        if not html:
            slug = _slug_of(chapter.url)
            post = self._fetch_post_by_slug(slug) if slug else None
            if post is not None:
                html = post.get("content") or ""
            else:
                soup = self.scraper.get_soup(chapter.url)
                if soup.select_one("form.post-password-form"):
                    raise LNException(f"Password-protected chapter: {chapter.url}")
                tag = soup.select_one("div.entry-content, div.wp-block-post-content, article")
                if tag is None:
                    raise LNException(f"No chapter body at {chapter.url}")
                self._clean_body_soup(tag)
                chapter.body = self.cleaner.extract_contents(tag)
                return

        if "post-password-form" in html:
            raise LNException(f"Password-protected chapter: {chapter.url}")

        soup = self.scraper.make_soup(html)
        body = soup.body or soup
        self._clean_body_soup(body)
        chapter.body = self.cleaner.extract_contents(body)
