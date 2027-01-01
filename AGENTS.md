# AGENTS.md

Guidance for Claude Code working in this repo —
[Lightnovel Crawler](https://github.com/lncrawl/lightnovel-crawler): a **CLI scraper** that
produces e-books and a **FastAPI server + web UI** that turns the same engine into a
multi-user job/library service, in one package. Both share a single in-process `AppContext`
(`ctx`) singleton — concurrency is threads + asyncio inside one Python process. The web UI
source lives in the sibling `lncrawl-web` repo; the HTTP `Scraper` lives in the external
`lncrawl-scraper` package (imported as `scraper`) — **1.0+**, which is organised around a
model of bot detection rather than a request pipeline. Two consequences show up here:
the profile owns the header set and the User-Agent (never set one), and per-origin state
is shared via one process-wide `SharedState` owned by `ctx.scraper`
([services/scraper.py](lncrawl/services/scraper.py)) — the only place a `Scraper` is
constructed.

## Skills

Deep, task-scoped knowledge lives in `.claude/skills/`. **Read the matching skill before
starting work in its area** — they hold the recipes and invariants this file only points to:

| Skill                    | Use when                                                                          |
| ------------------------ | --------------------------------------------------------------------------------- |
| `triage-source-issues`   | Working the tracker's `source`/`source-issue` backlog; bulk host probing          |
| `add-api-endpoint`       | Server routes, security, DTOs, pagination, errors (`server/`)                     |
| `add-job-type`           | Job kinds, handlers, scheduler behavior (`services/scheduler/`, `services/jobs/`) |
| `db-migration`           | DAO model changes and Alembic migrations (`dao/`, `migrations/`)                  |
| `output-and-translation` | Output formats (binder) and the translation service                               |
| `releasing`              | Version bumps, the tag-triggered release pipeline, CI workflows                   |

## Build & development commands

Toolchain: [uv](https://docs.astral.sh/uv/), Python per `pyproject.toml`. The
[Makefile](Makefile) wraps all common tasks — read it for the full target list.

```bash
make install       # setup + uv sync --all-extras --all-groups
make start         # run the server (make dev = with auto-reload)
make lint          # pyright lncrawl + ruff format --check + ruff check — run before finishing
make lint-fix      # ruff check --fix + ruff format
make test          # pytest — run after a change to the jobs or the scheduler
```

Run without make: `uv run python -m lncrawl [args]`.

**The tests cover only the job queue**: who waits for whom, the limits of the tiers, and how requests
end. [tests/](tests/) runs the real scheduler and handlers on a data folder and a database of its own,
and replaces what reads a site or makes an e-book. `Runners` in `tests/helpers.py` stands in for the
threads, and counts time in jobs that ended, so a test never waits and never depends on the speed of a
machine. Set `TEST_DATABASE_URL` to a PostgreSQL server to run them there, as CI does. A rule that the
README or the changelog promises gets a test. For everything else `test.py` is a scratchpad. Validate
with lint, then exercise the real thing, e.g.:

```bash
uv run python -m lncrawl crawl "https://site.com/novel/url" --first 3 -f epub
```

## Architecture

### AppContext (`ctx`)

[lncrawl/context.py](lncrawl/context.py) exports `ctx`, the service registry — read it for
the current service list. Every service is a `@cached_property` with a **function-local lazy
import** returning a no-arg constructor: constructed on first access, never before. The lazy
import is load-bearing — it keeps `lncrawl crawl` from importing the FastAPI/DB stack.
**Always use `ctx.<service>`; never instantiate service classes directly** (services reach
each other the same way).

- `ctx.setup()` boots logger → config → DB (Alembic migrations) → seed data (admin user,
  secrets) → sources. `ctx.destroy()` closes resource-holding services, guarded by
  `if "<name>" in self.__dict__` so never-touched services aren't constructed at shutdown —
  the guard string must match the property name exactly.
- Most terminal commands wait for `ctx.setup()`, and most of that wait is imports. A module
  it loads (`services/users.py`, `utils/github.py`, `_server_errors.py`, the models) imports
  FastAPI, `jwt`, `httpx` and Alembic inside the function that needs them, never at its top.
  `python -X importtime -m lncrawl sources list` shows what a change added.
- **Adding a service**: new `@cached_property` with lazy import; no constructor args; add a
  `destroy()` guard if it holds threads/connections/files; add a `setup()` call only for
  boot-time initialization; server-start background work goes in the FastAPI lifespan
  instead.
- **Work that goes through many files runs in a process of its own**, with `run_apart`
  ([utils/folder_worker.py](lncrawl/utils/folder_worker.py)). In a thread each file waits for the
  crawls to hand Python's lock back, 5 to 16 ms instead of microseconds. Delete a folder with
  `ctx.files.remove_folders`, not `shutil.rmtree`. That module imports only the standard library.
- Notable services: **`ctx.tier`** (`AccessManager`, [services/access.py](lncrawl/services/access.py))
  — every quota/permission check goes through `ctx.tier.<check>(user)`; limits are per-tier
  class dicts where `None` means unlimited. A user has the higher of `tier`, which an
  administrator gave, and `sponsor_tier` (`tier_of`), so never read `user.tier` for a limit.
  The numbers of `UserTier` are not its order: compare with `rank`. A refusal for the tier is
  built there too (`job_limit_reached`, `formats_refused`, ...) and not raised from
  `ServerErrors` directly: it carries `upgrade: {tier, needs}`, the lowest tier that would
  allow it, which the web app reads from any response to open its upgrade dialog.
  **`ctx.sponsors`** (`SponsorService`, [services/sponsors.py](lncrawl/services/sponsors.py))
  — a user connects a GitHub account by signing in to the OAuth app of the `sponsor`
  settings, and a thread reads the sponsors of the account there with an owner's token and
  writes `sponsor_tier`. It never touches `tier`, and changes nothing when GitHub does not
  answer. **`ctx.github_login`**
  (`GithubLoginService`, [services/github_login.py](lncrawl/services/github_login.py)) — the
  login with GitHub, by the same OAuth app. It finds the user a GitHub account is connected
  to, or the one with the same email address when both sides have confirmed it. For a
  sponsor whose sponsorship gives a tier the word of GitHub is enough: an account with the
  address unconfirmed is marked verified, and without one an account is made. The password of
  an account that exists is never changed here, which is up to its user. An administrator's
  account is never taken over so.
  **`ctx.scraper`** (`ScraperService`,
  [services/scraper.py](lncrawl/services/scraper.py)) — the only place a `Scraper` is built;
  `open()` for crawl traffic (paced, remembered, routed through the configured exits) and
  `plain()` for everything else. **`ctx.http`** ([services/fetch.py](lncrawl/services/fetch.py))
  wraps `plain()` for non-crawl HTTP (translators, published sources); pass `signal=` per
  request rather than assigning it to the session. Its `favicon()` goes through `probe()`,
  since many sites refuse a plain request. It sends a request again after a timeout, so the
  Calibre API is called with `requests` instead. **`ctx.job_notifier`** — job-state
  emails, triggered automatically by handler helpers.

### Entry points

- [lncrawl/\_\_main\_\_.py](lncrawl/__main__.py) → `main()` in `lncrawl/__init__.py`: frozen
  (PyInstaller) double-click launches the desktop app, and so does `gui()`, which the
  `lncrawlw` program runs with no console; otherwise the Typer CLI in [lncrawl/app.py](lncrawl/app.py)
  (`version`, `config`, `profile`, `sources`, `crawl`, `search`, `server`, `app`, plus a hidden
  `dev` group with the migration commands). A `StartProblem` ends up in `main()`, which prints its
  reason, asks how to go on (`commands/recovery.py`) and runs the command again after
  `ctx.forget()`. So a command calls `ctx.setup()` before it asks or changes anything. Without a
  terminal or with `--noin` nothing is asked. The choices are the same as in the window of the desktop app
  ([recovery.py](lncrawl/recovery.py)). `config`, `profile` and `version` work without the
  database, and the last two without the settings too.
- [lncrawl/server/app.py](lncrawl/server/app.py): FastAPI app. `lifespan` runs `ctx.setup()`
  then starts the background services (mail, scheduler, recommendation warmup) and
  `ctx.destroy()`s on exit. API at `/api`, SPA at `/`, Swagger at `/docs`, `/health` for
  liveness.
- [lncrawl/server/desktop/](lncrawl/server/desktop/): desktop launcher — Chrome/Edge
  app-mode, fallback to system browser; logs in via a LOCAL-scope `?authToken=`. `start` in
  `launcher.py` runs the steps; `server.py` is the server thread, `window.py` the browser
  window, `console.py` what is printed or shown in a dialog. The window opens at once on a
  copy of `assets/pages/loading.html`. A page opened from a file can only load scripts from
  its folder, so `AppWindow` writes numbered `message-N.js` files there: what the app logs
  while it starts (`logs.py`), and at the end where to go, or why it failed. The page's
  `receive` and `AppWindow._tell` have to agree on the keys. The page has buttons after a start that
  failed while `ctx.setup()` ran, and to choose a profile when there are several (`recovery.py`). It
  sends a choice to a small server that answers "204 No Content" (`choices.py`), so every choice needs
  a message back. The app then starts in the same process after `ctx.forget()`.
  Its server answers only its own pages
  (`middleware.py` in that folder) and does not take the default admin password. A plain
  `lncrawl server` does both, which is accepted: see [SECURITY.md](SECURITY.md).
  **`ctx.updates`** ([services/updates.py](lncrawl/services/updates.py)) tells its window of a new
  release, and does nothing until the launcher calls `attach`. The installer replaces the files the
  app runs from, so the launcher starts it only once the window is closed.

### Job scheduler

[lncrawl/services/scheduler/](lncrawl/services/scheduler/) — `JobScheduler` spawns daemon
worker threads: general job runners, a dedicated artifact-only worker, and a stale-job reset
loop. Old records are deleted only when an administrator starts the cleanup on the Storage page
(`services/scrubber.py`). `JobRunner._claim_next()` does find-and-claim under a
module-level `EventLock` (the request with the highest priority, then of a user with nothing
running, then with the fewest steps left, and of that its oldest step. One of three or more runners
leaves the priority out, so that every tier goes on. A source domain never runs more than its
`max_jobs()`, and a user not more requests than `ctx.tier.max_running_jobs`);
`run_job()` executes outside the lock, dispatching to the first matching handler in
`_HANDLER_REGISTRY`. Cancellation is **cooperative** — a per-claim `Event` that handlers
poll; nothing kills threads. Job status is polled via REST; there is no WebSocket.
[docs/job-queue.md](docs/job-queue.md) shows all of this in two pictures. Change `job-queue.html` and
`running-job.html` in `res/diagrams/` with the rules or the limits, and take the pictures again.
Full contracts and the add-a-job-type recipe: **`add-job-type` skill**.

### Source crawlers

Every site is read from a definition in [lncrawl/sources](https://github.com/lncrawl/sources), and
nothing loads a Python crawler any more. [sources/](sources/) holds only the last index of those, which
4.14 and older download. Nothing reads or renews it here, and it must stay where it is. What they
stored is still in every library, stamped `legacy` or not at all, so
[core/tiers.py](lncrawl/core/tiers.py) never compares its version with that of a definition: that
would download whole libraries again.
Reading a site is the work of `sourcelib`: its `Interpreter` runs a definition, and its `Guesser` goes by
the shape of the pages where there is none. [`Crawler`](lncrawl/core/crawler.py) is the only class around
them here, with what the app adds: covers, pictures, logins, limits, and errors worded for a reader.
The models are those of `sourcelib` too. Their `extras` stay apart from the fields: a definition can have an
`id` of its own there, which `{chapter.id}` means, while `Chapter.id` is only the number of the chapter.
**A source never drives a browser**: the scraper escalates to one on its own evidence, and a
page whose HTML is not its content has `render` in its definition.
A site nobody has described is refused unless `generic_fallback` is on.
Then `matching.py` tries every base on it, and a plain `Crawler` guesses when none reads it. Neither is
ever registered as a source.

**New sources are not written here.** They are definitions in `lncrawl/sources`, and the skills for
adding and fixing them are in that repository (`make setup` clones it to `../sources`). Its `disabled/`
folder also records the sites that are turned off and why, which `Sources.load_disabled` reads. **A rebuilt
site needs a parser fix instead.** An administrator can turn off a source for one server: `Sources.disable`
keeps that in `local_edits/disabled.json`, which `_load_all` applies last. Such an item has
`disabled_here`, and stays editable: look it up with `known_source`, not in `sources`.

`spec_sync.py` keeps the latest release of that repository in `sources-v2` of the data folder and
`spec_tier.py` turns each file into a `Crawler`. How a release is checked, written and read is in
`sourcelib.release`, with tests. A check asks for `VERSION`, the tag of the release, and a new one is
downloaded as one archive: never a request for each file, which took minutes. A reload reads
`bundle.json`, which the sync writes next to the files with the text of all of them: opening hundreds of
files, or a statement for each search key, takes minutes while crawls keep Python busy. So an edit by
hand in that folder is not read, and is undone after a restart. A server uses the sources on disk while it looks for newer ones at its start, and a command waits for both (`wait_for_sync`), because it can end before the download does. The sync is all or nothing, and leaves a sibling checkout (`make setup` clones one) or `LNCRAWL_SPECS_PATH` alone. What is merged there reaches users only with a release of
that repository. Release builds carry the published archive as
`lncrawl/specs.zip` (`make fetch-specs`, git-ignored), which is unpacked once where nothing has been
downloaded yet, so a new install works offline. [CONTRIBUTING.md](.github/CONTRIBUTING.md) shows this flow
as a chart. Change `res/diagrams/source-update-flow.html` with it, and take the picture again.

What an administrator adds or edits on a server is kept in `sources-local` of the data folder by `local.py` and
serves its hosts ahead of anything else, without a reload. No sync touches that folder, and a file in it is
dropped once the same text is published. New sources are always definitions, and pull requests for them go
to `lncrawl/sources`, so the server's GitHub token needs write access to that repository.

`workbench.py` runs the tools of `sourcelib` for the source editor. They read bases from the published
copies only, so it hands them a document that is merged already with the bases of this server, and finds the
line of each finding again in the text being edited. They wait on the site, so their routes answer through
`slow_json` (`server/slow.py`), which keeps a proxy from closing the connection. It sends the status first,
so a tool puts what went wrong in `error` and does not raise it.

### Persistence

SQLModel/SQLAlchemy; models in [lncrawl/dao/](lncrawl/dao/) (all extend `BaseTable`: UUID id,
UNIX-ms timestamps, JSON `extra`). Enums in [lncrawl/enums.py](lncrawl/enums.py),
re-exported from `dao/__init__.py`, stored as plain numbers (`IntEnum`) or names, never as a
native ENUM, so a new member needs no migration as a rule. SQLite by default, Postgres/MySQL via
`DATABASE_URL`; Alembic migrations run automatically on startup via the `dev migrate` CLI machinery.
`ctx.db.bootstrap()` raises `DatabaseProblem` with a reason for the user. It creates a database that
is missing, but never deletes one or puts a new one in its place.
Recipe: **`db-migration` skill**.

### Server API

Routers in [lncrawl/server/api/](lncrawl/server/api/), aggregated with router-level
`Security(ensure_user)`/`ensure_admin` dependencies in its `__init__.py`. Pydantic DTOs in
[server/models/](lncrawl/server/models/) are distinct from the DAO models. Errors are
pre-instantiated `ServerErrors` singletons ([lncrawl/exceptions.py](lncrawl/exceptions.py)) —
never hand-roll `HTTPException`. [server/web/](lncrawl/server/web/) is committed build
output synced from lncrawl-web — never hand-edit. Recipes: **`add-api-endpoint` skill**.

### Output & translation

**Binder** ([services/binder/](lncrawl/services/binder/)): EPUB/JSON/text native; every other
format converts from EPUB via Calibre (local exe or remote API). **Translation**
([services/translators.py](lncrawl/services/translators.py)): in-process via the external
`lncrawl-translator` package — lncrawl owns the glossary loop and persistence, the package
owns engines/routing/failover; its dashboard is mounted admin-gated at `/api/translator`.
Recipes: **`output-and-translation` skill**.

### Configuration

[lncrawl/config.py](lncrawl/config.py): typed config — `Section` subclasses exposing
`@property` getter/setter pairs over a JSON-persisted store; property docstrings surface in
the admin settings UI. That file holds definitions only: reading and saving is in
[utils/settings_store.py](lncrawl/utils/settings_store.py), and a check that a setter needs goes to
[utils/settings_values.py](lncrawl/utils/settings_values.py). Give the first line, the name, two or three words and leave out what the
section already says. Keep the rest to one or two short sentences, and explain more in a comment.
The page keeps the order of definition. `browser`, `proxy` and `scheduler` are sections of
their own but are saved under `crawler`, so a key must be unique across the four. Secrets are
marked `Annotated[..., Sensitive]` and redacted in the admin API. Data dir: `LNCRAWL_DATA_PATH`
env var, else the last used **profile** ([profiles.py](lncrawl/profiles.py)): a folder with the settings,
the database and the files of one library. `profiles.txt` in the platform app dir lists them, and
without it that dir is the only one. `lncrawl profile` changes them, and after a failed start the
same process can go on with another one, so call `profiles.current()` where the folder is needed and
never at import. `DATABASE_URL` and `LNCRAWL_CONFIG` override DB and config file; `.env` is auto-loaded.

## Conventions

- **ruff** ([pyproject.toml](pyproject.toml)) + **pyright** — the pyproject is the source of
  truth for line length, quote style, target version, and excluded dirs.
- **Support the lowest Python the package can.** Never raise `requires-python` or a CI
  interpreter to satisfy a dependency or quiet a type-checker — mark the dependency with an
  environment marker and ignore at the import site instead. Users run old interpreters.
- **f-strings** for all string interpolation and **type annotations** on function signatures
  and variable declarations — house conventions (not machine-enforced; follow them anyway).
- `README.md` is also the PyPI long description, so every link and image in it must be an
  absolute URL. It holds the output of `lncrawl -h`, so update that when a command changes.
  `CHANGELOG.md` sections are curated by hand and become release notes.
- **`CHANGELOG.md`: one line per paragraph, and keep entries short.** The release workflow
  lifts a version's section out verbatim, and the renderer on the other side turns a single
  newline into a line break — so never hard-wrap, or the paragraph arrives as a ragged
  column with its indentation showing. (Blank lines still separate paragraphs, and a
  continuation paragraph inside a bullet still needs its indent.) An entry is a bold lead
  sentence plus the shortest _why_ that would stop someone undoing it — not the
  investigation that produced it. Reasoning at length belongs in the code comment or the
  docstring, where the reader is already looking at the thing it explains.
- Prefer patching over refactoring in vendored/generated areas; `lncrawl/server/web/` is
  generated.

## Commits

- **Never commit or push automatically.** When work is done, pause and ask; at most draft a
  commit message for the user to commit themselves. Only run `git commit` when the user
  explicitly requests it in that moment — prior approval does not carry over.
- **No AI attribution trailers** — never append `Co-Authored-By: Claude` (or similar).
- Message style: imperative subject, no type prefix; body bullets for non-trivial changes.
