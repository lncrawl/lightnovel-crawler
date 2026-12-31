<div align="center">

<img src="https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/lncrawl-icon.png" width="112" alt="Lightnovel Crawler" />

# Lightnovel Crawler

Download web novels as e-books, or run your own server to read, translate and update them in the browser.

[![PyPI](https://img.shields.io/pypi/v/lightnovel-crawler?logo=pypi&logoColor=white)](https://pypi.org/project/lightnovel-crawler/)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Flncrawl%2Flightnovel-crawler%2Fdev%2Fpyproject.toml&label=python&logo=python&logoColor=white)](https://pypi.org/project/lightnovel-crawler/)
[![Docker](https://img.shields.io/badge/docker-ghcr.io-2496ed?logo=docker&logoColor=white)](https://github.com/lncrawl/lightnovel-crawler/pkgs/container/lightnovel-crawler)
[![Tests](https://img.shields.io/github/actions/workflow/status/lncrawl/lightnovel-crawler/lint.yml?branch=dev&label=tests&logo=github&logoColor=white)](https://github.com/lncrawl/lightnovel-crawler/actions/workflows/lint.yml?query=branch%3Adev)
[![Downloads](https://img.shields.io/pepy/dt/lightnovel-crawler?label=downloads)](https://pepy.tech/project/lightnovel-crawler)
[![License](https://img.shields.io/github/license/lncrawl/lightnovel-crawler)](https://github.com/lncrawl/lightnovel-crawler/blob/dev/LICENSE)

[**Install**](https://github.com/lncrawl/lightnovel-crawler#install) ·
[**Web app**](https://github.com/lncrawl/lightnovel-crawler#web-app) ·
[**Command line**](https://github.com/lncrawl/lightnovel-crawler#command-line) ·
[**Supported sites**](https://lncrawl.github.io/sources/) ·
[**Changelog**](https://github.com/lncrawl/lightnovel-crawler/blob/dev/CHANGELOG.md) ·
[**Contributing**](https://github.com/lncrawl/lightnovel-crawler/blob/dev/.github/CONTRIBUTING.md)

</div>

---

```bash
pip install -U lightnovel-crawler

lncrawl crawl "https://example.com/novel/page" -f epub --all
```

These two commands install the app, find the chapters of a novel, download all of them and write an EPUB file.
The same package includes a web app that can run on your desktop or on a server for several people.

It reads almost 600 sites. [See the list](https://lncrawl.github.io/sources/).

[![The web app](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/discover.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/discover.png)

> **For personal use only.** Novels are published under their own terms and copyright. Use this app for personal
> backups of content you have legitimate access to. Do not redistribute or sell other people's work.

## Features

- **Many sites.** Paste the URL of a novel, or search by title across every site that supports searching. When
  a site changes, the fix is downloaded by the app and does not need a new version.
- **18 output formats.** EPUB, TXT and JSON are built in. The others need Calibre. One download can produce
  several formats, for the whole novel or for each volume.
- **Library.** Group novels into libraries and mark favourites. Updating a novel fetches only its new chapters.
- **Reader.** Read in the browser with your choice of font and theme, or listen with text-to-speech. Your place
  in each novel is saved to your account.
- **Translation.** Translate chapters during the download, with several engines to fall back on. Each novel
  has a glossary that keeps names consistent.
- **Accounts.** A server supports many users, with tiers, quotas, e-mail notifications and admin pages.
- **Source editor.** Admins can add or fix a site in the browser, test it, and use the change right away.
- **Site logins.** Save your username and password for a site under **Site Logins**. It is stored
  encrypted and used only for your own downloads from that site, for the chapters only your account can read.
- **REST API.** Everything the web app does is available through an API. A running server documents it at
  `/docs` and `/redoc`.

## Install

Choose one of the three. They have the same features.

### Desktop app

This does not need Python. Download the file for your system and run it. No login is required.

| System  | Download                                              |
| ------- | ----------------------------------------------------- |
| Windows | [lncrawl.exe](https://go.bitanon.dev/lncrawl-windows) |
| Linux   | [lncrawl](https://go.bitanon.dev/lncrawl-linux)       |
| macOS   | [lncrawl.dmg](https://go.bitanon.dev/lncrawl-mac)     |

On Windows, the installer adds **Lightnovel Crawler** to the Start menu, which opens the app in its own window
without a console. For the commands, tick **Add to PATH** in the installer and use `lncrawl` in a terminal.

On Linux, make the file executable with `chmod +x lncrawl`. Run it without arguments to open the app, or with a
command.

On macOS, open the disk image and drag the app to Applications. It is for Apple Silicon and is not signed with an Apple developer account, so the first time you have to open it with a right click and **Open**, or allow it under **System Settings → Privacy & Security**.

Older versions are on the [releases page](https://github.com/lncrawl/lightnovel-crawler/releases).

### pip

This needs Python 3.11.5 or newer.

```bash
pip install -U lightnovel-crawler
lncrawl -h
```

If `pip` is not found, use `python -m pip`. If `lncrawl` is not found, use `python -m lncrawl`.

It installs two programs. `lncrawl` runs the commands, and `lncrawlw` only opens the app in its own window. On
Windows `lncrawlw` has no console, so a shortcut to it opens nothing but the app.

<details>
<summary>Install from the repository</summary>

```bash
# latest stable version
pip install -U git+https://github.com/lncrawl/lightnovel-crawler.git#egg=lightnovel-crawler

# development version, which has the newest fixes and may be unstable
pip install -U https://github.com/lncrawl/lightnovel-crawler/tarball/refs/heads/dev#egg=lightnovel-crawler
```

</details>

### Docker

This runs the server, and beside it a [solver](https://github.com/lncrawl/solver), which has the browser for sites that
show a browser challenge. Save it as `compose.yml`:

```yaml
services:
  server:
    image: ghcr.io/lncrawl/lightnovel-crawler
    container_name: lncrawl-server
    command: -ll server
    restart: unless-stopped
    ports:
      - "8181:8181"
    volumes:
      - ./lncrawl-data:/data
    environment:
      TZ: Europe/London
      SOLVER_URL: http://solver:8191
    depends_on:
      - solver

  solver:
    image: ghcr.io/lncrawl/solver
    restart: unless-stopped
    environment:
      TZ: Europe/London
```

Then start both:

```bash
docker compose up -d
```

Open <http://localhost:8181> and log in as `admin` with the password `admin`. Change the password under
**Settings > Account** before other people can reach the server.

Set both `TZ` lines to the time zone of the place your server connects from. Some sites compare the browser's clock
with the location of its address and block a mismatch. In one test with three protected sites, one opened with the
default UTC clock and all three opened with the right time zone.

## Web app

`lncrawl app` opens the web app in a desktop window without a login, and so does `lncrawlw`, without a terminal.
`lncrawl server` serves it on your network with accounts, as the Docker image does.

1. Paste the URL of a novel into the search bar, or pick a site from **Crawlers**.
2. Choose the chapters, the output formats and, if you want a translation, the language.
3. Follow the progress under **Requests**.
4. Read the novel in the browser or download the files.

|                                                                                                                                                                                                                |                                                                                                                                                                                                             |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [![Novels](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novels.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novels.png)          | [![Requests](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/requests.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/requests.png) |
| [![Novel page](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novel.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novel.png)        | [![Reader](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/reader.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/reader.png)       |
| [![Libraries](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/libraries.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/libraries.png) | [![Crawlers](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/crawlers.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/crawlers.png) |

The app has a built-in tutorial that explains each page.

[![Tutorial](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/tutorial.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/tutorial.png)

## Command line

```bash
# download the first 10 chapters as EPUB
lncrawl crawl "https://example.com/novel/page" -f epub --first 10

# download everything in two formats
lncrawl crawl "https://example.com/novel/page" -f epub -f txt --all

# download only the chapters you do not have yet
lncrawl crawl "https://example.com/novel/page" -f epub --resume

# search by title
lncrawl search "The Beginning After The End"

# show what the app has learned about a site
lncrawl dev explain https://example.com/

# open the web app, or run it as a server
lncrawl app
lncrawl server --port 8181

# bring in the novels that version 3 saved on disk, without downloading anything
lncrawl import "path/to/Lightnovels"
```

`lncrawl <command> -h` shows the options of a command. `lncrawl config` reads and changes the same settings as the
**Settings** page of the web app.

<details>
<summary>All commands</summary>

```text
$ lncrawl -h
Usage: lncrawl [OPTIONS] COMMAND [ARGS]...

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --verbose             -l              Log levels: -l = warn, -ll = info,     │
│                                       -lll = debug                           │
│ --config              -c      <path>  Config file                            │
│ --install-completion          <bool>  Install completion for the current     │
│                                       shell.                                 │
│ --show-completion             <bool>  Show completion for the current shell, │
│                                       to copy it or customize the            │
│                                       installation.                          │
│ --help                -h      <bool>  Show this message and exit.            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ app      Launches the web application.                                       │
│ version  Show current version.                                               │
│ dev      Run development commands.                                           │
│ config   View and modify configuration settings.                             │
│ sources  Manage sources.                                                     │
│ crawl    Crawl from novel page URL.                                          │
│ search   Search for novels by query string.                                  │
│ import   Bring in novels that version 3 saved in a folder, without           │
│          downloading them again.                                             │
│ server   Run web server.                                                     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

</details>

## Import a version 3 library

Version 3 saved each novel in a folder of its own, inside a folder for the site. `lncrawl import` adds those novels to
the app with their chapters, pictures and covers, and downloads nothing. It needs version 4.15.1 or newer.

```bash
lncrawl import "path/to/Lightnovels"
```

With Docker, copy the old folder into the container first. Replace `lncrawl-server` with the name of your container.

```bash
docker cp "path/to/Lightnovels" lncrawl-server:/tmp/Lightnovels
docker exec -it lncrawl-server /app/.venv/bin/python -m lncrawl import /tmp/Lightnovels
docker exec lncrawl-server rm -rf /tmp/Lightnovels
```

The novels are then on the **Novels** page.

- The folder of a novel needs its `meta.json` file and its `json` folder, because the text is read from there.
- EPUB and other book files are not copied. You can make them again from the page of the novel.
- You can run the command again. A novel that is already there only gets the text it is missing.
- If a novel is skipped, the command prints the reason.

## Output formats

| Format       | Calibre | Best for                        |
| ------------ | :-----: | ------------------------------- |
| 📚 **epub**  |         | Most e-readers and reading apps |
| 📃 **txt**   |         | Any text editor                 |
| 🗂️ **json**  |         | Scripts and pipelines           |
| 📄 **pdf**   |    ✓    | Print-ready, universal          |
| 🔳 **azw3**  |    ✓    | Kindle (current)                |
| 🔲 **mobi**  |    ✓    | Kindle (older devices)          |
| 📓 **kepub** |    ✓    | Kobo                            |
| 📝 **docx**  |    ✓    | Word, LibreOffice               |
| 📑 **rtf**   |    ✓    | WordPad and others              |
| 📔 **fb2**   |    ✓    | FB2 readers                     |
| 🌐 **htmlz** |    ✓    | A book as one HTML bundle       |
| 📕 **lit**   |    ✓    | MS Reader (obsolete)            |
| 📗 **lrf**   |    ✓    | Sony readers                    |
| 🗄️ **pdb**   |    ✓    | PalmOS (legacy)                 |
| 📒 **pmlz**  |    ✓    | eReader / Palm Markup           |
| 📘 **rb**    |    ✓    | RocketBook / REB1100            |
| 📙 **tcr**   |    ✓    | Psion readers                   |
| 📓 **snb**   |    ✓    | Shanda Bambook                  |

The formats marked ✓ are converted from the EPUB by [Calibre](https://calibre-ebook.com/download), which you install
separately. On Linux and macOS the app finds it by itself. On Windows, add the Calibre folder to your `Path`. A server
can use a remote [ebook-convert-api](https://github.com/lncrawl/ebook-convert-api) instead, set in the `calibre`
section of the configuration.

## Blocked sites

Many novel sites block automated requests. The app finds out what kind of block it met and answers that one:

- It starts with a plain request.
- If the site objects to your address, it tries another one, provided you have added a proxy.
- If the site shows a browser challenge, it opens Chrome or Firefox in the background and solves it there. With
  Docker the solver does this. The result is saved and used for the rest of the novel.
- If the site limits the number of requests, it slows down.

A challenge page or an empty page counts as a failure, so it does not end up in your book as a chapter.

When a site does not work, run `lncrawl dev explain <url>`. It shows what is blocking the site, how the app deals with
that, and how many requests have succeeded. The error message of a failed download says whether a proxy or a browser
would help.

The app does not pay captcha-solving services, and it cannot open sites that only show their chapters to paying
members. This part of the app is a separate library, [lncrawl-scraper](https://github.com/lncrawl/scraper).

## Supported sites

[The list of sources](https://lncrawl.github.io/sources/) shows every supported site, and the sites that were
turned off with the reason for each.

Every site is described by a YAML definition in [lncrawl/sources](https://github.com/lncrawl/sources).

To get a new site supported, [open a request](https://github.com/lncrawl/sources/issues/new?template=new-source.yml) with
a link to one of its novels, or [write the definition yourself](https://github.com/lncrawl/sources#add-or-fix-a-source).
You do not need Python or this repository for that.

## Contributing

Bug fixes, new sites and documentation are welcome.

```bash
git clone https://github.com/lncrawl/lightnovel-crawler.git
cd lightnovel-crawler
make install   # install uv and the dependencies
make start     # run the server
make lint      # check types and style, please run this before opening a pull request
```

<details>
<summary>Other make commands</summary>

```bash
# setup
make setup            # install uv, and clone lncrawl/sources next to this repository
make sync             # install the dependencies only
make upgrade          # update the lock file to the newest versions

# development
make dev              # run the server and reload it on changes
make lint-fix         # fix style problems
make check-sources    # check which sites are online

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

- [CONTRIBUTING.md](https://github.com/lncrawl/lightnovel-crawler/blob/dev/.github/CONTRIBUTING.md) covers
  setup, code style and pull requests.
- [AGENTS.md](https://github.com/lncrawl/lightnovel-crawler/blob/dev/AGENTS.md) describes the architecture.
- [FORKING.md](https://github.com/lncrawl/lightnovel-crawler/blob/dev/.github/FORKING.md) explains how to
  run CI in a fork.
- The web interface is developed in its own repository. CI copies its builds here.

![Repobeats](https://repobeats.axiom.co/api/embed/ecf3e93f676c27ba6404315e22523033d50aab45.svg "Repobeats analytics image")

## Help

Ask questions in [GitHub Discussions](https://github.com/lncrawl/lightnovel-crawler/discussions).
[Report bugs](https://github.com/lncrawl/lightnovel-crawler/issues/new/choose) in the issue tracker.

## License

[GPLv3](https://github.com/lncrawl/lightnovel-crawler/blob/dev/LICENSE)
