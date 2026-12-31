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
retries jobs. The rest of it comes from its base classes: `create.py` (the factories), `progress.py`
(counts, locks and how a job ends), `queue.py` (which job runs next) and `overview.py` (the pages of
an administrator). The queries that they share are in `queries.py`.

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
   request), resolves `domain`, and rolls `total` up the ancestor chain. If the job hits one source domain and must respect the
   one-running-job-per-domain rule, add its type to `_DOMAIN_JOB_TYPES` and make sure the
   job data lets `_resolve_domain` work (`domain`/`url`/`novel_id`/`chapter_id`).
3. **Handler** — create `services/scheduler/handlers/my_job.py`:
   - `BaseHandler` for a leaf job; `BatchHandler` when the job spawns child jobs;
     `ItemBatchHandler` when it spawns one for each of a list of ids.
   - Implement `can_activate(job)` (match on `job.type`) and `run()`, or for an
     `ItemBatchHandler` `batch_key`, `child_key` and `create(item)`. Its `run()` leaves out an
     item that is gone (a 404) with a warning, and fails when all of them are.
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
- Helpers `_set_running()`, `_increment()`, `_set_success()`, `_set_failure()`,
  `_set_extra(**values)` commit their own DB session **and call
  `ctx.job_notifier.notify(...)`** — email notifications come for free; don't call the
  notifier manually.
- Idiom inside `run()`: `if not self.job.is_running: self._set_running()`, and poll
  `if self.signal.is_set(): raise AbortedException()` between units of work — cancellation is
  **cooperative**; nothing kills the thread.
- **`BatchHandler.run()` runs again after a restart** that interrupted it. It must not create a
  child twice: `self.children` holds those from before (see `added_types` in `novel.py`).
- A child is not created under a job that ended or was deleted: `_create` raises
  `AbortedException`, which stops the handler.

## Scheduling model (what to know when debugging)

- Find-and-claim happens in `JobRunner._claim_next()` under a module-level `EventLock`; the
  actual `run_job()` executes outside the lock. Fairness: a user on the free tier who has a
  running claim is skipped, unless nothing else is left. A domain at its source's
  `max_jobs()` is always skipped.
- `_pending` selects PENDING (or interrupted RUNNING) jobs whose `depends_on` is done,
  ordered by priority then age, so the oldest request is finished first. 4.16.0 gave every
  request an equal share instead: long ones all finished late, and the query took seconds
  with thousands of open jobs. It runs under the lock, so time it with 8000 open jobs on
  SQLite after a change. When it finds nothing, no runner asks again for one
  `runner_cooldown`, or until a claim is released (`_idle_until`). The artifact worker sees only `JobType.ARTIFACT`; general runners
  see everything else.
- A source whose site says it was asked too much is paused (`ctx.pauses`, in memory): a scraper error of
  the behavioural layer on its own host, or an error with one behind it (`over_limit` in
  `core/diagnosis.py`). A hook raises the same error. The lengths are ours, never the site's
  `Retry-After`. Jobs for which `JobService.can_wait` is true stay open and are left out by
  `_pending`; the others are claimed only to fail with the reason. A new type that hits a source
  and may wait goes into `_PATIENT_JOB_TYPES` in `services/jobs/queue.py`.
- Cancel = set the claim's `Event` (in-memory) + mark the job and its descendants CANCELED in
  DB (`ctx.jobs.cancel`, which also sends the mail). A job that ended stays as it is.
  `reset_stale` re-signals claims older than the configured max age.
- `JobScheduler.stop()` keeps the claim of a job whose worker is still busy, as with a
  conversion that cannot be interrupted, or the job would run twice after a Soft Restart.
- Progress (`done/failed/total`) rolls up ancestor chains via recursive CTEs
  (`services/jobs/queries.py`); a parent auto-completes when `done == total`, so a step that is
  counted twice leaves its request running forever. Whatever counts holds the request first
  (`_lock_parents`, which `_count_pending` calls), always from the top, or two of them wait for each other.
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
