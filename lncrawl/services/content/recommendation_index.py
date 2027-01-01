"""What finds novels with a similar title, and remembers what was found."""

from collections import OrderedDict
import heapq
import math
import re
import threading
import time
from typing import NamedTuple

import sqlmodel as sq

from ...context import ctx
from ...dao import Novel

MAX_DF_RATIO = 0.3  # words present in more titles than this fraction are near stop-words
MIN_DF_CAP = 100  # never treat a word as a stop-word below this document frequency
_WORD_RE = re.compile(r"[a-z0-9]+")


def title_words(text: str) -> set[str]:
    """Lowercase alphanumeric tokens — strips punctuation."""
    return set(_WORD_RE.findall(text.lower()))


def author_set(authors: str | None) -> set[str]:
    """Split a comma-separated authors string into a lowercase set."""
    if not authors:
        return set()
    return {a.strip().lower() for a in authors.split(",") if a.strip()}


def jaccard(a: set[str], b: set[str]) -> float:
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _idf(total: int, df: int) -> float:
    """Smoothed IDF = log((N+1) / (df+1))."""
    return math.log((total + 1) / (df + 1)) if total > 0 else 1.0


class LRUTTLCache:
    """
    LRU cache with per-entry TTL. Not thread-safe — must be accessed under a lock.

    Stores (ids, inserted_at) pairs. Expired entries are lazily evicted on access;
    LRU entries are evicted when the cache reaches capacity.
    """

    def __init__(self, maxsize: int, ttl: float) -> None:
        self._maxsize = maxsize
        self._ttl = ttl
        self._store: OrderedDict[str, tuple[list[str], float]] = OrderedDict()

    def get(self, key: str) -> tuple[list[str] | None, float]:
        """Return (ids, inserted_at), or (None, 0.0) if absent or expired."""
        item = self._store.get(key)
        if item is None:
            return None, 0.0
        ids, ts = item
        if time.monotonic() - ts > self._ttl:
            del self._store[key]
            return None, 0.0
        self._store.move_to_end(key)
        return ids, ts

    def set(self, key: str, ids: list[str]) -> None:
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = (ids, time.monotonic())
        if len(self._store) > self._maxsize:
            self._store.popitem(last=False)  # evict least recently used

    def pop(self, key: str) -> None:
        self._store.pop(key, None)


class SourceFeatures(NamedTuple):
    """Extracted scoring features for the source novel."""

    id: str
    domain: str
    words: set[str]
    tags: set[str]
    authors: set[str]
    idf: dict[str, float]  # IDF weight for each title word (precomputed, reused per candidate)


class CandidateRow(NamedTuple):
    """A single row from the candidate fetch queries — matches _SCORE_COLS order."""

    id: str
    tags: list[str]
    domain: str
    title: str
    authors: str | None


class InvertedIndex:
    """
    In-memory inverted index over novel titles.

    Replaces ILIKE queries for candidate selection, giving uniform performance
    across SQLite, PostgreSQL, and MySQL. Also provides IDF weights so that
    rare title words contribute more to the similarity score.

    Tracks the indexed words per novel, so `add` is an upsert (a title change
    cleans up the old words) and `remove` needs only the novel ID.
    """

    def __init__(self) -> None:
        self._word_ids: dict[str, set[str]] = {}  # word → set of novel IDs
        self._novel_words: dict[str, set[str]] = {}  # novel ID → indexed title words
        self._lock = threading.Lock()  # guards reads and writes of both maps

    def build(self) -> None:
        """Load all (id, title) pairs from the DB and build the index."""
        with ctx.db.session() as sess:
            rows = sess.exec(sq.select(Novel.id, Novel.title)).all()
        word_ids: dict[str, set[str]] = {}
        novel_words: dict[str, set[str]] = {}
        for nid, title in rows:
            words = title_words(title)
            novel_words[nid] = words
            for w in words:
                word_ids.setdefault(w, set()).add(nid)
        with self._lock:
            self._word_ids = word_ids
            self._novel_words = novel_words

    def _unlink(self, novel_id: str, words: set[str]) -> None:
        for w in words:
            ids = self._word_ids.get(w)
            if ids:
                ids.discard(novel_id)
                if not ids:
                    del self._word_ids[w]

    def add(self, novel_id: str, title: str) -> None:
        """Insert a novel, or update its indexed words if the title changed."""
        new_words = title_words(title)
        with self._lock:
            old_words = self._novel_words.get(novel_id, set())
            self._unlink(novel_id, old_words - new_words)
            for w in new_words - old_words:
                self._word_ids.setdefault(w, set()).add(novel_id)
            self._novel_words[novel_id] = new_words

    def remove(self, novel_id: str) -> None:
        with self._lock:
            old_words = self._novel_words.pop(novel_id, None)
            if old_words:
                self._unlink(novel_id, old_words)

    def idf(self, word: str) -> float:
        ids = self._word_ids.get(word)
        return _idf(len(self._novel_words), len(ids) if ids else 0)

    def candidates(self, words: set[str], exclude_id: str, limit: int) -> list[str]:
        """
        Return up to `limit` candidate IDs ranked by IDF-weighted title-word overlap,
        so preselection mirrors the final title score. Near stop-words (present in
        more than MAX_DF_RATIO of all titles) are skipped — they carry almost no
        signal but match huge ID sets — unless every matched word is that common.
        """
        with self._lock:
            total = len(self._novel_words)
            df_cap = max(MIN_DF_CAP, MAX_DF_RATIO * total)
            matched = [ids for w in words if (ids := self._word_ids.get(w))]
            informative = [ids for ids in matched if len(ids) <= df_cap]
            scores: dict[str, float] = {}
            for ids in informative or matched:
                weight = _idf(total, len(ids))
                for nid in ids:
                    scores[nid] = scores.get(nid, 0.0) + weight
        scores.pop(exclude_id, None)
        return heapq.nlargest(limit, scores, key=scores.__getitem__)
