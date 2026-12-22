"""decodednovels.ca (Decoded Novels) — human English translations of Korean web novels.

WordPress site. Each novel has a metadata page under ``/novels/<slug>/``
(alternative title, author, genre, status, summary, cover). The chapters are
posts in one WordPress category per novel, read through ``/wp-json/wp/v2``.
The category slug does not always match the novel page slug, so the category
is found from a few chapter posts linked on the novel page.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, cast
from urllib.parse import quote_plus

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_NOVEL_URL_RE = re.compile(r"^https://decodednovels\.ca/novels/([^/]+)/?$")
_POST_LINK_RE = re.compile(r"decodednovels\.ca/\d{4}/\d{2}/\d{2}/([^/]+)/?")
_LABEL_RE = re.compile(r"^(Alternative Titles?|Author|Genre|Status|Summary)\s*:?\s*(.*)$")
_LOCK_RE = re.compile(r"^\W*(locked|patreon|members? only|premium)\b", re.IGNORECASE)
_PER_PAGE = 100
_MAX_PAGES = 20
_CATEGORY_LOOKUPS = 3
_NAV_CSS = "select, hr, .collapsible-container"
_NAV_TEXT_RE = re.compile(r"^\W*(previous\b.*\bnext|toc|table of contents)\W*$", re.IGNORECASE)
_CHAPTER_LIST_RE = re.compile(r"^\W*chapter lists?\b", re.IGNORECASE)


def _original_image(url: str) -> str:
    m = re.match(r"^https?://i\d*\.wp\.com/(.+?)(\?.*)?$", url)
    return f"https://{m.group(1)}" if m else url


class DecodedNovelsCrawler(CrawlerTemplate):
    base_url = ["https://decodednovels.ca/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._bodies: Dict[str, str] = {}

    def _listing(self) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}novels/")
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = self.absolute_url(a.get("href")).split("#")[0]
            m = _NOVEL_URL_RE.match(href)
            if not m or href in seen:
                continue
            seen.add(href)
            title = re.sub(
                r"^[\s◖◗]+|[\s◖◗]+$", "", unescape(a.get_text(separator=" ", strip=True))
            )
            if not title:
                title = m.group(1).replace("-", " ").title()
            results.append(SearchResult(title=title, url=href, info=""))
        return results

    def _listing_title(self, url: str) -> str:
        for r in self._listing():
            if r.url.rstrip("/") == url.rstrip("/"):
                return r.title
        return ""

    def search(self, query: str) -> Iterable[SearchResult]:
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        return [r for r in self._listing() if all(w in r.title.lower() for w in words)][:50]

    def _get_json_list(self, path: str) -> List[Any]:
        return cast(
            List[Any],
            self.scraper.get_json(f"{self.scraper.origin}wp-json/wp/v2/{path}"),
        )

    def _category_id_from_page(self, content: PageSoup) -> Optional[int]:
        slugs: List[str] = []
        for a in content.select("a[href]"):
            m = _POST_LINK_RE.search(str(a.get("href") or ""))
            if m and m.group(1) not in slugs:
                slugs.append(m.group(1))
                if len(slugs) == _CATEGORY_LOOKUPS:
                    break
        found: List[List[int]] = []
        for slug in slugs:
            posts = self._get_json_list(f"posts?slug={quote_plus(slug)}&_fields=categories")
            if posts and posts[0].get("categories"):
                found.append([int(c) for c in posts[0]["categories"]])
        if not found:
            return None
        shared = set(found[0]).intersection(*found[1:])
        for c in found[0]:
            if c in shared:
                return c
        return None

    def _fetch_posts(self, category_id: int) -> List[Dict[str, Any]]:
        posts: List[Dict[str, Any]] = []
        page = 1
        while page <= _MAX_PAGES:
            try:
                resp = self.scraper.get(
                    f"{self.scraper.origin}wp-json/wp/v2/posts"
                    f"?categories={category_id}&per_page={_PER_PAGE}&page={page}"
                    "&orderby=date&order=asc&_fields=id,link,title,content"
                )
            except Exception as e:
                if page > 1 and str(e).startswith("HTTP Error 400"):
                    break
                raise
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            posts.extend(batch)
            total_pages = resp.headers.get("X-WP-TotalPages")
            if total_pages is not None and page >= int(total_pages):
                break
            if len(batch) < _PER_PAGE:
                break
            page += 1
        return posts

    @staticmethod
    def _labels(lines: List[str]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for i, line in enumerate(lines):
            m = _LABEL_RE.match(line)
            if not m or m.group(1) in out:
                continue
            value = m.group(2).strip().lstrip(":").strip()
            if not value and i + 1 < len(lines):
                value = lines[i + 1].lstrip(":").strip()
            if m.group(1) == "Summary":
                body = [m.group(2)] if m.group(2) else []
                for line_item in lines[i + 1 :]:
                    s = line_item.strip()
                    if s.upper().startswith("CHAPTER LIST") or re.fullmatch(
                        r"[^.!?]{1,80}Chapter \d+", s
                    ):
                        break
                    body.append(line_item)
                out["Summary"] = "\n".join(x for x in body if x.strip()).strip()
                continue
            out[m.group(1)] = value
        return out

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        content = soup.select_one(".entry-content") or soup.body
        if not content:
            raise LNException(f"Missing novel page content at {novel.url}")
        lines = [
            line.strip()
            for line in content.get_text(separator="\n", strip=True).split("\n")
            if line.strip()
        ]
        info = self._labels(lines)

        category_id = self._category_id_from_page(content)
        if category_id is None:
            raise LNException(f"No chapter category found for {novel.url}")
        novel.title = self._listing_title(novel.url)
        if not novel.title:
            cats = self._get_json_list(f"categories?include={category_id}&_fields=name")
            novel.title = unescape(cats[0]["name"]).strip() if cats else ""

        img = content.find("img", src=True)
        if img:
            novel.cover_url = _original_image(self.absolute_url(img.get("src")))

        alt = info.get("Alternative Titles") or info.get("Alternative Title")
        if alt:
            novel.alternative_titles = [
                t.strip() for t in re.split(r"\s+/\s+|,\s+", alt) if t.strip()
            ]
        if info.get("Author"):
            novel.author = info["Author"]
        if info.get("Genre"):
            novel.tags = [g.strip() for g in info["Genre"].split(",") if g.strip()]
        if info.get("Summary"):
            novel.synopsis = info["Summary"]

        status = info.get("Status", "").lower()
        if "complete" in status:
            novel.status = "Completed"
        elif "ongoing" in status:
            novel.status = "Ongoing"
        elif "hiatus" in status:
            novel.status = "Hiatus"

        skipped = 0
        seen = set()
        for post in self._fetch_posts(category_id):
            if post["link"] in seen:
                continue
            seen.add(post["link"])
            rendered = post["content"]["rendered"] or ""
            body_text = self.scraper.make_soup(rendered).get_text(separator=" ", strip=True)
            if len(body_text) < 200 and _LOCK_RE.match(body_text):
                skipped += 1
                continue

            self._bodies[post["link"]] = rendered
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=post["link"],
                    title=unescape(post["title"]["rendered"]).strip(),
                )
            )

        if skipped:
            logger.info("Skipped %d locked chapter(s) of %s", skipped, novel.title)
        if not novel.chapters:
            logger.warning("No readable chapters found for %s", novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        rendered = self._bodies.pop(chapter.url, None)
        if rendered is None:
            slug = chapter.url.rstrip("/").rsplit("/", 1)[-1]
            posts = self._get_json_list(f"posts?slug={quote_plus(slug)}&_fields=content")
            rendered = posts[0]["content"]["rendered"] if posts and posts[0].get("content") else ""
        soup = self.scraper.make_soup(rendered)
        root = soup.body or soup
        for el in root.select(_NAV_CSS):
            el.decompose()
        for el in root.find_all(["div", "p", "nav", "ul"]):
            text = el.get_text(separator=" ", strip=True)
            if not text:
                continue
            if _CHAPTER_LIST_RE.match(text) and not el.find("p"):
                el.decompose()
                continue
            links = el.find_all("a")
            if not links:
                continue
            link_text = sum(len(a.get_text(separator=" ", strip=True)) for a in links)
            if _NAV_TEXT_RE.match(text) or (len(links) >= 2 and link_text / len(text) > 0.8):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(root)
