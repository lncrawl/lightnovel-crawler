# Contributing

Thanks for contributing! The most common contributions are:

- **Sources**: adding or fixing support for a novel site, mostly in [lncrawl/sources](https://github.com/lncrawl/sources)
- **Bug fixes**: fixing crashes, wrong output, or server issues
- **Features**: new capabilities in the CLI or web server

---

## Dev setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11+.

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

---

## Code style

The project uses **ruff** (formatting + linting) and **pyright** (type checking).

```bash
make lint       # runs pyright, ruff format --check, ruff check
make lint-fix   # auto-fix ruff issues and reformat
```

Rules to keep in mind:

- Line length: 100, double quotes, target Python 3.11. `pyproject.toml` is the source of truth
- HTTP goes through the external [`lncrawl-scraper`](https://github.com/lncrawl/scraper) package. It owns the headers and the User-Agent, and it decides on its own evidence when a page needs a browser. Never set those from a source or drive a browser yourself

Run `make lint` before opening a PR and fix any errors it reports.

---

## Adding a source

Sources are moving out of this repository. A new source is a YAML file in
[lncrawl/sources](https://github.com/lncrawl/sources), and you do not need this repository to write one.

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

### Fixing a source that is still Python

The sites that have not moved yet are in `sources/`, one Python file each. A fix to one of these is welcome.
If the site needs more than a small change, a definition in `lncrawl/sources` is better, and the Python file
can be deleted once that is published.

After a change, check that every crawler still loads, then crawl the site:

```bash
uv run python -m lncrawl dev check-sources
uv run python -m lncrawl crawl "https://example.com/novel/some-book" --first 3 -f epub
```

Open the EPUB and read a chapter. A crawl can finish without an error and still contain empty chapters or
advertising.

Do not commit `sources/_index.json`, `sources/_index.zip` or `SOURCES.md`. CI regenerates them after your PR
is merged.

---

## Opening a PR

- **One logical change per PR.** If you are fixing a bug and adding a source, open two PRs.
- Run `make lint` and fix all errors before pushing.
- For source PRs: include a novel URL you tested against in the PR description.
- For bug fixes: describe what was wrong and how you verified the fix.

### CI on forks

Lint and build workflows run on forks automatically. See [FORKING.md](FORKING.md) for details on how CI works and how to download build artifacts from your fork.

---

## Questions?

Open a [Discussion](https://github.com/lncrawl/lightnovel-crawler/discussions) rather than an issue if you are unsure about something or want feedback before starting.
