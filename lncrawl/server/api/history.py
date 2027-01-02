from fastapi import APIRouter, Path, Query, Security

from ...context import ctx
from ...dao import User
from ..models import ContinueReadingResponse, Paginated, ReadHistoryNovel
from ..security import ensure_user

# The root router
router = APIRouter()


@router.get("", summary="List recently read novels for the current user")
def list_read_history(
    user: User = Security(ensure_user),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=0, le=100),
) -> Paginated[ReadHistoryNovel]:
    return ctx.history.list_recent_novels(user.id, offset, limit)


@router.get("/continue", summary="Resolve the chapter to continue reading from")
def continue_reading(
    user: User = Security(ensure_user),
    novel_id: str = Query(description="Novel id"),
) -> ContinueReadingResponse:
    return ctx.history.continue_reading(user.id, novel_id)


@router.post("/add/{chapter_id}", summary="Mark a chapter as read")
def mark_as_read(
    user: User = Security(ensure_user),
    chapter_id: str = Path(),
) -> bool:
    ctx.history.add(user.id, chapter_id)
    return True


@router.post("/add-until/{chapter_id}", summary="Mark a chapter and all before it as read")
def mark_as_read_until(
    user: User = Security(ensure_user),
    chapter_id: str = Path(),
) -> int:
    return ctx.history.add_until(user.id, chapter_id)


@router.delete("/from/{chapter_id}", summary="Mark a chapter and all after it as unread")
def mark_as_unread_from(
    user: User = Security(ensure_user),
    chapter_id: str = Path(),
) -> int:
    return ctx.history.remove_from(user.id, chapter_id)


@router.delete("/novel/{novel_id}", summary="Forget what the current user has read of a novel")
def remove_novel_from_history(
    user: User = Security(ensure_user),
    novel_id: str = Path(),
) -> bool:
    return ctx.history.remove_novel(user.id, novel_id)


@router.delete("", summary="Forget everything the current user has read. Returns how many novels")
def clear_read_history(
    user: User = Security(ensure_user),
) -> int:
    return ctx.history.clear(user.id)


@router.get("/counts", summary="Return how many chapters of each novel are read")
def get_read_counts(
    user: User = Security(ensure_user),
    novel_id: str = Query(description="Novel id (can be comma separated)"),
) -> dict[str, int]:
    return ctx.history.read_counts(user.id, novel_id)


@router.get("/by-novel", summary="Return history by novel id")
def get_read_history_by_novels(
    user: User = Security(ensure_user),
    novel_id: str = Query(description="Novel id (can be comma separated)"),
) -> dict[str, bool]:
    return ctx.history.list(user.id, novel_id=novel_id)


@router.get("/by-volume", summary="Return history by volume id")
def get_read_history_by_volumes(
    user: User = Security(ensure_user),
    volume_id: str = Query(description="Volume id (can be comma separated)"),
) -> dict[str, bool]:
    return ctx.history.list(user.id, volume_id=volume_id)


@router.get("/by-chapter", summary="Return history by chapter id")
def get_read_history_by_chapters(
    user: User = Security(ensure_user),
    chapter_id: str = Query(description="Chapter id (can be comma separated)"),
) -> dict[str, bool]:
    return ctx.history.list(user.id, chapter_id=chapter_id)
