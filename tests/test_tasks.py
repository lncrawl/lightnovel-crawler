"""The threads that work in the background, and what a Soft Restart does to them."""

from threading import Event

from helpers import add_user

from lncrawl.config import SchedulerConfig
from lncrawl.context import ctx
from lncrawl.dao import ActivityType, User


def restart() -> None:
    """Close the threads as a Soft Restart does, and wait until they are gone."""
    managers = list(ctx.tasks._background.values())
    ctx.tasks.close()
    for manager in managers:
        manager._executor.shutdown(wait=True)


def visit(user: User) -> None:
    ctx.activity.record(user.id, ActivityType.ACCOUNT, user.id)


def test_what_is_queued_is_done_after_the_threads_are_closed():
    go_on = Event()
    done: list[int] = []
    ctx.tasks.background("test", 1, go_on.wait, 10)
    for number in range(3):
        ctx.tasks.background("test", 1, done.append, number)
    managers = list(ctx.tasks._background.values())
    ctx.tasks.close()
    assert done == []
    go_on.set()
    for manager in managers:
        manager._executor.shutdown(wait=True)
    assert done == [0, 1, 2]


def test_visits_count_after_a_restart():
    user = add_user()
    visit(user)
    restart()
    visit(user)
    restart()
    assert ctx.activity.get_user_stats(user.id).activity_count == 2


def test_a_restart_takes_the_new_number_of_runners(monkeypatch):
    user = add_user()
    for count in (2, 7):
        restart()
        monkeypatch.setattr(SchedulerConfig, "runner_concurrency", count)
        visit(user)
        assert ctx.tasks._background["activity"]._executor._max_workers == count
    restart()
