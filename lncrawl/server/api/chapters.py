from fastapi import APIRouter, Path, Query, Security

from ...context import ctx
from ...dao import ActivityType, Chapter, ChapterImage, Job, LanguageCode, User
from ...exceptions import ServerErrors
from ..models import ReadChapterResponse
from ..security import ensure_user, hide_traceback

# The root router
router = APIRouter()


@router.get("/{chapter_id}", summary="Returns a chapter details")
def get_chapter(
    chapter_id: str = Path(),
    language: LanguageCode | None = Query(
        default=None,
        description="Target language code, e.g. 'fr', 'zh-CN'",
    ),
) -> Chapter:
    return ctx.chapters.get_translated(chapter_id, language)


@router.get("/{chapter_id}/images", summary="Gets list of chapter images")
def get_chapter_images(
    chapter_id: str = Path(),
    available_only: bool = Query(default=False, description="List only available images"),
) -> list[ChapterImage]:
    return ctx.images.list(
        chapter_id=chapter_id,
        is_crawled=available_only,
    )


@router.get("/{chapter_id}/read", summary="Get chapter content for reading")
def read_chapter(
    chapter_id: str = Path(),
    user: User = Security(ensure_user),
    language: LanguageCode | None = Query(
        default=None,
        description="Target language code, e.g. 'fr', 'zh-CN'",
    ),
    auto_fetch: bool | None = Query(
        default=None,
        description="Fetch content automatically if not available",
    ),
) -> ReadChapterResponse:
    ctx.activity.record(user.id, ActivityType.CHAPTER, chapter_id)
    if language:
        ctx.activity.record(user.id, ActivityType.CHAPTER_TRANSLATION, chapter_id)
    response = ctx.chapters.read(
        user,
        chapter_id,
        language=language,
        auto_fetch=auto_fetch,
    )
    if response.job:
        hide_traceback(user, response.job)
    return response


@router.get("/{chapter_id}/fetch", summary="Create a job to fetch chapter content")
def fetch_chapter(
    user: User = Security(ensure_user),
    chapter_id: str = Path(),
) -> Job:
    job = ctx.jobs.get_chapter_job(user.id, chapter_id)
    if not job:
        job = ctx.jobs.fetch_chapter(user, chapter_id)
    hide_traceback(user, job)
    return job


@router.get("/{chapter_id}/translate", summary="Create a job to translate chapter content")
def translate_chapter(
    user: User = Security(ensure_user),
    chapter_id: str = Path(),
    language: LanguageCode = Query(description="Target language code, e.g. 'fr', 'zh-CN'"),
) -> Job:
    if not ctx.config.translator.enabled:
        raise ServerErrors.translation_disabled
    if not ctx.tier.translation_enabled(user):
        raise ServerErrors.tier_not_allowed
    job = ctx.jobs.get_chapter_job(user.id, chapter_id, language)
    if not job:
        job = ctx.jobs.translate_chapter(user, chapter_id, language)
    hide_traceback(user, job)
    return job
