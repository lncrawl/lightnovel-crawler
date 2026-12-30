from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
import logging
from pathlib import Path
import re
import shlex
import shutil
import subprocess
from threading import Event, Thread
from uuid import uuid4

import requests
from urllib3.exceptions import NewConnectionError

from ...assets.images import default_cover_image
from ...context import ctx
from ...dao import Artifact, LanguageCode, Novel, OutputFormat, Volume
from ...exceptions import AbortedException, ServerError, ServerErrors
from ...utils.live_progress import Report, no_report
from ...utils.platforms import NO_WINDOW
from .scope import book_title, single_volume

logger = logging.getLogger(__name__)

__is_available = None

# Longer than the converter allows itself (`CONVERSION_TIMEOUT_SECONDS`, 600 in compose), so that
# it ends the conversion and says why. Once this side gives up first, it converts on for nobody.
__api_timeout = 900

# How often a converter that is busy or restarting is asked, and the wait after the first time.
__api_attempts = 5
__api_retry_wait = 5

# Seconds between two looks at how far a conversion is.
_PROGRESS_INTERVAL = 1.0

# How Calibre says how far it is, such as "34% Running transforms on e-book...".
_PROGRESS = re.compile(r"^(\d{1,3})% (.+)$", re.MULTILINE)

# How much of the end of a failed conversion's output goes into the error message.
_ERROR_LOG_SIZE = 5000

# Filesystem-path flags rejected by the ebook-convert-api service.
_BLOCKED_FLAGS = {
    "cover",
    "debug-pipeline",
    "extract-to",
    "transform-css-rules",
}

# An ordered conversion option: (flag, value). A `None` value means a boolean flag.
Option = tuple[str, str | None]


@cache
def __calibre_exe_path() -> Path | None:
    command = ctx.config.calibre.command
    exe_path = shutil.which(command)
    if not exe_path:
        return None
    path = Path(exe_path)
    if path.is_file():
        return path
    return path


def is_calibre_available() -> bool:
    """Whether any conversion backend (API service or local Calibre) is usable."""
    if ctx.config.calibre.api_enabled:
        return True
    return __calibre_exe_path() is not None


def __parse_option_string(value: str) -> list[Option]:
    """Parse a command-line option string into ordered (flag, value) pairs."""
    tokens = shlex.split(value)
    options: list[Option] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token.startswith("--"):
            continue
        flag = token[2:]
        if index < len(tokens) and not tokens[index].startswith("-"):
            options.append((flag, tokens[index]))
            index += 1
        else:
            options.append((flag, None))
    return options


def __build_options(artifact: Artifact, novel: Novel, volume: Volume | None) -> list[Option]:
    """Build the ordered conversion options shared by both backends."""
    options: list[Option] = []
    options += [
        ("enable-heuristics", None),
        ("no-chapters-in-toc", None),
        ("unsmarten-punctuation", None),
        ("disable-renumber-headings", None),
    ]
    options += [
        ("title", book_title(novel, volume)),
        ("authors", novel.authors or "Unknown"),
        ("tags", ",".join(novel.tags)),
        ("series", novel.title),
        ("publisher", novel.url),
        ("book-producer", "Lightnovel Crawler"),
    ]
    if volume:
        options += [("series-index", str(volume.serial))]
    language = artifact.language or novel.language
    if language:
        options += [("language", language)]
    if artifact.format == OutputFormat.pdf:
        options += [
            ("paper-size", "letter"),
            ("pdf-page-numbers", None),
            ("pdf-hyphenate", None),
            (
                "pdf-header-template",
                '<p style="text-align:center; color:#555; font-size:0.9em">'
                "⦗ _TITLE_ &mdash; _SECTION_ ⦘</p>",
            ),
        ]
    return options


def __to_cli_args(options: list[Option]) -> list[str]:
    """Render options as `ebook-convert` command-line arguments."""
    args: list[str] = []
    for flag, value in options:
        args.append(f"--{flag}")
        if value is not None:
            args.append(value)
    return args


def __ebook_convert(
    epub_file: Path,
    tmp_file: Path,
    cli_args: list,
    signal: Event,
    report: Report,
) -> None:
    """
    Calls `ebook-convert` with given args
    Visit https://manual.calibre-ebook.com/generated/en/ebook-convert.html for argument list.
    """
    exe_path = __calibre_exe_path()
    if not exe_path:
        raise ServerErrors.calibre_exe_not_found.with_extra(exe_path)

    cmd = [exe_path.as_posix(), epub_file, tmp_file] + cli_args
    cmd = list(map(str, cmd))
    logger.info(shlex.join(cmd))  # type: ignore
    # Into a file, because it stops and waits forever once a pipe that nobody reads is full.
    log_file = tmp_file.with_name("ebook-convert.log")
    with (
        log_file.open("wb") as output,
        subprocess.Popen(cmd, stdout=output, stderr=subprocess.STDOUT, **NO_WINDOW) as p,
    ):
        polls = 0
        while p.poll() is None:
            if signal.is_set():
                p.terminate()
                p.kill()
                raise AbortedException()
            signal.wait(0.1)
            polls += 1
            if polls % 10 == 0 and (found := _PROGRESS.findall(__log_tail(log_file))):
                report(int(found[-1][0]), found[-1][1].strip())
        if p.returncode != 0:
            msg = __log_tail(log_file) or f"exit code {p.returncode}"
            raise ServerErrors.ebook_convert_error.with_extra(msg)


def __log_tail(log_file: Path) -> str:
    """The end of the output. Opened anew, as the converter writes where its own handle points."""
    with log_file.open("rb") as fp:
        fp.seek(max(0, log_file.stat().st_size - _ERROR_LOG_SIZE))
        return fp.read().decode(errors="replace").replace("\r\n", "\n").strip()


def __to_form_fields(options: list[Option]) -> dict:
    """Render options as ebook-convert-api form fields."""
    data: dict = {}
    for flag, value in options:
        if flag in _BLOCKED_FLAGS:
            continue
        name = flag.replace("-", "_")
        if value is None:
            data[name] = "true"
        else:
            data[name] = value
    return data


@contextmanager
def __watch_api(progress_id: str, report: Report) -> Iterator[None]:
    """Report how far the service is with a conversion while the body runs.

    A service from before it could tell answers 404, which leaves the progress as it is.
    """
    url = f"{ctx.config.calibre.api_url}/progress/{progress_id}"
    done = Event()

    def watch() -> None:
        while not done.wait(_PROGRESS_INTERVAL):
            try:
                resp = requests.get(url, timeout=5)
                if resp.ok:
                    data = resp.json()
                    report(int(data["percent"]), str(data["message"]) or "Starting the converter")
            except Exception as e:
                logger.debug(f"No progress from {url}: {e!r}")

    Thread(target=watch, name="CalibreProgress", daemon=True).start()
    try:
        yield
    finally:
        done.set()


def __post_to_api(
    epub_file: Path,
    cover_file: Path,
    fields: dict,
    report: Report,
) -> requests.Response:
    report(0, "Sending the book to the converter")
    progress_id = uuid4().hex
    with (
        open(epub_file, "rb") as fp,
        open(cover_file, "rb") as cp,
        __watch_api(progress_id, report),
    ):
        return requests.post(
            f"{ctx.config.calibre.api_url}/convert",
            params={"progress_id": progress_id},
            data=fields,
            files={
                "file": (epub_file.name, fp),
                "cover": (cover_file.name, cp),
            },
            timeout=(10, __api_timeout),
        )


def __convert_via_api(
    epub_file: Path,
    tmp_file: Path,
    cover_file: Path,
    fields: dict,
    signal: Event,
    report: Report,
) -> None:
    """Convert the EPUB using the remote ebook-convert-api service.

    Not through `ctx.http`, which sends a request again after any timeout. A book that takes too
    long would be converted from the start five times over, and keep the service busy for an hour.
    Only a service that did not take the book is asked again: one that is busy or restarting.
    """
    for attempt in range(1, __api_attempts):
        if signal.is_set():
            raise AbortedException()
        try:
            resp = __post_to_api(epub_file, cover_file, fields, report)
            if resp.status_code != 503:
                break
        except requests.ConnectionError as e:
            if not __was_unreachable(e):
                raise
        report(0, "The converter is busy or restarting, trying again soon")
        signal.wait(__api_retry_wait * 2 ** (attempt - 1))
    else:
        if signal.is_set():
            raise AbortedException()
        resp = __post_to_api(epub_file, cover_file, fields, report)

    if not resp.ok:
        # The body carries the API's reason (e.g. which form field failed a
        # 422 validation) — surface it instead of a bare status code.
        logger.warning(f"calibre-api {resp.status_code} for {resp.url}: {resp.text}")
        raise ServerErrors.ebook_convert_error.with_extra(__api_reason(resp))
    tmp_file.write_bytes(resp.content)


def __was_unreachable(error: requests.ConnectionError) -> bool:
    """Whether the service never got the request, and did not just die while working on it."""
    if isinstance(error, requests.ConnectTimeout):
        return True
    reason = getattr(error.args[0] if error.args else None, "reason", None)
    return isinstance(reason, NewConnectionError)


def __api_reason(resp: requests.Response) -> str:
    try:
        reason = resp.json()["detail"]
    except Exception:
        reason = resp.text
    return str(reason).strip()[-_ERROR_LOG_SIZE:] or f"HTTP {resp.status_code}"


def convert_epub(
    working_dir: Path,
    artifact: Artifact,
    signal=Event(),
    epub: Artifact | None = None,
    report: Report = no_report,
) -> None:
    out_file = ctx.files.resolve(artifact.output_file)
    tmp_file = working_dir / out_file.name
    if not epub:
        raise ServerErrors.no_epub_file

    language = LanguageCode(artifact.language) if artifact.language else None
    novel = ctx.novels.get(artifact.novel_id, language)
    epub_file = ctx.files.resolve(epub.output_file)

    cfg = ctx.config.calibre
    if not is_calibre_available():
        raise ServerErrors.calibre_exe_not_found

    tmp_file.parent.mkdir(parents=True, exist_ok=True)
    logger.info(f'Converting "{epub_file.name}" to "{out_file.name}"')

    options = __build_options(artifact, novel, single_volume(artifact, language))
    if novel.cover_available:
        cover_file = ctx.files.resolve(novel.cover_file)
    else:
        cover_file = default_cover_image()

    converted = False
    if cfg.api_enabled:
        try:
            fields = __to_form_fields(options)
            fields["output_format"] = str(artifact.format)
            __convert_via_api(epub_file, tmp_file, cover_file, fields, signal, report)
            converted = tmp_file.is_file()
        except AbortedException:
            raise
        except Exception as e:
            logger.warning(f"calibre-api conversion failed. {e!r}", exc_info=ctx.logger.is_debug)
            # Without a Calibre to fall back to, the reason to show is the one of the service.
            if not cfg.api_fallback_to_local or not __calibre_exe_path():
                if isinstance(e, ServerError):
                    raise
                raise ServerErrors.ebook_convert_error.with_extra(e) from e

    if not converted:
        args = __to_cli_args(options)
        args += ["--cover", cover_file.as_posix()]
        __ebook_convert(epub_file, tmp_file, args, signal=signal, report=report)
        converted = tmp_file.is_file()

    if not converted:
        raise ServerErrors.failed_creating_artifact

    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.unlink(True)
    shutil.move(str(tmp_file), str(out_file))
    logger.info("Created: %s", out_file.name)
