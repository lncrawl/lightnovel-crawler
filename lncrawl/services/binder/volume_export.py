"""Conservative reuse of completed, unchanged multi-volume exports."""

import hashlib
import json
from pathlib import Path
from stat import S_ISREG

import sqlmodel as sq

from ...assets.version import get_version
from ...context import ctx
from ...dao import (
    Artifact,
    Chapter,
    ChapterImage,
    ChapterTranslation,
    Job,
    JobStatus,
    JobType,
    Novel,
    NovelTranslation,
    Volume,
    VolumeTranslation,
)


def file_signature(path: Path) -> list[int] | None:
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not S_ISREG(info.st_mode):
        return None
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def source_fingerprint(novel_id: str, language: str | None) -> str | None:
    """Identify the saved book inputs, without reading or retaining its chapter text.

    Include chapter/volume membership, metadata, translations, images and file
    timestamps/sizes. An unavailable file has a different signature. Reading
    progress and popularity are not changes to the book.
    """
    digest = hashlib.sha256()

    def add(value):
        digest.update(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        digest.update(b"\n")

    def record(row, path: str | None = None):
        add(
            row.model_dump(
                mode="json",
                exclude={
                    "popularity",
                    "cover_available",
                    "is_available",
                },
            )
        )
        if path:
            add(file_signature(ctx.files.resolve(path)))

    try:
        add(["volume-export-v1", get_version(), novel_id, language])
        with ctx.db.session() as session:
            novel = session.get(Novel, novel_id)
            if novel is None:
                return None
            record(novel, novel.cover_file)
            for volume in session.exec(
                sq.select(Volume).where(Volume.novel_id == novel_id).order_by(sq.col(Volume.serial))
            ):
                record(volume)
            for chapter in session.exec(
                sq.select(Chapter)
                .where(Chapter.novel_id == novel_id)
                .order_by(sq.col(Chapter.serial))
            ):
                record(chapter, chapter.content_file)
            for image in session.exec(
                sq.select(ChapterImage)
                .where(ChapterImage.novel_id == novel_id)
                .order_by(sq.col(ChapterImage.id))
            ):
                record(image, image.image_file)
            if language:
                for translation in session.exec(
                    sq.select(NovelTranslation).where(
                        NovelTranslation.novel_id == novel_id, NovelTranslation.language == language
                    )
                ):
                    record(translation)
                for translation in session.exec(
                    sq.select(VolumeTranslation)
                    .where(
                        VolumeTranslation.novel_id == novel_id,
                        VolumeTranslation.language == language,
                    )
                    .order_by(sq.col(VolumeTranslation.volume_serial))
                ):
                    record(translation)
                for translation in session.exec(
                    sq.select(ChapterTranslation)
                    .where(
                        ChapterTranslation.novel_id == novel_id,
                        ChapterTranslation.language == language,
                    )
                    .order_by(sq.col(ChapterTranslation.chapter_serial))
                ):
                    record(translation, translation.content_file)
        return digest.hexdigest()
    except OSError:
        # A cache miss is preferable to refusing a normal artifact request.
        return None


def completed_files(
    job: Job, *, require_signatures: bool = False
) -> list[tuple[Path, str, list[int]]] | None:
    """Return exact requested artifacts with the signatures validated here."""
    volumes = job.extra.get("volume_serials")
    formats = job.extra.get("formats")
    if (
        job.type != JobType.ARTIFACT_BATCH
        or job.status != JobStatus.SUCCESS
        or not volumes
        or not formats
    ):
        return None
    expected = {(volume, format) for volume in volumes for format in formats}
    novel_id = job.extra.get("novel_id")
    if not novel_id:
        return None
    root = ctx.files.root.resolve()
    base = ctx.files.resolve(f"novels/{novel_id}/artifacts").resolve()
    if not base.is_relative_to(root):
        return None
    with ctx.db.session() as session:
        children = sq.select(Job.id).where(
            Job.parent_job_id == job.id, Job.status == JobStatus.SUCCESS
        )
        artifacts = list(
            session.exec(sq.select(Artifact).where(sq.col(Artifact.job_id).in_(children))).all()
        )
    paths = {}
    try:
        for artifact in artifacts:
            key = (artifact.volume, artifact.format.value)
            if key not in expected:
                continue
            path = ctx.files.resolve(artifact.output_file).resolve()
            signature = file_signature(path)
            stored = artifact.extra.get("volume_file_signature")
            if (
                artifact.novel_id != novel_id
                or artifact.language != job.extra.get("language")
                or Path(artifact.file_name).name != artifact.file_name
                or path.parent != base
                or signature is None
                or signature[0] != artifact.file_size
                or (stored is not None and signature != stored)
                or (require_signatures and stored is None)
                or key in paths
            ):
                return None
            paths[key] = (path, artifact.file_name, signature)
    except OSError:
        return None
    if paths.keys() != expected or len({name.casefold() for _, name, _ in paths.values()}) != len(
        expected
    ):
        return None
    return [paths[key] for key in sorted(expected)]


def find_reusable(
    user_id: str,
    novel_id: str,
    signature: str,
    volumes: list[int],
    formats: tuple,
    language: str | None,
) -> Job | None:
    """Only reuse the same user's successful all-volume request."""
    with ctx.db.session() as session:
        jobs = session.exec(
            sq.select(Job)
            .where(
                Job.user_id == user_id,
                sq.col(Job.parent_job_id).is_(None),
                Job.type == JobType.ARTIFACT_BATCH,
                Job.status == JobStatus.SUCCESS,
                Job.extra["novel_id"].as_string() == novel_id,
                Job.extra["volume_input_fingerprint"].as_string() == signature,
            )
            .order_by(sq.col(Job.created_at).desc())
            .limit(20)
        ).all()
    for job in jobs:
        if (
            job.extra.get("volume_serials") == volumes
            and set(job.extra.get("formats") or ()) == set(formats)
            and job.extra.get("language") == language
            and completed_files(job, require_signatures=True)
        ):
            return job
    return None
