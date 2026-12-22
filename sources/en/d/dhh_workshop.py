"""dhh-workshop.blogspot.com (DHH Workshop) — English team translations, Blogger.

One label per novel, but the label list also holds genre, tag and noise labels.
A label is a novel when its posts name a novel page of the static-pages feed:
the page title is the post-title prefix of most of its posts, or the label
name is contained in the page title. One label is kept per page.
Bodies are ``div.post-body`` on each post.

Metadata comes from each novel's page: "Author:" block, "Author's words"
blurb, "Key words:" tags, first body image as cover. Translator and editor are
read from the About page's "composed of: X and Y" line (the one who handles
the Chinese translates, the other edits). Left empty when that line does not parse.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
from typing import Any, cast

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _clean_title

logger = logging.getLogger(__name__)
_ABOUT_FALLBACK = "about.html"
_CLOSING_RE = re.compile(
    r"^\s*(?:best regards|regards|sincerely|cheers|thanks|thank you)\s*[,.!]?\s*$",
    re.IGNORECASE,
)
_WORDS_RE = re.compile(r"^Author[’']s\s+(words|note)\s*:?$", re.IGNORECASE)
_TEAM_RE = re.compile(r"composed of:\s*(\w+)\s+and\s+(\w+)", re.IGNORECASE)
_ROLE_RE = re.compile(r"(\w+)\s+handles the Chinese", re.IGNORECASE)
_CREDIT_RE = re.compile(r"^\s*Translated by Team DHH\b", re.IGNORECASE)
# the credit sentence only: up to a period ending a sentence, or the end of the line
_CREDIT_SENT_RE = re.compile(
    r"^\s*Translated by Team DHH[^\n]*?(?:\.(?=\s|$)|(?=\n)|$)", re.IGNORECASE
)
_STOP_RE = re.compile(
    r"^(Key words|Tables? of Contents|Chapters?\b|\d+ chapters?|Total of)",
    re.IGNORECASE,
)


def _lines(node: Any) -> list[Any]:
    return [
        s
        for s in (
            x.replace("\u200b", "").strip() for x in node.get_text("\n", strip=True).split("\n")
        )
        if s
    ]


def _key(text: str) -> str:
    """Lowercase words only: punctuation and case dropped, non-Latin letters kept."""
    return " ".join(re.sub(r"[\W_]+", " ", text.lower()).split())


class DhhWorkshopCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://dhh-workshop.blogspot.com/"]
    language = "en"
    #: genre and tag labels of the site (never a novel)
    excluded_label_re = re.compile(
        r"^(?:modern|romance|esports|female lead|lol|league of legends|pro gaming"
        r"|video games|chinese|college life|web novel|secret crush|writer|short story"
        r"|internet|dota|xianxia|entertainment industry|kings of glory|strike of kings)$",
        re.IGNORECASE,
    )
    body_selector = "div.post-body"

    def _novel_pages(self) -> dict[str, tuple[str, str]]:
        """Novel pages of the static-pages feed: title key -> (slug, cleaned title)."""
        pages: dict[str, Any] = {}
        for slug, title in self.pages().items():
            if self.excluded_page_re.search(slug[:-5]):
                continue
            title = self._clean_page_title(title)
            if title:
                pages.setdefault(_key(title), (slug, title))
        return pages

    def _owners(self) -> dict[str, tuple[str, str, str]]:
        """label -> (page slug, page title, page title key), one label per novel page."""
        cache = self._cache()
        if "owners" in cache:
            return cast(dict[str, tuple[str, str, str]], cache["owners"])
        pages = self._novel_pages()
        best: dict[str, tuple[Any, ...]] = {}
        for label in self._candidate_labels():
            sample = self.label_posts(label)
            if len(sample) < 2:
                continue
            lk = _key(label)
            prefixes = Counter(
                _key(
                    _clean_title(
                        self.post_title_chapter_re.sub("", e.get("title", {}).get("$t", ""))
                    )
                )
                for e in sample
            )
            top, count = prefixes.most_common(1)[0]
            owner: str | None
            if top in pages:
                owner = top
            else:
                # the label names a page it is part of: "secret room" in "... in a secret room"
                owner = max(
                    (pk for pk in pages if f" {lk} " in f" {pk} "),
                    key=len,
                    default=None,
                )
            if owner is None or count / len(sample) < 0.5:
                continue
            rank = (
                lk == owner,
                len(set(lk.split()) & set(owner.split())),
                count / len(sample),
                len(sample),
            )
            if owner not in best or rank > best[owner][0]:
                best[owner] = (rank, label)
        owners: dict[str, tuple[str, str, str]] = {}
        for owner, (_, label) in best.items():
            slug, title = pages[owner]
            owners[label] = (slug, title, owner)
        cache["owners"] = owners
        return owners

    def _candidate_labels(self) -> list[Any]:
        data = self._summary()
        terms = [c.get("term", "") for c in data.get("feed", {}).get("category", [])]
        return [
            t
            for t in terms
            if t
            and t.lower() not in self.excluded_labels
            and not (self.excluded_label_re and self.excluded_label_re.search(t))
        ]

    def list_labels(self) -> list[Any]:
        return list(self._owners())

    def label_title(self, label: str) -> str:
        owned = self._owners().get(label)
        return owned[1] if owned else super().label_title(label)

    def _summary(self) -> dict[str, Any]:
        """Blog feed summary (no entries), read once per instance: labels and blog title."""
        if not hasattr(self, "_summary_feed"):
            self._summary_feed = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary?alt=json&max-results=0"
            )
        return cast(dict[str, Any], self._summary_feed)

    def _about_url(self) -> str:
        """The static page titled "About" (slug from pages()), else the usual slug."""
        for slug, title in self.pages().items():
            if _key(title) == "about":
                return f"{self.home_url}p/{slug}"
        return f"{self.home_url}p/{_ABOUT_FALLBACK}"

    def _team(self) -> Any:
        """(translator, editor) from the About page, or None when it is missing or does not parse.
        Read once per instance."""
        if not hasattr(self, "_team_cache"):
            self._team_cache = self._read_team()
        return self._team_cache

    def _read_team(self) -> tuple[str, str] | None:
        try:
            text = self.raw_soup(self._about_url()).get_text(" ", strip=True)
        except Exception as e:  # 404, network or bot wall: the credits stay empty  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning("About page unavailable, translator and editor left empty: %s", e)
            return None
        team, role = _TEAM_RE.search(text), _ROLE_RE.search(text)
        if not team or not role:
            return None
        pair = [team.group(1), team.group(2)]
        translator = next((n for n in pair if n.lower() == role.group(1).lower()), None)
        editor = next((n for n in pair if n != translator), None) if translator else None
        return (cast(str, translator), cast(str, editor)) if editor else None

    def _signoff_re(self) -> Any:
        """The blog's team sign-off line, from its title: "X Translations" -> "X Translation Team"."""
        if not hasattr(self, "_signoff_cache"):
            title = ((self._summary().get("feed") or {}).get("title") or {}).get("$t", "")
            words = title.split()
            pattern = None
            if words:
                last = re.sub(r"s$", "", words[-1], flags=re.IGNORECASE)
                parts = [re.escape(w) for w in words[:-1]]
                parts.append(re.escape(last) + ("s?" if last != words[-1] else ""))
                pattern = re.compile(r"^\s*" + r"\s+".join(parts) + r"\s+Team\s*$", re.IGNORECASE)
            self._signoff_cache = pattern
        return self._signoff_cache

    def _strip_signoff(self, body: Tag) -> None:
        """Removes the team sign-off ("Best regards," and the team line) wherever it sits."""
        team_re = self._signoff_re()
        if team_re is None:
            return
        for node in body.find_all(string=team_re):
            block = node.find_parent(["div", "p"])
            gap, prev = [], node.previous_sibling
            while prev is not None and (
                getattr(prev, "name", None) == "br"
                or (isinstance(prev, NavigableString) and not prev.strip())
            ):
                gap.append(prev)
                prev = prev.previous_sibling
            if isinstance(prev, NavigableString) and _CLOSING_RE.match(prev):
                gap.append(prev)
            else:
                gap = []  # no closing line: only the team line goes
            for n in gap + [node]:
                n.extract()
            if block is not None and block is not body and not block.get_text(strip=True):
                block.decompose()

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        owned = self._owners().get(label)
        if owned is None:
            logger.warning("No novel page for label %s: metadata left empty", label)
            return
        body = self.raw_soup(f"{self.home_url}p/{owned[0]}").select_one("div.post-body")
        if body is None:
            logger.warning("No novel text on %s: metadata left empty", owned[0])
            return
        lines = _lines(body)
        team = self._team()
        if team:
            novel.translators, novel.editors = [team[0]], [team[1]]
        img = body.find("img")
        if img:
            novel.cover_url = self.image_url(img)
        if any(line.lower().startswith("web novel") for line in lines):
            novel.edition = "Web Novel"
        if any(line.rstrip(".").lower() == "abandoned" for line in lines):
            novel.status = NovelStatus.cancelled.value
        for i, line in enumerate(lines):
            if line.rstrip(":").lower() == "author" and i + 1 < len(lines):
                name = lines[i + 1]
                if i + 4 < len(lines) and lines[i + 2] == "(" and lines[i + 4] == ")":
                    name = f"{name} ({lines[i + 3]})"
                novel.author = name
                break
        start = next((i + 1 for i, line in enumerate(lines) if _WORDS_RE.match(line)), None)
        if start is not None:
            para: list[Any] = []
            for line in lines[start:]:
                if _STOP_RE.match(line):
                    break
                para.append(line)
            novel.synopsis = "\n".join(para)
        m = re.search(r"Key words:\s*(.+)", "\n".join(lines))
        if m:
            novel.tags = [t.strip() for t in m.group(1).split(",") if t.strip()]

    def download_chapter(self, chapter: Chapter) -> None:
        body = self.raw_soup(chapter.url).select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        # the credit is a <div> paragraph (no <p> in the raw HTML), matched on its text.
        # Only the credit sentence goes; prose sharing the block stays. A block left empty is removed.
        for node in body.find_all(string=_CREDIT_RE):
            block = node.find_parent(["div", "p"])
            rest = _CREDIT_SENT_RE.sub("", str(node), count=1)
            if rest.strip():
                node.replace_with(NavigableString(rest))
            else:
                node.extract()
            if block is not None and not block.get_text(strip=True):
                block.decompose()
        self._strip_signoff(body)
        # the post repeats the novel title as its first line; the downloader adds its own heading
        title_key = _key(getattr(self, "_novel_title", None) or "")
        if title_key:
            for node in body.find_all(string=True, limit=12):
                if not node.strip():
                    continue
                if _key(node) == title_key:
                    node.extract()
                break
        chapter.body = self.cleaner.extract_contents(body)
        return
