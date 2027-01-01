from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ....exceptions import ServerErrors
from ._base import ItemBatchHandler


class VolumeTranslationBatchHandler(ItemBatchHandler):
    batch_key = "volume_ids"
    child_key = "volume_id"
    gone = ServerErrors.no_such_volume

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.VOLUME_TRANSLATION_BATCH

    def create_many(self, items: list[str]) -> list[Job]:
        language = self.require("language", "target language")
        return ctx.jobs.add_volumes(self.job, items, language)
