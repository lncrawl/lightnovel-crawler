from tempfile import SpooledTemporaryFile
from zipfile import ZIP_STORED, ZipFile

from fastapi import APIRouter, Body, Path, Query, Security
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from ...context import ctx
from ...dao import Job, JobPriority, JobStatus, JobType, User
from ...exceptions import ServerErrors
from ...services.binder.volume_export import completed_files, file_signature
from ..models import (
    FetchChaptersRequest,
    FetchImagesRequest,
    FetchLatestRequest,
    FetchLibraryRequest,
    FetchMissingChaptersRequest,
    FetchNovelsRequest,
    FetchVolumesRequest,
    MakeArtifactsRequest,
    Paginated,
    SearchSourceRequest,
    TranslateChaptersRequest,
    TranslateNovelsRequest,
    TranslateVolumesRequest,
)
from ..security import ensure_user

# The root router
router = APIRouter()

_BATCH_TRANSLATIONS = frozenset(
    [
        JobType.CHAPTER_TRANSLATION_BATCH,
        JobType.VOLUME_TRANSLATION,
        JobType.VOLUME_TRANSLATION_BATCH,
        JobType.FULL_NOVEL_TRANSLATION,
        JobType.NOVEL_TRANSLATION_BATCH,
        JobType.FULL_NOVEL_TRANSLATION_BATCH,
    ]
)
_TRANSLATIONS = _BATCH_TRANSLATIONS | {JobType.CHAPTER_TRANSLATION, JobType.NOVEL_TRANSLATION}


def _ensure_replay_allowed(user: User, job: Job) -> None:
    """Hold a replay to the limits of a new job, as the job may be of another user."""
    if job.type in _TRANSLATIONS:
        if not ctx.config.translator.enabled:
            raise ServerErrors.translation_disabled
        if not ctx.tier.translation_enabled(user):
            raise ServerErrors.tier_not_allowed
        if job.type in _BATCH_TRANSLATIONS and not ctx.tier.batch_translation_enabled(user):
            raise ctx.tier.batch_translation_refused(user)
    elif job.type in (JobType.ARTIFACT, JobType.ARTIFACT_BATCH):
        formats = job.extra.get("formats") or [job.extra.get("format")]
        if not ctx.tier.enabled_formats(user).issuperset(formats):
            raise ctx.tier.formats_refused(user, formats)
    elif job.type == JobType.FULL_NOVEL_BATCH and not ctx.tier.full_novel_batch_allowed(user):
        raise ServerErrors.full_novel_not_allowed


def _fetch_novel_urls(user: User, urls: list[str], full: bool) -> Job:
    if not urls:
        raise ServerErrors.no_novels_to_download
    if len(urls) == 1:
        return ctx.jobs.fetch_novel(user, urls[0], full=full)
    if full and not ctx.tier.full_novel_batch_allowed(user):
        raise ServerErrors.full_novel_not_allowed
    return ctx.jobs.fetch_many_novels(user, *urls, full=full)


@router.get(
    "s",
    summary="Returns a list of jobs",
    dependencies=[Security(ensure_user)],
)
def list_jobs(
    offset: int = Query(default=0),
    limit: int = Query(default=20, le=100),
    type: JobType | None = Query(default=None),
    user_id: str | None = Query(default=None),
    status: JobStatus | None = Query(default=None),
    priority: JobPriority | None = Query(default=None),
    parent_job_id: str | None = Query(default=None),
    is_done: bool | None = Query(default=None),
) -> Paginated[Job]:
    return ctx.jobs.list(
        limit=limit,
        offset=offset,
        user_id=user_id,
        job_type=type,
        status=status,
        is_done=is_done,
        priority=priority,
        parent_job_id=parent_job_id,
    )


@router.delete("/{job_id}", summary="Deletes a job")
def delete_job(
    user: User = Security(ensure_user),
    job_id: str = Path(),
) -> bool:
    ctx.jobs.verify_access(user, job_id)
    ctx.scheduler.stop_job(job_id)
    ctx.jobs.delete(job_id)
    return True


@router.get("/{job_id}", summary="Gets job details")
def get_job(
    job_id: str = Path(),
) -> Job:
    return ctx.jobs.get(job_id)


@router.get(
    "/{job_id}/volume-artifacts.zip", summary="Download completed volume artifacts as one ZIP"
)
def download_volume_artifacts(
    user: User = Security(ensure_user),
    job_id: str = Path(),
) -> StreamingResponse:
    ctx.jobs.verify_access(user, job_id)
    job = ctx.jobs.get(job_id)
    paths = completed_files(job)
    if paths is None:
        raise ServerErrors.volume_export_changed
    archive = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")  # noqa: SIM115 - streamed; closed below
    try:
        with ZipFile(archive, "w", compression=ZIP_STORED) as output:
            for file, name, signature in paths:
                # Check against the original validation, not a fresh baseline.
                if file_signature(file) != signature:
                    raise ServerErrors.volume_export_changed
                try:
                    output.write(file, name)
                except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
                    raise ServerErrors.volume_export_changed from exc
        if any(file_signature(file) != signature for file, _, signature in paths):
            raise ServerErrors.volume_export_changed
        archive.seek(0)
    except BaseException:
        archive.close()
        raise

    def chunks():
        try:
            while data := archive.read(1024 * 1024):
                yield data
        finally:
            archive.close()

    import re

    title = re.sub(r"[^a-zA-Z0-9 ._-]", "", str(job.extra.get("novel_title") or "Novel"))[
        :120
    ].strip(" .")
    filename = f"{title or 'Novel'} - Volumes.zip"
    return StreamingResponse(
        chunks(),
        media_type="application/zip",
        background=BackgroundTask(archive.close),
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/{job_id}/cancel", summary="Cancel a job")
def cancel_job(
    user: User = Security(ensure_user),
    job_id: str = Path(),
) -> bool:
    user_id = ctx.jobs.verify_access(user, job_id)
    who = "user" if user.id == user_id else "admin"
    # In this order, or a worker that picks the job up in between is never told to stop
    ctx.jobs.cancel(job_id, who)
    ctx.scheduler.stop_job(job_id)
    return True


@router.post("/{job_id}/replay", summary="Replay a job")
def replay_job(
    user: User = Security(ensure_user),
    job_id: str = Path(),
) -> Job:
    job = ctx.jobs.get(job_id)
    _ensure_replay_allowed(user, job)
    data = dict(**job.extra)
    if job.type in (JobType.SEARCH_ALL_SOURCES, JobType.SEARCH_SOURCE):
        data["search_results"] = []
    return ctx.jobs._create(
        user=user,
        data=data,
        type=job.type,
        depends_on=job.depends_on,
    )


@router.post("/create/fetch-novels", summary="Create a job to fetch multiple novels")
def fetch_novels(
    user: User = Security(ensure_user),
    body: FetchNovelsRequest = Body(),
) -> Job:
    return _fetch_novel_urls(user, [str(url) for url in body.urls], body.full)


@router.post("/create/fetch-library", summary="Create a job to fetch every novel of a library")
def fetch_library(
    user: User = Security(ensure_user),
    body: FetchLibraryRequest = Body(),
) -> Job:
    return _fetch_novel_urls(
        user,
        ctx.libraries.list_novel_urls(body.library_id, user),
        body.full,
    )


@router.post(
    "/create/fetch-volumes", summary="Create a job to fetch all chapter contents for the volumes"
)
def fetch_volumes(
    user: User = Security(ensure_user),
    body: FetchVolumesRequest = Body(),
) -> Job:
    volumes = list(dict.fromkeys(body.volumes))
    if not volumes:
        raise ServerErrors.no_volumes_to_download
    if len(volumes) == 1:
        return ctx.jobs.fetch_volume(user, volumes[0])
    return ctx.jobs.fetch_many_volumes(user, *volumes)


@router.post("/create/fetch-chapters", summary="Create a job to fetch chapter contents")
def fetch_chapters(
    user: User = Security(ensure_user),
    body: FetchChaptersRequest = Body(),
) -> Job:
    chapters = list(dict.fromkeys(body.chapters))
    if not chapters:
        raise ServerErrors.no_chapters_to_download
    if len(chapters) == 1:
        return ctx.jobs.fetch_chapter(user, chapters[0])
    return ctx.jobs.fetch_many_chapters(user, *chapters)


@router.post("/create/fetch-images", summary="Create a job to fetch chapter images")
def fetch_images(
    user: User = Security(ensure_user),
    body: FetchImagesRequest = Body(),
) -> Job:
    images = list(set(body.images))
    if not images:
        raise ServerErrors.no_images_to_download
    if len(images) == 1:
        return ctx.jobs.fetch_image(user, images[0])
    return ctx.jobs.fetch_many_images(user, *images)


@router.post("/create/make-artifacts", summary="Create a job to make novel artifacts")
def make_artifacts(
    user: User = Security(ensure_user),
    body: MakeArtifactsRequest = Body(),
) -> Job:
    formats = list(set(body.formats) & ctx.tier.enabled_formats(user))
    if len(formats) == 0:
        raise ServerErrors.no_artifacts_to_create
    if body.volume is not None:
        # validate the volume exists for this novel (raises if not found)
        ctx.volumes.find(body.novel_id, body.volume)
    return ctx.jobs.make_many_artifacts(
        user,
        body.novel_id,
        *formats,
        language=body.language,
        volume=body.volume,
        volumes=body.volumes,
        all_volumes=body.all_volumes,
        reuse_completed=body.reuse_completed,
    )


@router.post(
    "/create/fetch-missing",
    summary="Create a job to fetch missing (not yet downloaded) chapters for a novel",
)
def fetch_missing_chapters(
    user: User = Security(ensure_user),
    body: FetchMissingChaptersRequest = Body(),
) -> Job:
    return ctx.jobs.fetch_missing_chapters(user, body.novel_id)


@router.post(
    "/create/fetch-latest",
    summary="Refresh metadata, download missing chapters, then make artifacts",
)
def fetch_latest(
    user: User = Security(ensure_user),
    body: FetchLatestRequest = Body(),
) -> Job:
    return ctx.jobs.fetch_latest(user, body.novel_id)


@router.post("/create/translate-novels", summary="Create a job to translate novels")
def translate_novels(
    user: User = Security(ensure_user),
    body: TranslateNovelsRequest = Body(),
) -> Job:
    if not ctx.config.translator.enabled:
        raise ServerErrors.translation_disabled
    if not ctx.tier.translation_enabled(user):
        raise ServerErrors.tier_not_allowed
    novel_ids = list(set(body.novel_ids))
    if not novel_ids:
        raise ServerErrors.no_novels_to_download
    # Full-novel translation and multi-novel batches fan out into many chapters.
    if (body.full or len(novel_ids) > 1) and not ctx.tier.batch_translation_enabled(user):
        raise ctx.tier.batch_translation_refused(user)
    if len(novel_ids) == 1:
        return ctx.jobs.translate_novel(user, novel_ids[0], body.language, full=body.full)
    return ctx.jobs.translate_many_novels(user, *novel_ids, language=body.language, full=body.full)


@router.post("/create/translate-volumes", summary="Create a job to translate volumes")
def translate_volumes(
    user: User = Security(ensure_user),
    body: TranslateVolumesRequest = Body(),
) -> Job:
    if not ctx.config.translator.enabled:
        raise ServerErrors.translation_disabled
    if not ctx.tier.translation_enabled(user):
        raise ServerErrors.tier_not_allowed
    volume_ids = list(dict.fromkeys(body.volumes))
    if not volume_ids:
        raise ServerErrors.no_volumes_to_download
    # Any volume translation fans out into every chapter it contains.
    if not ctx.tier.batch_translation_enabled(user):
        raise ctx.tier.batch_translation_refused(user)
    if len(volume_ids) == 1:
        return ctx.jobs.translate_volume(user, volume_ids[0], body.language)
    return ctx.jobs.translate_many_volumes(user, *volume_ids, language=body.language)


@router.post("/create/translate-chapters", summary="Create a job to translate chapter contents")
def translate_chapters(
    user: User = Security(ensure_user),
    body: TranslateChaptersRequest = Body(),
) -> Job:
    if not ctx.config.translator.enabled:
        raise ServerErrors.translation_disabled
    if not ctx.tier.translation_enabled(user):
        raise ServerErrors.tier_not_allowed
    chapters = list(dict.fromkeys(body.chapters))
    if not chapters:
        raise ServerErrors.no_chapters_to_download
    if len(chapters) > 1 and not ctx.tier.batch_translation_enabled(user):
        raise ctx.tier.batch_translation_refused(user)
    if len(chapters) == 1:
        return ctx.jobs.translate_chapter(user, chapters[0], body.language)
    return ctx.jobs.translate_many_chapters(user, *chapters, language=body.language)


@router.post("/create/search-sources", summary="Create a job to search novels in available sources")
def search_sources(
    user: User = Security(ensure_user),
    body: SearchSourceRequest = Body(),
) -> Job:
    if body.domain:
        return ctx.jobs.search_single_source(user, body.query, body.domain)
    else:
        return ctx.jobs.search_all_sources(user, body.query)
