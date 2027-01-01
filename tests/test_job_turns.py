"""What the tiers promise: who waits for whom when the runners are busy.

Time is counted in steps, which are jobs that end. With all runners busy, nothing can start before
one of them is free, so "at once" is after one step.
"""

from types import SimpleNamespace

from helpers import add_novel, add_user, chapter_of, get, request
import pytest

from lncrawl.config import CrawlerConfig
from lncrawl.context import ctx
from lncrawl.dao import JobType, OutputFormat, UserTier

AT_ONCE = 1


def by_tier(*tiers: UserTier):
    return pytest.mark.parametrize("tier", tiers, ids=lambda tier: tier.name.lower())


def run_a_third(pool, job) -> None:
    pool.run(lambda: get(job).done > get(job).total / 3 > 5)


# ------------------------------------------------------------
# Two requests of one user
# ------------------------------------------------------------


@by_tier(UserTier.SAGE, UserTier.BOOKWORM)
@pytest.mark.parametrize(
    ("rate", "number"),
    [
        pytest.param(3.0, 5, id="usual"),
        pytest.param(1.0, 5, id="slow-site"),
        pytest.param(3.0, 1, id="one-runner"),
    ],
)
def test_a_second_request_runs_beside_a_long_one(runners, sites, tier, rate, number):
    sites["one.example"] = rate
    pool, user = runners(number), add_user(tier)
    long = request(user, add_novel(25, volumes=3, site="one.example"))
    run_a_third(pool, long)

    update = ctx.jobs.fetch_latest(user, add_novel(5, site="one.example").id)
    assert pool.steps_to_start(update) <= AT_ONCE
    pool.steps_to_end(update)
    assert not get(long).is_done
    pool.assert_each_ran_once(long, update)


def test_the_second_request_of_a_reader_waits_for_the_first(runners):
    pool, user = runners(), add_user(UserTier.READER)
    first, second = request(user), request(user)
    pool.steps_to_start(second)
    assert get(first).is_done
    pool.assert_each_ran_once(first, second)


def test_many_requests_all_start_soon_and_do_not_all_end_late(runners):
    pool, user = runners(), add_user(UserTier.SAGE)
    requests = [request(user, add_novel(6)) for _ in range(16)]
    assert pool.steps_to_start(requests[-1]) <= len(requests)
    ended_at = []
    while len(ended_at) < len(requests):
        pool.run(lambda: sum(get(job).is_done for job in requests) > len(ended_at))
        ended_at.append(pool.ended)
    pool.assert_each_ran_once(*requests)
    assert ended_at[0] < pool.ended / 2
    assert ended_at[len(requests) // 2] < pool.ended * 3 / 4


def test_the_shorter_of_two_long_requests_ends_first(runners):
    pool, user = runners(), add_user(UserTier.SAGE)
    long = request(user, add_novel(60, site="one.example"))
    pool.run(lambda: get(long).done > 5)
    shorter = request(user, add_novel(30, site="one.example"))
    pool.steps_to_end(shorter)
    assert not get(long).is_done
    pool.assert_each_ran_once(long, shorter)


# ------------------------------------------------------------
# A chapter that is opened to read
# ------------------------------------------------------------


@by_tier(*UserTier)
def test_a_chapter_to_read_does_not_wait_for_the_own_requests(runners, tier):
    pool, user = runners(), add_user(tier)
    requests = [request(user, add_novel(40)) for _ in range(3)]
    run_a_third(pool, requests[0])
    chapter = ctx.jobs.fetch_chapter(user, chapter_of(add_novel(1)))
    assert pool.steps_to_start(chapter) <= AT_ONCE


@by_tier(*UserTier)
def test_a_chapter_to_read_is_next_at_a_site_that_is_busy(runners, tier):
    pool, user, novel = runners(), add_user(tier), add_novel(40)
    requests = [request(user, novel), request(user, add_novel(40))]
    run_a_third(pool, requests[0])
    chapter = ctx.jobs.fetch_chapter(user, chapter_of(novel))
    before = len(pool.started)
    pool.steps_to_start(chapter)
    assert [job.id for job in pool.started[before:] if job.domain == novel.domain] == [chapter.id]


def test_a_chapter_to_read_waits_little_for_others_of_the_same_tier(runners):
    pool, users = runners(), [add_user() for _ in range(8)]
    requests = [request(user, add_novel(20)) for user in users]
    run_a_third(pool, requests[0])
    for user in users:
        chapter = ctx.jobs.fetch_chapter(user, chapter_of(add_novel(1)))
        assert pool.steps_to_start(chapter) <= pool.number


# ------------------------------------------------------------
# Two users
# ------------------------------------------------------------


@by_tier(*UserTier)
@pytest.mark.parametrize("rate", [3.0, 1.0], ids=["usual", "slow-site"])
def test_a_long_request_does_not_hold_up_another_user(runners, sites, tier, rate):
    sites["one.example"] = rate
    pool = runners()
    long = request(add_user(tier), add_novel(25, volumes=3, site="one.example"))
    run_a_third(pool, long)

    other = request(add_user(tier), add_novel(5, site="one.example"))
    assert pool.steps_to_start(other) <= AT_ONCE
    pool.steps_to_end(other)
    assert not get(long).is_done
    pool.assert_each_ran_once(long, other)


@by_tier(UserTier.READER, UserTier.BOOKWORM, UserTier.COLLECTOR, UserTier.SCHOLAR)
def test_first_class_goes_before_every_other_tier(runners, sites, tier):
    sites["fast.example"] = 50.0
    pool = runners()
    others = [request(add_user(tier), add_novel(12)) for _ in range(5)]
    run_a_third(pool, others[0])

    first_class = request(add_user(UserTier.SAGE), add_novel(12, site="fast.example"))
    assert pool.steps_to_start(first_class) <= AT_ONCE
    pool.assert_each_ran_once(first_class, *others)
    chapters = [
        n
        for n, job in enumerate(pool.started)
        if job.request_id == first_class.id and job.type == JobType.CHAPTER
    ]
    # Every runner works on its chapters, from the first one to the last
    assert chapters[-1] - chapters[0] == 12 - 1


def test_first_class_gets_every_runner(runners):
    pool, sage = runners(), add_user(UserTier.SAGE)
    others = [request(add_user(tier), add_novel(12)) for tier in UserTier if tier != sage.tier]
    run_a_third(pool, others[0])

    # Two sites, as each of them takes three jobs at a time
    first_class = [request(sage, add_novel(30)) for _ in range(2)]
    pool.run(lambda: all(get(job).done > 5 for job in first_class))
    assert [job.user_id for job, *_ in pool.held] == [sage.id] * 5
    pool.assert_each_ran_once(*first_class, *others)


@pytest.mark.parametrize("number", [1, 2, 5])
def test_every_tier_waits_while_first_class_needs_all_runners(runners, sites, number):
    sites["fast.example"] = 50.0
    pool = runners(number)
    first_class = request(add_user(UserTier.SAGE), add_novel(20, site="fast.example"))
    run_a_third(pool, first_class)
    other = request(add_user(UserTier.SCHOLAR), add_novel(5))
    # By then only its last steps are left: a chapter for each other runner, and the e-book
    pool.steps_to_start(other)
    assert get(first_class).total - get(first_class).done <= number
    pool.assert_each_ran_once(first_class, other)


@by_tier(UserTier.READER, UserTier.BOOKWORM, UserTier.COLLECTOR, UserTier.SCHOLAR)
def test_other_tiers_get_the_runners_that_first_class_has_no_job_for(runners, tier):
    pool = runners()
    first_class = request(add_user(UserTier.SAGE), add_novel(30))
    run_a_third(pool, first_class)

    other = request(add_user(tier), add_novel(5))
    assert pool.steps_to_start(other) <= AT_ONCE
    pool.steps_to_end(other)
    assert not get(first_class).is_done
    pool.assert_each_ran_once(first_class, other)


# ------------------------------------------------------------
# A search, which fetches every novel that it finds
# ------------------------------------------------------------


@pytest.fixture
def search(monkeypatch):
    """Ask for a search of 20 sources, each of which finds a novel."""
    sources = [SimpleNamespace(domain=f"source{n}.example") for n in range(20)]
    monkeypatch.setattr(ctx.sources, "list", lambda **kwargs: sources)
    monkeypatch.setattr(CrawlerConfig, "fetch_search_results", True)
    return lambda user: ctx.jobs.search_all_sources(user, "story")


def starts(pool, job, type: JobType) -> list[int]:
    return [
        n
        for n, started in enumerate(pool.started)
        if started.request_id == job.id and started.type == type
    ]


def test_a_search_goes_after_a_request_with_fewer_steps_left(runners, sites, search):
    sites["fast.example"] = 50.0
    pool, user = runners(), add_user(UserTier.SAGE)
    short = request(user, add_novel(15, site="fast.example"))
    pool.run(lambda: get(short).done > 5)
    found = search(user)
    pool.run()
    assert max(starts(pool, short, JobType.CHAPTER)) < min(
        starts(pool, found, JobType.SEARCH_SOURCE)
    )
    assert len(starts(pool, found, JobType.NOVEL)) == 20


def test_a_search_goes_before_a_request_with_more_steps_left(runners, sites, search):
    sites["fast.example"] = 50.0
    pool, user = runners(), add_user(UserTier.SAGE)
    long = request(user, add_novel(120, site="fast.example"))
    pool.run(lambda: get(long).done > 5)
    found = search(user)
    pool.steps_to_end(found)
    assert not get(long).is_done


def test_users_take_turns_with_e_books(runners):
    pool, novel = runners(), add_novel()
    many = ctx.jobs.make_many_artifacts(add_user(UserTier.SAGE), novel.id, *OutputFormat)
    pool.run(lambda: get(many).done > 3)

    other = add_user(UserTier.SAGE)
    few = ctx.jobs.make_many_artifacts(other, novel.id, OutputFormat.epub, OutputFormat.json)
    pool.steps_to_end(few)
    assert not get(many).is_done
    pool.assert_each_ran_once(many, few)


def test_a_request_says_when_it_waits_for_its_site(runners):
    pool, sage = runners(), add_user(UserTier.SAGE)
    first = request(sage, add_novel(50, site="busy.example"))
    started = request(add_user(), add_novel(site="busy.example"))
    pool.run(lambda: pool.ended >= 10)
    pending = request(add_user(), add_novel(site="busy.example"))
    for _ in range(20):
        pool.step()
        assert get(first).stage is None
        for job in (started, pending):
            assert get(job).stage == "Waiting for busy.example"
    assert get(started).is_running and get(pending).is_pending
    pool.run()
    assert get(pending).is_done and get(pending).stage is None


def test_a_request_that_waits_for_a_runner_does_not_name_its_site(runners):
    pool, sage = runners(), add_user(UserTier.SAGE)
    for _ in range(3):
        request(sage, add_novel(50))
    pool.run(lambda: pool.ended >= 10)
    pending = request(add_user(), add_novel())
    pool.run(lambda: pool.ended >= 20)
    assert get(pending).is_pending and get(pending).stage is None


def test_a_request_says_how_long_its_site_is_paused(runners):
    pool, user = runners(), add_user()
    job = request(user, add_novel(site="paused.example"))
    pool.step()
    assert get(job).is_running and get(job).stage is None
    ctx.pauses.start("paused.example")
    assert get(job).stage == "paused.example is paused, 5 min left"
