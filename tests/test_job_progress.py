"""How the jobs of a request belong together, go on and end."""

from types import SimpleNamespace

from helpers import add_novel, add_user, chapter_of, claim_all, end_step, get, request, steps_of
import pytest

from lncrawl.context import ctx
from lncrawl.dao import JobStatus, JobType, OutputFormat, UserTier
from lncrawl.exceptions import AbortedException


def test_every_step_names_its_request(runners):
    pool, user = runners(), add_user(UserTier.SAGE)
    full = request(user, add_novel(3, volumes=2, images=2))
    update = ctx.jobs.fetch_latest(user, add_novel(2).id)
    books = ctx.jobs.make_many_artifacts(user, add_novel().id, OutputFormat.epub, OutputFormat.json)
    pool.assert_each_ran_once(full, update, books)

    for job in (full, update, books):
        assert {step.request_id for step in (get(job), *steps_of(job))} == {job.id}
    assert {step.type for step in steps_of(full)} == {
        JobType.VOLUME_BATCH,
        JobType.VOLUME,
        JobType.CHAPTER,
        JobType.IMAGE_BATCH,
        JobType.IMAGE,
        JobType.ARTIFACT,
    }


def test_a_failed_step_does_not_stop_the_others(runners, monkeypatch):
    pool, novel = runners(), add_novel(10)
    broken = chapter_of(novel)
    fetch_chapter = ctx.crawler.fetch_chapter

    def fail_one(user_id, chapter_id, signal, **kwargs):
        if chapter_id == broken:
            return SimpleNamespace(is_available=False)
        return fetch_chapter(user_id, chapter_id, signal, **kwargs)

    monkeypatch.setattr(ctx.crawler, "fetch_chapter", fail_one)
    job = request(add_user(), novel)
    pool.run()
    job = get(job)
    assert (job.status, job.failed, job.done) == (JobStatus.SUCCESS, 1, job.total)
    failed = [step for step in steps_of(job) if step.status == JobStatus.FAILED]
    assert [step.extra["chapter_id"] for step in failed] == [broken]


def test_a_canceled_request_stops_with_all_its_steps(runners):
    pool, job = runners(), request(add_user(), add_novel(30))
    pool.run(lambda: get(job).done > 10)
    ctx.jobs.cancel(job.id)
    ctx.scheduler.stop_job(job.id)
    started = len(pool.started)
    pool.run()
    assert len(pool.started) == started
    assert {get(job).status} | {step.status for step in steps_of(job)} == {
        JobStatus.CANCELED,
        JobStatus.SUCCESS,
    }
    assert get(job).status == JobStatus.CANCELED


@pytest.mark.parametrize("remove", ["cancel", "delete"])
def test_a_request_ends_without_a_step_that_was_removed(runners, remove):
    pool, job = runners(), request(add_user(), add_novel(10))
    pool.run(lambda: get(job).total > 10)
    step = next(step for step in steps_of(job) if step.status == JobStatus.PENDING)
    getattr(ctx.jobs, remove)(step.id)
    pool.run()
    job = get(job)
    assert (job.status, job.done) == (JobStatus.SUCCESS, job.total)


def test_no_step_is_added_to_a_request_that_was_canceled():
    user = add_user()
    job = request(user)
    ctx.jobs.cancel(job.id)
    with pytest.raises(AbortedException):
        ctx.jobs.fetch_many_chapters(user, parent_id=job.id)


def test_a_restart_takes_up_what_it_interrupted():
    user = add_user(UserTier.SAGE)
    interrupted, held, waiting, over = (request(user) for _ in range(4))
    assert len(claim_all()) == 4
    step = ctx.jobs.fetch_many_chapters(user, parent_id=waiting.id)
    end_step(waiting)
    orphan = ctx.jobs.fetch_many_chapters(user, parent_id=over.id)
    with ctx.db.session() as sess:
        ctx.jobs._update(sess, over.id, is_done=True, status=JobStatus.FAILED)
        sess.commit()

    ctx.jobs.recover([held.id])
    assert get(held).status == JobStatus.RUNNING
    assert get(waiting).status == JobStatus.RUNNING  # only its step is left
    assert get(orphan).status == JobStatus.CANCELED
    assert claim_all() == [interrupted.id, step.id]


def test_the_request_and_user_of_a_job():
    user = add_user()
    job = request(user)
    step = ctx.jobs.fetch_many_chapters(user, parent_id=job.id)
    for id in (job.id, step.id):
        found = ctx.jobs.get_request_and_user(id)
        assert found and (found[0].id, found[1].id) == (job.id, user.id)
    assert ctx.jobs.get_request_and_user("gone") is None


def test_steps_wait_while_their_site_is_paused(runners):
    pool, novel = runners(), add_novel(10)
    job = request(add_user(), novel)
    pool.run(lambda: get(job).done > 5)
    ctx.pauses.start(novel.domain)
    ctx.jobs.refuse_waiting(novel.domain)
    pool.run()
    assert (get(job).is_done, get(job).failed) == (False, 0)

    ctx.pauses._pauses.clear()
    ctx.scheduler.wake()
    pool.run()
    assert (get(job).status, get(job).failed) == (JobStatus.SUCCESS, 0)


def test_a_chapter_to_read_is_refused_while_its_site_is_paused():
    user, novel = add_user(), add_novel()
    ctx.pauses.start(novel.domain)
    job = ctx.jobs.fetch_chapter(user, chapter_of(novel))
    assert job.status == JobStatus.FAILED
    assert novel.domain in (job.error or "")
