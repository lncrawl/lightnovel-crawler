import logging
import os
from pathlib import Path
from typing import Annotated

import typer

from .commands.config import app as config
from .commands.crawl import app as crawl
from .commands.dev import app as dev
from .commands.importer import app as importer
from .commands.profile import app as profile
from .commands.search import app as search
from .commands.server import app as server
from .commands.sources import app as sources
from .commands.version import app as version
from .context import ctx

logger = logging.getLogger(__name__)

# They have to work when the profile or its settings do not. The desktop app loads the settings
# once its profile is chosen, and shows what is wrong in its window.
_WITHOUT_SETTINGS = frozenset({"app", "profile", "version"})

# Define typer
app = typer.Typer(
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
    no_args_is_help=True,
    pretty_exceptions_short=True,
    pretty_exceptions_enable=True,
    pretty_exceptions_show_locals=False,
)

# Register subcommands
app.add_typer(version)
app.add_typer(dev, name="dev")
app.add_typer(config, name="config")
app.add_typer(profile, name="profile")
app.add_typer(sources, name="sources")
app.add_typer(crawl)
app.add_typer(search)
app.add_typer(importer)
app.add_typer(server)


# Define main command
@app.callback()
def main(
    context: typer.Context,
    log_level: Annotated[
        int,
        typer.Option(
            "--verbose",
            "-l",
            help="Log levels: -l = warn, -ll = info, -lll = debug",
            show_default=False,
            count=True,
            metavar="",
        ),
    ] = 0,
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="Config file",
            show_default=False,
            file_okay=True,
        ),
    ] = None,
):
    # set context object
    context.obj = ctx
    context.call_on_close(ctx.destroy)

    # setup logger
    os.environ["LNCRAWL_LOG_LEVEL"] = str(log_level)
    ctx.logger.setup()

    # load config
    if config:
        os.environ["LNCRAWL_CONFIG"] = str(config)
    if context.invoked_subcommand not in _WITHOUT_SETTINGS:
        ctx.config.load()


@app.command("app", help="Launches the web application.")
def start_app():
    from .server.desktop import start

    start()
