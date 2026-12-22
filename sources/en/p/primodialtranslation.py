"""Primodial Translation (primodialtranslation.com) — WordPress MangaStream translation group."""

import re

from lncrawl.core import Chapter, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.mangastream import MangaStreamTLTemplate

_PROMO_LINK_RE = re.compile(r"patreon\.com|ko-fi\.com|novelupdates\.com", re.IGNORECASE)
_PROMO_TEXT_RE = re.compile(
    r"\b(support|check out|join|rate|review)\b.{0,40}\b(patreon|ko-?fi|novel ?updates|this novel|the (translation|translators?|team))\b"
    r"|\badvance chapters?\b.{0,40}\bpatreon\b",
    re.IGNORECASE,
)
_TRANSLATOR_NOTE_RE = re.compile(r"^(tl|tn|t/n|translator|author|note)\b", re.IGNORECASE)
_PROMO_MAX_CHARS = 300
_BLOCK_TAGS = ["p", "div", "section", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"]


def _text(tag: PageSoup) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _is_promo(block: PageSoup) -> bool:
    text = _text(block)
    if not text or len(text) > _PROMO_MAX_CHARS or _TRANSLATOR_NOTE_RE.match(text):
        return False
    linked = any(
        _PROMO_LINK_RE.search(str(a.get("href") or "")) for a in block.find_all("a", href=True)
    )
    return linked or bool(_PROMO_TEXT_RE.search(text))


def _strip_promo(root: PageSoup) -> None:
    for block in reversed(root.find_all(_BLOCK_TAGS)):
        if _is_promo(block):
            prev = block.previous_sibling
            block.decompose()
            if prev.name == "hr":
                prev.decompose()


class PrimodialTranslation(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://primodialtranslation.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update({'.entry-content div[style*="display: flex"]'})

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            raise LNException("No chapter body found")
        _strip_promo(soup)
        super().parse_chapter_body(soup, chapter)
