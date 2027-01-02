# AGENTS.md

[Lightnovel Crawler](https://github.com/lncrawl/lightnovel-crawler): a CLI that makes e-books, and a FastAPI
server with a web UI around the same engine. One package and one process, with threads and asyncio.

Its parts live in other repositories, usually checked out next to this one: `lncrawl-web` (the web UI),
`sources` (the site definitions), `sourcelib` (what reads them), `scraper` (HTTP and browsers) and
`translator`. Each has an `AGENTS.md` of its own: read it before you work there.

This file has only what the code does not show. How a part works is in the docstring at the top of its module.

## Keep the context small

- **Search first, then read only those lines.** Grep gives the line number, and Read takes `offset` and
  `limit`. Read a whole file only when it is short (under 300 lines) or you rewrite it.
- **Read nothing twice.** What you have read or written is still in the context, edits included.
- **Cap what a command prints.** `git diff --stat` first, then the one file. `Select-Object -First 80` on
  anything that can be long. Of a test run, only the failures. A long log goes to a file that you search.
- **Never print source files in the shell**, least of all several at once.
- **Never open these whole:** `CHANGELOG.md` (the first 40 lines do), lock files, `lncrawl/server/web/`,
  `fixtures/`, and papers in `.tex` (search `\section` first).
- **Load the one skill and the one doc that the task needs.** Nothing "to be safe".

## Commands

```bash
make install       # uv sync, with all extras and groups
make dev           # the server with auto-reload (make start: without)
make lint          # pyright and ruff. Run it before you finish
make lint-fix
make test          # of the job queue and the databases. Run it after a change to jobs, the scheduler or dao/
uv run python -m lncrawl crawl "<novel-url>" --first 3 -f epub    # try the real thing
```

[tests/](tests/) runs the real scheduler and handlers on a database of its own. `Runners` in
`tests/helpers.py` stands in for the threads and counts time in jobs that ended, so no test ever waits.
`TEST_DATABASE_URL` runs them on a server, as CI does with PostgreSQL and MySQL (`mysql+pymysql://`). A rule
that the README or the changelog promises gets a test. `test.py` is a scratchpad.

## Skills

Read the one that matches, in `.claude/skills/<name>/SKILL.md`, before you work in its area:

- `add-api-endpoint`: `server/`, security, errors
- `add-job-type`: `services/jobs/`, `services/scheduler/`
- `db-migration`: `dao/`, `migrations/`
- `output-and-translation`: `services/binder/`, `services/content/translators.py`
- `releasing`: versions, CI, installers
- `triage-source-issues`: the backlog of source issues

## Rules, by area

### Services (`ctx`, [context.py](lncrawl/context.py))

- Always use `ctx.<service>`, never make a service yourself. Each is a `@cached_property` that imports inside
  the function, so that `lncrawl crawl` loads neither FastAPI nor the database.
- A new service takes no arguments. If it holds threads, connections or files, close it in `ctx.destroy()`
  behind `if "<name>" in self.__dict__`, with the exact name of the property. Only what a start needs goes in
  `ctx.setup()`. Background work of the server starts in `ctx.start()`, also after a Soft Restart.
- A service goes in the folder of its area. The `__init__.py` of `accounts/`, `content/`, `network/`,
  `crawling/` and `system/` stays empty, or every command loads the whole area.
- `network/` gets a page and knows nothing of novels. `crawling/` gets a novel.
- A helper that one area uses is in the folder of that area. `utils/` is for what several share.
- Threads for many small tasks come from `ctx.tasks`: `open()` for a crawl or a search, `background()` for what
  nobody waits for. No service keeps a pool, as a Soft Restart closes them but keeps the services.
- What `ctx.setup()` loads imports FastAPI, `jwt`, `httpx` and Alembic inside functions, since every command
  waits for it. `python -X importtime -m lncrawl sources list` shows what a change added.
- Work through many files goes in a process of its own, with `run_apart` (`services/system/folder_worker.py`).
  Delete a folder with `ctx.files.remove_folders`, not `shutil.rmtree`.

### Requests

- Only `ctx.scraper` makes a `Scraper`: `open()` for crawls, `plain()` for the rest. Never set a header or a
  User-Agent, which belong to its profile.
- `ctx.http` is for everything that is not a crawl. Pass `signal=` with each request. It sends a request again
  after a timeout, so the Calibre API is called with `requests`.

### Tiers and accounts

- Every limit is a check of `ctx.tier` (`services/accounts/access.py`), where `None` means no limit. A user has the
  higher of `tier` and `sponsor_tier`, so ask `tier_of` and never read `user.tier`. Compare tiers with
  `rank`, since their numbers are not their order.
- A refusal for the tier is made there too (`job_limit_reached`, ...), not raised from `ServerErrors`. It
  carries `upgrade: {tier, needs}`, which opens the upgrade dialog of the web UI.
- `ctx.sponsors` writes `sponsor_tier`, never `tier`. `ctx.github_login` never changes the password of an
  account that exists, and never takes over that of an administrator.

### Start and commands

- A command calls `ctx.setup()` before it asks or changes anything. After a `StartProblem`, `main()` offers
  what to do (`commands/recovery.py`), calls `ctx.forget()` and runs the command again.
- `config`, `profile` and `version` must work without the database, the last two without the settings too.
- The data folder can change in a running process: call `profiles.current()` where you need it, never at import.
- Desktop app (`desktop/`, start at the docstring of its `__init__.py`): `AppWindow._tell` and `receive`
  in `assets/pages/loading.html` have to agree on the keys, and every choice on that page needs a message back.
  The installer starts only after the window is closed, as it replaces the files the app runs from.
- Only the desktop app refuses the default admin password. `lncrawl server` takes it, which is accepted
  ([SECURITY.md](SECURITY.md)): add no check against it.

### Jobs

- [docs/job-queue.md](docs/job-queue.md) shows which job runs next. When the rules or the limits change, change
  `job-queue.html` and `running-job.html` in `res/diagrams/` as well, and take the pictures again.
- Cancelling is cooperative: a handler polls its signal. The status of a job is polled, there is no WebSocket.

### Sources

- **No source is written here.** They are definitions in `lncrawl/sources`, with skills there. `make setup`
  clones it to `../sources`. A redesigned site needs a fix there too, not an entry in `disabled/`.
- `sources/` in this repository is the last index for version 4.14 and older. Leave it where it is.
  They download it from the branches `dev` and `master`, which are frozen for that: work goes to `main`.
- [`Crawler`](lncrawl/services/crawling/crawler.py) is the only class around `sourcelib`.
  `Chapter.id` is the number of the chapter. An `id` of the definition is in `extras`.
- A source never drives a browser. The scraper does that by itself, and a definition can ask with `render`.
- Content of the old Python crawlers is stamped `legacy` or not at all. Never compare its version with that of
  a definition (`services/crawling/tiers.py`), or whole libraries are downloaded again.
- A site without a definition is refused, unless `generic_fallback` is on. What reads it then is never
  registered as a source.
- A source that an administrator turned off has `disabled_here`. Look it up with `known_source`, not in
  `sources`.
- The sync (`spec_sync.py`) asks for one tag and downloads one archive, never a file at a time. A reload reads
  `bundle.json`, so an edit by hand in `sources-v2` has no effect. It leaves `../sources` and
  `LNCRAWL_SPECS_PATH` alone. A server starts with what is on disk, a command waits (`wait_for_sync`). Change
  `res/diagrams/source-update-flow.html` with this, and take the picture again.
- Release builds carry `lncrawl/specs.zip` (`make fetch-specs`), so a new install works offline.
- Sources that were added or edited on a server are in `sources-local` (`local.py`), which goes before the
  published ones. Pull requests for them go to `lncrawl/sources`, so the GitHub token needs write access there.
- The tools of the source editor (`workbench.py`) put what went wrong in `error` and do not raise it: their
  routes answer through `slow_json`, which has sent the status by then.

### Data

- Models are in `dao/`. Enums (`enums.py`) are stored as numbers or names, never as a native ENUM.
- `ctx.db.bootstrap()` creates a database that is missing. It never deletes or replaces one.
- Everything has to work on SQLite, PostgreSQL, MySQL and MariaDB. The last two are both `mysql` in the code:
  `ctx.db.url` turns `mysql://` and `mariadb://` into the address of the one driver.

### Server

- Routers are in `server/api/`, and errors are the ready-made `ServerErrors`, never an `HTTPException`.
- `server/web/` is the build of `lncrawl-web`. Never edit it.

### Settings ([config.py](lncrawl/config.py))

- A setting is a property of a `Section`, and its docstring is shown to users: a name of two or three words
  that does not repeat the section, then one or two short sentences. More goes in a comment. A check for a
  setter goes in `utils/settings_values.py`.
- `browser`, `proxy` and `scheduler` are saved under `crawler`, so a key must be unique across the four.
- A secret is `Annotated[..., Sensitive]`.
- The data folder is `LNCRAWL_DATA_PATH`, else the profile used last. `LNCRAWL_CONFIG` replaces the settings
  file. `DATABASE_URL` counts only at the first start of a profile, which saves it. `.env` is read.

## Conventions

- Type annotations on functions and variables, and f-strings. `pyproject.toml` has the rest.
- **Support the lowest Python the package can.** Never raise `requires-python` or the version in CI for a
  dependency or a type checker. Use an environment marker, and an ignore at the import.
- `README.md` is also the page on PyPI, so its links and images are absolute. It holds the output of
  `lncrawl -h`: update that when a command changes.
- `CHANGELOG.md` becomes the release notes. Never wrap a line in it. An entry is a bold sentence and the
  shortest reason that would stop someone from undoing it.
- **Never commit or push unless the user asks for it in that moment.** Draft the message instead: an imperative
  subject without a type prefix, bullets for a change that is not trivial, no AI attribution.
