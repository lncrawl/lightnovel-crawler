import contextlib
import heapq
import logging
import threading
import time
from typing import Any

import sqlmodel as sq

from ...context import ctx
from ...dao import Novel
from ...exceptions import ServerErrors
from .recommendation_index import (
    CandidateRow,
    InvertedIndex,
    LRUTTLCache,
    SourceFeatures,
    author_set,
    jaccard,
    title_words,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tunable knobs
# ---------------------------------------------------------------------------

# Scoring weights
WEIGHT_TITLE = 50  # IDF-weighted Jaccard² title overlap × this value
WEIGHT_TAGS = 40  # plain Jaccard tag overlap × this value
WEIGHT_AUTHOR = 30  # flat bonus when candidate shares at least one author
WEIGHT_DOMAIN = 20  # flat bonus when candidate shares the same source domain

# Candidate pool limits per phase
TITLE_CANDIDATE_LIMIT = 400  # max title-similar candidates from the inverted index
PHASE2_DOMAIN_LIMIT = 100  # max same-domain candidates fetched
MIN_WORD_LENGTH = 2  # title words shorter than this are skipped in index lookups

# Cache settings
CACHE_MAX_ENTRIES = 10000  # max novels cached simultaneously (LRU eviction after this)
CACHE_TTL_SECONDS = 7200  # absolute expiry: entries older than 2 h are evicted
CACHE_RESULTS = 20  # top-N IDs stored per entry; any limit ≤ this is free
FRESH_TTL_SECONDS = 3600  # entries older than 1 h trigger a background refresh

# ---------------------------------------------------------------------------


# Columns needed for scoring — avoids fetching synopsis, cover_url, etc.
_SCORE_COLS = (Novel.id, Novel.tags, Novel.domain, Novel.title, Novel.authors)


class RecommendationService:
    def __init__(self) -> None:
        self._index = InvertedIndex()
        self._index_ready = False
        self._index_init_lock = threading.Lock()
        # Cache stores ranked novel IDs only — full Novel objects are never cached.
        self._cache: LRUTTLCache = LRUTTLCache(maxsize=CACHE_MAX_ENTRIES, ttl=CACHE_TTL_SECONDS)
        self._pending: set[str] = set()  # novel IDs being refreshed in a background thread
        self._computing: dict[str, threading.Event] = {}  # synchronous computes in progress
        self._cache_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Index lifecycle
    # ------------------------------------------------------------------

    def _ensure_index(self) -> None:
        """Lazy double-checked init: build the inverted index on first use."""
        if self._index_ready:
            return
        with self._index_init_lock:
            if self._index_ready:
                return
            self._index.build()
            self._index_ready = True

    def index_add(self, novel_id: str, title: str) -> None:
        """Call when a novel is persisted so it appears in future title candidates."""
        if self._index_ready:
            self._index.add(novel_id, title)

    def index_remove(self, novel_id: str) -> None:
        """Call when a novel is deleted to keep the inverted index consistent."""
        if self._index_ready:
            self._index.remove(novel_id)

    # ------------------------------------------------------------------
    # Core computation
    # ------------------------------------------------------------------

    def _load_novels(self, ids: list[str]) -> list[Novel]:
        """Fetch full Novel objects for the given IDs, preserving rank order."""
        if not ids:
            return []
        with ctx.db.session() as sess:
            id_to_novel: dict[str, Novel] = {
                n.id: n for n in sess.exec(sq.select(Novel).where(sq.col(Novel.id).in_(ids))).all()
            }
        return [id_to_novel[i] for i in ids if i in id_to_novel]

    def _extract_features(self, novel: Novel) -> SourceFeatures:
        """Extract scoring features from the source novel. Pure Python — no DB access."""
        words = title_words(novel.title)
        return SourceFeatures(
            id=novel.id,
            domain=novel.domain,
            words=words,
            tags={t.lower() for t in (novel.tags or [])},
            authors=author_set(novel.authors),
            idf={w: self._index.idf(w) for w in words},
        )

    def _fetch_candidates(self, src: SourceFeatures, sess: Any) -> list[CandidateRow]:
        """Run the three-phase candidate query and return typed rows."""
        # Phase 1: inverted index lookup (cross-DB; no ILIKE full-table scan).
        # Candidates are pre-sorted by number of matching title words.
        sig_words = {w for w in src.words if len(w) >= MIN_WORD_LENGTH}
        title_ids = self._index.candidates(sig_words, src.id, TITLE_CANDIDATE_LIMIT)
        title_rows: list[CandidateRow] = []
        if title_ids:
            title_rows = [
                CandidateRow(*r)
                for r in sess.exec(
                    sq.select(*_SCORE_COLS).where(sq.col(Novel.id).in_(title_ids))  # type: ignore[call-overload]
                ).all()
            ]
        seen_ids = {r.id for r in title_rows}

        # Phase 2: same domain (domain column is indexed)
        domain_conds: list[Any] = [Novel.id != src.id, Novel.domain == src.domain]
        if seen_ids:
            domain_conds.append(sq.col(Novel.id).not_in(list(seen_ids)))
        domain_rows = [
            CandidateRow(*r)
            for r in sess.exec(
                sq.select(*_SCORE_COLS).where(*domain_conds).limit(PHASE2_DOMAIN_LIMIT)  # type: ignore[call-overload]
            ).all()
        ]
        seen_ids.update(r.id for r in domain_rows)

        all_rows = title_rows + domain_rows

        # Phase 3: fallback when pool is still too small
        if len(all_rows) < CACHE_RESULTS:
            fb_conds: list[Any] = [Novel.id != src.id]
            if seen_ids:
                fb_conds.append(sq.col(Novel.id).not_in(list(seen_ids)))
            all_rows += [
                CandidateRow(*r)
                for r in sess.exec(
                    sq.select(*_SCORE_COLS)  # type: ignore[call-overload]
                    .where(*fb_conds)
                    .limit(CACHE_RESULTS - len(all_rows))
                ).all()
            ]

        return all_rows

    def _score_candidates(self, src: SourceFeatures, candidates: list[CandidateRow]) -> list[str]:
        """Score candidates against the source novel. Pure CPU — no DB access."""
        # IDF lookups are memoized across all candidates — titles share many words.
        idf_cache: dict[str, float] = dict(src.idf)
        src_idf_sum = sum(src.idf.values())

        scored: list[tuple[float, str]] = []
        for row in candidates:
            # IDF-weighted Jaccard: intersection weight / union weight, in one pass.
            w_inter = 0.0
            w_extra = 0.0
            for w in title_words(row.title):
                weight = idf_cache.get(w)
                if weight is None:
                    weight = self._index.idf(w)
                    idf_cache[w] = weight
                if w in src.words:
                    w_inter += weight
                else:
                    w_extra += weight
            w_union = src_idf_sum + w_extra
            title_sim = w_inter / w_union if w_union else 0.0

            score = title_sim**2 * WEIGHT_TITLE
            score += jaccard(src.tags, {t.lower() for t in (row.tags or [])}) * WEIGHT_TAGS
            if row.domain == src.domain:
                score += WEIGHT_DOMAIN
            if src.authors and src.authors & author_set(row.authors):
                score += WEIGHT_AUTHOR
            if score > 0:
                scored.append((score, row.id))

        return [rid for _, rid in heapq.nlargest(CACHE_RESULTS, scored, key=lambda x: x[0])]

    def _compute(self, novel_id: str) -> list[str]:
        """Orchestrate feature extraction, candidate fetch, and scoring."""
        self._ensure_index()
        with ctx.db.session() as sess:
            novel = sess.get(Novel, novel_id)
            if not novel:
                raise ServerErrors.no_such_novel
            src = self._extract_features(novel)
            candidates = self._fetch_candidates(src, sess)
        return self._score_candidates(src, candidates)

    def _warmup(self, limit: int) -> None:
        start_time = time.monotonic()
        logger.info("Warmup started")
        with ctx.db.session() as sess:
            ids = sess.exec(
                sq.select(Novel.id).order_by(sq.desc(Novel.updated_at)).limit(limit)
            ).all()
        for novel_id in ids:
            with contextlib.suppress(Exception):
                self.get(novel_id)
        logger.info(f"Warmup complete in {time.monotonic() - start_time:0.3} seconds")

    # ------------------------------------------------------------------
    # Stale-while-revalidate cache
    # ------------------------------------------------------------------

    def _refresh_background(self, novel_id: str) -> None:
        """Recompute recommendations in a background thread; always clears _pending."""
        try:
            top_ids = self._compute(novel_id)
            with self._cache_lock:
                self._cache.set(novel_id, top_ids)
        except Exception:
            pass
        finally:
            with self._cache_lock:
                self._pending.discard(novel_id)

    def _maybe_refresh(self, novel_id: str) -> None:
        """Spawn a background refresh thread if one is not already running."""
        with self._cache_lock:
            if novel_id in self._pending:
                return
            self._pending.add(novel_id)
        threading.Thread(target=self._refresh_background, args=(novel_id,), daemon=True).start()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def warmup(self, limit: int = 100) -> None:
        threading.Thread(target=self._warmup, args=[limit], daemon=True).start()

    def invalidate(self, novel_id: str) -> None:
        with self._cache_lock:
            self._cache.pop(novel_id)

    def get(self, novel_id: str, limit: int = 8) -> list[Novel]:
        """
        Return novels ranked by similarity.

        Cache hit (fresh, age < FRESH_TTL_SECONDS):  return immediately.
        Cache hit (stale, age ≥ FRESH_TTL_SECONDS):  return immediately + background refresh.
        Cache miss, first thread:                     compute synchronously, store, return.
        Cache miss, concurrent thread:                wait for the first thread, then read cache.
        """
        while True:
            stale = False
            waiting: threading.Event | None = None
            with self._cache_lock:
                cached, cached_time = self._cache.get(novel_id)
                if cached is not None:
                    stale = time.monotonic() - cached_time > FRESH_TTL_SECONDS
                elif novel_id not in self._computing:
                    # This thread will compute — register an event others can wait on.
                    compute_event = threading.Event()
                    self._computing[novel_id] = compute_event
                    break
                else:
                    waiting = self._computing[novel_id]

            if cached is not None:
                if stale:
                    self._maybe_refresh(novel_id)  # called outside lock — no deadlock
                return self._load_novels(cached[:limit])

            # Another thread is already computing this novel; wait for it then re-check cache.
            if waiting is not None:
                waiting.wait(timeout=60)

        try:
            top_ids = self._compute(novel_id)
            with self._cache_lock:
                self._cache.set(novel_id, top_ids)
            return self._load_novels(top_ids[:limit])
        finally:
            with self._cache_lock:
                self._computing.pop(novel_id, None)
            compute_event.set()
