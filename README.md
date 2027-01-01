<div align="center">

<img src="https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/lncrawl-icon.png" width="112" alt="Lightnovel Crawler" />

# Lightnovel Crawler

**Turn web novels into e-books, or read them in your own library.**

[![Release](https://img.shields.io/github/v/release/lncrawl/lightnovel-crawler?label=release&logo=github&logoColor=white)](https://github.com/lncrawl/lightnovel-crawler/releases/latest)
[![Stars](https://img.shields.io/github/stars/lncrawl/lightnovel-crawler?logo=github&label=stars)](https://github.com/lncrawl/lightnovel-crawler)
[![Downloads](https://img.shields.io/pepy/dt/lightnovel-crawler?label=downloads&logo=pypi&logoColor=white)](https://pepy.tech/project/lightnovel-crawler)
[![Docker](https://img.shields.io/badge/docker-ghcr.io-2496ed?logo=docker&logoColor=white)](https://github.com/lncrawl/lightnovel-crawler/pkgs/container/lightnovel-crawler)
[![License](https://img.shields.io/github/license/lncrawl/lightnovel-crawler)](https://github.com/lncrawl/lightnovel-crawler/blob/dev/LICENSE)
[![Sponsor](https://img.shields.io/badge/sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/lncrawl)

[**Install**](https://github.com/lncrawl/lightnovel-crawler#install) ·
[**Web app**](https://github.com/lncrawl/lightnovel-crawler#web-app) ·
[**Command line**](https://github.com/lncrawl/lightnovel-crawler#command-line) ·
[**Supported sites**](https://lncrawl.github.io/sources/) ·
[**Changelog**](https://github.com/lncrawl/lightnovel-crawler/blob/dev/CHANGELOG.md) ·
[**Sponsor**](https://github.com/lncrawl/lightnovel-crawler#support-the-project)

[![The novels page of the web app](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novels.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novels.png)

</div>

Paste the link of a novel and get a clean e-book with all its chapters, ready for your phone, Kindle or Kobo. It reads
around 600 sites and runs as a desktop app, a command, or a server for you and your friends. Free and open source
since 2018.

## Features

- **Around 600 sites.** Paste a link, or search by title on many sites at once. When a site changes, the app downloads
  the fix by itself.
- **18 e-book formats.** EPUB, PDF, MOBI, AZW3, KEPUB, DOCX and more, for the whole novel or for each volume.
- **Only the new chapters.** Update a novel, or a whole library, without downloading it again.
- **A reader in the browser.** Choose the font, theme and layout, or let it read to you. It remembers where you stopped.
- **Translation.** Translate chapters with several engines. A glossary for each novel keeps the names the same.
- **Sites that block robots.** The app works out what blocks it and answers that, with a real browser if needed.
- **A server for several people.** It has accounts, limits, e-mail notifications, admin pages and a REST API.
- **Sources you can edit.** Each site is a short YAML file. Add or repair one in the browser and use it right away.

> **For personal use only.** Novels are published under their own terms and copyright. Use this app for personal
> backups of content you have legitimate access to. Do not redistribute or sell other people's work.

## Install

### Desktop app

Download the file for your system and run it. It needs no Python and no account.

| System  | Download                                              | First start                                                                                               |
| ------- | ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| Windows | [lncrawl.exe](https://go.bitanon.dev/lncrawl-windows) | Run the installer, then open **Lightnovel Crawler** from the Start menu                                   |
| macOS   | [lncrawl.dmg](https://go.bitanon.dev/lncrawl-mac)     | Drag the app to Applications, then right click it and choose **Open** the first time. Apple Silicon only. |
| Linux   | [lncrawl-linux](https://go.bitanon.dev/lncrawl-linux) | `chmod +x lncrawl-linux`, then `./lncrawl-linux`                                                          |

The app is not signed with an Apple developer account. If macOS still refuses to open it, allow it under
**System Settings > Privacy & Security**. To use the commands on Windows, tick **Add to PATH** in the installer. Older
versions are on the [releases page](https://github.com/lncrawl/lightnovel-crawler/releases).

### pip

This needs Python 3.11.5 or newer.

```bash
pip install -U lightnovel-crawler

lncrawl app                                                        # open the app
lncrawl crawl "https://example.com/novel/page" -f epub --all       # or download a novel right here
```

If `pip` is not found, use `python -m pip`. If `lncrawl` is not found, use `python -m lncrawl`. A second program,
`lncrawlw`, opens the app without a terminal, which is handy for a shortcut.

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

Open <http://localhost:8181> and log in as `admin` with the password `admin`. **Change the password** under
**Settings > Account** before other people can reach the server.

Set both `TZ` lines to the time zone of the place your server connects from. Some sites compare the browser's clock
with the location of its address and block a mismatch.

The library is an SQLite file in the data folder. To keep it on a database server instead, set `DATABASE_URL` before the
first start, or change it later with `lncrawl config set database url "<address>"`:

| Server     | Address                                           |
| ---------- | ------------------------------------------------- |
| PostgreSQL | `postgresql+psycopg://user:password@host/lncrawl` |
| MySQL      | `mysql://user:password@host/lncrawl`              |
| MariaDB    | `mariadb://user:password@host/lncrawl`            |

The database is created if it is missing. It starts empty: nothing is copied from the one before.

### Public server

To try it without installing anything, use [lncrawl.bitanon.dev](https://lncrawl.bitanon.dev/). Accounts are by
invitation: write to [lncrawl@pm.me](mailto:lncrawl@pm.me) and you get one by e-mail.

## Support the project

Lightnovel Crawler is free, and every feature works on your own computer without paying. But novel sites change their
pages, move to new addresses and put up new blocks every week, and somebody has to repair each one. Sponsors pay for
that time, and for the servers.

[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor_on_GitHub-ea4aaa?style=for-the-badge&logo=githubsponsors&logoColor=white)](https://github.com/sponsors/lncrawl)
[![Donate with PayPal](https://img.shields.io/badge/Donate_with_PayPal-00457c?style=for-the-badge&logo=paypal&logoColor=white)](https://paypal.me/bitan0n)

A sponsorship on GitHub also gives you a rank on the public server for as long as it lasts. Connect your GitHub account
on the **Account** page there.

| Rank          | A month | Requests |  Running | Also on the public server                                            |
| ------------- | ------: | -------: | -------: | -------------------------------------------------------------------- |
| Reader        |    free |        3 |        1 | EPUB files                                                           |
| **Bookworm**  |      $5 |       10 |        2 | Kindle and Kobo files, translation of whole novels                   |
| **Collector** |     $10 |       25 |        3 | All 18 formats, chapters that download when you open them            |
| **Scholar**   |     $20 |      100 |        5 | High priority requests, 2,500 libraries with up to 5,000 novels each |
| **Sage**      |    $100 | no limit | no limit | First in line, no limit on anything                                  |

**Requests** is how many you can have open at a time, and **Running** how many of them run side by side while the others
wait. A chapter that you open to read does not count. Requests of a higher rank go first.

No money to spare? These help just as much:

- **Star this repository**, so that other readers find it.
- **[Report a broken site](https://github.com/lncrawl/sources/issues/new?template=broken-source.yml)** with a link to
  the novel.
- **[Add a site](https://github.com/lncrawl/sources#add-or-fix-a-source).** It takes a short YAML file and no Python.
- **Tell a friend** who reads web novels.

### Sponsors

Thank you to [everyone who sponsors the project](https://github.com/sponsors/lncrawl).

<!-- Scholars: name. Sages: name or logo, with a link. -->

## Web app

`lncrawl app` opens it in a desktop window without a login. `lncrawl server` serves it on your network with accounts,
as the Docker image does.

1. Paste the link of a novel on the **Discover** page, or search by title.
2. Follow the progress under **Requests**.
3. Read the novel in the browser or download the e-book. **Make Artifact** on its page makes other formats.

|                                                                                                                                                                                                              |                                                                                                                                                                                                             |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [![Novel page](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novel.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/novel.png)      | [![Reader](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/reader.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/reader.png)       |
| [![Discover](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/discover.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/discover.png)  | [![Requests](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/requests.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/requests.png) |
| [![Library](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/libraries.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/libraries.png) | [![Crawlers](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/crawlers.png)](https://raw.githubusercontent.com/lncrawl/lightnovel-crawler/dev/res/screenshots/crawlers.png) |

The **Tutorial** in the app explains each page. A running server documents its API at `/docs`.

If a site shows some chapters only to your account, save your login under **Site Logins**. It is stored encrypted and
used only for your own downloads from that site.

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

# open the web app, or run it as a server
lncrawl app
lncrawl server --port 8181

# keep a second library in a folder of its own, and choose between them
lncrawl profile add "path/to/folder"
lncrawl profile use
```

`lncrawl <command> --help` shows the options of a command. `lncrawl config` reads and changes the same settings as the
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
│ profile  Keep several libraries, each in a folder of its own.                │
│ sources  Manage sources.                                                     │
│ crawl    Crawl from novel page URL.                                          │
│ search   Search for novels by query string.                                  │
│ import   Bring in novels that version 3 saved in a folder, without           │
│          downloading them again.                                             │
│ server   Run web server.                                                     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

</details>

## Output formats

| For                      | Formats                              | Needs Calibre |
| ------------------------ | ------------------------------------ | :-----------: |
| Most readers and apps    | **epub**                             |      no       |
| Text editors and scripts | **txt**, **json**                    |      no       |
| Kindle                   | **azw3**, **mobi** for older devices |      yes      |
| Kobo                     | **kepub**                            |      yes      |
| Printing and office apps | **pdf**, **docx**, **rtf**           |      yes      |
| Other readers            | **fb2**, **htmlz**                   |      yes      |
| Devices no longer sold   | lit, lrf, pdb, pmlz, rb, tcr, snb    |      yes      |

[Calibre](https://calibre-ebook.com/download) is a free program that you install separately. On Linux and macOS the app
finds it by itself. On Windows, add the Calibre folder to your `Path`. A server can use a remote
[ebook-convert-api](https://github.com/lncrawl/ebook-convert-api) instead, set in the `calibre` section of the
configuration.

## Supported sites

[The list of sources](https://lncrawl.github.io/sources/) shows every supported site, and the sites that were turned
off with the reason for each. Is yours missing?
[Ask for it](https://github.com/lncrawl/sources/issues/new?template=new-source.yml) with a link to one of its novels,
or [write the definition yourself](https://github.com/lncrawl/sources#add-or-fix-a-source).

### Blocked sites

Many novel sites block automated requests. The app starts with a plain request and goes on by what it meets: it slows
down for a limit, tries another address if you have added a proxy, and opens a browser in the background for a browser
challenge. With Docker the solver does this. A challenge page or an empty page counts as a failure, so it never ends up
in your book as a chapter.

When a site does not work, the error message says why and what could help. `lncrawl dev explain <url>` shows more. The
app does not pay captcha-solving services, and it cannot open chapters that a site shows only to paying members. This
part is a library of its own, [lncrawl-scraper](https://github.com/lncrawl/scraper).

## Import a version 3 library

Version 3 saved each novel in a folder of its own. `lncrawl import` adds those novels to the app with their chapters,
pictures and covers, and downloads nothing.

```bash
lncrawl import "path/to/Lightnovels"
```

<details>
<summary>With Docker, and what is imported</summary>

Copy the old folder into the container first. Replace `lncrawl-server` with the name of your container.

```bash
docker cp "path/to/Lightnovels" lncrawl-server:/tmp/Lightnovels
docker exec -it lncrawl-server /app/.venv/bin/python -m lncrawl import /tmp/Lightnovels
docker exec lncrawl-server rm -rf /tmp/Lightnovels
```

- The folder of a novel needs its `meta.json` file and its `json` folder, because the text is read from there.
- EPUB and other book files are not copied. You can make them again from the page of the novel.
- You can run the command again. A novel that is already there only gets the text it is missing.
- If a novel is skipped, the command prints the reason.

</details>

## Contributing

Bug fixes, new sites and documentation are welcome.

```bash
git clone https://github.com/lncrawl/lightnovel-crawler.git
cd lightnovel-crawler
make install   # install uv and the dependencies
make start     # run the server
make lint      # check types and style before you open a pull request
```

- [CONTRIBUTING.md](https://github.com/lncrawl/lightnovel-crawler/blob/dev/.github/CONTRIBUTING.md) covers setup, code
  style, pull requests and the other `make` commands.
- [AGENTS.md](https://github.com/lncrawl/lightnovel-crawler/blob/dev/AGENTS.md) describes the architecture.
- [FORKING.md](https://github.com/lncrawl/lightnovel-crawler/blob/dev/.github/FORKING.md) explains how to run CI in a
  fork.

Thank you to the more than 100 people who
[have contributed](https://github.com/lncrawl/lightnovel-crawler/graphs/contributors) so far.

## Help

- Ask questions in [GitHub Discussions](https://github.com/lncrawl/lightnovel-crawler/discussions).
- [Report a bug](https://github.com/lncrawl/lightnovel-crawler/issues/new/choose) in the issue tracker.
- Report a security problem as [SECURITY.md](https://github.com/lncrawl/lightnovel-crawler/blob/dev/SECURITY.md) says,
  and not in a public issue.

## License

[GPLv3](https://github.com/lncrawl/lightnovel-crawler/blob/dev/LICENSE)
