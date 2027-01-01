from ...enums import JobStatus, JobType
from ._novel_report import NovelReportMail


class NovelSuccessMail(NovelReportMail):
    @staticmethod
    def can_activate(job) -> bool:
        if job.status != JobStatus.SUCCESS:
            return False
        return job.type in (JobType.FULL_NOVEL, JobType.NOVEL)
