import builtins
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
import logging
from threading import Lock, RLock
from typing import TypeVar

from sourcelib.models import Chapter as CrawlerChapter
import sqlmodel as sq

from ...context import ctx
from ...dao import Chapter, ChapterTranslation, Volume
from ...exceptions import ServerErrors
from ...utils.time_utils import current_timestamp

logger = logging.getLogger(__name__)

# SQLite binds each member of an IN clause as its own variable, and older builds stop at
# 999 of them.
ID_CHUNK = 500

# Ending of a text file that stepped aside while its chapter gets another number.
_PARKED = ".moving"
_K = TypeVar("_K", int, str)

# One for every novel. Two refreshes at once would each move the same files.
_novel_locks: dict[str, RLock] = {}

_novel_locks_guard = Lock()


class ChapterSync:
    """Brings the stored chapters of a novel in line with what its source lists."""

    @contextmanager
    def holding(self, novel_id: str) -> Iterator[None]:
        """Keep the chapters of a novel from changing number, while their files are written."""
        with _novel_locks_guard:
            lock = _novel_locks.setdefault(novel_id, RLock())
        with lock:
            yield

    def sync(self, novel_id: str, chapters: builtins.list[CrawlerChapter]) -> int:
        """Store the chapter list a source gave, and return how many chapters the novel has.

        That can be more than were given: a downloaded chapter stays where it was after the
        source stops listing it, which happens when a site locks or takes down old chapters.
        """
        with self.holding(novel_id), ctx.db.session() as sess:
            _settle(novel_id)  # what a crash left aside

            vol_id_map: dict[int | None, str] = {
                v.serial: v.id
                for v in sess.exec(sq.select(Volume).where(Volume.novel_id == novel_id)).all()
            }

            wanted = {c.id: c for c in chapters}
            existing = {
                c.serial: c
                for c in sess.exec(sq.select(Chapter).where(Chapter.novel_id == novel_id)).all()
            }
            if existing and not wanted:
                raise ServerErrors.no_chapters

            matched = _match_serials(existing, wanted)
            dropped = existing.keys() - set(matched.values())
            kept = {serial: existing[serial] for serial in dropped if existing[serial].is_available}
            if kept:
                wanted, matched = _merge_kept(wanted, matched, kept)
                logger.info(f"Kept {len(kept)} downloaded chapter(s) that are no longer listed")

            to_delete = dropped - kept.keys()
            moves = {old: new for new, old in matched.items() if old != new}
            # A translation is found by serial, so one that outlived its chapter would show up
            # under whichever takes the number next.
            orphans = _translations_of(
                sess, novel_id, to_delete | (wanted.keys() - existing.keys())
            )
            moved = _translations_of(sess, novel_id, moves)

            try:
                # Text is stored under the number, and a shift moves a run of chapters onto each
                # other's numbers, so all of it steps aside before anything is renumbered.
                for row in [*(existing[old] for old in moves), *moved]:
                    _park(row)

                for serials in _chunks(to_delete):
                    sess.exec(
                        sq.delete(Chapter)
                        .where(sq.col(Chapter.novel_id) == novel_id)
                        .where(sq.col(Chapter.serial).in_(serials))
                    )
                for orphan in orphans:
                    sess.delete(orphan)
                sess.flush()

                # Negative numbers are free, and both tables hold numbers unique within a novel.
                for table, name in ((Chapter, "serial"), (ChapterTranslation, "chapter_serial")):
                    column = sq.col(getattr(table, name))
                    for serials in _chunks(moves):
                        sess.exec(
                            sq.update(table)
                            .where(sq.col(table.novel_id) == novel_id)
                            .where(column.in_(serials))
                            .values({name: -column - 1})
                            .execution_options(synchronize_session=False)
                        )

                now = current_timestamp()
                if matched:
                    sess.exec(
                        sq.update(Chapter),
                        params=[
                            {
                                "id": existing[old].id,
                                "serial": new,
                                "url": wanted[new].url,
                                "title": wanted[new].title,
                                "extra": {**existing[old].extra, **wanted[new].extras},
                                "volume_id": vol_id_map.get(wanted[new].volume),
                                "updated_at": now,
                            }
                            for new, old in matched.items()
                        ],
                    )
                if moved:
                    sess.exec(
                        sq.update(ChapterTranslation),
                        params=[
                            {"id": item.id, "chapter_serial": moves[item.chapter_serial]}
                            for item in moved
                        ],
                    )
                sess.add_all(
                    Chapter(
                        serial=serial,
                        novel_id=novel_id,
                        url=wanted[serial].url,
                        title=wanted[serial].title,
                        extra=wanted[serial].extras,
                        volume_id=vol_id_map.get(wanted[serial].volume),
                    )
                    for serial in wanted.keys() - matched.keys()
                )
                ctx.history.renumber(sess, novel_id, moves, to_delete)

                if kept:
                    counts = Counter(chapter.volume for chapter in wanted.values())
                    sess.exec(
                        sq.update(Volume),
                        params=[
                            {"id": id, "chapter_count": counts[serial]}
                            for serial, id in vol_id_map.items()
                        ],
                    )
                sess.commit()
                # Before the parked files come back, as one of them can take the same path.
                for orphan in orphans:
                    ctx.files.resolve(orphan.content_file).unlink(True)
            except BaseException:
                sess.rollback()
                raise
            finally:
                _settle(novel_id)
            return len(wanted)


def _park(row: Chapter | ChapterTranslation) -> None:
    file = ctx.files.resolve(row.content_file)
    if file.is_file():
        file.replace(file.with_name(f"{row.id}{_PARKED}"))


def _settle(novel_id: str) -> None:
    """Put the files that stepped aside where the database says that they belong.

    It is asked rather than told, so this is right whether or not the new numbers were saved, and
    also for what a crash left behind.
    """
    folder = ctx.files.resolve(Chapter.content_path(novel_id, 0)).parent
    parked = {file.name.removesuffix(_PARKED): file for file in folder.glob(f"*{_PARKED}")}
    if not parked:
        return
    with ctx.db.session() as sess:
        for table in (Chapter, ChapterTranslation):
            for ids in _chunks(parked):
                for row in sess.exec(sq.select(table).where(sq.col(table.id).in_(ids))).all():
                    try:
                        parked[row.id].replace(ctx.files.resolve(row.content_file))
                    except OSError as e:
                        logger.warning(f"Could not put back {row.content_file}: {e}")


def _chunks(keys: Iterable[_K]) -> Iterator[list[_K]]:
    ordered = sorted(keys)  # type: ignore[type-var]
    for start in range(0, len(ordered), ID_CHUNK):
        yield ordered[start : start + ID_CHUNK]


def _translations_of(
    sess: sq.Session, novel_id: str, serials: Iterable[int]
) -> list[ChapterTranslation]:
    found: list[ChapterTranslation] = []
    for chunk in _chunks(serials):
        found += sess.exec(
            sq.select(ChapterTranslation)
            .where(ChapterTranslation.novel_id == novel_id)
            .where(sq.col(ChapterTranslation.chapter_serial).in_(chunk))
        ).all()
    return found


def _match_serials(
    existing: dict[int, Chapter], wanted: dict[int, CrawlerChapter]
) -> dict[int, int]:
    """Which stored chapter each listed chapter is, as new number to old number.

    The address decides, as a site that adds or drops a chapter renumbers everything after it.
    Chapters sharing an address are paired in order. The number decides only where that cannot:
    when the site changed every address, or changed this one and kept the title. Otherwise a new
    chapter would take the text of the one that used to have its number.
    """
    by_address: dict[str, deque[int]] = defaultdict(deque)
    for serial in sorted(existing):
        by_address[_address(existing[serial].url)].append(serial)

    matched: dict[int, int] = {}
    for serial in sorted(wanted):
        same = by_address[_address(wanted[serial].url)]
        if same:
            matched[serial] = same.popleft()

    all_moved = not matched
    claimed = set(matched.values())
    for serial in (wanted.keys() & existing.keys()) - matched.keys() - claimed:
        if all_moved or wanted[serial].title == existing[serial].title:
            matched[serial] = serial
    return matched


def _address(url: str) -> str:
    return url.partition("://")[2].removeprefix("www.").rstrip("/") or url


def _merge_kept(
    wanted: dict[int, CrawlerChapter],
    matched: dict[int, int],
    kept: dict[int, Chapter],
) -> tuple[dict[int, CrawlerChapter], dict[int, int]]:
    """Put the *kept* chapters back into the new list and number the whole again.

    Each goes behind the chapter it used to follow, so the reading order survives.
    """
    new_by_old = {old: new for new, old in matched.items()}
    behind: dict[int, builtins.list[int]] = defaultdict(list)
    anchor = 0
    for old in sorted(new_by_old.keys() | kept.keys()):
        if old in kept:
            behind[anchor].append(old)
        else:
            anchor = new_by_old[old]

    merged: builtins.list[tuple[int | None, CrawlerChapter]] = []
    for new in [0, *sorted(wanted)]:
        if new:
            merged.append((matched.get(new), wanted[new]))
        volume = wanted[new or min(wanted)].volume
        for old in behind[new]:
            row = kept[old]
            chapter = CrawlerChapter(id=old, url=row.url, title=row.title, volume=volume)
            merged.append((old, chapter))
    return (
        {serial: chapter for serial, (_, chapter) in enumerate(merged, 1)},
        {serial: old for serial, (old, _) in enumerate(merged, 1) if old is not None},
    )
