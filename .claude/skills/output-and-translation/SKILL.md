---
name: output-and-translation
description: E-book formats and novel translation in lncrawl. Use when working in services/binder/ or services/content/translators.py.
---

# Binder (`lncrawl/services/binder/`)

`archive_maker` in `service.py` maps each `OutputFormat` to a builder. EPUB, JSON and text have their own. Every
other format is `convert_epub`, where Calibre converts an EPUB artifact that exists already. Without Calibre only
the first three are available.

**A builder** is `make_x(working_dir, artifact, signal=Event(), report=no_report, **kwargs) -> None`. It writes a
temporary file in `working_dir`, then replaces `ctx.files.resolve(artifact.output_file)` with it. It polls
`signal.is_set()` and raises `AbortedException`, and tells `report` how far it is (`ChapterCount` does so for
chapters). `make_artifact` owns the row, the folder and the cleanup.

**Calibre** (`calibre.py`) is a remote API, called with `requests` because `ctx.http` would send a slow book again,
or the local `ebook-convert`. Options are `(flag, value)` pairs that fit both.

**To add a format:**

1. Add it to `OutputFormat` in `lncrawl/enums.py`. The database holds the name in a `VARCHAR(5)`: a longer one
   needs a migration (`db-migration` skill).
2. Add it to `archive_maker`: `convert_epub` if Calibre knows the extension, else a builder of your own. A builder
   that makes a zip goes in `requires_zip` too.
3. Who may use it is in `ctx.tier.enabled_formats`.

**Files**: chapters on disk are compressed. Read and write them with `ctx.files.load_text` and `save_text`.

# Translation (`lncrawl/services/content/translators.py`)

`ctx.translator` keeps the glossary and stores results. Engines, prompts, chunks, limits and retries belong to the
`lncrawl-translator` package (sibling repository): change them there, and raise its version in `pyproject.toml`.

- `ctx.translator.engine` runs the package on an event loop of its own. Its settings are a YAML file
  (`ctx.config.translator.config_file`), edited in its dashboard.
- The dashboard is a raw ASGI mount at `/api/translator` (`server/api/translator.py`). The exception handlers and
  router security of the app do **not** apply inside it.
- Calls go through `_invoke` (`translation_engine.py`), which turns the errors of the package into
  `ServerErrors`, and passes the job's signal and the timeout.
- **The package refuses a request whole** when it is over a limit: 5000 characters for a context field, 50,000
  glossary terms. Anything new in a request has to pass through `_limit` or `_terms_in`.
- A glossary term that is stored keeps its translation. New ones are merged in after each call.
- `detect_language(text)` is local and free, and gives an ISO 639-1 code or None. `_normalize_language` in
  `services/crawling/service.py` cleans what a source says.
