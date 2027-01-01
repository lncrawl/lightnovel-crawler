from __future__ import annotations

from itertools import chain
import logging

from rich import print
from rich.markup import escape
import typer

from ...context import ctx
from ...enums import OutputFormat
from .app import app

logger = logging.getLogger(__name__)


def _failures_by_reason(failed: dict[str, str]) -> list[tuple[str, list[int]]]:
    """Chapter numbers whose errors share the first line, the most common one first.

    With the whole error of the first of them, as what to do about it comes after that line.
    """
    ids = list(failed)
    groups: dict[str, tuple[str, list[int]]] = {}
    # In batches, because SQLite limits how many ids one query may name.
    for chapter in chain.from_iterable(
        ctx.chapters.get_many(ids[i : i + 500]) for i in range(0, len(ids), 500)
    ):
        # Most messages name the address, which would put every chapter in a group of its own.
        first, *more = failed[chapter.id].replace(chapter.url, "").strip().split("\n")
        first = first.rstrip(" :")
        reason = "\n  ".join([first, *more])
        groups.setdefault(first, (reason, []))[1].append(chapter.serial)
    return sorted(groups.values(), key=lambda item: (-len(item[1]), min(item[1])))


def _as_ranges(numbers: list[int], limit: int = 5) -> str:
    """`1-3, 7` for 1, 2, 3 and 7, cut short after *limit* ranges."""
    ranges: list[list[int]] = []
    for number in sorted(numbers):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    text = ", ".join(f"{a}" if a == b else f"{a}-{b}" for a, b in ranges[:limit])
    return f"{text} and more" if len(ranges) > limit else text


@app.command(help="Crawl from novel page URL.")
def crawl(
    non_interactive: bool = typer.Option(
        False,
        "--noin",
        help="Disable interactive mode",
    ),
    range_all: bool | None = typer.Option(
        None, "--all", is_flag=True, help="Download all chapters"
    ),
    range_first: int | None = typer.Option(
        None, "--first", min=1, metavar="N", help="Download first few chapters"
    ),
    range_last: int | None = typer.Option(
        None,
        "--last",
        min=1,
        metavar="N",
        help="Download latest few chapters",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        "--missing",
        help="Download only chapters that have not been downloaded yet",
    ),
    refresh: bool = typer.Option(
        False,
        "--refresh",
        help="Re-download selected chapters even if they are already available",
    ),
    rate_limit: float | None = typer.Option(
        None,
        "--rate-limit",
        min=0.01,
        metavar="N",
        help="Limit crawler tasks to N requests per second for this run",
    ),
    formats: list[OutputFormat] = typer.Option(
        [],
        "-f",
        "--format",
        show_choices=True,
        help="Output formats",
    ),
    username: str | None = typer.Option(
        None,
        "--user",
        help="Username/Email",
    ),
    password: str | None = typer.Option(
        None,
        "--pass",
        help="Password/Token",
    ),
    url: str = typer.Argument(
        default=None,
        help="Novel details page URL.",
    ),
):
    from rich.console import Console
    from rich.panel import Panel

    from ...dao import Artifact
    from ...exceptions import ServerError
    from ...services.network.diagnosis import explain
    from ...utils.file_tools import format_size, open_folder
    from .prompts import (
        prompt_format_selection,
        prompt_login_details,
        prompt_open_artifact_folder,
        prompt_range_selection,
        prompt_url,
    )

    console = Console()

    if resume and refresh:
        print("[red]Cannot use --resume and --refresh together[/red]")
        raise typer.Exit(1)

    # setup context
    ctx.setup()

    # ensure url
    if not url and not non_interactive:
        url = prompt_url()
    if not url:
        print("[red]Please enter a novel page URL[/red]")
        raise typer.Exit(1)

    # init crawler
    try:
        crawler = ctx.sources.init_crawler(url)
        if rate_limit:
            ctx.scraper.set_rate_limit(url, rate_limit)
        can_login = getattr(crawler, "can_login", False)
    except ServerError as e:
        console.print(e.plain(), style="red", markup=False)
        raise typer.Exit(1) from e

    # get login details
    if can_login:
        if not (username and password) and not non_interactive:
            username, password = prompt_login_details()
        if username and password:
            crawler.login(username, password)

    # fetch novel details
    with console.status("Fetching novel details..."):
        user = ctx.users.get_admin()
        try:
            novel = ctx.crawler.fetch_novel(user.id, url, custom=crawler)
        except Exception as e:
            reason = explain(e, advise=ctx.scraper.advice)
            if not reason:
                raise
            console.print(reason, style="red", markup=False)
            raise typer.Exit(1) from e
    print(
        Panel(
            "\n".join(
                filter(
                    None,
                    [
                        f"[cyan]{escape(novel.url)}[/cyan]",
                        f"[yellow][b]{escape(novel.title)}[/b][/yellow]",
                        f"[green]{escape(novel.authors)}[/green]" if novel.authors else None,
                        f"[i]{novel.volume_count} volumes, {novel.chapter_count} chapters[/i]",
                    ],
                )
            )
        )
    )

    if novel.chapter_count == 0:
        print("[red]No chapters to download[/red]")
        raise typer.Exit(1)

    # select chapters to download
    chapters: list[str] = []
    if not non_interactive and all(
        [
            range_all is None,
            range_first is None,
            range_last is None,
        ]
    ):
        chapters = prompt_range_selection(novel)
    else:
        chapters = ctx.chapters.list_ids(
            novel_id=novel.id,
            is_crawled=False if resume else None,
            descending=bool(range_last),
            limit=range_last or range_first,
        )
    if not chapters:
        if resume:
            print("[green]All selected chapters are already downloaded[/green]")
            return
        print("[red]No chapters to download[/red]")
        raise typer.Exit(1)

    # select formats to bind
    if not formats:
        if non_interactive:
            formats = list(ctx.binder.available_formats)
        else:
            formats = prompt_format_selection()

    def has_failed(future) -> bool:
        return future.done() and not future.cancelled() and future.exception() is not None

    # download chapters
    chapter_futures = {
        crawler.taskman.submit_task(
            ctx.crawler.fetch_chapter,
            user.id,
            chapter_id,
            custom=crawler,
            refresh=refresh,
        ): chapter_id
        for chapter_id in sorted(set(chapters))
    }
    chapter_image_ids = []
    for chapter in crawler.taskman.resolve(chapter_futures, desc="Chapters", unit=" c"):
        if not chapter:
            continue
        chapter_image_ids += ctx.images.list_ids(chapter_id=chapter.id)

    failed_chapters = {
        chapter_id: explain(error, advise=ctx.scraper.advice) or str(error) or type(error).__name__
        for future, chapter_id in chapter_futures.items()
        if has_failed(future) and (error := future.exception())
    }
    if failed_chapters:
        print(f"[red]{len(failed_chapters)} chapter(s) failed to download[/red]")
        for reason, serials in _failures_by_reason(failed_chapters)[:10]:
            console.print(f"- Chapter {_as_ranges(serials)}: {reason}", style="red", markup=False)

    # download chapter images
    image_futures = {
        crawler.taskman.submit_task(
            ctx.crawler.fetch_image,
            user.id,
            image_id,
            custom=crawler,
            refresh=refresh,
        ): image_id
        for image_id in sorted(set(chapter_image_ids))
    }
    crawler.taskman.resolve_futures(
        image_futures,
        desc="Images",
        unit=" img",
    )
    failed_images = [image_id for future, image_id in image_futures.items() if has_failed(future)]
    if failed_images:
        print(f"[red]{len(failed_images)} image(s) failed to download[/red]")

    # create artifacts
    format_set = set(formats)
    if OutputFormat.epub in format_set or (format_set & ctx.binder.depends_on_epub):
        format_set -= {OutputFormat.epub}
        formats = [OutputFormat.epub] + list(format_set)
    else:
        formats = list(format_set)

    artifacts: dict[OutputFormat, Artifact] = {}
    for fmt in formats:
        try:
            with console.status(f"Generating {fmt}...") as status:
                artifact = ctx.binder.make_artifact(
                    novel.id,
                    novel.title,
                    format=fmt,
                    user_id=user.id,
                    epub=artifacts.get(OutputFormat.epub),
                    report=lambda percent, message, fmt=fmt, status=status: status.update(
                        f"Generating {fmt}... {percent}% {escape(message)}"
                    ),
                )
        except ServerError as e:
            console.print(f"Failed to generate {fmt}: {e.format()}", style="red", markup=False)
            continue
        if artifact.is_available:
            artifacts[fmt] = artifact
            file = ctx.files.resolve(artifact.output_file)
            size = format_size(artifact.file_size or 0)
            print(f"[b]{fmt}[/b] ({size}): [cyan]{escape(str(file))}[/cyan]")
        else:
            print(f"[red]Failed to generate [b]{fmt.value}[/b][/red]")

    if not non_interactive and prompt_open_artifact_folder():
        cover_file = ctx.files.resolve(novel.cover_file)
        open_folder(cover_file.parent / "artifacts")
