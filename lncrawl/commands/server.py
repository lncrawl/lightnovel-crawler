from __future__ import annotations

import os
from typing import Annotated

import typer

from ..context import ctx

app = typer.Typer()


@app.command(help="Run web server.")
def server(
    host: Annotated[str, typer.Option("-h", "--host", help="Server host")] = "0.0.0.0",
    port: Annotated[int, typer.Option("-p", "--port", help="Server port")] = 8181,
    watch: Annotated[bool, typer.Option("-w", "--watch", help="Run server in watch mode")] = False,
    # It has no effect, and is taken for the scripts that still give it
    workers: Annotated[int, typer.Option("-n", "--worker", hidden=True)] = 1,
):
    import uvicorn

    if watch:
        uvicorn.run(
            "lncrawl.server.app:app",
            reload=True,
            port=port,
            host=host,
            access_log=ctx.logger.is_debug,
            log_level=ctx.logger.level or "error",
            use_colors=os.getenv("NO_COLOR") != "1",
        )
    else:
        # The app does it as it starts, but a failure there is a traceback in the log of
        # uvicorn. Here it ends the command with its reason.
        ctx.setup(wait_for_sync=False)

        # Not before: it takes the folder of the files as it is imported, and after a failure
        # the user can choose another profile.
        from ..server.app import app as server

        uvicorn.run(
            server,
            port=port,
            host=host,
            access_log=ctx.logger.is_debug,
            log_level=ctx.logger.level or "error",
            use_colors=os.getenv("NO_COLOR") != "1",
        )
