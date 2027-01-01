"""Novel translation on top of the embedded `lncrawl-translator` package.

This service owns the glossary loop: it loads a novel's stored glossary, sends
the terms a request's text contains, and merges the `new_terms` the engine
returns back into storage so names stay consistent across chapters. How the
package is asked is in `translation_engine.py`.
"""

from hashlib import sha256
import logging
from threading import Event, Lock
from typing import Any

import sqlmodel as sq

from ...context import ctx
from ...dao import (
    Chapter,
    ChapterTranslation,
    Novel,
    NovelGlossary,
    NovelTranslation,
    Volume,
    VolumeTranslation,
)
from ...enums import LanguageCode
from .translation_engine import TranslationEngine, language_code, plain_text

logger = logging.getLogger(__name__)

# How many characters of the previous translated chapter to pass as continuity context.
_PREV_TAIL_CHARS = 500

# Serializes read-modify-write of a glossary row per (novel_id, language). Concurrent
# chapter/volume translation jobs of the same novel+language would otherwise both insert
# the first row (IntegrityError on the UniqueConstraint) or clobber each other's terms.
_glossary_locks: dict[str, Lock] = {}
_glossary_locks_guard = Lock()


def _glossary_lock(novel_id: str, language: str) -> Lock:
    key = f"{novel_id}:{language}"
    with _glossary_locks_guard:
        lock = _glossary_locks.get(key)
        if lock is None:
            lock = Lock()
            _glossary_locks[key] = lock
        return lock


def _source_code(novel: Novel) -> str | None:
    """A known source language for `novel`, or None to let the service auto-detect."""
    lang = getattr(novel, "language", None)
    if not lang:
        return None
    try:
        return LanguageCode(lang).value
    except ValueError:
        return None


class TranslationService(TranslationEngine):
    # ---------------------------------------------------------------------------------------------
    # Glossary storage
    # ---------------------------------------------------------------------------------------------

    def _load_glossary(self, novel_id: str, target: Any) -> dict[str, str]:
        with ctx.db.session() as sess:
            row = sess.exec(
                sq.select(NovelGlossary).where(
                    sq.col(NovelGlossary.novel_id) == novel_id,
                    sq.col(NovelGlossary.language) == language_code(target),
                )
            ).first()
            return dict(row.terms) if row else {}

    def _merge_glossary(self, novel_id: str, target: Any, new_terms: dict[str, str]) -> None:
        """Add the terms an engine proposed to the stored glossary. A stored term keeps
        its translation: the package only leaves out a proposal for a term it was sent,
        and it is not sent the ones the text does not contain."""
        if not new_terms:
            return
        language = language_code(target)
        with _glossary_lock(novel_id, language), ctx.db.session() as sess:
            row = sess.exec(
                sq.select(NovelGlossary).where(
                    sq.col(NovelGlossary.novel_id) == novel_id,
                    sq.col(NovelGlossary.language) == language,
                )
            ).first()
            if row:
                merged = dict(row.terms)
                for term, translation in new_terms.items():
                    merged.setdefault(term, translation)
                row.terms = merged
                sess.add(row)
            else:
                sess.add(
                    NovelGlossary(
                        novel_id=novel_id,
                        language=language,
                        terms=dict(new_terms),
                    )
                )
            sess.commit()

    def _previous_chapter_tail(self, chapter: Chapter, target: Any) -> str | None:
        if chapter.serial <= 1:
            return None
        with ctx.db.session() as sess:
            prev = sess.exec(
                sq.select(ChapterTranslation).where(
                    sq.col(ChapterTranslation.novel_id) == chapter.novel_id,
                    sq.col(ChapterTranslation.chapter_serial) == chapter.serial - 1,
                    sq.col(ChapterTranslation.language) == language_code(target),
                )
            ).first()
        if not prev or not prev.is_available:
            return None
        from bs4 import BeautifulSoup

        text = ctx.files.load_text(prev.content_file)
        plain = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
        return plain[-_PREV_TAIL_CHARS:] if plain else None

    # ---------------------------------------------------------------------------------------------
    # Public methods
    # ---------------------------------------------------------------------------------------------

    def translate_novel(
        self,
        novel: Novel,
        target: LanguageCode,
        signal: Event | None = None,
    ) -> None:
        if ctx.novels.get_novel_translation(novel, target):
            return

        source = _source_code(novel)
        glossary = self._load_glossary(novel.id, target)

        result = self._translate_texts(
            [novel.title, novel.authors or ""],
            target,
            source=source,
            glossary=glossary,
            context="Web novel title and author names",
            signal=signal,
        )
        translations = result.translations
        terms = result.new_terms
        engine = result.engine
        title = translations[0] if translations else novel.title
        authors = translations[1] if len(translations) > 1 else (novel.authors or "")

        synopsis = ""
        if novel.synopsis:
            syn = self._translate_html(
                novel.synopsis,
                target,
                source=source,
                glossary={**glossary, **terms},
                context={"novel_title": title},
                signal=signal,
            )
            synopsis = syn.html
            terms = {**terms, **syn.new_terms}

        with ctx.chapters.holding(novel.id), ctx.db.session() as sess:
            if ctx.novels.get_novel_translation(novel, target):
                return  # another request was faster
            sess.add(
                NovelTranslation(
                    novel_id=novel.id,
                    language=language_code(target),
                    title=title,
                    authors=authors or None,
                    synopsis=synopsis or None,
                    extra={"engine": engine} if engine else {},
                )
            )
            sess.commit()

        self._merge_glossary(novel.id, target, terms)

    def translate_volume(
        self,
        volume: Volume,
        target: LanguageCode,
        signal: Event | None = None,
    ) -> None:
        if ctx.volumes.get_volume_translation(volume, target):
            return

        glossary = self._load_glossary(volume.novel_id, target)
        result = self._translate_texts(
            [volume.title],
            target,
            glossary=glossary,
            context="Web novel volume title",
            signal=signal,
        )
        terms = result.new_terms
        engine = result.engine
        title = result.translations[0] if result.translations else volume.title

        with ctx.chapters.holding(volume.novel_id), ctx.db.session() as sess:
            if ctx.volumes.get_volume_translation(volume, target):
                return  # another request was faster
            sess.add(
                VolumeTranslation(
                    novel_id=volume.novel_id,
                    volume_serial=volume.serial,
                    language=language_code(target),
                    volume_title=title,
                    extra={"engine": engine} if engine else {},
                )
            )
            sess.commit()

        self._merge_glossary(volume.novel_id, target, terms)

    def translate_chapter(
        self,
        chapter: Chapter,
        target: LanguageCode,
        signal: Event | None = None,
    ) -> None:
        translation = ctx.chapters.get_chapter_translation(chapter, target)

        content = ctx.files.load_text(chapter.content_file)
        content_hash = sha256(content.encode()).hexdigest()
        if translation and translation.content_hash == content_hash and translation.is_available:
            return

        novel = ctx.novels.get(chapter.novel_id)
        source = _source_code(novel)
        glossary = self._load_glossary(chapter.novel_id, target)

        context: dict[str, str] = {"chapter_title": chapter.title}
        if novel.title:
            context["novel_title"] = novel.title
        if novel.synopsis:
            # Stored as HTML, and only a hint here: its text says the same in less.
            context["synopsis"] = " ".join(plain_text(novel.synopsis).split())
        tail = self._previous_chapter_tail(chapter, target)
        if tail:
            context["previous_chapter_tail"] = tail

        body = self._translate_html(
            content,
            target,
            source=source,
            glossary=glossary,
            context=context,
            signal=signal,
        )
        translated = body.html
        terms = body.new_terms
        engine = body.engine
        if body.warnings:
            logger.info(f"translate/html warnings (chapter {chapter.serial}): {body.warnings}")

        title_result = self._translate_texts(
            [chapter.title],
            target,
            source=source,
            glossary={**glossary, **terms},
            context="Web novel chapter title",
            signal=signal,
        )
        title_terms = title_result.new_terms
        title = title_result.translations[0] if title_result.translations else chapter.title

        # A translation takes minutes, and a refresh of the novel may have given the chapter
        # another number meanwhile.
        with ctx.chapters.holding(chapter.novel_id):
            chapter = ctx.chapters.get(chapter.id)
            translation = ctx.chapters.get_chapter_translation(chapter, target)
            with ctx.db.session() as sess:
                if not translation:
                    translation = ChapterTranslation(
                        novel_id=chapter.novel_id,
                        chapter_serial=chapter.serial,
                        language=language_code(target),
                        chapter_title=title,
                        content_hash=content_hash,
                        extra={"engine": engine} if engine else {},
                    )
                    sess.add(translation)
                else:
                    extra = dict(**translation.extra)
                    if engine:
                        extra["engine"] = engine
                    sess.exec(
                        sq.update(ChapterTranslation)
                        .where(sq.col(ChapterTranslation.id) == translation.id)
                        .values(
                            chapter_title=title,
                            content_hash=content_hash,
                            extra=extra,
                        )
                    )
                sess.commit()

            ctx.files.save_text(translation.content_file, translated)
        self._merge_glossary(chapter.novel_id, target, {**terms, **title_terms})
