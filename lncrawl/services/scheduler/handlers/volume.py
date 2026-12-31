from collections.abc import Iterable

from ....context import ctx
from ....enums import JobType
from .chapter_batch import ChapterBatchHandler


class VolumeHandler(ChapterBatchHandler):
    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.VOLUME

    def items(self) -> Iterable[str]:
        return ctx.chapters.list_ids(
            volume_id=self.require("volume_id"),
        )
