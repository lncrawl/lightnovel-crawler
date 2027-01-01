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
