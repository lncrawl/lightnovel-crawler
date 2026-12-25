from collections.abc import Callable, Collection, Mapping
from functools import partial
from typing import Any

from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ..context import ctx
from ..dao import Chapter, Novel, ReadProgress
from ..server.models import ContinueReadingResponse, Paginated, ReadHistoryNovel
from ..utils.serial_ranges import format_serials, parse_serials
from ..utils.time_utils import current_timestamp

# Novels kept in the reading histories of the whole server. One takes about 400 bytes on
# PostgreSQL with its indexes, so this stays around 1 GB.
_MAX_TOTAL = 2_500_000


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
        chapters = sq.select(Chapter.id, Chapter.novel_id, Chapter.serial)
        for column, value in (
            (Chapter.novel_id, novel_id),
            (Chapter.volume_id, volume_id),
            (Chapter.id, chapter_id),
        ):
            if value:
                chapters = chapters.where(sq.col(column).in_([x.strip() for x in value.split(",")]))

        with ctx.db.session() as sess:
            rows = sess.exec(
                chapters.join(
                    ReadProgress, sq.col(ReadProgress.novel_id) == sq.col(Chapter.novel_id)
                ).where(ReadProgress.user_id == user_id)
            ).all()
            progress = sess.exec(
                sq.select(ReadProgress.novel_id, ReadProgress.serials)
                .where(ReadProgress.user_id == user_id)
                .where(sq.col(ReadProgress.novel_id).in_({row[1] for row in rows}))
            ).all()
        read = {id: parse_serials(serials) for id, serials in progress}
        return {id: True for id, novel, serial in rows if serial in read.get(novel, ())}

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
            chapters = sess.exec(
                sq.select(Chapter.id, Chapter.serial)
                .where(Chapter.novel_id == novel_id)
                .order_by(sq.col(Chapter.serial).asc())
            ).all()

        read = parse_serials(item.serials) if item else set()
        first = chapters[0][0] if chapters else None
        return ContinueReadingResponse(
            chapter_id=next((id for id, serial in chapters if serial not in read), first),
            has_history=bool(item),
        )

    def add(self, user_id: str, chapter_id: str) -> None:
        self._change(user_id, chapter_id, lambda read, serial, _: read | {serial})

    def add_until(self, user_id: str, chapter_id: str) -> int:
        """Mark a chapter and all chapters before it as read. Returns how many were unread."""
        return self._change(user_id, chapter_id, lambda read, _, until: read | until())

    def remove_from(self, user_id: str, chapter_id: str) -> int:
        """Mark a chapter and all chapters after it as unread. Returns how many were read."""
        return self._change(
            user_id, chapter_id, lambda read, serial, _: {s for s in read if s < serial}
        )

    def _change(
        self,
        user_id: str,
        chapter_id: str,
        change: Callable[[set[int], int, Callable[[], set[int]]], set[int]],
    ) -> int:
        """Store what *change* makes of the read numbers, and return how many it changed.

        It gets the numbers read so far, the one of the chapter, and a function for all numbers
        up to that one.
        """
        novel_id = ctx.chapters.get(chapter_id).novel_id
        while True:
            # The numbers must not shift meanwhile.
            with ctx.chapters.holding(novel_id), ctx.db.session() as sess:
                serial = ctx.chapters.get(chapter_id).serial
                item = sess.get(ReadProgress, (user_id, novel_id))
                old = parse_serials(item.serials) if item else set()
                new = change(old, serial, partial(_numbers_until, sess, novel_id, serial))
                if new == old:
                    return 0

                last_serial, read_at = (item.last_serial, item.read_at) if item else (0, 0)
                if new > old:
                    last_serial, read_at = serial, current_timestamp()
                values = {"read_at": read_at, **_columns(new, last_serial)}
                if self._replace(sess, user_id, novel_id, item and item.serials, values):
                    return len(new ^ old)

    def _replace(
        self,
        sess: sq.Session,
        user_id: str,
        novel_id: str,
        old: str | None,
        values: dict[str, Any],
    ) -> bool:
        """Store the values, unless another server process has changed the row since it was read.

        Row locks would not do, as SQLite has none.
        """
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
        for item in sess.exec(
            sq.select(ReadProgress).where(ReadProgress.novel_id == novel_id).with_for_update()
        ).all():
            old = parse_serials(item.serials)
            new = {moves.get(serial, serial) for serial in old if serial not in deleted}
            if not new:
                sess.delete(item)
            elif new != old or item.last_serial in moves:
                last_serial = moves.get(item.last_serial, item.last_serial)
                item.sqlmodel_update(_columns(new, last_serial))
                sess.add(item)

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


def _numbers_until(sess: sq.Session, novel_id: str, serial: int) -> set[int]:
    return set(
        sess.exec(
            sq.select(Chapter.serial)
            .where(Chapter.novel_id == novel_id)
            .where(Chapter.serial <= serial)
        ).all()
    )


def _columns(serials: set[int], last_serial: int) -> dict[str, Any]:
    return {
        "serials": format_serials(serials),
        "read_count": len(serials),
        "last_serial": last_serial if last_serial in serials else max(serials, default=0),
    }
