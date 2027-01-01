from ...assets import emails
from ...context import ctx
from ...dao import Job, User
from ...enums import JobStatus
from ._base import MailNotification


class JobReportMail(MailNotification):
    """Tells the status of a request."""

    def send(self, user: User, job: Job) -> None:
        base_url = ctx.config.server.base_url
        job_url = f"{base_url}/job/{job.id}"
        error = (job.error or "").strip()
        job_type = job.type.name.lower().replace("_", " ").title()
        job_status = job.status.name.lower().replace("_", " ").title()
        subject = f"{job_status}: {job_type}"
        body = emails.job_status_template().render(
            failure=error,
            job_url=job_url,
            job_type=job_type,
            job_status=job_status,
            job_title=job.job_title,
            is_running=job.status == JobStatus.RUNNING,
            is_success=job.status == JobStatus.SUCCESS,
            is_canceled=job.status == JobStatus.CANCELED,
            is_failed=job.status == JobStatus.FAILED,
        )
        ctx.mail.send(user.email, subject, body)
