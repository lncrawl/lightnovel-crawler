from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ..context import ctx
from ..core.taskman import TaskManager
from ..dao import Chapter, Novel, ReadHistory
from ..server.models import ContinueReadingResponse, Paginated, ReadHistoryNovel
from ..utils.time_utils import current_timestamp

# Read marks kept on the whole server. One takes about 500 bytes on PostgreSQL with its indexes.
_MAX_TOTAL = 5_000_000


class ReadHistoryService:
    def __init__(self) -> None:
        self.taskman = TaskManager(5)

    def list(
        self,
        user_id: str,
        *,
        novel_id: str | None = None,
        volume_id: str | None = None,
        chapter_id: str | None = None,
    ) -> dict[str, bool]:
        with ctx.db.session() as sess:
            stmt = sq.select(ReadHistory)
            stmt = stmt.where(ReadHistory.user_id == user_id)

            if novel_id:
                ids = [x.strip() for x in novel_id.split(",")]
                stmt = stmt.where(
                    sq.col(ReadHistory.novel_id).in_(ids),
                )
            if volume_id:
                ids = [x.strip() for x in volume_id.split(",")]
                stmt = stmt.where(
                    sq.col(ReadHistory.volume_id).in_(ids),
                )
            if chapter_id:
                ids = [x.strip() for x in chapter_id.split(",")]
                stmt = stmt.where(
                    sq.col(ReadHistory.chapter_id).in_(ids),
                )

            items = sess.exec(stmt).all()
            return {item.chapter_id: True for item in items}

    def list_recent_novels(
        self, user_id: str, offset: int, limit: int
    ) -> Paginated[ReadHistoryNovel]:
        """List the novels a user has read, most-recently-read first.

        Each entry carries the last-read chapter (a resume target for the
        reader) and how many chapters of the novel have been read.
        """
        with ctx.db.session() as sess:
            total = (
                sess.exec(
                    sq.select(
                        sq.func.count(
                            sq.distinct(sq.col(ReadHistory.novel_id)),
                        ),
                    ).where(
                        ReadHistory.user_id == user_id,
                    )
                ).one()
                or 0
            )

            rows = sess.exec(
                sq.select(
                    ReadHistory.novel_id,
                    sq.func.max(ReadHistory.created_at),
                    sq.func.count(),
                )
                .where(ReadHistory.user_id == user_id)
                .group_by(sq.col(ReadHistory.novel_id))
                .order_by(sq.func.max(ReadHistory.created_at).desc())
                .offset(offset)
                .limit(limit)
            ).all()

            novel_ids = [r[0] for r in rows]
            if not novel_ids:
                return Paginated(total=total, offset=offset, limit=limit, items=[])

            novels = {
                n.id: n
                for n in sess.exec(
                    sq.select(Novel).where(
                        sq.col(Novel.id).in_(novel_ids),
                    )
                ).all()
            }

            # Resolve the most-recently-read chapter per novel (resume target).
            # Bounded to the page's novels; read_history is tier-capped per user.
            last_chapter: dict[str, str] = {}
            chapter_rows = sess.exec(
                sq.select(ReadHistory.novel_id, ReadHistory.chapter_id)
                .where(ReadHistory.user_id == user_id)
                .where(sq.col(ReadHistory.novel_id).in_(novel_ids))
                .order_by(sq.desc(ReadHistory.created_at))
            ).all()
            for novel_id, chapter_id in chapter_rows:
                last_chapter.setdefault(novel_id, chapter_id)

            items = [
                ReadHistoryNovel(
                    novel=novels[novel_id],
                    last_read_at=int(last_read),
                    last_chapter_id=last_chapter.get(novel_id),
                    read_count=int(read_count),
                )
                for novel_id, last_read, read_count in rows
                if novel_id in novels
            ]

        return Paginated(total=total, offset=offset, limit=limit, items=items)

    def continue_reading(self, user_id: str, novel_id: str) -> ContinueReadingResponse:
        """Resolve where the user should (re)start reading a novel.

        Returns the first unread chapter (by serial). If nothing has been read,
        or every chapter has been read, this falls back to the first chapter.
        """
        with ctx.db.session() as sess:
            read_subq = (
                sq.select(ReadHistory.chapter_id)
                .where(ReadHistory.user_id == user_id)
                .where(ReadHistory.novel_id == novel_id)
                .scalar_subquery()
            )
            has_history = bool(
                sess.exec(
                    sq.select(ReadHistory.id)
                    .where(ReadHistory.user_id == user_id)
                    .where(ReadHistory.novel_id == novel_id)
                    .limit(1)
                ).first()
            )

            chapter_id = sess.exec(
                sq.select(Chapter.id)
                .where(Chapter.novel_id == novel_id)
                .where(sq.col(Chapter.id).not_in(read_subq))
                .order_by(sq.col(Chapter.serial).asc())
                .limit(1)
            ).first()

            if not chapter_id:
                # no unread chapter left; fall back to the first chapter
                chapter_id = sess.exec(
                    sq.select(Chapter.id)
                    .where(Chapter.novel_id == novel_id)
                    .order_by(sq.col(Chapter.serial).asc())
                    .limit(1)
                ).first()

            return ContinueReadingResponse(
                chapter_id=chapter_id,
                has_history=has_history,
            )

    def check(self, user_id: str, chapter_id: str) -> bool:
        with ctx.db.session() as sess:
            item = sess.exec(
                sq.select(ReadHistory.id)
                .where(ReadHistory.user_id == user_id)
                .where(ReadHistory.chapter_id == chapter_id)
            ).first()
            return bool(item)

    def add(self, user_id: str, chapter_id: str) -> None:
        with ctx.db.session() as sess:
            chapter = ctx.chapters.get(chapter_id)
            try:
                history = ReadHistory(
                    user_id=user_id,
                    chapter_id=chapter_id,
                    novel_id=chapter.novel_id,
                    volume_id=chapter.volume_id,
                )
                sess.add(history)
                sess.commit()
                self.taskman.submit_task(self.prune, user_id)
            except IntegrityError:
                sess.rollback()
                return

    def add_until(self, user_id: str, chapter_id: str) -> int:
        """Mark a chapter and all chapters before it as read. Returns how many were unread."""
        chapter = ctx.chapters.get(chapter_id)
        with ctx.db.session() as sess:
            read = (
                sq.select(ReadHistory.chapter_id)
                .where(ReadHistory.user_id == user_id)
                .where(ReadHistory.novel_id == chapter.novel_id)
                .scalar_subquery()
            )
            unread = (
                sq.select(Chapter.id, Chapter.volume_id)
                .where(Chapter.novel_id == chapter.novel_id)
                .where(Chapter.serial <= chapter.serial)
                .where(sq.col(Chapter.id).not_in(read))
                .order_by(sq.col(Chapter.serial).asc())
            )
            for attempt in range(3):
                rows = sess.exec(unread).all()
                if not rows:
                    return 0
                # The times rise with the chapters, so that the last one is where reading
                # stopped, and the first ones are the first to go when there are too many.
                start = current_timestamp() - len(rows) + 1
                try:
                    sess.exec(
                        sq.insert(ReadHistory),
                        params=[
                            {
                                "user_id": user_id,
                                "chapter_id": row_id,
                                "novel_id": chapter.novel_id,
                                "volume_id": volume_id,
                                "created_at": start + index,
                            }
                            for index, (row_id, volume_id) in enumerate(rows)
                        ],
                    )
                    sess.commit()
                except IntegrityError:
                    sess.rollback()  # the reader marked one of them at the same moment
                    if attempt == 2:
                        raise
                    continue
                self.taskman.submit_task(self.prune, user_id)
                return len(rows)
        return 0

    def remove_from(self, user_id: str, chapter_id: str) -> int:
        """Mark a chapter and all chapters after it as unread. Returns how many were read."""
        chapter = ctx.chapters.get(chapter_id)
        with ctx.db.session() as sess:
            later = (
                sq.select(Chapter.id)
                .where(Chapter.novel_id == chapter.novel_id)
                .where(Chapter.serial >= chapter.serial)
                .scalar_subquery()
            )
            result = sess.exec(
                sq.delete(ReadHistory)
                .where(sq.col(ReadHistory.user_id) == user_id)
                .where(sq.col(ReadHistory.novel_id) == chapter.novel_id)
                .where(sq.col(ReadHistory.chapter_id).in_(later))
            )
            sess.commit()
            return result.rowcount

    def prune_total(self) -> int:
        """Delete the oldest marks of the server beyond the total it keeps."""
        with ctx.db.session() as sess:
            newest_to_go = sess.exec(
                sq.select(ReadHistory.id)
                .order_by(sq.desc(ReadHistory.id))
                .offset(_MAX_TOTAL)
                .limit(1)
            ).first()
            if newest_to_go is None:
                return 0
            result = sess.exec(sq.delete(ReadHistory).where(sq.col(ReadHistory.id) <= newest_to_go))
            sess.commit()
            return result.rowcount

    def prune(self, user_id: str) -> None:
        user = ctx.users.get(user_id)
        limit = ctx.tier.max_read_history(user)
        if limit is None:
            return
        with ctx.db.session() as sess:
            tbd = (
                sq.select(ReadHistory.id)
                .where(ReadHistory.user_id == user_id)
                .order_by(sq.desc(ReadHistory.created_at))
                .offset(limit)
                .scalar_subquery()
            )
            stmt = sq.delete(ReadHistory).where(
                sq.col(ReadHistory.id).in_(tbd),
            )
            sess.exec(stmt)
            sess.commit()
