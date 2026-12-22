"""carpeado-plotka.blogspot.com (Carpeado Traduz) — pt-BR amateur translations
of web/light novels, Blogger, one label per novel.

Shape of the catalog (verified against the posts feed): 221 chapter posts
titled "Chapter N: ..." (the English marker is used even in Portuguese
posts; the body heads itself "Capítulo N") plus one index post per novel
titled with the full novel title. The index post carries the synopsis,
cover and an ``#extra-info`` dt/dd block (Autor, Outros Nomes, Tags) and
the novel's genre/status/format/rating labels, which appear on no chapter
post. Chapter posts carry only the novel's title label plus the generic
Chapter/Project labels.

Novel titles therefore come from the index post, never from the chapters:
a label can be a short form of the title ("Ms. Elf!" for the long index
title, "OrcEroica" without the space). The title label of an index post is
derived structurally — the category matching the index title compactly,
or word-for-word inside it (whole words only, and never a status,
format or genre label, so a genre word inside a longer title word
never wins); the category shared with that novel's chapter posts and
with no other index post is preferred over those weaker matches. No
label or title is hardcoded. Genres,
status and edition are read from the index post's categories, classified
by generic anchored vocabularies in both languages (a bare number is a
rating, never a genre). Two listed projects have an index post only and
no chapters yet; they stay in the catalog and refuse to open until a
chapter is posted.

Search builds the catalog on demand: deriving the
catalog walks the summary feed once (about 50 posts per page) instead of
one feed per label. The builder raises on an incomplete walk, so a
partial catalog is never stored. ``novel_url`` may be a ``/search/label/``
URL or any post URL of the novel (index or chapter); a post URL is
resolved to its title label through the same feed walk.

Chapters are free Blogger posts — there is no lock mechanism on the site
(the donation modal is theme boilerplate outside the article), so the
locked check below is only a defensive phrase match. The "Translation
MTL RAW" reader-settings widget in the page footer is theme boilerplate
present on every page, outside the article: it is not a per-novel MTL
signal and is never read. A novel whose index categories declare
machine translation (anchored PT/EN phrases) is filtered out of
search/browse; an extra-info declaration, which the feed-only catalog
builder does not fetch, only sets ``is_mtl`` when opened directly.

Chapter text sits in ``article.txt``; its first ``<p>`` can be a bare
"Capítulo N – ..." heading repeated from the post title and is dropped.
"""

from __future__ import annotations

from collections import Counter
import logging
import re
from typing import Any, cast
import unicodedata
from urllib.parse import quote, unquote_plus

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import (
    _MAX_PAGES,
    BloggerLabelTemplate,
    _alt_link,
    _clean_title,
    _publish_order,
)

logger = logging.getLogger(__name__)

#: numbered chapter post ("Chapter 130: ...", "Chapter116: ...", PT variants)
_CHAPTER_RE = re.compile(
    r"^\s*(?:chapter|cap[ií]tulo|chap\.?|ch\.?|episode|epis[oó]dio|ep\.?)\s*\.?\s*\d+",
    re.IGNORECASE,
)
#: unnumbered special chapter posts a label feed can hold besides chapters
_SPECIAL_RE = re.compile(
    r"^\s*(?:prologue|pr[oó]logo|epilogue|ep[ií]logo|side\s+story"
    r"|hist[oó]ria\s+paralela|extra|b[oô]nus|bonus|special|one[\s-]shot)\b",
    re.IGNORECASE,
)
_PROLOGUE_RE = re.compile(r"^\s*(?:prologue|pr[oó]logo)\b", re.IGNORECASE)
_EPILOGUE_RE = re.compile(r"^\s*(?:epilogue|ep[ií]logo)\b", re.IGNORECASE)
#: the bare chapter heading that heads a chapter body ("Capítulo 130 – ...")
_CHAPTER_HEAD_RE = re.compile(r"^\s*(?:chapter|cap[ií]tulo|chap\.?|ch\.?)\s*\d+\b", re.IGNORECASE)
#: volume marker inside a chapter title ("Chapter 04 - Vol 03: ...")
_VOLUME_RE = re.compile(r"\bvol(?:ume)?\.?\s*0*(\d+)", re.IGNORECASE)
_SKIP_TITLE_RE = re.compile(
    r"^\s*(?:announcement|notice|index|table of contents|aviso|an[uú]ncio|comunicado)\b",
    re.IGNORECASE,
)
#: a bare number category is a rating ("7.5"), never a genre or a title label
_RATING_RE = re.compile(r"^\d+(?:[.,]\d+)?$")
#: per-novel MTL declaration, anchored phrases only (the page-footer theme
#: widget "Translation MTL RAW" sits outside the article and is not read)
_MTL_RE = re.compile(
    r"\bmtl\b|machine[\s-]?translat(?:ion|ed)|ai[\s-]?translat(?:ion|ed)"
    r"|tradu[çc][ãa]o autom[aá]tica|traduzid[oa] automaticamente"
    r"|tradu[çc][ãa]o por m[aá]quina",
    re.IGNORECASE,
)
#: labels that are never novels (template fallback list_labels only; the
#: catalog itself is derived structurally and does not use this list)
_EXCLUDED_LABELS = {
    "projeto",
    "projects",
    "projetos",
    "series",
    "serie",
    "série",
    "capítulo",
    "capitulo",
    "wn",
    "ln",
    "manga",
    "manhwa",
    "manhua",
    "raw",
    "mtl",
    "dropped",
    "cancelado",
    "cancelled",
    "canceled",
    "completo",
    "complete",
    "completed",
    "ativo",
    "em andamento",
    "pausado",
    "hiatus",
    "hiato",
    "nsfw",
    "adult",
    "adulto",
}
#: generic genre/demographic vocabulary (PT + EN), anchored: a label that is
#: exactly a genre word or a bare rating number is not a novel title label
_EXCLUDED_LABEL_RE = re.compile(
    r"^(?:\d+(?:[.,]\d+)?|"
    r"fantasia|fantasy|aventura|adventure|ação|acao|action|comédia|comedia|comedy"
    r"|romance|drama|ecchi|harem|isekai|shounen|shoujo|seinen|josei"
    r"|psicológico|psicologico|psychological|slice of life|sci-fi"
    r"|ficção científica|ficcao cientifica|science fiction|horror|terror|mistério"
    r"|misterio|mystery|suspense|thriller|artes marciais|martial arts|magia|magic"
    r"|masmorra|dungeon|reencarnação|reencarnacao|reincarnation|regressão|regressao"
    r"|regression|transmigração|transmigracao|transmigration|vida escolar|school life"
    r"|militar|military|guerra|war|vampiro|vampire|demônio|demonio|demon|jogo|game"
    r"|histórico|historico|historical|yuri|yaoi|bl|gl|nsfw|adulto|adult|maduro"
    r"|mature|erótico|erotico|sobrenatural|supernatural|culinária|culinaria"
    r"|cooking|agricultura|farming|escolar|academia|academy)$",
    re.IGNORECASE,
)
_GENERIC_LABELS = {
    "project",
    "projeto",
    "projects",
    "projetos",
    "series",
    "serie",
    "série",
    "chapter",
    "capítulo",
    "capitulo",
    "post",
    "posts",
    "novel",
    "novels",
    "novela",
    "novelas",
}
_STATUS_LABELS = {
    "ongoing": NovelStatus.ongoing.value,
    "em andamento": NovelStatus.ongoing.value,
    "andamento": NovelStatus.ongoing.value,
    "ativo": NovelStatus.ongoing.value,
    "atualizando": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "completo": NovelStatus.completed.value,
    "concluído": NovelStatus.completed.value,
    "concluido": NovelStatus.completed.value,
    "finalizado": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "hiato": NovelStatus.hiatus.value,
    "pausado": NovelStatus.hiatus.value,
    "pausa": NovelStatus.hiatus.value,
    "on hold": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
    "cancelado": NovelStatus.cancelled.value,
    "cancelled": NovelStatus.cancelled.value,
    "canceled": NovelStatus.cancelled.value,
    "abandonado": NovelStatus.cancelled.value,
    "descontinuado": NovelStatus.cancelled.value,
    "discontinued": NovelStatus.cancelled.value,
}
_FORMAT_LABELS = {
    "wn": "Web Novel",
    "web novel": "Web Novel",
    "ln": "Light Novel",
    "light novel": "Light Novel",
    "manga": "Manga",
    "manhwa": "Manhwa",
    "manhua": "Manhua",
    "raw": "Raw",
    "original": "Original",
}
_ADULT_GENRES = {
    "ecchi",
    "adulto",
    "adult",
    "nsfw",
    "maduro",
    "mature",
    "erótico",
    "erotico",
    "hentai",
}
_FEED_PAGE_SIZE = 150
_CATALOG_KEY = "carpeado_plotka_novels_v3"


def _compact(text: str) -> str:
    """Letters/digits only, accent- and case-folded ("OrcEroica" -> "orceroica")."""
    decomposed = unicodedata.normalize("NFKD", (text or "").casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", plain)


def _entry_title(entry: dict[str, Any]) -> str:
    return str((entry.get("title") or {}).get("$t", "") or "").strip()


def _entry_categories(entry: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for cat in entry.get("category") or []:
        if isinstance(cat, dict):
            term = str(cat.get("term") or "").strip()
            if term:
                out.append(term)
    return out


def _is_chapter_title(title: str) -> bool:
    return bool(_CHAPTER_RE.match(title) or _SPECIAL_RE.match(title))


def _words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", (text or "").casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", plain)


def _contains_words(words: list[str], phrase: list[str]) -> bool:
    """True when phrase occurs in words as one contiguous run of whole words."""
    n = len(phrase)
    return n > 0 and any(words[i : i + n] == phrase for i in range(len(words) - n + 1))


def _title_label_match(title: str, categories: list[str]) -> tuple[str | None, int]:
    """The title label of an index post and its tier, by decreasing
    strength of match against the post title: tier 3 compact equality
    ("OrcEroica" == "Orc Eroica"), tier 2 the label's words as a
    contiguous run of the title's words ("Ms. Elf!" inside "Welcome to
    Japan, Ms. Elf!"; whole words only), then tier 1 a raw compact
    substring (at least 3 compact characters) as a weak fallback.
    Generic site labels (Chapter/Project/Series) and bare-number
    ratings never match, and status/format/genre/MTL vocabulary never
    matches below tier 3, so e.g. "WN" cannot steal "Down the Rabbit
    Hole" via "doWN" nor "Fantasy" a title starting with that word."""
    title_key = _compact(title)
    if not title_key:
        return None, 0
    title_words = _words(title)
    best: str | None = None
    best_score = (0, 0, 0)
    for cat in categories:
        stripped = cat.strip()
        folded = stripped.casefold()
        if _RATING_RE.fullmatch(stripped) or folded in _GENERIC_LABELS:
            continue
        key = _compact(cat)
        cat_words = _words(cat)
        if key == title_key:
            score = (3, len(key), 0)
        else:
            if (
                folded in _STATUS_LABELS
                or folded in _FORMAT_LABELS
                or _EXCLUDED_LABEL_RE.fullmatch(stripped)
                or _MTL_RE.search(stripped)
            ):
                continue
            if cat_words and _contains_words(title_words, cat_words):
                score = (2, len(cat_words), len(key))
            elif len(key) >= 3 and key in title_key:
                score = (1, len(key), 0)
            else:
                continue
        if score > best_score:
            best, best_score = cat, score
    return best, best_score[0]


def _title_label(title: str, categories: list[str]) -> str | None:
    label, _tier = _title_label_match(title, categories)
    return label


def _classify_categories(
    categories: list[str], title_label: str
) -> tuple[list[str], str | None, str, bool]:
    """Split an index post's categories into genres, status, edition and
    the MTL flag. Generic ANCHORED vocabularies (PT + EN); a bare number is
    a rating and the title label itself is neither."""
    genres: list[str] = []
    status: str | None = None
    edition = ""
    has_mtl = False
    for cat in categories:
        term = cat.strip()
        key = term.casefold()
        if not term or key == title_label.casefold() or key in _GENERIC_LABELS:
            continue
        if _RATING_RE.fullmatch(term):
            continue
        if _MTL_RE.search(term):
            has_mtl = True
            continue
        found = _STATUS_LABELS.get(key)
        if found is not None:
            if status is None:
                status = found
            continue
        fmt = _FORMAT_LABELS.get(key)
        if fmt:
            edition = fmt
            continue
        genres.append(term)
    return genres, status, edition, has_mtl


class CarpeadoPlotkaCrawler(BloggerLabelTemplate):
    extended_features = True
    auto_novel_extras = False
    can_search = True
    base_url = ["https://carpeado-plotka.blogspot.com/"]
    language = "pt"
    body_selector = "article.txt, article.prose"
    excluded_labels = _EXCLUDED_LABELS | BloggerLabelTemplate.excluded_labels
    excluded_label_re = _EXCLUDED_LABEL_RE
    skip_title_re = _SKIP_TITLE_RE
    locked_re = re.compile(
        r"get instant access to all chapters|this chapter is locked"
        r"|chapter is locked|locked chapter|cap[ií]tulo bloqueado"
        r"|conte[uú]do bloqueado|exclusivo para assinantes",
        re.IGNORECASE,
    )

    # -- feed walks ---------------------------------------------------- #

    def _feed_entries(self, path_label: str | None) -> list[dict[str, Any]]:
        """Summary-feed walk, newest first, deduped by link, capped at
        _MAX_PAGES pages. Blogger returns fewer entries than asked, so the
        next page starts after what actually came back."""
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total = 0
        start = 1
        suffix = f"/-/{quote(path_label, safe='')}" if path_label else ""
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary{suffix}"
                f"?alt=json&max-results={_FEED_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            if not total:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for entry in batch:
                link = _alt_link(entry)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(entry)
                    new += 1
            start += len(batch)
            if not batch or new == 0 or (total and len(seen) >= total):
                break
        else:
            raise LNException(
                f"Feed walk for {path_label or 'all posts'} stopped after "
                f"{_MAX_PAGES} pages; enumeration incomplete"
            )
        if total and len(entries) < total:
            raise LNException(f"Feed walk incomplete: {len(entries)} of {total} posts")
        return entries

    def _all_post_entries(self) -> list[dict[str, Any]]:
        cache = self._cache().setdefault("all_posts", None)
        if cache is None:
            cache = self._feed_entries(None)
            self._cache()["all_posts"] = cache
        return cast(list[dict[str, Any]], cache)

    def _label_entries(self, label: str) -> list[dict[str, Any]]:
        entries = self._feed_entries(label)
        entries.sort(key=_publish_order)
        return entries

    # -- index post / titles ------------------------------------------- #

    @staticmethod
    def _find_index_entry(entries: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
        candidates = [
            e
            for e in entries
            if not _is_chapter_title(_entry_title(e)) and not _SKIP_TITLE_RE.search(_entry_title(e))
        ]
        for entry in candidates:
            found = _title_label(_entry_title(entry), _entry_categories(entry))
            if found is not None and _compact(found) == _compact(label):
                return entry
        for entry in candidates:
            if any(c.casefold() == label.casefold() for c in _entry_categories(entry)):
                return entry
        return candidates[0] if candidates else None

    def _index_entry(
        self, label: str, entries: list[dict[str, Any]] | None = None
    ) -> dict[str, Any] | None:
        cache = self._cache().setdefault("index", {})
        if label in cache:
            return cast("dict[str, Any] | None", cache[label])
        if entries is None:
            entries = self._label_entries(label)
        entry = self._find_index_entry(entries, label)
        cache[label] = entry
        return entry

    def label_title(self, label: str) -> str:
        titles = self._cache()["titles"]
        if label in titles:
            return cast(str, titles[label])
        entry = self._index_entry(label)
        if entry is not None and _entry_title(entry):
            title = _clean_title(_entry_title(entry))
        else:
            logger.warning("No index post for label %s; using the label", label)
            title = label
        titles[label] = title
        return title

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, str]]:
        """One row per novel, derived from a single walk of the summary
        feed: index posts are the non-chapter posts, and each one's title
        label is matched back to its categories. Raises on an implausibly
        small or incomplete walk, or on any index post it cannot resolve
        (logged per dropped post), so a partial catalog is never stored."""
        entries = self._all_post_entries()
        if len(entries) < 5:
            raise LNException(
                f"Carpeado Traduz post walk implausibly small: {len(entries)} posts; not stored"
            )
        chapter_labels: Counter[str] = Counter()
        index_labels: Counter[str] = Counter()
        index_entries: list[dict[str, Any]] = []
        for entry in entries:
            title = _entry_title(entry)
            cats = _entry_categories(entry)
            if _is_chapter_title(title):
                chapter_labels.update(cats)
            elif not _SKIP_TITLE_RE.search(title):
                index_entries.append(entry)
                index_labels.update(cats)
        rows: list[dict[str, str]] = []
        seen_labels: set[str] = set()
        dropped: list[str] = []
        for entry in index_entries:
            title = _entry_title(entry)
            cats = _entry_categories(entry)
            if any(_MTL_RE.search(c) for c in cats):
                logger.info("Skipping MTL-labelled novel %r", title)
                continue
            label, tier = _title_label_match(title, cats)
            candidates = [
                c
                for c in cats
                if chapter_labels[c] > 0
                and index_labels[c] == 1
                and c.strip().casefold() not in _GENERIC_LABELS
                and not _RATING_RE.fullmatch(c.strip())
                and c.strip().casefold() not in _STATUS_LABELS
                and c.strip().casefold() not in _FORMAT_LABELS
                and not _EXCLUDED_LABEL_RE.fullmatch(c.strip())
                and not _MTL_RE.search(c.strip())
            ]
            # The structural fallback (shared with this novel's chapters,
            # unique among index posts) is definitive here, so it beats
            # any weaker title match, unless the title match is itself a
            # structural candidate; only compact equality (tier 3) wins
            # outright.
            if candidates and tier < 3 and label not in candidates:
                label = candidates[0]
            if not label:
                logger.warning("Dropping index post %r: no title label", title)
                dropped.append(title)
                continue
            if label in seen_labels:
                logger.warning("Dropping index post %r: duplicate label %r", title, label)
                dropped.append(title)
                continue
            seen_labels.add(label)
            rows.append({"title": title, "url": self.label_url(label), "label": label})
        if dropped:
            raise LNException(
                f"Carpeado Traduz catalog incomplete: dropped "
                f"{len(dropped)} index post(s) {dropped!r}; not stored"
            )
        if len(rows) < 5:
            raise LNException(
                f"Carpeado Traduz catalog implausibly small: {len(rows)} novels; not stored"
            )
        return rows

    def _catalog(self, build: bool = False) -> list[dict[str, str]]:
        return self._build_catalog()

    def search(self, query: str) -> list[SearchResult]:
        """Cache only: a cold search must not walk the whole feed."""
        words = query.lower().split()
        if not words:
            return []
        return [
            SearchResult(title=rec["title"], url=rec["url"])
            for rec in self._catalog()
            if all(word in f"{rec.get('label', '')} {rec['title']}".lower() for word in words)
        ][:50]

    # -- novel --------------------------------------------------------- #

    def novel_label(self, url: str = "") -> str:
        target_url = url or self.novel_url
        match = re.search(r"/search/label/([^/?#]+)", target_url)
        if match:
            return unquote_plus(match.group(1))
        # A post URL (index or chapter): resolve it through the feed walk.
        target = re.split(r"[?#]", target_url, maxsplit=1)[0].rstrip("/")
        for entry in self._all_post_entries():
            link = _alt_link(entry)
            if link is None or link.rstrip("/") != target:
                continue
            cats = _entry_categories(entry)
            title = _entry_title(entry)
            if _is_chapter_title(title):
                # A chapter post's categories are the title label plus the
                # generic Chapter/Project labels: what remains is the label.
                rest = [c for c in cats if c.casefold() not in _GENERIC_LABELS]
                if rest:
                    return max(rest, key=len)
                break
            label = _title_label(title, cats)
            if label:
                return label
            # Same lexical exclusions as the catalog candidates, so an
            # index URL resolves to the label the builder would pick
            # instead of e.g. a genre label ("Fantasy" over "FWC").
            rest = [
                c
                for c in cats
                if c.strip().casefold() not in _GENERIC_LABELS
                and not _RATING_RE.fullmatch(c.strip())
                and c.strip().casefold() not in _STATUS_LABELS
                and c.strip().casefold() not in _FORMAT_LABELS
                and not _EXCLUDED_LABEL_RE.fullmatch(c.strip())
                and not _MTL_RE.search(c.strip())
            ]
            if rest:
                return max(rest, key=len)
            break
        raise LNException(
            f"Expected a /search/label/<label> or a post URL of this site: {target_url}"
        )

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        entries = self._label_entries(label)
        index_entry = self._index_entry(label, entries)
        novel.title = _clean_title(_entry_title(index_entry)) if index_entry else label
        index_link = _alt_link(index_entry) if index_entry else None

        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in entries:
            title = _entry_title(entry)
            link = _alt_link(entry)
            if not link or link in seen:
                continue
            seen.add(link)
            if self.skip_title_re.search(title):
                continue
            if index_link and link == index_link:
                continue
            if not _is_chapter_title(title):
                continue
            kind: str | None = None
            if not _CHAPTER_RE.match(title):
                if _PROLOGUE_RE.match(title):
                    kind = "prologue"
                elif _EPILOGUE_RE.match(title):
                    kind = "epilogue"
            vol_match = _VOLUME_RE.search(title)
            rows.append(
                {
                    "title": title,
                    "url": link,
                    "volume": int(vol_match.group(1)) if vol_match else None,
                    "kind": kind,
                    "idx": len(rows),
                }
            )
        if not rows:
            if index_entry:
                raise LNException(f"No chapters yet under label {label!r}")
            raise LNException(f"No posts under label {label!r}")

        distinct = {r["volume"] for r in rows if r["volume"] is not None}
        if len(distinct) >= 2:
            # Group by the "Vol N" marker in the chapter titles; a chapter
            # without one stays with the previous volume in publish order.
            next_known: list[int | None] = [None] * len(rows)
            upcoming: int | None = None
            for i in range(len(rows) - 1, -1, -1):
                if rows[i]["volume"] is not None:
                    upcoming = rows[i]["volume"]
                next_known[i] = upcoming
            last: int | None = None
            for i, row in enumerate(rows):
                if row["volume"] is None:
                    row["volume"] = last if last is not None else (next_known[i] or 1)
                last = row["volume"]
            rows.sort(key=lambda r: (r["volume"], r["idx"]))
            novel.volumes = [
                Volume(id=v, title=f"Volume {v}") for v in sorted({r["volume"] for r in rows})
            ]
        else:
            for row in rows:
                row["volume"] = 1
            novel.volumes = [Volume(id=1)]

        for row in rows:
            chapter = Chapter(
                id=len(novel.chapters) + 1,
                title=row["title"],
                url=row["url"],
                volume=row["volume"],
            )
            if row["kind"]:
                chapter.update(kind=row["kind"])
            novel.chapters.append(chapter)
        self.parse_novel_extras(novel, label, index_entry)

    def parse_novel_extras(
        self, novel: Novel, label: str, index_entry: dict[str, Any] | None = None
    ) -> None:
        """Genres/status/edition from the index categories; cover, synopsis,
        author, alternative titles and tags from the index post page."""
        if index_entry is None:
            index_entry = self._index_entry(label)
        if index_entry is None:
            logger.warning("No index post for label %s; extras unavailable", label)
            return

        genres, status, edition, has_mtl = _classify_categories(
            _entry_categories(index_entry), label
        )
        if genres:
            novel.genres = genres
            if any(g.casefold() in _ADULT_GENRES for g in genres):
                novel.is_adult = True
        if status is not None:
            novel.status = status
        if edition:
            novel.edition = edition
        if has_mtl:
            novel.is_mtl = True

        link = _alt_link(index_entry)
        if not link:
            return
        soup = self.raw_soup(link)
        article = soup.select_one("article")
        if article is None:
            return

        heading = article.select_one("h1")
        if heading:
            text = _clean_title(heading.get_text(" ", strip=True))
            if text:
                novel.title = text

        img = article.select_one("img.thumb")
        if img is None:
            for cand in article.select("img"):
                if _compact(str(cand.get("alt") or "")) == _compact(novel.title):
                    img = cand
                    break
        cover = self.image_url(img) if img else None
        if cover:
            novel.cover_url = cover

        synopsis = article.select_one("#synopsis")
        if synopsis:
            paras = [
                p.get_text(" ", strip=True)
                for p in synopsis.select("p")
                if p.get_text(" ", strip=True)
            ]
            if not paras:
                # Bare text (no <p>): split on <br>/line breaks.
                for br in synopsis.find_all("br"):
                    br.replace_with("\n")
                paras = [
                    line.strip()
                    for line in synopsis.get_text("\n", strip=True).splitlines()
                    if line.strip()
                ]
            if paras:
                novel.synopsis = "\n\n".join(paras)

        extra = article.select_one("#extra-info")
        if extra is None:
            return
        extra_texts: list[str] = []
        for dt, dd in zip(extra.select("dt"), extra.select("dd")):
            key = _compact(dt.get_text(" ", strip=True))
            lines = [ln.strip() for ln in dd.get_text("\n", strip=True).split("\n") if ln.strip()]
            extra_texts.append(dd.get_text(" ", strip=True))
            if key in {"autor", "author", "autores", "authors"}:
                author = ", ".join(lines).strip(" -")
                if author and author != "--":
                    novel.author = author
            elif key in {
                "outrosnomes",
                "nomesalternativos",
                "alternativenames",
                "alternatetitles",
                "altnames",
            }:
                alts = [
                    ln for ln in lines if ln != "--" and ln.casefold() != novel.title.casefold()
                ]
                if alts:
                    novel.alternative_titles = alts
            elif key in {"tags", "tag", "etiquetas", "etiqueta"}:
                tokens: list[str] = []
                for line in lines:
                    for part in line.split(","):
                        part = part.strip().strip(".").strip()
                        if part and part != "--":
                            tokens.append(part)
                genre_keys = {g.casefold() for g in novel.genres}
                novel.tags = [t for t in dict.fromkeys(tokens) if t.casefold() not in genre_keys]
        if any(_MTL_RE.search(t) for t in extra_texts):
            novel.is_mtl = True

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for tag in body.find_all(["script", "style", "iframe", "ins", "form"]):
            tag.decompose()
        first_p = body.find("p")
        if first_p is not None:
            head = re.sub(r"\s+", " ", first_p.get_text(" ", strip=True)).strip()
            if len(head) <= 160 and (
                _CHAPTER_HEAD_RE.match(head)
                or head.casefold() == (chapter.title or "").strip().casefold()
            ):
                first_p.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
