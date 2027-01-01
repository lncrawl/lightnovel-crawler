"""The desktop app: the server in a thread, and a browser window of its own to show it.

- `launcher`: the steps of a start, in order. `start` is the one thing others call.
- `server`: the server thread, and the address that signs the window in.
- `window`: the browser window, which opens on a loading page before the server is up.
- `logs`: what the app logs while it starts, which the loading page shows.
- `console`: what is printed, the console window on Windows, and the dialogs without one.
- `middleware`: what keeps the server to that window. `lncrawl server` does not use it.
"""

from .launcher import start

__all__ = ["start"]
