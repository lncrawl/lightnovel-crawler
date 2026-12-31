import typer

from ..assets.version import get_version

app = typer.Typer()


@app.command(help="Show current version.")
def version():
    from ..config import AppConfig

    typer.echo(f"{AppConfig.name} v{get_version()}")
