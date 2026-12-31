from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ._base import ItemBatchHandler


class VolumeTranslationBatchHandler(ItemBatchHandler):
    batch_key = "volume_ids"
    child_key = "volume_id"

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.VOLUME_TRANSLATION_BATCH

    def create(self, item: str) -> Job:
        return ctx.jobs.translate_volume(
            self.user,
            item,
            self.require("language", "target language"),
            parent_id=self.job.id,
            novel_title=self.job.extra.get("novel_title"),
        )
