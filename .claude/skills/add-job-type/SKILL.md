---
name: add-job-type
description: Add or modify a background job type in lncrawl — JobType enum, JobService factory, handler class, registry, notifications. Use when creating a new job kind, changing a handler, or debugging job scheduling/cancellation.
---

# Adding a job type

Job execution: `JobScheduler` (services/scheduler/service.py) spawns daemon worker threads —
N general runners (count from `ctx.config.scheduler.runner_concurrency`), one dedicated
**artifact-only** worker, and one stale-job reset loop. `JobRunner`
(runner.py) claims jobs; handlers in `scheduler/handlers/` execute them.

`ctx.jobs` is the `JobService` in `services/jobs/service.py`, which reads, deletes, cancels and
retries jobs. The rest of it comes from its base classes: `create.py` (the factories), `queue.py`
(which job runs next), `progress.py` (counts, locks and how a job ends) and `overview.py` (the pages
of an administrator). The queries that they share are in `queries.py`.

## The recipe, end to end

1. **Enum** — add a member to `JobType(IntEnum)` in `lncrawl/enums.py` (values are grouped by
   domain; pick a free integer near its siblings). Enums re-export automatically via
   `dao/__init__.py`. The database holds the number, so this needs no migration. Never give a
   number to another member later.
2. **JobService factory** — add a `def my_job(self, user, ..., *, parent_id=None,
   depends_on=None, **data) -> Job` method in `services/jobs/create.py` that funnels into
   `self._create(user, type, data, parent_id, depends_on)`. A job about one novel calls
   `self._add_novel(data, novel_id)` first, which names the novel in its `extra`. `_create` applies
   tier limits (`ctx.tier.max_active_jobs`), sets the priority (of the parent, or of the tier for a
   request), resolves `domain`, and rolls `total` up the ancestor chain. If the job hits one source domain and must count
   for the `max_jobs()` of its source, add its type to `_DOMAIN_JOB_TYPES` and make sure the
   job data lets `_resolve_domain` work (`domain`/`url`/`novel_id`/`chapter_id`).
   Steps that a batch makes by the hundreds get an `add_...` method as well, which hands the `extra` of
   all of them to `_add_steps`: one transaction, and not seven queries for each.
3. **Handler** — create `services/scheduler/handlers/my_job.py`:
   - `BaseHandler`, or `ItemBatchHandler` when it spawns a job for each of a list of ids.
   - Implement `can_activate(job)` (match on `job.type`) and `run()`, or for an
     `ItemBatchHandler` `batch_key`, `child_key`, `gone` and `create_many(items)`, or
     `create(item)` where the jobs have to be made one by one. Its `run()` leaves out an item that
     is gone with a warning, and fails with `gone` when all of them are.
   - Register it in `_HANDLER_REGISTRY` in `handlers/__init__.py` — **before**
     `FallbackHandler`, which must stay last (it fails any unmatched job).
4. **`job_title`** — add a branch in `Job.job_title` (`dao/job.py`) so the UI/logs render a
   label.
5. **API endpoint** (usually) — a `POST /api/job/create/<hyphenated-kind>` route in
   `server/api/jobs.py` with `Security(ensure_user)` and a Pydantic body model from
   `server/models/`, calling the JobService factory.

## Handler contract (`handlers/_base.py`)

- Constructor gets `(job, signal)`; `process()` wraps `run()` with logging and terminal-state
  handling: `AbortedException` → silent stop, `HandlerException` → failure with its message,
  any other exception → generic failure.
- `process()` also counts the own step when `run()` returns, which ends a job without children. It
  and `_set_failure()` call `ctx.job_notifier.notify(...)` — email notifications come for free;
  don't call the notifier manually. `_set_extra(**values)` notes something in the job.
- Inside `run()` poll `if self.signal.is_set(): raise AbortedException()` between units of work —
  cancellation is **cooperative**; nothing kills the thread.
- **`run()` runs again after a restart or a pause** that interrupted it. It must not create a
  child twice: `self.children` holds those from before (see `added_types` in `novel.py`).
- `self.user` costs a query. `self.job.user_id` is enough most of the time.
- A child is not created under a job that ended or was deleted: `_create` raises
  `AbortedException`, which stops the handler.

## Scheduling model (what to know when debugging)

- Find-and-claim happens in `JobRunner._claim_next()` under a module-level `EventLock`; the
  actual `run_job()` executes outside the lock.
- **The queue is every PENDING job.** `ctx.jobs.claim` takes one whose `depends_on` is done and marks
  it RUNNING in the same transaction. It picks the request first: the highest priority, then a user
  with nothing running, then the fewest steps left (`total - done`). Then it takes the oldest step of
  that request. So a new request starts when the next
  runner is free, and the shorter one of two ends first. 4.16.0 gave every request an equal share
  instead: long ones all finished late, and the query took seconds with thousands of open jobs.
- One general runner of three or more (`run_any_tier`) leaves the priority out. Without it, a few long
  requests of a high tier would stop every lower one for hours.
- **Every job names its request in `Job.request_id`**, a request itself. `_create` and `_add_steps` set
  it, and a job without it is never found. `recover` sets it at the start of the scheduler for open jobs
  of an older version. Ended ones keep NULL.
- A domain at its source's `max_jobs()` and a paused one are left out, and so is a request whose user
  has `ctx.tier.max_running_jobs` of them running. That limit and the order come from the priority of
  the job, never from the tier of its user, which would have to be read. Steps are not held back, nor
  are chapters that are opened to read (`READING_JOB_TYPES`). A search is a request as any other.
- The query runs under the lock, so time it after a change, with 8000 open jobs on SQLite and with a
  few hundred thousand on PostgreSQL after an `ANALYZE`. It took 50 ms with 180,000, where a query over
  the steps took 430. Two partial indexes of open jobs keep it there, `ix_jobs_open_requests` and
  `ix_jobs_open_steps`. Run `make test` too: `tests/test_job_turns.py` holds what the tiers promise. The
  artifact worker sees only
  `JobType.ARTIFACT`; general runners see everything else.
- When nothing is found, no runner asks again for `_IDLE_TIME`, until a job is added
  (`ctx.scheduler.wake()`, which `_save` calls) or a claim is released.
- A job whose own step is cut short goes back to PENDING (`put_back`), with the `started_at` that it
  has. RUNNING without a worker means that its children are going on. What a crash left is taken up by
  `recover` when the scheduler starts: it puts back the interrupted ones, and cancels steps that are
  open under a request that ended.
- A source whose site says it was asked too much is paused (`ctx.pauses`, in memory): a scraper error of
  the behavioural layer on its own host, or an error with one behind it (`over_limit` in
  `core/diagnosis.py`). A hook raises the same error. The lengths are ours, never the site's
  `Retry-After`. Jobs for which `JobService.can_wait` is true wait in the queue; the others fail with
  the reason, when the pause begins (`refuse_waiting`) or when they are made (`_save`). A new type
  that hits a source and may wait goes into `_PATIENT_JOB_TYPES` in `services/jobs/queue.py`.
- Cancel = set the claim's `Event` (in-memory) + mark the job and its descendants CANCELED in
  DB (`ctx.jobs.cancel`, which also sends the mail). A job that ended stays as it is.
  `reset_stale` re-signals claims older than the configured max age.
- `JobScheduler.stop()` keeps the claim of a job whose worker is still busy, as with a
  conversion that cannot be interrupted, or the job would run twice after a Soft Restart.
- Progress (`done/failed/total`) rolls up ancestor chains via recursive CTEs
  (`services/jobs/queries.py`); a parent auto-completes when `done == total`, so a step that is
  counted twice leaves its request running forever. Whatever counts holds the request first
  (`_lock_parents`, which `_lock_open` calls), always from the top, or two of them wait for each other.
- Deleting a job would take along those that `depends_on` it, also of other requests. Call
  `ctx.jobs.let_go` first, as `ctx.jobs.delete` does.
- The `Scrubber` (`services/scrubber.py`) deletes old jobs, tokens and activities, only when an
  administrator starts the cleanup on the Storage page. Nothing deletes them by itself, so a
  query over jobs has to stay fast on a table that keeps growing.

## New email notification (only for a new email *type*)

Subclass `MailNotification` (`services/notifications/_base.py`), add a `NotificationItem`
enum member, and register the class in the `NOTIFICATIONS` dict in
`services/notifications/__init__.py`. Delivery is deduped via `job.extra["email_sent"]`, which is
noted before the mail is sent and taken back when that fails, on a background `TaskManager`.
