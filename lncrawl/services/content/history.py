from collections.abc import Callable, Collection, Mapping
from functools import partial
from typing import Any

from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ...context import ctx
from ...dao import Chapter, Novel, ReadProgress, Volume
from ...exceptions import ServerErrors
from ...server.models import ContinueReadingResponse, Paginated, ReadHistoryNovel
from ...utils.serial_ranges import (
    Ranges,
    count_serials,
    cut_ranges,
    expand_ranges,
    format_ranges,
    join_ranges,
    parse_ranges,
    range_of,
)
from ...utils.time_utils import current_timestamp

# Novels kept in the reading histories of the whole server. One takes about 400 bytes on
# PostgreSQL with its indexes, so this stays around 1 GB.
_MAX_TOTAL = 2_500_000

# Ranges of a novel that a query names one by one.
_MAX_CONDITIONS = 10


class ReadHistoryService:
    def list(
        self,
        user_id: str,
        *,
        novel_id: str | None = None,
        volume_id: str | None = None,
        chapter_id: str | None = None,
    ) -> dict[str, bool]:
        """The chapters a user has read, among the ones of the given ids."""
        novel_ids = _split(novel_id)
        volume_ids = _split(volume_id)
        chapter_ids = _split(chapter_id)

        with ctx.db.session() as sess:
            progress = sq.select(ReadProgress.novel_id, ReadProgress.serials).where(
                ReadProgress.user_id == user_id
            )
            chapters = sq.select(Chapter.id, Chapter.novel_id, Chapter.serial)
            # The novels are looked up first. Neither chapters nor what was read are indexed by
            # volume, and most novels that are opened have nothing read yet.
            if novel_ids:
                progress = progress.where(sq.col(ReadProgress.novel_id).in_(novel_ids))
            if volume_ids:
                novels = sq.select(Volume.novel_id).where(sq.col(Volume.id).in_(volume_ids))
                progress = progress.where(sq.col(ReadProgress.novel_id).in_(novels))
                chapters = chapters.where(sq.col(Chapter.volume_id).in_(volume_ids))
            if chapter_ids:
                novels = sq.select(Chapter.novel_id).where(sq.col(Chapter.id).in_(chapter_ids))
                progress = progress.where(sq.col(ReadProgress.novel_id).in_(novels))
                chapters = chapters.where(sq.col(Chapter.id).in_(chapter_ids))

            read = {id: parse_ranges(serials) for id, serials in sess.exec(progress).all()}
            if not read:
                return {}
            rows = sess.exec(
                chapters.where(sq.or_(*(_read_chapters(id, read[id]) for id in read)))
            ).all()
        return {id: True for id, novel, serial in rows if range_of(read[novel], serial)}

    def read_counts(self, user_id: str, novel_id: str) -> dict[str, int]:
        """How many chapters a user has read of each novel. Those not started are left out."""
        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(ReadProgress.novel_id, ReadProgress.read_count)
                .where(ReadProgress.user_id == user_id)
                .where(sq.col(ReadProgress.novel_id).in_(_split(novel_id)))
            ).all()
        return dict(rows)

    def list_recent_novels(
        self, user_id: str, offset: int, limit: int
    ) -> Paginated[ReadHistoryNovel]:
        """List the novels a user has read, most-recently-read first.

        Each entry carries the last-read chapter (a resume target for the
        reader) and how many chapters of the novel have been read.
        """
        with ctx.db.session() as sess:
            total = sess.exec(
                sq.select(sq.func.count())
                .select_from(ReadProgress)
                .join(Novel, sq.col(Novel.id) == sq.col(ReadProgress.novel_id))
                .where(ReadProgress.user_id == user_id)
            ).one()
            rows = sess.exec(
                sq.select(ReadProgress, Novel, Chapter.id)
                .join(Novel, sq.col(Novel.id) == sq.col(ReadProgress.novel_id))
                .join(
                    Chapter,
                    sq.and_(
                        sq.col(Chapter.novel_id) == sq.col(ReadProgress.novel_id),
                        sq.col(Chapter.serial) == sq.col(ReadProgress.last_serial),
                    ),
                    isouter=True,
                )
                .where(ReadProgress.user_id == user_id)
                .order_by(sq.col(ReadProgress.read_at).desc())
                .offset(offset)
                .limit(limit)
            ).all()

        return Paginated(
            total=total,
            offset=offset,
            limit=limit,
            items=[
                ReadHistoryNovel(
                    novel=novel,
                    last_read_at=item.read_at,
                    last_chapter_id=chapter_id,
                    read_count=item.read_count,
                )
                for item, novel, chapter_id in rows
            ],
        )

    def continue_reading(self, user_id: str, novel_id: str) -> ContinueReadingResponse:
        """Resolve where the user should (re)start reading a novel.

        Returns the first unread chapter (by serial). If nothing has been read,
        or every chapter has been read, this falls back to the first chapter.
        """
        with ctx.db.session() as sess:
            item = sess.get(ReadProgress, (user_id, novel_id))
            read = parse_ranges(item.serials) if item else []
            serial = 0
            while True:
                chapter = sess.exec(
                    sq.select(Chapter.id, Chapter.serial)
                    .where(Chapter.novel_id == novel_id)
                    .where(Chapter.serial >= serial)
                    .order_by(sq.col(Chapter.serial).asc())
                    .limit(1)
                ).first()
                found = range_of(read, chapter[1]) if chapter else None
                if found:
                    serial = found[1] + 1
                elif chapter or not serial:
                    break
                else:
                    # All are read. Nothing is left out from here on, so this ends with the first.
                    read, serial = [], 0

        return ContinueReadingResponse(
            chapter_id=chapter[0] if chapter else None,
            has_history=bool(item),
        )

    def add(self, user_id: str, chapter_id: str) -> None:
        self._change(
            user_id, chapter_id, lambda read, serial, _: join_ranges([*read, (serial, serial)])
        )

    def add_until(self, user_id: str, chapter_id: str) -> int:
        """Mark a chapter and all chapters before it as read. Returns how many were unread."""
        return self._change(
            user_id, chapter_id, lambda read, _, until: join_ranges([*read, *until()])
        )

    def remove_from(self, user_id: str, chapter_id: str) -> int:
        """Mark a chapter and all chapters after it as unread. Returns how many were read."""
        return self._change(user_id, chapter_id, lambda read, serial, _: cut_ranges(read, serial))

    def remove_novel(self, user_id: str, novel_id: str) -> bool:
        """Forget what a user has read of a novel. False if there was nothing."""
        with ctx.db.session() as sess:
            result = sess.exec(
                sq.delete(ReadProgress).where(
                    sq.col(ReadProgress.user_id) == user_id,
                    sq.col(ReadProgress.novel_id) == novel_id,
                )
            )
            sess.commit()
            return result.rowcount > 0

    def clear(self, user_id: str) -> int:
        """Forget everything a user has read. Returns the number of novels."""
        with ctx.db.session() as sess:
            result = sess.exec(
                sq.delete(ReadProgress).where(
                    sq.col(ReadProgress.user_id) == user_id,
                )
            )
            sess.commit()
            return result.rowcount

    def _change(
        self,
        user_id: str,
        chapter_id: str,
        change: Callable[[Ranges, int, Callable[[], Ranges]], Ranges],
    ) -> int:
        """Store what *change* makes of the read numbers, and return how many it changed.

        It gets the numbers read so far, the one of the chapter, and a function for all numbers
        up to that one.
        """
        # This must not wait for `ctx.chapters.holding`. A refresh keeps that for as long as it
        # saves, and every reader of the novel would take up a thread of the server meanwhile.
        while True:
            with ctx.db.session() as sess:
                chapter = sess.get(Chapter, chapter_id)
                if not chapter:
                    raise ServerErrors.no_such_chapter
                novel_id, serial = chapter.novel_id, chapter.serial
                item = sess.get(ReadProgress, (user_id, novel_id))
                old = parse_ranges(item.serials) if item else []
                new = change(old, serial, partial(_numbers_until, sess, novel_id, serial))
                if new == old:
                    return 0

                before, after = count_serials(old), count_serials(new)
                last_serial, read_at = (item.last_serial, item.read_at) if item else (0, 0)
                if after > before:
                    last_serial, read_at = serial, current_timestamp()
                values = {"read_at": read_at, **_columns(new, last_serial)}
                if self._replace(sess, chapter, user_id, item and item.serials, values):
                    return abs(after - before)

    def _replace(
        self,
        sess: sq.Session,
        chapter: Chapter,
        user_id: str,
        old: str | None,
        values: dict[str, Any],
    ) -> bool:
        """Store the values, unless the row or the number of the chapter changed since it was read.

        Row locks would not do, as SQLite has none.
        """
        novel_id = chapter.novel_id
        if old is None:
            sess.add(ReadProgress(user_id=user_id, novel_id=novel_id, **values))
            try:
                sess.commit()
            except IntegrityError:
                sess.rollback()
                return False
            return True

        same = (
            sq.col(ReadProgress.user_id) == user_id,
            sq.col(ReadProgress.novel_id) == novel_id,
            sq.col(ReadProgress.serials) == old,
            sq.exists()
            .where(sq.col(Chapter.id) == chapter.id)
            .where(sq.col(Chapter.serial) == chapter.serial),
        )
        if values["read_count"]:
            result = sess.exec(sq.update(ReadProgress).where(*same).values(**values))
        else:
            result = sess.exec(sq.delete(ReadProgress).where(*same))
        sess.commit()
        return result.rowcount > 0

    def renumber(
        self,
        sess: sq.Session,
        novel_id: str,
        moves: Mapping[int, int],
        deleted: Collection[int],
    ) -> None:
        """Follow the chapters of a novel to their new numbers. The caller commits."""
        if not moves and not deleted:
            return
        first = min((*moves, *deleted))
        for item in sess.exec(
            sq.select(ReadProgress).where(ReadProgress.novel_id == novel_id).with_for_update()
        ).all():
            old = parse_ranges(item.serials)
            if old[-1][1] < first:
                continue
            new = join_ranges(
                (number, number)
                for number in (
                    moves.get(serial, serial)
                    for serial in expand_ranges(old)
                    if serial not in deleted
                )
            )
            if not new:
                sess.delete(item)
            elif new != old or item.last_serial in moves:
                last_serial = moves.get(item.last_serial, item.last_serial)
                item.sqlmodel_update(_columns(new, last_serial))
                sess.add(item)

    def over_total(self) -> int:
        """How many novels are remembered beyond the total the server keeps."""
        with ctx.db.session() as sess:
            total = sess.exec(sq.select(sq.func.count()).select_from(ReadProgress)).one()
        return max(0, total - _MAX_TOTAL)

    def prune_total(self) -> int:
        """Forget the novels read longest ago, beyond the total the server keeps."""
        with ctx.db.session() as sess:
            total = sess.exec(sq.select(sq.func.count()).select_from(ReadProgress)).one()
            if total <= _MAX_TOTAL:
                return 0
            last_to_go = sess.exec(
                sq.select(ReadProgress.read_at)
                .order_by(sq.col(ReadProgress.read_at).asc())
                .offset(total - _MAX_TOTAL - 1)
                .limit(1)
            ).one()
            result = sess.exec(
                sq.delete(ReadProgress).where(sq.col(ReadProgress.read_at) <= last_to_go)
            )
            sess.commit()
            return result.rowcount


def _split(ids: str | None) -> list[str]:
    return [id.strip() for id in ids.split(",")] if ids else []


def _read_chapters(novel_id: str, read: Ranges) -> Any:
    """A condition for the chapters read of a novel, or for a few more where it would get long."""
    ranges = read if len(read) <= _MAX_CONDITIONS else [(read[0][0], read[-1][1])]
    serial = sq.col(Chapter.serial)
    return sq.and_(
        sq.col(Chapter.novel_id) == novel_id,
        sq.or_(*(serial.between(first, last) for first, last in ranges)),
    )


def _numbers_until(sess: sq.Session, novel_id: str, serial: int) -> Ranges:
    numbers = sess.exec(
        sq.select(Chapter.serial)
        .where(Chapter.novel_id == novel_id)
        .where(Chapter.serial <= serial)
    ).all()
    return [(number, number) for number in numbers]


def _columns(ranges: Ranges, last_serial: int) -> dict[str, Any]:
    if ranges and not range_of(ranges, last_serial):
        last_serial = ranges[-1][1]
    return {
        "serials": format_ranges(ranges),
        "read_count": count_serials(ranges),
        "last_serial": last_serial,
    }
