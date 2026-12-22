"""sodadays.blogspot.com (soda days) — English adult novel translations, Blogger.

One label = one novel. Chapter posts carry the novel's label and are titled
"<Label> Chapter N". The novel's info post (type label "Novel") carries the
label too, and its title is the novel's title; it holds the status, the
synopsis (modal), the cover and the genre tags. Free chapters are the public
feed. The "Advanced Chapters" are sold ahead of release and are not in it.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, cast
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

#: site-level words that are never a novel label (type, status, audience, genres)
_NON_NOVEL = re.compile(
    r"^(?:novels?|chapters?|advanced chapters?|ongoing|completed|dropped|hiatus|"
    r"series|projects?|adult|romance|modern day|new)$",
    re.IGNORECASE,
)
_TYPE_LABEL = "Novel"  # the info post's type label on this site
#: a synopsis that only says the novel moved elsewhere is no synopsis
_RELOCATED = re.compile(r"^this novel is moving to\b", re.IGNORECASE)
#: info-post status words, most decisive first
_STATUS = [
    ("dropped", NovelStatus.cancelled.value),
    ("completed", NovelStatus.completed.value),
    ("hiatus", NovelStatus.hiatus.value),
    ("ongoing", NovelStatus.ongoing.value),
]
_INFO_TTL = 12 * 3600
_INFO: dict[str, dict[str, Any]] = {}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _norm(text: str) -> str:
    """Lowercase words, no punctuation or extra spaces: "Heart." -> "heart"."""
    return " ".join(re.findall(r"\w+", (text or "").lower()))


class SodaDaysCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://sodadays.blogspot.com/"]
    language = "en"
    excluded_label_re = _NON_NOVEL
    body_selector = "article#reader"

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        # Genre and trope labels have no chapter posts; a novel label does.
        return [t for t in super().list_labels() if self._has_chapters(t)]

    def _has_chapters(self, label: str) -> bool:
        for e in self.label_posts(label):
            title = _clean(e.get("title", {}).get("$t", ""))
            cut = _clean(self.post_title_chapter_re.sub("", title))
            if cut != title and cut.lower() == label.lower():
                return True
        return False

    def _info(self) -> list[dict[str, Any]]:
        """The type-label posts (novel info pages): title, link, labels."""
        hit = _INFO.get(self.home_url)
        if hit is None or time.time() - hit["ts"] > _INFO_TTL:
            posts: list[dict[str, Any]] = []
            start = 1
            for _ in range(20):
                data = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/summary/-/{_TYPE_LABEL}"
                    f"?alt=json&max-results=150&start-index={start}"
                )
                feed = data.get("feed", {})
                batch = feed.get("entry") or []
                for e in batch:
                    link = next(
                        (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                        None,
                    )
                    posts.append(
                        {
                            "title": _clean(e.get("title", {}).get("$t", "")),
                            "link": link,
                            "cats": [c.get("term", "") for c in e.get("category", [])],
                        }
                    )
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
                start += len(batch)
                if not batch or start > total:
                    break
            hit = _INFO[self.home_url] = {"ts": time.time(), "posts": posts}
        return cast(list[dict[str, Any]], hit["posts"])

    def _info_of(self, label: str) -> dict[str, Any] | None:
        """The one info post carrying the label, or None."""
        hits = [p for p in self._info() if label in p["cats"]]
        return hits[0] if len(hits) == 1 else None

    def label_title(self, label: str) -> str:
        info = self._info_of(label)
        return info["title"] if info else super().label_title(label)

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        novel.title = self.label_title(label)
        labels = set(self.list_labels()) | {label}
        names = {_norm(x): x for x in labels if _norm(x)}
        # A post belongs to the novel its title starts with ("Heart Chapter 42"
        # filed under Baby goes to Heart); with no such novel, to its own label.
        posts: list[Any] = []
        for lab in labels:
            for e in self._source_feed(lab):
                if self._home(e.get("title", {}).get("$t", ""), lab, names) == label:
                    posts.append(e)
        info_links = {p["link"] for p in self._info() if label in p["cats"]}
        chapters: list[Chapter] = []
        seen = set()
        for e in sorted(posts, key=lambda e: e.get("published", {}).get("$t", "")):
            link = next(
                (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                None,
            )
            title = _clean(e.get("title", {}).get("$t", ""))
            if not link or link in seen or link in info_links or self.skip_title_re.search(title):
                continue
            seen.add(link)
            chapters.append(
                Chapter(
                    id=len(chapters) + 1,
                    title=self._drop_name(novel, title, label),
                    url=link,
                    volume=1,
                )
            )
        if not chapters:
            raise LNException(f"No free chapter posts under label {label}")
        novel.chapters = chapters
        novel.volumes = [Volume(id=1)]

    def _source_feed(self, label: str) -> list[dict[str, Any]]:
        """Every entry of a label's summary feed."""
        entries: list[dict[str, Any]] = []
        start = 1
        for _ in range(20):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
                f"?alt=json&max-results=150&start-index={start}"
            )
            feed = data.get("feed", {})
            batch = feed.get("entry") or []
            entries.extend(batch)
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            start += len(batch)
            if not batch or start > total:
                break
        return entries

    def _home(self, title: str, origin: str, names: dict[str, str]) -> str:
        """The novel a post belongs to: the longest novel name its title starts
        with (exactly, or followed by a space), else the label it came from."""
        cut = _norm(self.post_title_chapter_re.sub("", title or ""))
        best = None
        for key, lab in names.items():
            if (cut == key or cut.startswith(key + " ")) and (
                best is None or len(key) > len(best[0])
            ):
                best = (key, lab)
        return best[1] if best else origin

    def _drop_name(self, novel: Novel, title: str, label: str) -> str:
        """ "Dragon Chapter 14" -> "Chapter 14": the novel name prefix goes."""
        for name in (label, novel.title):
            cut = re.sub(rf"^\s*{re.escape(name)}\s+(?=\S)", "", title, flags=re.IGNORECASE)
            if cut != title:
                return _clean(cut)
        return _clean(title)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        info = self._info_of(label)
        if info is None or not info["link"]:
            logger.warning("No info post for label %s; metadata unavailable", label)
            return
        soup = self.raw_soup(info["link"])
        main = soup.select_one("main") or soup

        statuses = {
            str(s.get("data-status", "") or "").lower() for s in main.select("span[data-status]")
        }
        for word, status in _STATUS:
            if word in statuses:
                novel.status = status
                break

        # The info post's "Adult" label marks an adult novel; no label, no flag.
        novel.is_adult = any(c.lower() == "adult" for c in info["cats"])
        novel.tags = [
            c for c in info["cats"] if c != label and c != _TYPE_LABEL and not _NON_NOVEL.search(c)
        ]

        synopsis = soup.select_one("#synopsis")
        if synopsis is not None:
            lines = [_clean(x) for x in synopsis.get_text("\n").split("\n")]
            kept = [x for x in lines if x and x.lower() != "close modal"]
            if not any(_RELOCATED.match(x) for x in kept):
                novel.synopsis = "\n".join(kept)

        img = main.select_one("img")
        if img is not None:
            novel.cover_url = self.image_url(img)
