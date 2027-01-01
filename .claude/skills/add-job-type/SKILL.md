---
name: add-job-type
description: Add or change a background job of lncrawl. Use for a new job kind, a handler, or a fault in the queue, the limits, progress or cancelling.
---

# Jobs

`ctx.jobs` is the `JobService` in `services/jobs/service.py`, which reads, deletes, cancels and retries. Its
base classes have the rest: `create.py` (the factories), `insert.py` (the limits, and how a job gets into the
table), `queue.py` (which job is next), `progress.py` (counts, locks, how a job ends), `overview.py` (the admin
pages), and they share `queries.py`. `JobScheduler` (`services/scheduler/service.py`) runs the `JobRunner`
threads: general ones (`ctx.config.scheduler.runner_concurrency`), one for artifacts only, and a loop that
resets stale jobs.

## Add a job type

1. **Enum**: a member of `JobType` in `lncrawl/enums.py`, with a free number near its siblings. No migration.
   Never give a used number to another member.
2. **Factory** in `services/jobs/create.py`: `def my_job(self, user, ..., *, parent_id=None, depends_on=None,
   **data) -> Job`, which ends in `self._create(user, type, data, parent_id, depends_on)`. That applies the
   limits and sets priority, domain and totals.
   - About one novel: call `self._add_novel(data, novel_id)` first.
   - Counts for the `max_jobs()` of a source: add the type to `_DOMAIN_JOB_TYPES` in `insert.py`, and put `domain`,
     `url`, `novel_id` or `chapter_id` in the data.
   - Hits a source and may wait while it is paused: add it to `_PATIENT_JOB_TYPES` in `queue.py`.
   - Made by the hundreds: add an `add_...` method that hands all of them to `_add_steps`, in one transaction.
3. **Handler** in `services/scheduler/handlers/my_job.py`, with `can_activate(job)` and `run()`. For a job for
   each of a list of ids, extend `ItemBatchHandler` with `batch_key`, `child_key`, `gone` and
   `create_many(items)` or `create(item)`. Register it in `_HANDLER_REGISTRY` **before** `FallbackHandler`.
4. **Label**: a branch in `Job.job_title` (`dao/job.py`).
5. **Endpoint**, usually: `POST /api/job/create/<kind>` in `server/api/jobs.py`.

## What a handler must do (`handlers/_base.py`)

- Poll `if self.signal.is_set(): raise AbortedException()` between units of work. Nothing kills a thread.
- Fail with a `HandlerException`, whose message the user sees. Any other exception becomes a general failure.
- **`run()` runs again after a restart or a pause.** It must not make a child twice: `self.children` has those
  from before (see `added_types` in `novel.py`).
- Do not call the notifier: `process()` and `_set_failure()` send the mails.
- `self._set_extra(**values)` notes something in the job. `self.user` costs a query, `self.job.user_id` none.
- `_create` raises `AbortedException` under a parent that ended or was deleted. Let it stop the handler.

## Which job runs next

- The queue is every PENDING job. `JobRunner._claim_next()` finds and claims under an `EventLock`, and
  `run_job()` runs outside of it.
- **First a request**: the highest priority, then a user with nothing running, then the fewest steps left
  (`total - done`). **Then its oldest step** whose `depends_on` is done. Do not go back to equal shares, as in
  4.16.0: all long requests finished late, and the query took seconds.
- No runner is set aside for the lower tiers, on purpose: a higher one gets all that it has jobs for.
- Left out: a domain at its `max_jobs()`, a paused one, and a request of a user who has
  `ctx.tier.max_running_jobs` running. That limit and the order come from the priority of the job, never from
  the tier of its user. Steps are not held back, nor are chapters opened to read (`READING_JOB_TYPES`). A
  search is a request as any other.
- Every job names its request in `Job.request_id`, a request itself. One without it is never found.
- **The query runs under the lock, so time it after a change**: with 8000 open jobs on SQLite, and a few hundred
  thousand on PostgreSQL after an `ANALYZE` (50 ms with 180,000). It needs `ix_jobs_open_requests` and
  `ix_jobs_open_steps`. Then `make test`: `tests/test_job_turns.py` holds what the tiers promise.
- After finding nothing, no runner asks again for `_IDLE_TIME`, until `ctx.scheduler.wake()` or a released claim.

## How jobs end, stop and wait

- A job that is cut short goes back to PENDING (`put_back`). RUNNING without a worker means that its children are
  going on. `recover` takes up what a crash left when the scheduler starts, and ends what 4.18 counted wrong.
- Progress rolls up the ancestors, and a parent ends when `done == total`. A step counted twice leaves its
  request running forever, so whatever counts holds the request first (`_lock_open`), always from the top.
- Cancel sets the `Event` of the claim and marks the job and its descendants. A job that ended stays as it is.
- `JobScheduler.stop()` keeps the claim of a job whose worker is still busy, or it would run twice after a Soft
  Restart.
- A source whose site was asked too much is paused (`ctx.pauses`, in memory; `over_limit` in
  `services/network/diagnosis.py`). The lengths are ours, never the `Retry-After` of the site. Jobs for which
  `can_wait` is true stay in the queue, the others fail with the reason.
- Before deleting a job, call `ctx.jobs.let_go` as `ctx.jobs.delete` does, or those that `depends_on` it go too.
- Old jobs are deleted only when an administrator starts the cleanup on the Storage page
  (`services/system/scrubber.py`). So the table keeps growing, and a query over it has to stay fast.

## A new kind of email

Subclass `JobReportMail`, `NovelReportMail` or, for a mail that looks different, `MailNotification`
(`services/notifications/`). Add a `NotificationItem` member, and register it in `NOTIFICATIONS`
(`services/notifications/__init__.py`). The mail is written there, and `ctx.mail` only sends it.
`job.extra["email_sent"]` keeps it from being sent twice.
