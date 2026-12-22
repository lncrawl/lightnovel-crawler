"""plumlizi.com - English translations of Chinese web novels, self-hosted WordPress.

One WordPress category per novel; chapters are its posts. Announcement, donation and
site-navigation categories, and categories written in another language, are not listed.
Chapters behind a locked or protected post are refused at read time and counted as locked.

A hand-off post (a short body whose only link is one page of this site) is replaced by the
body of that page. Translator and editor credit lines ("Translated by X", "TL: X", "Edited by Y")
are removed from the body and recorded as the novel's translators and editors.
"""

from html import unescape
import re
from typing import Any, Dict, List
from urllib.parse import urljoin, urlparse

from lncrawl.core import Chapter, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

#: a category that is not a novel: notices, donations, uncategorized, or another language
_NON_NOVEL_RE = re.compile(
    r"announce|donate|uncategorized|news|update|"
    r"bahasa|indonesia|espa(?:n|ñ)ol|portugu|deutsch|fran(?:c|ç)ais|vietnam|ti(?:e|ế)ng",
    re.IGNORECASE,
)
#: "Translated by X", "TL: X", "Edited by Y", "Proofread by Z" at the start of a paragraph
_CREDIT_RE = re.compile(
    r"^\s*(translated|translation|translator|tl|edited|editing|editor|proofread|proofreading|pr)"
    r"\s*(?:by)?\s*:?\s+(.+?)\s*$",
    re.IGNORECASE,
)
#: site promo and navigation lines (the cleaner matches these case-sensitively)
_PROMO_PATTERNS = [
    r"[Pp]atreon",
    r"come over to [Dd]iscord|discord\.gg",
    r"^\s*<?\s*[Pp]revious\s*>?\s*(?:\||<?\s*)[Ii]ndex\s*>?\s*(?:\||<?\s*)[Nn]ext\s*>?\s*$",
]
#: a paragraph that is only the 'Previous | Index | Next' links of a chapter
_NAV_LINE = re.compile(r"^\s*<?\s*previous\s*\|\s*index\s*\|\s*next\s*>?\s*$", re.IGNORECASE)
#: element tags that can hold a credit line
_TEXT_TAGS = [
    "p",
    "div",
    "span",
    "h1",
    "h2",
    "h3",
    "h4",
    "strong",
    "em",
    "b",
    "i",
    "font",
]
#: a body this short whose only link is one same-site page is a hand-off to that page
_HANDOFF_MAX = 1000
#: a site-wide notice paragraph (donation box, Discord, character list, chapter links)
_PROMO_LINE = re.compile(
    r"donate by going|donations? for faster|join our discord|character list:|chapter links?:",
    re.IGNORECASE,
)
#: the cleaner puts a space between an inline tag and the punctuation after it: 'Liu <em>jie</em> .'
_INLINE_SPACE = re.compile(r"(</(?:em|i|strong|b|span|u)>) (?=[.,!?;:)’”])")


class PlumliziCrawler(WpCategoryTemplate):
    base_url = ["https://plumlizi.com/"]
    language = "en"
    has_mtl = False
    locked_body_re = re.compile(
        r"This chapter is locked|unlock this chapter|Premium Chapter", re.IGNORECASE
    )

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        for pattern in _PROMO_PATTERNS:
            self.cleaner.bad_text_regex.add(pattern)
        self.translators: List[str] = []
        self.editors: List[str] = []

    def _categories(self, query: str, pages: int) -> List[Dict[str, Any]]:
        cats = super()._categories(query, pages)

        def is_non_novel(c: Dict[str, Any]) -> bool:
            return any(
                _NON_NOVEL_RE.search(unescape(str(c.get(k) or ""))) for k in ("slug", "name")
            )

        return [c for c in cats if not is_non_novel(c) and c.get("count", 0) > 0]

    def _record_credit(self, text: str) -> bool:
        m = _CREDIT_RE.match(text)
        if not m:
            return False
        role, names = (m.group(1) or "").lower(), m.group(2) or ""
        is_editor = role.startswith(("edit", "proof", "pr"))
        target = self.editors if is_editor else self.translators
        for name in re.split(r"\s*(?:&|,| and )\s*", re.split(r"\s+from\s+", names)[0].strip(" .")):
            name = name.strip()
            if name and len(name) <= 80 and name not in target:
                target.append(name)
        return True

    def _handoff_target(self, soup: PageSoup, chapter: Chapter) -> str:
        """The one same-site page a short hand-off body links to, or '' when the body is the text."""
        if len(soup.get_text(" ", strip=True)) >= _HANDOFF_MAX:
            return ""
        # the hand-off link is often bare text (a URL in a paragraph), not an <a> element
        found = [str(a["href"]) for a in soup.select("a[href]")] + re.findall(
            r"https?://[^\s<>\"']+", soup.get_text(" ")
        )
        host = urlparse(self.home_url).netloc.lower()
        # off-site links (Discord, donation pages) are promotion; only same-site pages count
        hrefs = {urljoin(chapter.url, h.rstrip(".,;)")) for h in found}
        hrefs = {h.split("#")[0] for h in hrefs}
        hrefs = {h for h in hrefs if urlparse(h).netloc.lower() == host}
        if len(hrefs) != 1:
            return ""
        target: str = hrefs.pop()
        if urlparse(target).path.rstrip("/") == urlparse(chapter.url).path.rstrip("/"):
            return ""
        return target

    def download_chapter(self, chapter: Chapter) -> None:
        html = self.fetch_chapter_html(chapter)
        soup = self.scraper.make_soup(html)
        target = self._handoff_target(soup, chapter)
        if target:
            page = self.scraper.get_soup(target)
            body_el = page.select_one("div.entry-content") or page.select_one("article")
            if not body_el:
                raise LNException(f"No chapter body at {target}")
            if self.locked_body_re and self.locked_body_re.search(str(body_el)[:3000]):
                raise LNException(f"Locked chapter: {target}")
            soup = self.scraper.make_soup(str(body_el))
        for el in soup.find_all("p"):
            text = el.get_text(" ", strip=True)
            if _NAV_LINE.match(text):
                el.decompose()
            elif _PROMO_LINE.search(text):
                # a notice paragraph; its credit segments (Editor: X) are still recorded
                for seg in re.split(r"[|\[\]]", text):
                    self._record_credit(seg.strip())
                el.decompose()
        for el in soup.find_all(_TEXT_TAGS):
            if el.find(["p", "div"]):
                continue
            if self._record_credit(el.get_text(" ", strip=True)):
                el.extract()
        body = soup.body or soup
        text = self.cleaner.extract_contents(body)
        chapter.body = _INLINE_SPACE.sub(r"\1", text)
