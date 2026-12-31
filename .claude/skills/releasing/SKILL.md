---
name: releasing
description: How lncrawl (lightnovel-crawler) releases work — version bump, tag-triggered release pipeline, changelog, per-OS builds, PyPI, Docker, web sync. Use when cutting a release, editing workflows, or debugging CI.
---

# Releasing lightnovel-crawler

There is **no version-bump GitHub workflow** — bumping is local and the release is triggered
by pushing a `v*` tag.

## The chain

```
make major|minor|patch        # scripts/bump.py edits lncrawl/VERSION only
<fill in CHANGELOG.md>        # add a "## [x.y.z]" section matching lncrawl/VERSION
make push-tag                 # tags v$(VERSION) and pushes → fires release.yml
```

`release.yml` (on tag `v*`) then runs, in dependency order:

1. **validate** — reuses `lint.yml` with the live crawl test enabled.
2. **sync-web** — reuses `web.yml` to pull the latest web build.
3. **build-docker** — reuses `build-docker.yml` (multi-arch → ghcr.io, tagged `latest`, the
   SHA, and the VERSION).
4. **create-release** — slices the matching version section out of `CHANGELOG.md`, adds the
   `## Contributors` (who had a pull request merged since the last release) and the link to the
   full changelog, and creates a **draft** GitHub release. Don't write these two into
   `CHANGELOG.md`. Who helped without a pull request is added to the draft by hand.
5. **build-windows / build-mac / build-linux** — wheel + PyInstaller exe per OS (Windows also
   runs Inno Setup for the installer; macOS also builds the app bundle and `lncrawl.dmg` with
   `setup_pyi.py --dmg`; Linux also uploads the wheel); artifacts attach to the draft release.
6. **publish-package** — publishes the wheel to PyPI, updates short links, and flips the
   release from draft to published.

## Supporting workflows

- **`lint.yml`** — CI on push/PR touching `lncrawl/**` or dependency files:
  lint (pyright + ruff), wheel build + install smoke test, `sources list`, and
  `dev migrate verify` (schema-drift gate). A live crawl test is opt-in via input/dispatch.
- **`web.yml`** ("Sync Web") — on `repository_dispatch: web-build-updated` from the
  lncrawl-web repo (or manual/`workflow_call`): checks out lncrawl-web's `artifacts` branch
  into `lncrawl/server/web/` and auto-commits to `dev`. That directory is committed build
  output — **never hand-edit it**.

## Changelog & README

- `CHANGELOG.md` sections are curated by hand; the release step extracts the section whose
  heading matches `lncrawl/VERSION` for the release notes. `scripts/changelog_gen.py` is a
  manual maintainer tool that back-fills missing sections from GitHub Releases.
- `README.md` holds the output of `lncrawl -h`. Update it by hand when a command changes.

## Packaging notes

- PyInstaller via `setup_pyi.py`: `--onedir` on Windows, `--onefile` elsewhere. A new
  top-level data dependency may need adding to `gather_data_files`.
- macOS disk image (`build_dmg` in `setup_pyi.py`): a second, windowed PyInstaller run into
  `dist/app/`, because only a windowed build becomes an `.app`. The bundle is signed again after
  `Info.plist` gets its name and version — Apple Silicon will not start one with a broken
  signature. It is not notarized, so Gatekeeper asks on the first open. The app has no console:
  anything it must tell or ask the user goes through `dialog` in `server/desktop/console.py`.
- The Windows folder holds two programs that share every other file: `lncrawl.exe` for the
  commands, and `lncrawlw.exe`, which has no console and only opens the app. `setup_pyi.py`
  writes the spec file and adds the second one to it, since PyInstaller's command line makes
  one program only. The installer's shortcuts point to `lncrawlw.exe`. The wheel has the same
  pair, as a script and a GUI script.
- The desktop app looks for its update in the latest release, by the names `lncrawl.exe`,
  `lncrawl.dmg`, `lncrawl-mac` and `lncrawl-linux` (`_asset_name` in `services/updates.py`). Apps
  that are out there go on looking for these, so **don't rename them**. The tag has to be `vX.Y.Z`.
- Inno Setup (`installer/installer.iss`): the **AppId GUID must never change** — it identifies
  the app for upgrades/uninstalls. Install is per-user (`PrivilegesRequired=lowest`). The
  doubled `{{` in the AppId is Inno's escape for a literal brace — don't "fix" it.
