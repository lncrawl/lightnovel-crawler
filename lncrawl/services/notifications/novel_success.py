from ...context import ctx
from ...enums import JobStatus, JobType
from ._base import MailNotification


class NovelSuccessMail(MailNotification):
    @staticmethod
    def can_activate(job) -> bool:
        if job.status != JobStatus.SUCCESS:
            return False
        return job.type in (JobType.FULL_NOVEL, JobType.NOVEL)

    def send(self, user, job) -> None:
        ctx.mail.send_full_novel_job_success(user, job)
