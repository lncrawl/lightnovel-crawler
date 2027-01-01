"""The mails about a request."""

from threading import Event
import time

from helpers import add_novel, add_user, request
import pytest

from lncrawl.config import MailConfig
from lncrawl.context import ctx
from lncrawl.dao import NotificationItem
from lncrawl.services.notifications import NOTIFICATIONS
from lncrawl.services.system import mail_sender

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


def test_mails_that_wait_are_sent_after_a_soft_restart(monkeypatch):
    go_on, sending = Event(), Event()
    connections: list[object] = []
    sent: list[str] = []

    class Server:
        def __init__(self, *args, **kwargs):
            connections.append(self)

        def login(self, *args): ...
        def starttls(self): ...
        def close(self): ...

        def noop(self):
            return 250, b""

        def sendmail(self, sender, receivers, text):
            sending.set()
            go_on.wait(10)
            sent.extend(receivers)

    monkeypatch.setattr(mail_sender, "SMTP", Server)
    for name in ("smtp_server", "smtp_username", "smtp_password"):
        monkeypatch.setattr(MailConfig, name, "x")
    monkeypatch.setattr(MailConfig, "smtp_enabled", True)
    monkeypatch.setattr(ctx.sources, "ensure_load", lambda: None)
    monkeypatch.setattr(ctx, "start", ctx.mail.start)

    wanted = [f"{number}@example.com" for number in range(8)]
    for email in wanted:
        ctx.tasks.background("notifications", 5, ctx.mail.send, email, "Subject", "<p>Text</p>")
    threads = ctx.tasks._background["notifications"]._executor
    assert sending.wait(10)
    ctx.admin.soft_restart()
    time.sleep(0.3)  # those that wait look at their lock every 0.1 seconds
    go_on.set()
    threads.shutdown(wait=True)
    ctx.mail.send("later@example.com", "Subject", "<p>Text</p>")
    ctx.mail._drop_connection()

    assert sorted(sent) == [*wanted, "later@example.com"]
    assert len(connections) == 2  # the settings may be others now
