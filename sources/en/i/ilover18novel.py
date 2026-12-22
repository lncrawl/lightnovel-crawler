"""ilover18novel.blogspot.com (willkissonyou / tenderflower): English translations, Blogger.

One novel per title label; posts also carry genre labels (CNovel, Spicy, R-18,
Quick Transmigration, Transmigration, Rebirth), which are not novels. Post
titles are ``[Genre] <Title> Chapter N``: the bracket prefix and the novel
title are cut from chapter titles. Novel pages (``/p/<slug>.html``) give author,
translator, summary and cover; status comes from the completed/ongoing list
pages or a ``Status:`` line on the page. R18 catalog: ``is_adult``. Bodies keep
the translator's own notes; the Ko-fi promo, the anti-theft credit line and
navigation are removed. The footer credit names the translator's own blog
(this is not a mirror site).
"""

from __future__ import annotations

import logging
import re

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_LIST_STATUS: dict[str, dict[str, str]] = {}
_BRACKET = re.compile(r"^\s*\[[^\]]+\]\s*")
_CREDIT = re.compile(r"\s*Original translation is from\b[^.]*\.", re.IGNORECASE)
_CREDIT_DIV = re.compile(r"^original translation is from\b.*stolen", re.IGNORECASE)
_KOFI = re.compile(r"buy me a coffee", re.IGNORECASE)
_NAV = re.compile(
    r"^\s*(?:<-?\s*)?(?:Back|Previous(?: Chapter)?)?\s*(?:\|\|\s*)?"
    r"(?:Index|TOC|Table of Contents)?\s*(?:\|\|\s*)?"
    r"(?:Next(?: Chapter)?\s*-?>?)?\s*>?\s*$",
    re.IGNORECASE,
)
_SEPARATOR = re.compile(r"^[~\-=\s]{3,}$")
_NOT_TAG = {"cnovel", "r-18"}


def _clean_page_title(title: str) -> str:
    title = _BRACKET.sub("", title or "")
    return re.sub(r"\s+(?:CNovel|Novel)\s*$", "", title, flags=re.IGNORECASE).strip()


def _field(lines: list[str], name: str) -> tuple[str, int]:
    """(value, next index) of a ``Name:`` / ``Name`` line: same-line remainder,
    else the following line. ("", -1) when absent."""
    pat = re.compile(rf"^{re.escape(name)}\s*:?\s*(.*)$", re.IGNORECASE)
    for i, line in enumerate(lines):
        m = pat.match(line)
        if not m:
            continue
        rest = m.group(1).strip().lstrip(":").strip()
        if rest:
            return rest, i + 1
        if i + 1 < len(lines):
            return lines[i + 1], i + 2
        return "", i + 1
    return "", -1


def _paragraphs(lines: list[str]) -> str:
    """Join <br>-split fragments (no sentence end) with a space; keep a break
    where a line ends a sentence."""
    paras: list[str] = []
    cur = ""
    for line in lines:
        if not cur:
            cur = line
        elif re.search(r"[.!?…。．][\"'”’)]?$", cur):
            paras.append(cur)
            cur = line
        else:
            cur = re.sub(r"\s+", " ", f"{cur} {line}")
    if cur:
        paras.append(cur)
    return "\n".join(paras)


class Ilover18novelCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://ilover18novel.blogspot.com/"]
    language = "en"
    is_adult = True
    excluded_label_re = re.compile(
        r"^(?:cnovel|spicy|r-18|quick transmigration|transmigration|rebirth)$",
        re.IGNORECASE,
    )

    def label_title(self, label: str) -> str:
        return _clean_page_title(super().label_title(label))

    def _page_slug(self, label: str) -> str | None:
        slug = self.novel_page_slug(label)
        if slug:
            return slug
        want = _clean_page_title(label).lower()
        for page_slug, title in self.pages().items():
            if _clean_page_title(title).lower() == want:
                return page_slug
        base = slugify(label)
        for candidate in (base + ".html", base + "-novel.html", base + "-cnovel.html"):
            if candidate in self.pages():
                return candidate
        return None

    def _list_status(self) -> dict[str, str]:
        """Novel page slug -> status, from the completed/ongoing list pages
        (cached per host)."""
        cached = _LIST_STATUS.get(self.home_url)
        if cached is not None:
            return cached
        mapping: dict[str, str] = {}
        for page, status in (
            ("completed.html", NovelStatus.completed.value),
            ("my-list-of-translations.html", NovelStatus.ongoing.value),
        ):
            try:
                soup = self.raw_soup(f"{self.home_url}p/{page}")
            except LNException:
                logger.warning("List page %s unavailable; status unknown", page)
                continue
            body = soup.select_one("div.post-body") or soup
            for a in body.select("a[href]"):
                href = str(a.get("href") or "")
                if "/p/" in href:
                    mapping.setdefault(href.rsplit("/p/", 1)[-1], status)
        _LIST_STATUS[self.home_url] = mapping
        return mapping

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        for c in novel.chapters:
            title = _BRACKET.sub("", c.title or "").strip()
            if title.lower().startswith(novel.title.lower()):
                title = title[len(novel.title) :].strip()
            if title:
                c.title = title
        tags: list[str] = []
        for entry in self.label_posts(label):
            for cat in entry.get("category", []) or []:
                term = str(cat.get("term", "")).strip()
                if term and term != label and term.lower() not in _NOT_TAG and term not in tags:
                    tags.append(term)
        if tags:
            novel.tags = tags
        slug = self._page_slug(label)
        if slug:
            status = self._list_status().get(slug)
            if status is not None:
                novel.status = status
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body") or soup.select_one("div.post")
        if body is None:
            return
        lines = [
            x.strip()
            for x in body.get_text("\n", strip=True).split("\n")
            if x.strip() and "adsbygoogle" not in x
        ]
        translator, _ = _field(lines, "Translator")
        if translator:
            novel.translators = [translator]
        author, _ = _field(lines, "Author")
        author = author.split("作者")[0].strip()
        if not author:
            # No label: the author names sit among the short lines before Summary.
            summary_at = next(
                (i for i, x in enumerate(lines) if re.match(r"^Summary\s*:?$", x, re.IGNORECASE)),
                len(lines),
            )
            for x in lines[:summary_at]:
                if (
                    len(x) <= 40
                    and re.fullmatch(r"[A-Za-z][A-Za-z .'-]*", x)
                    and x.lower() != novel.title.lower()
                    and x.lower() != label.lower()
                    and x != translator
                ):
                    author = x
        if author:
            novel.author = author
        if novel.status in (None, NovelStatus.unknown.value):
            status_value, _ = _field(lines, "Status")
            lowered = status_value.lower()
            if "complet" in lowered:
                novel.status = NovelStatus.completed.value
            elif "ongoing" in lowered:
                novel.status = NovelStatus.ongoing.value
        for i, line in enumerate(lines):
            m = re.match(r"^Summary\s*:?\s*(.*)$", line, re.IGNORECASE)
            if not m:
                continue
            synopsis: list[str] = []
            if m.group(1).strip().lstrip(":").strip():
                synopsis.append(m.group(1).strip().lstrip(":").strip())
            for x in lines[i + 1 :]:
                if x.lower() in {
                    "table of contents",
                    "contents",
                    "translator:",
                    "translator",
                } or x.startswith("Translator:"):
                    break
                synopsis.append(x)
            if synopsis:
                novel.synopsis = _paragraphs(synopsis)
            break
        img = body.find("img")
        if img is not None:
            cover = self.image_url(img)
            if cover:
                novel.cover_url = cover

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for script in body.find_all(["script", "style"]):
            script.decompose()
        for el in body.find_all(["p", "div"]):
            if el.name == "div" and el.find(["p", "div"]) is not None:
                continue  # wrapper: its leaf children are handled instead
            text = el.get_text(" ", strip=True)
            if not text:
                continue
            if (
                _KOFI.search(text)
                or _CREDIT_DIV.match(text)
                or (
                    len(text) <= 80
                    and _NAV.fullmatch(text)
                    and re.search(r"Back|Index|Next|TOC|Contents|Previous", text, re.IGNORECASE)
                )
            ):
                el.decompose()
        for node in body.find_all(string=True):
            text = str(node)
            if "original translation is from" in text.lower():
                cleaned = _CREDIT.sub("", text)
                if cleaned != text and cleaned.strip():
                    node.replace_with(cleaned)
        # Trailing separator-only elements left by the removed footer.
        for el in reversed(body.find_all(["p", "div"])):
            text = el.get_text(" ", strip=True)
            if not text or _SEPARATOR.fullmatch(text):
                el.decompose()
            else:
                break
        chapter.body = self.cleaner.extract_contents(body)
        return
