from collections import defaultdict

import sqlalchemy as sa

from ..utils.serial_ranges import expand_ranges, format_serials, parse_ranges


def convert_read_history(conn: sa.Connection) -> int:
    """Fill `read_progress`, a row for each novel, from `read_history`, a row for each chapter.

    The server does this in a migration script and SQLite when it starts, as it runs no scripts.
    There a user or a novel can be gone and have left rows behind, which have no place here.
    """
    users = conn.scalars(
        sa.text("SELECT id FROM users WHERE id IN (SELECT user_id FROM read_history)")
    ).all()
    total = 0
    for user_id in users:
        marks: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for novel_id, read_at, serial in conn.execute(
            sa.text(
                "SELECT c.novel_id, h.created_at, c.serial FROM read_history h"
                " JOIN chapters c ON c.id = h.chapter_id"
                " JOIN novels n ON n.id = c.novel_id WHERE h.user_id = :user_id"
            ),
            {"user_id": user_id},
        ):
            marks[novel_id].append((read_at, serial))
        if marks:
            conn.execute(
                sa.text(
                    "INSERT INTO read_progress"
                    " (user_id, novel_id, read_at, read_count, last_serial, serials) VALUES"
                    " (:user_id, :novel_id, :read_at, :read_count, :last_serial, :serials)"
                ),
                [
                    {
                        "user_id": user_id,
                        "novel_id": novel_id,
                        "read_at": max(found)[0],
                        "last_serial": max(found)[1],
                        "read_count": len(found),
                        "serials": format_serials(serial for _, serial in found),
                    }
                    for novel_id, found in marks.items()
                ],
            )
        total += len(marks)
    return total


def restore_read_history(conn: sa.Connection) -> None:
    """The way back. Only the last chapter of a novel gets the time that it was read."""
    for user_id, novel_id, read_at, last_serial, serials in conn.execute(
        sa.text("SELECT user_id, novel_id, read_at, last_serial, serials FROM read_progress")
    ).all():
        read = set(expand_ranges(parse_ranges(serials)))
        found = [
            {
                "created_at": read_at if serial == last_serial else read_at - 1,
                "user_id": user_id,
                "chapter_id": chapter_id,
                "novel_id": novel_id,
                "volume_id": volume_id,
            }
            for chapter_id, volume_id, serial in conn.execute(
                sa.text("SELECT id, volume_id, serial FROM chapters WHERE novel_id = :novel_id"),
                {"novel_id": novel_id},
            )
            if serial in read
        ]
        if found:
            conn.execute(
                sa.text(
                    "INSERT INTO read_history"
                    " (created_at, user_id, chapter_id, novel_id, volume_id) VALUES"
                    " (:created_at, :user_id, :chapter_id, :novel_id, :volume_id)"
                ),
                found,
            )
