import json
import logging
from pathlib import Path
import shutil
from threading import Event
import zipfile

from ...context import ctx
from ...dao import Artifact, LanguageCode
from ...exceptions import AbortedException
from ...utils.live_progress import Report, no_report
from .chapter_count import ChapterCount
from .pictures import BookPictures
from .scope import single_volume

logger = logging.getLogger(__name__)


def make_json(
    working_dir: Path,
    artifact: Artifact,
    signal=Event(),
    report: Report = no_report,
    **kwargs,
) -> None:
    out_file = ctx.files.resolve(artifact.output_file)
    tmp_file = working_dir / out_file.name

    language = LanguageCode(artifact.language) if artifact.language else None
    novel = ctx.novels.get(artifact.novel_id, language)
    only = single_volume(artifact, language)
    novel_data = novel.model_dump()
    novel_data["volumes"] = []
    pictures = BookPictures(artifact, only)

    with zipfile.ZipFile(tmp_file, "w", zipfile.ZIP_DEFLATED) as zipf:
        if signal.is_set():
            raise AbortedException()
        volumes = [only] if only else ctx.volumes.list(artifact.novel_id, language=language)
        count = ChapterCount(report, volumes)
        for volume in volumes:
            vol_data = volume.model_dump()
            vol_data["chapters"] = []
            novel_data["volumes"].append(vol_data)

            if signal.is_set():
                raise AbortedException()
            for chapter in ctx.chapters.list(volume_id=volume.id, language=language):
                chap_data = chapter.model_dump()
                vol_data["chapters"].append(chap_data)

                content: str = ""
                if language:
                    translation = ctx.chapters.get_chapter_translation(chapter, language)
                    if translation and translation.is_available:
                        content = ctx.files.load_text(translation.content_file)
                elif chapter.is_available:
                    content = ctx.files.load_text(chapter.content_file)

                if content:
                    content_data = dict(**chap_data, content=pictures.point(content))
                    content_json = json.dumps(content_data, indent=2, ensure_ascii=False)
                    chapter_file = f"{volume.serial:03}/{chapter.serial:05}.json"
                    zipf.writestr(chapter_file, content_json.encode())
                    count.add()

        count.finish()
        if signal.is_set():
            raise AbortedException()
        for image in pictures.images:
            img_data = ctx.files.load(image.image_file)
            zipf.writestr(f"images/{image.id}.jpg", img_data)

        if signal.is_set():
            raise AbortedException()
        if novel.cover_available:
            img_data = ctx.files.load(novel.cover_file)
            zipf.writestr("cover.jpg", img_data)

        meta_json = json.dumps(novel_data, indent=2, ensure_ascii=False)
        zipf.writestr("meta.json", meta_json.encode())

    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.unlink(True)
    shutil.move(str(tmp_file), str(out_file))
    logger.info(f"Created: {out_file}")
