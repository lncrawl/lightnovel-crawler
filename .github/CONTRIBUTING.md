# Contributing

Thanks for contributing! The most common contributions are:

- **Sources**: adding or fixing support for a novel site, in [lncrawl/sources](https://github.com/lncrawl/sources)
- **Bug fixes**: fixing crashes, wrong output, or server issues
- **Features**: new capabilities in the CLI or web server

---

## Dev setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11.5+.

```bash
git clone https://github.com/lncrawl/lightnovel-crawler.git
cd lightnovel-crawler
make install   # sets up venv and installs all dependencies
```

Start the server with auto-reload while you work:

```bash
make dev
```

Or run the CLI directly:

```bash
uv run python -m lncrawl crawl "https://example.com/novel/url" --first 3 -f epub
```

<details>
<summary>All make commands</summary>

```bash
# setup
make setup            # install uv, and clone lncrawl/sources next to this repository
make install          # install uv and the dependencies
make sync             # install the dependencies only
make upgrade          # update the lock file to the newest versions

# development
make start            # run the server
make dev              # run the server and reload it on changes
make app              # open the desktop app
make lint             # check types and style
make lint-fix         # fix style problems
make test             # run the tests of the job queue

# version, written to lncrawl/VERSION
make patch            # or: make minor, make major

# build
make build            # wheel, executable and installer
make build-wheel
make build-exe
make fetch-specs      # download the site definitions that a build includes

# dependencies
make add-dep <pkg>    # add a dependency
make add-dev <pkg>    # add a development dependency
make rm-dep <pkg>
make rm-dev <pkg>

# docker
make docker-build
make docker-up
make docker-down
make docker-logs

# other
make clean            # remove .venv, builds and caches
make version          # print the current version
```

</details>

---

## Code style

The project uses **ruff** (formatting + linting) and **pyright** (type checking).

```bash
make lint       # runs pyright, ruff format --check, ruff check
make lint-fix   # auto-fix ruff issues and reformat
```

Rules to keep in mind:

- Line length: 100, double quotes, target Python 3.11.5. `pyproject.toml` is the source of truth
- HTTP goes through the external [`lncrawl-scraper`](https://github.com/lncrawl/scraper) package. It owns the headers and the User-Agent, and it decides on its own evidence when a page needs a browser. Never set those from a source or drive a browser yourself

Run `make lint` before opening a PR and fix any errors it reports.

---

## Adding a source

Sources are not in this repository. Each one is a YAML file in
[lncrawl/sources](https://github.com/lncrawl/sources), and you do not need this repository to write or fix one.

The quickest way is to
[request the site](https://github.com/lncrawl/sources/issues/new?template=new-source.yml) with a link to one
of its novels. A workflow tries the known site templates on it and drafts the file if one of them works.

To write it yourself, in a clone of `lncrawl/sources`:

```bash
uv sync
uv run poe new https://example.com/novel/some-book
```

The [README](https://github.com/lncrawl/sources#add-or-fix-a-source) there lists the other ways, and
[its guide](https://github.com/lncrawl/sources/blob/main/docs/adding-a-source.md) covers the sites that no
template can read.

### Trying it in the app

`make setup` clones `lncrawl/sources` next to this repository. The app uses that checkout when it is there, so
you can crawl with your change before it is merged:

```bash
make setup install
uv run python -m lncrawl crawl "https://example.com/novel/some-book" --first 3 -f epub
```

The app never updates the checkout. Run `git pull` in it when you want the latest sources. Set
`LNCRAWL_SPECS_PATH` if your checkout is somewhere else.

### How it reaches users

A merged source reaches nobody until `lncrawl/sources` makes a release. Every app then finds it at its next
start, a running server within a day, and both when an admin presses **Update**:

[![How a source update reaches the app, from the release to the reload](../res/diagrams/source-update-flow.png)](../res/diagrams/source-update-flow.png)

---

## Opening a PR

- **One logical change per PR.** If you are fixing a bug and adding a source, open two PRs.
- Run `make lint` and `make test`, and fix all errors before pushing.
- For source PRs: include a novel URL you tested against in the PR description.
- For bug fixes: describe what was wrong and how you verified the fix.

### CI on forks

Lint and build workflows run on forks automatically. See [FORKING.md](FORKING.md) for details on how CI works and how to download build artifacts from your fork.

---

## Questions?

Open a [Discussion](https://github.com/lncrawl/lightnovel-crawler/discussions) rather than an issue if you are unsure about something or want feedback before starting.
