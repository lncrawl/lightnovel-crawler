#!/usr/bin/env python
import os
from pathlib import Path
import shutil
import sys

IS_WINDOWS = sys.platform == "win32"

# `--dmg` builds the macOS app and its disk image, in place of the single file for the terminal.
BUILD_DMG = "--dmg" in sys.argv[1:]
if BUILD_DMG and sys.platform != "darwin":
    raise SystemExit("--dmg needs macOS")

APP_NAME = "Lightnovel Crawler"
BUNDLE_ID = "com.github.lncrawl"
GUI_EXE_NAME = "lncrawlw"

ROOT = Path(__file__).resolve().parent

# Determine venv directory: use VIRTUAL_ENV if set, otherwise detect based on OS
VENV_DIR = os.getenv("VIRTUAL_ENV")
if VENV_DIR:
    VENV_DIR = Path(VENV_DIR).relative_to(ROOT).as_posix()
elif (ROOT / ".venv-win").exists():
    VENV_DIR = ".venv-win"
elif (ROOT / ".venv-posix").exists():
    VENV_DIR = ".venv-posix"
else:
    VENV_DIR = ".venv"
AVAILABLE_SITE_PACKAGES = list(ROOT.glob(f"{VENV_DIR}/**/site-packages"))
if not AVAILABLE_SITE_PACKAGES:
    raise RuntimeError(f"No site-packages found in {VENV_DIR}")

SITE_PACKAGES = AVAILABLE_SITE_PACKAGES[0]
DIST_DIR = ROOT / "dist"
SPEC_DIR = ROOT / "windows"
BUILD_DIR = SPEC_DIR / "build"
# Apart from the single file, which is `dist/lncrawl` as well.
APP_DIST_DIR = DIST_DIR / "app"


def spec_options():
    """What describes the program, which is all that a spec file is made from."""
    if BUILD_DMG:
        # Only a windowed build is made into an app bundle, and a bundle wants a folder.
        mode = ["--onedir", "--windowed", f"--osx-bundle-identifier={BUNDLE_ID}"]
    else:
        mode = ["--onedir" if IS_WINDOWS else "--onefile"]
    command = [
        str(ROOT / "lncrawl" / "__main__.py"),
        *mode,
        "--name=lncrawl",
        f"--icon={ROOT / 'res' / 'lncrawl.ico'}",
        f"--specpath={SPEC_DIR}",
    ]
    command += gather_packages()
    command += gather_data_files()
    command += gather_hidden_imports()
    command += gather_excluded_modules()
    return command


def build_options():
    return [
        "--clean",
        "--noconfirm",
        f"--distpath={APP_DIST_DIR if BUILD_DMG else DIST_DIR}",
        f"--workpath={BUILD_DIR}",
    ]


def windows_spec() -> Path:
    """Write the spec file with a second program in it, which opens the app without a console.

    `lncrawl.exe` is a console program, as the commands need one, so Windows opens a console
    for it even when it is started from a shortcut. The twin shares every other file with it.
    PyInstaller makes two programs for one folder from a spec file only.
    """
    from PyInstaller.building import makespec  # type: ignore
    from PyInstaller.utils.cliutils.makespec import generate_parser  # type: ignore

    args = generate_parser().parse_args(spec_options())
    spec = Path(makespec.main(args.scriptname, **vars(args)))

    text = spec.read_text(encoding="utf-8")
    start, end = text.find("exe = EXE("), text.find("coll = COLLECT(")
    collect = "coll = COLLECT(\n    exe,\n"
    program = text[start:end]
    twin = (
        program.replace("exe = EXE(", "exew = EXE(")
        .replace("name='lncrawl'", f"name='{GUI_EXE_NAME}'")
        .replace("console=True", "console=False")
    )
    if not 0 <= start < end or text.count(collect) != 1 or twin.count("console=False") != 1:
        raise SystemExit("❌ Build failed: the spec file is not laid out as expected.")
    spec.write_text(
        text.replace(collect, twin + "coll = COLLECT(\n    exe,\n    exew,\n"), encoding="utf-8"
    )
    return spec


def gather_packages():
    packages = [
        "pylsp",
        "translator",
        "curl_cffi",
        # Unconditional, and it has to be. The solver imports websockets lazily per the
        # AppContext contract, so PyInstaller's static analysis never sees it — and a
        # frozen build would ship the solver with no transport, falling back to no
        # solver at all without saying so. Exactly the bug that left curl_cffi out.
        "websockets",
    ]
    return [f"--collect-all={pkg}" for pkg in packages]


def gather_data_files():
    file_map = {
        ROOT / "pyproject.toml": ".",
        ROOT / "lncrawl": "lncrawl",
        ROOT / "sources": "sources",
        SITE_PACKAGES / "wcwidth" / "version.json": "wcwidth",
        SITE_PACKAGES / "text_unidecode" / "data.bin": "text_unidecode",
    }

    results = []
    for src, dst in file_map.items():
        if src.exists():
            results.extend(["--add-data", f"{src.as_posix()}:{dst}"])
    return results


def gather_hidden_imports():
    hidden = [
        "passlib.handlers.argon2",
    ]

    return [f"--hidden-import={module}" for module in hidden]


def gather_excluded_modules():
    exclude = [
        "pip",
        "wheel",
        "ujson",
        "altgraph",
        "macholib",
        "pyinstaller",
        "pkg_resources",
        "pyinstaller-hooks-contrib",
    ]
    return [flag for mod in exclude for flag in ["--exclude-module", mod]]


def package():
    # Cleanup only build artifacts inside the spec dir, not the whole directory
    # (installer.iss and other files in windows/ must be preserved)
    shutil.rmtree(BUILD_DIR, ignore_errors=True)
    for spec_file in SPEC_DIR.glob("*.spec"):
        spec_file.unlink(missing_ok=True)
    SPEC_DIR.mkdir(parents=True, exist_ok=True)

    if IS_WINDOWS:
        command = [str(windows_spec()), *build_options()]
    else:
        command = spec_options() + build_options()

    print("🔧 Running PyInstaller:")
    print(" ".join(command))
    print("-" * 60)

    # Run PyInstaller
    from PyInstaller import __main__ as pyi  # type: ignore

    pyi.run(command)

    # Cleanup temp build dir
    shutil.rmtree(BUILD_DIR, ignore_errors=True)

    if BUILD_DMG:
        print(f"✅ Disk image created: {build_dmg()}")
        return

    # Final output confirmation
    OUTPUT_WIN = DIST_DIR / "lncrawl" / "lncrawl.exe"  # onedir (Windows)
    OUTPUT_POSIX = DIST_DIR / "lncrawl"  # onefile (Mac/Linux)
    if IS_WINDOWS and not OUTPUT_WIN.with_name(f"{GUI_EXE_NAME}.exe").is_file():
        raise SystemExit(f"❌ Build failed: {GUI_EXE_NAME}.exe not found.")
    if OUTPUT_WIN.is_file():
        print(f"✅ Executable created: {OUTPUT_WIN}")
    elif OUTPUT_POSIX.is_file():
        print(f"✅ Executable created: {OUTPUT_POSIX}")
    else:
        print("❌ Build failed: Output not found.")


def build_dmg() -> Path:
    """Name the app, give it its version, and pack it with a link to Applications to drag it on."""
    import plistlib
    import subprocess
    import time

    app = APP_DIST_DIR / f"{APP_NAME}.app"
    shutil.rmtree(app, ignore_errors=True)
    (APP_DIST_DIR / "lncrawl.app").rename(app)
    shutil.rmtree(APP_DIST_DIR / "lncrawl", ignore_errors=True)  # the same files, outside a bundle

    version = (ROOT / "lncrawl" / "VERSION").read_text().strip()
    plist = app / "Contents" / "Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info.update(
        CFBundleName=APP_NAME,
        CFBundleDisplayName=APP_NAME,
        CFBundleVersion=version,
        CFBundleShortVersionString=version,
    )
    plist.write_bytes(plistlib.dumps(info))
    # The signature covers Info.plist, and Apple Silicon refuses to run an app whose
    # signature is broken. PyInstaller signs the same way, without an identity.
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)

    stage = DIST_DIR / "dmg"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    # `ditto` keeps the links inside the bundle, which the signature also covers.
    subprocess.run(["ditto", str(app), str(stage / app.name)], check=True)
    (stage / "Applications").symlink_to("/Applications")

    dmg = DIST_DIR / "lncrawl.dmg"
    command = ["hdiutil", "create", "-volname", APP_NAME, "-srcfolder", str(stage)]
    command += ["-ov", "-format", "UDZO", str(dmg)]
    # It fails with "Resource busy" now and then on a build server.
    for attempt in range(3):
        if subprocess.run(command, check=False).returncode == 0:
            break
        time.sleep(5 * (attempt + 1))
    else:
        raise SystemExit("❌ Build failed: hdiutil could not create the disk image.")
    shutil.rmtree(stage, ignore_errors=True)
    return dmg


if __name__ == "__main__":
    package()
