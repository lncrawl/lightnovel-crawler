from ...context import ctx
from ...dao import Job, NotificationItem, User
from ..system.taskman import TaskManager
from ._base import MailNotification
from .artifact_success import ArtifactSuccessMail
from .job_canceled import JobCanceledMail
from .job_failure import JobFailureMail
from .job_running import JobRunningMail
from .job_success import JobSuccessMail
from .novel_success import NovelSuccessMail

_ALL_NOTIFICATION_ITEMS = frozenset(NotificationItem)


# Evaluated in order on every job state change.
# To add a notification, define a MailNotification subclass and list it here.
NOTIFICATIONS: dict[NotificationItem, type[MailNotification]] = {
    NotificationItem.JOB_SUCCESS: JobSuccessMail,
    NotificationItem.JOB_RUNNING: JobRunningMail,
    NotificationItem.JOB_CANCELED: JobCanceledMail,
    NotificationItem.JOB_FAILURE: JobFailureMail,
    NotificationItem.NOVEL_SUCCESS: NovelSuccessMail,
    NotificationItem.ARTIFACT_SUCCESS: ArtifactSuccessMail,
}


class JobNotificationService:
    def __init__(self) -> None:
        self._taskman = TaskManager(5)

    def close(self):
        self._taskman.close()

    def notify(self, job_id: str) -> None:
        """Mail the user what became of the request that a job belongs to.

        Resolves which emails to send for its current state. Hands delivery to a background
        worker so that the job runner is never blocked.
        """
        if not ctx.config.mail.smtp_enabled:
            return
        found = ctx.jobs.get_request_and_user(job_id)
        if not found:
            return
        job, user = found
        if not user.is_verified:
            return

        # send when notification is enabled and email is not already sent
        email_alerts = user.extra.get("email_alerts") or {}
        email_sent = set(job.extra.get("email_sent") or [])
        for item_value, is_enabled in email_alerts.items():
            if not is_enabled:
                continue
            if isinstance(item_value, str) and item_value.isdigit():
                item_value = int(item_value)
            if not isinstance(item_value, int):
                continue
            if item_value not in _ALL_NOTIFICATION_ITEMS:
                continue
            if item_value in email_sent:
                continue

            item = NotificationItem(item_value)
            if item not in NOTIFICATIONS:
                ctx.logger.warn(f"No handler defined for {item!r}")
                continue
            if not NOTIFICATIONS[item].can_activate(job):
                continue

            self._taskman.submit_task(self._deliver, item, user, job)

    def _deliver(self, item: NotificationItem, user: User, job: Job) -> None:
        try:
            if not self._mark_sent(job, item, True):
                return
            try:
                NOTIFICATIONS[item]().send(user, job)
            except Exception:
                self._mark_sent(job, item, False)
                raise
        except Exception:
            ctx.logger.warn(
                f"Failed to notify {item.name!r} for job {job.id!r}",
                exc_info=ctx.logger.is_debug,
            )

    @staticmethod
    def _mark_sent(job: Job, item: NotificationItem, is_sent: bool) -> bool:
        """Mark the mail as sent, or as not sent. False when the job has it that way already."""
        is_new = False

        def change(extra: dict) -> None:
            nonlocal is_new
            email_sent = set(extra.get("email_sent") or [])
            is_new = (item.value in email_sent) != is_sent
            extra["email_sent"] = sorted(email_sent ^ {item.value} if is_new else email_sent)

        ctx.jobs.update_extra(job, change)
        return is_new
