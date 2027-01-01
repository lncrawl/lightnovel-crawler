import asyncio
from pathlib import Path
from urllib.parse import quote, unquote

from starlette.requests import Request
from starlette.staticfiles import StaticFiles

from ...context import ctx
from ...dao import ActivityType, User
from ...exceptions import ServerError, ServerErrors
from ...services.accounts.user_tokens import URL_TOKEN_STATIC

_WHITELIST = frozenset(["novels", "sources"])


def _is_public_file(file_path: str) -> bool:
    """Whether the path names an existing file inside one of the whitelisted folders.

    The path is resolved first. Reading only its first part would accept
    `novels/../config.json`, which holds the passwords and the token secret.
    """
    folder = file_path.split("/")[0]
    if folder not in _WHITELIST:
        return False
    try:
        file = ctx.files.resolve(file_path).resolve()
        return file.is_relative_to(ctx.files.resolve(folder).resolve()) and file.is_file()
    except (OSError, ValueError):
        return False  # such as a name that is too long or holds a null byte


def _user_of(token: str) -> User:
    """Whose token this is. The web app sends one that opens only these files.

    A login token is still taken, for a script that downloads with one and for a web app
    older than the server. It is the one in an address that gives the account away, and
    the web app no longer puts it there.
    """
    try:
        return ctx.users.verify_url_token(token, URL_TOKEN_STATIC)
    except ServerError:
        return ctx.users.verify_token(token, [])


class StaticFilesGuard:
    def __init__(self, app, prefix: str = "/static") -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = unquote(scope["path"])
        if not path.startswith(self.prefix):
            await self.app(scope, receive, send)
            return

        file_path = path[len(self.prefix) + 1 :]
        if not _is_public_file(file_path):
            await ServerErrors.no_such_file.to_response()(scope, receive, send)
            return

        # Propagate decoded path so StaticFiles finds the file (handles Unicode filenames)
        scope["path"] = path

        token = Request(scope, receive).query_params.get("token")
        if not token:
            await ServerErrors.forbidden.to_response()(scope, receive, send)
            return

        loop = asyncio.get_event_loop()
        try:
            user = await loop.run_in_executor(None, _user_of, token)
        except ServerError as e:
            # the exception handlers of the app do not cover its middleware
            await e.to_response()(scope, receive, send)
            return
        if not user.is_active:
            await ServerErrors.inactive_user.to_response()(scope, receive, send)
            return

        scope["user"] = user
        await self.app(scope, receive, send)


class CustomStaticFiles(StaticFiles):
    def __init__(self) -> None:
        super().__init__(directory=ctx.config.app.app_dir)

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        user = scope["user"]

        if resp.status_code >= 400:
            return resp

        if "/artifacts/" in path:
            filename = Path(path).name
            ctx.activity.record(user.id, ActivityType.ARTIFACT, path)

            # RFC 5987: ASCII fallback + UTF-8 for non-ASCII filenames
            ascii_fallback = filename.encode("ascii", "replace").decode("ascii")
            utf8_encoded = quote(filename, safe="", encoding="utf-8")
            resp.headers["content-disposition"] = (
                f"inline; filename=\"{ascii_fallback}\"; filename*=UTF-8''{utf8_encoded}"
            )

            if path.endswith(".epub"):
                resp.media_type = "application/epub+zip"
                resp.headers["content-type"] = "application/epub+zip"

        return resp
