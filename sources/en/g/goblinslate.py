"""Goblinslate (goblinslate.com) - WordPress, human-translated CN webnovels.

One WP category = one novel, posts = chapters, discovered through the REST
API (``/wp-json/wp/v2/categories``); the "CN Webnovels" parent bucket and the
updates/wiki categories are not novels. The REST post content is empty on
this site, so chapter bodies come from the chapter page HTML
(``.entry-content.gs-chapter__body``) instead. Recent chapters are
password-protected Patreon-advance releases gated by a site plugin
(REST still reports ``content.protected`` false): protected-flagged
posts are skipped by the template, and ``download_chapter`` refuses any other
locked chapter on sight of the gate form.
The site prepends Patreon/ebook banners and repeats an anti-piracy line
between paragraphs; both are stripped. The category archive doubles as the
novel page and gives author and status; og:image is the site logo, so no
cover is reachable.
"""

from html import unescape
import logging
import re
from typing import Any, Dict

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_BANNER_RE = re.compile(
    r"\b(Patreon|Buy ?me a ?Coffee|BuymeaCoffee)\b.*\b(member|advance|ebook|shop|sponsor|available)\b"
    r"|\bEbook\b.*\b(now available|buy it)\b",
    re.IGNORECASE,
)
_STOLEN_RE = re.compile(
    r"^This chapter was stolen from\b.{0,120}?Please read (it|the chapter) at\b",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
    "canceled": NovelStatus.cancelled,
}


class GoblinSlateCrawler(WpCategoryTemplate):
    base_url = ["https://goblinslate.com/"]
    language = "en"

    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "cn-webnovels",  # parent bucket grouping every novel category
        "goblin-updates",  # site announcements, not a novel
        "webnovel-wiki",  # wiki entries, not a novel
    }

    category_search = True
    skip_locked_posts = True

    locked_body_re = re.compile(
        r"Premium Chapter Locked|This chapter is locked|unlock this chapter"
        r"|password protected|this (post|content|chapter) is protected",
        re.IGNORECASE,
    )

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        if cat.get("description"):
            text = unescape(re.sub(r"<[^>]+>", " ", str(cat["description"])))
            novel.synopsis = text.replace("\r\n", "\n").strip()
        try:
            page = self.scraper.get_soup(novel.url)
        except Exception as e:
            logger.info("Novel page %s unavailable: %s", novel.url, e)
            return
        meta = page.select_one(".gs-novel-header__meta")
        if not meta:
            return
        for span in meta.find_all("span"):
            text = " ".join(span.text.split())
            if text.lower().startswith("by "):
                novel.author = text[3:].strip()
            status = _STATUS.get(text.lower())
            if status is not None:
                novel.status = status.value
            else:
                for cls in str(span.get("class") or "").split():
                    suffix = cls.rsplit("--", 1)[-1].lower()
                    if suffix in _STATUS:
                        novel.status = _STATUS[suffix].value

    def download_chapter(self, chapter: Chapter) -> None:
        if self.locked_title_re and self.locked_title_re.search(chapter.title or ""):
            raise LNException(f"Locked chapter: {chapter.url}")
        soup = self.scraper.get_soup(chapter.url)
        if soup.find("input", attrs={"type": "password"}):
            raise LNException(f"Locked chapter: {chapter.url}")
        entry = soup.select_one(".gs-chapter__body") or soup.select_one(".entry-content")
        if not entry:
            raise LNException(f"No chapter body container at {chapter.url}")
        if self.locked_body_re and self.locked_body_re.search(entry.text[:3000]):
            raise LNException(f"Locked chapter: {chapter.url}")
        # Site banners prepended to the story (first paragraphs only).
        for p in entry.find_all("p", recursive=False)[:3]:
            if _BANNER_RE.search(p.text):
                p.decompose()
        # Anti-piracy lines woven between paragraphs.
        for tag in entry.find_all(["span", "p"]):
            text = tag.text
            if len(text) < 300 and _STOLEN_RE.match(text):
                tag.decompose()
        chapter.body = self.cleaner.extract_contents(entry)
