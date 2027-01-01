"""The mails about a request."""

from helpers import add_novel, add_user, request
import pytest

from lncrawl.config import MailConfig
from lncrawl.context import ctx
from lncrawl.dao import NotificationItem
from lncrawl.services.notifications import NOTIFICATIONS

ALERTS = {"email_alerts": {str(item.value): True for item in NotificationItem}}


@pytest.fixture
def mails(monkeypatch):
    """What is sent in place of a mail: the kind, the user and the request."""
    sent: list[tuple[NotificationItem, str, str]] = []

    def record(item):
        return lambda self, user, job: sent.append((item, user.id, job.id))

    for item, kind in NOTIFICATIONS.items():
        monkeypatch.setattr(kind, "send", record(item))
    monkeypatch.setattr(MailConfig, "smtp_enabled", True)

    background = ctx.tasks.background

    def mails_at_once(name, workers, task, *args):
        if name == "notifications":
            task(*args)
        else:
            background(name, workers, task, *args)

    monkeypatch.setattr(ctx.tasks, "background", mails_at_once)
    return sent


def test_each_mail_comes_once_for_the_request(runners, mails):
    user = add_user(is_verified=True, extra=ALERTS)
    job = request(user, add_novel(5))
    runners().run()
    assert mails == [
        (NotificationItem.JOB_RUNNING, user.id, job.id),
        (NotificationItem.JOB_SUCCESS, user.id, job.id),
        (NotificationItem.NOVEL_SUCCESS, user.id, job.id),
    ]


def test_a_canceled_request_is_told(mails):
    user = add_user(is_verified=True, extra=ALERTS)
    job = request(user)
    ctx.jobs.cancel(job.id)
    assert mails == [(NotificationItem.JOB_CANCELED, user.id, job.id)]


def test_no_mail_without_a_confirmed_address_or_a_wish(runners, mails):
    request(add_user(is_verified=False, extra=ALERTS))
    request(add_user(is_verified=True))
    runners().run()
    assert mails == []


def test_nothing_is_read_while_mails_are_off(monkeypatch):
    def fail(job_id):
        raise AssertionError("The database was asked")

    monkeypatch.setattr(ctx.jobs, "get_request_and_user", fail)
    ctx.job_notifier.notify(request(add_user(is_verified=True, extra=ALERTS)).id)
