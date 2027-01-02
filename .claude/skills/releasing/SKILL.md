---
name: releasing
description: Release lightnovel-crawler. Use for a version bump, a v* tag, the release workflows, the installers or the web sync.
---

# Releasing lightnovel-crawler

A `v*` tag starts the release. The version is bumped locally, there is no workflow for it.

```bash
make patch             # or minor, major. Changes lncrawl/VERSION only
# add a "## [x.y.z]" section to CHANGELOG.md with the same version, and commit
make push-tag          # tags and pushes, which starts release.yml
```

`release.yml` runs the checks with a live crawl (`lint.yml`), takes the newest web build (`web.yml`), builds the
Docker image, and makes a **draft** release from the section of `CHANGELOG.md`. Then it builds for Windows, macOS
and Linux, publishes to PyPI, and publishes the draft.

- It adds the contributors and the link to the full changelog by itself. Do not write them into `CHANGELOG.md`.
  Who helped without a pull request is added to the draft by hand.
- `web.yml` copies the `artifacts` branch of lncrawl-web into `lncrawl/server/web/`, also when that repository
  has a new build, and commits it to `main`.

## What must not change

- **The names `lncrawl.exe`, `lncrawl.dmg`, `lncrawl-mac` and `lncrawl-linux`, and the tag `vX.Y.Z`.** Installed
  apps look for their update by these (`_asset_name` in `services/system/updates.py`).
- **The AppId in `installer/installer.iss`**, which is how Windows knows an upgrade. Its doubled `{{` is right.

## Packaging (`setup_pyi.py`)

- A new data file may need a line in `gather_data_files`.
- Windows gets a folder with two programs: `lncrawl.exe` for the commands, and `lncrawlw.exe`, without a console,
  for the app. The script writes a spec file, since the command line of PyInstaller makes only one.
- macOS gets a second, windowed build for the `.app`. It is signed again after `Info.plist` changes, or Apple
  Silicon refuses to start it. It is not notarized. It has no console, so what it tells or asks goes through
  `dialog` in `desktop/console.py`.
