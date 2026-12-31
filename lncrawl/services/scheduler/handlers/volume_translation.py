from collections.abc import Iterable

from ....context import ctx
from ....enums import JobType
from .chapter_translation_batch import ChapterTranslationBatchHandler


class VolumeTranslationHandler(ChapterTranslationBatchHandler):
    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.VOLUME_TRANSLATION

    def items(self) -> Iterable[str]:
        volume = ctx.volumes.get(self.require("volume_id"))
        language = self.require("language", "target language")
        ctx.translator.translate_volume(volume, language, self.signal)
        return ctx.chapters.list_ids(volume_id=volume.id)
