"""The scheduler with its real threads."""

from collections import Counter
from threading import Lock, current_thread
import time

from helpers import add_novel, add_user, get, request, steps_of
import pytest

from lncrawl.config import SchedulerConfig
from lncrawl.context import ctx
from lncrawl.dao import JobStatus, UserTier
from lncrawl.services.scheduler.runner import JobRunner

ALLOWED = {UserTier.READER: 1, UserTier.BOOKWORM: 2}


def wait_for(ready, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, "It takes too long"
        time.sleep(0.01)


@pytest.fixture
def fetched(monkeypatch):
    """The chapters in the order they were fetched, each of which takes a moment."""
    chapters: list[str] = []
    lock = Lock()
    fetch_chapter = ctx.crawler.fetch_chapter

    def fetch(user_id, chapter_id, signal, **kwargs):
        with lock:
            chapters.append(chapter_id)
        time.sleep(0.01)
        return fetch_chapter(user_id, chapter_id, signal, **kwargs)

    monkeypatch.setattr(ctx.crawler, "fetch_chapter", fetch)
    monkeypatch.setattr(SchedulerConfig, "runner_cooldown", 0.01)
    return chapters


def test_all_is_done_once_and_nobody_has_more_running_than_allowed(fetched):
    users = [add_user(tier) for tier in (*ALLOWED, UserTier.SAGE)]
    requests = [request(user, add_novel(8)) for user in users for _ in range(3)]
    most: Counter[UserTier] = Counter()

    def all_done() -> bool:
        for user in users:
            running = ctx.jobs.list(user_id=user.id, status=JobStatus.RUNNING).total
            most[user.tier] = max(most[user.tier], running)
        return all(get(job).is_done for job in requests)

    ctx.scheduler.start()
    wait_for(all_done)
    assert set(Counter(fetched).values()) == {1}
    assert len(fetched) == 8 * len(requests)
    assert all(get(job).status == JobStatus.SUCCESS for job in requests)
    assert all(most[tier] <= limit for tier, limit in ALLOWED.items())


def test_a_second_request_starts_while_a_long_one_runs(fetched):
    user = add_user(UserTier.SAGE)
    long = request(user, add_novel(100, site="one.example"))
    ctx.scheduler.start()
    wait_for(lambda: len(fetched) > 20)
    update = ctx.jobs.fetch_latest(user, add_novel(5, site="one.example").id)
    wait_for(lambda: get(update).is_done)
    assert not get(long).is_done


@pytest.mark.parametrize("count", [1, 5])
def test_it_starts_as_many_runners_as_set_and_one_for_e_books(monkeypatch, count):
    runners: dict[str, bool] = {}

    def claim_next(signal, artifact):
        runners[current_thread().name] = artifact

    monkeypatch.setattr(SchedulerConfig, "runner_concurrency", count)
    monkeypatch.setattr(SchedulerConfig, "runner_cooldown", 0.01)
    monkeypatch.setattr(JobRunner, "_claim_next", staticmethod(claim_next))
    ctx.scheduler.start()
    wait_for(lambda: len(runners) > count)
    assert Counter(runners.values()) == {False: count, True: 1}


def test_it_goes_on_after_a_restart(fetched):
    job = request(add_user(), add_novel(40))
    ctx.scheduler.start()
    wait_for(lambda: len(fetched) > 10)
    ctx.scheduler.stop()
    stopped_at = len(fetched)
    assert not get(job).is_done
    time.sleep(0.1)
    assert len(fetched) == stopped_at

    ctx.scheduler.start()
    wait_for(lambda: get(job).is_done)
    assert get(job).status == JobStatus.SUCCESS
    assert {step.status for step in steps_of(job)} == {JobStatus.SUCCESS}
