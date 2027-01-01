from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ....exceptions import LNException
from ...network.diagnosis import explain
from ._base import ItemBatchHandler


class NovelBatchHandler(ItemBatchHandler):
    batch_key = "urls"
    child_key = "url"

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.NOVEL_BATCH or job.type == JobType.FULL_NOVEL_BATCH

    def create(self, item: str) -> Job:
        full = self.job.type == JobType.FULL_NOVEL_BATCH
        try:
            return ctx.jobs.fetch_novel(
                self.user,
                item,
                parent_id=self.job.id,
                full=full,
            )
        except LNException as e:
            # Failing here would cancel the other novels, for one whose site is turned off.
            return ctx.jobs.refuse_novel(
                self.user,
                item,
                explain(e),
                parent_id=self.job.id,
                full=full,
            )
