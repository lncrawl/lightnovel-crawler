from pathlib import Path

from rich import print
from rich.markup import escape
import typer

from ..context import ctx

app = typer.Typer()


@app.command(
    "import",
    help="Bring in novels that version 3 saved in a folder, without downloading them again.",
)
def import_old(
    folder: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        help="The old output folder, such as `Lightnovels`, or the folder of one novel.",
    ),
):
    from ..services.content.old_library import find_novel_folders, import_library

    ctx.setup(sync_remote_index=False)

    total = len(find_novel_folders(folder))
    if not total:
        print(
            f"[red]No novel found in {escape(str(folder))}. A novel folder has a meta.json.[/red]"
        )
        raise typer.Exit(1)

    novels = chapters = 0
    for result in import_library(folder):
        name = escape(result.title or str(result.folder))
        if result.skipped:
            print(f"[yellow]Skipped[/yellow] {name}: {escape(result.skipped)}")
            continue
        novels += 1
        chapters += result.imported
        state = "added" if result.is_new else "already here"
        print(
            f"[green]Imported[/green] {name} ({state}): "
            f"{result.imported} of {result.chapters} chapters, {result.images} pictures"
        )
        for note in result.notes:
            print(f"  [yellow]{escape(note)}[/yellow]")

    print(f"\n{novels} of {total} novels, {chapters} chapters with their text.")
