"""The update of a library that has jobs from before they named their request."""

from helpers import add_novel, add_user, get, request, steps_of
import sqlmodel as sq

from lncrawl.context import ctx
from lncrawl.dao import Job, JobStatus, UserTier


def before_the_update() -> None:
    """Take the column out of the table, as it is in a library of an older version."""
    if ctx.db.engine.dialect.name == "sqlite":
        with ctx.db.engine.begin() as connection:
            for index in ("ix_jobs_open_steps", "ix_jobs_open_requests"):
                connection.exec_driver_sql(f"DROP INDEX {index}")
            connection.exec_driver_sql("ALTER TABLE jobs DROP COLUMN request_id")
            connection.exec_driver_sql("PRAGMA user_version = 1")
    else:
        from alembic import command

        command.downgrade(ctx.db.revisions.config, "3f6d81c0a5e9")


def request_ids() -> dict[str, str | None]:
    with ctx.db.session() as sess:
        return dict(sess.exec(sq.select(Job.id, Job.request_id)).all())


def test_open_jobs_go_on_after_the_update(runners):
    pool, user = runners(), add_user(UserTier.SAGE)
    ended = request(user, add_novel(3))
    pool.run()
    running = request(user, add_novel(12, volumes=2, images=1))
    pool.run(lambda: get(running).done > 10)
    waiting = request(user)
    wanted = {
        job.id: None if job.is_done else above.id
        for above in map(get, (ended, running, waiting))
        for job in (above, *steps_of(above))
    }
    assert set(wanted.values()) == {None, running.id, waiting.id}

    before_the_update()
    ctx.db.bootstrap()
    assert set(request_ids().values()) == {None}
    ctx.jobs.recover([job.id for job, *_ in pool.held])
    assert request_ids() == wanted

    pool.run()
    for job in map(get, (running, waiting)):
        assert (job.status, job.failed) == (JobStatus.SUCCESS, 0)


def count_once_too_often(job: Job) -> None:
    """Leave a request as 4.18 did when a step was canceled just as a chapter in it ended."""
    with ctx.db.session() as sess:
        for id in (job.id, steps_of(job)[0].id):
            total = ctx.jobs.get(id).total
            sess.exec(
                sq.update(Job)
                .where(sq.col(Job.id) == id)
                .values(status=JobStatus.RUNNING, is_done=False, done=total + 1)
            )
        sess.commit()


def test_a_request_that_never_ended_does_not_hold_up_the_next(runners):
    pool, user = runners(), add_user(UserTier.READER)
    volumes = [volume.id for volume in ctx.volumes.list(novel_id=add_novel(3, volumes=2).id)]
    hanging = ctx.jobs.fetch_many_volumes(user, *volumes)
    pool.run()
    count_once_too_often(hanging)

    ctx.jobs.recover([])
    for job in (get(hanging), *steps_of(hanging)):
        assert (job.is_done, job.status, job.done) == (True, JobStatus.SUCCESS, job.total)
    pool.assert_each_ran_once(hanging, request(user))


def test_a_request_that_goes_on_is_left_open(runners):
    pool, user = runners(), add_user(UserTier.READER)
    running = request(user, add_novel(12, volumes=2))
    pool.run(lambda: get(running).done > 5)
    before = [(job.id, job.status, job.done) for job in (get(running), *steps_of(running))]
    ctx.jobs.recover([job.id for job, *_ in pool.held])
    assert [(job.id, job.status, job.done) for job in (get(running), *steps_of(running))] == before
