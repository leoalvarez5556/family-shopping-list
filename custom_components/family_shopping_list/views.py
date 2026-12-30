"""Web addresses for the app and its sync API."""

from http import HTTPStatus
from pathlib import Path
from typing import Any

from aiohttp import web

from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState

from .const import APP_PATH, DOMAIN, MAX_OPS_PER_SYNC, SYNC_PATH
from .shopping_data import InvalidOp, ShoppingData

CONTENT_TYPES = {
    ".css": "text/css",
    ".html": "text/html",
    ".js": "text/javascript",
    ".png": "image/png",
    ".webmanifest": "application/manifest+json",
}
APP_HEADERS = {
    # The app's own service worker does the caching.
    "Cache-Control": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
}


def load_app_files(version: str) -> dict[str, tuple[bytes, str]]:
    """Read the app's files. Blocking, so run it in the executor."""
    files = {}
    for path in (Path(__file__).parent / "app").iterdir():
        if content_type := CONTENT_TYPES.get(path.suffix):
            body = path.read_bytes()
            if path.name in ("app.js", "sw.js"):
                body = body.replace(b"__VERSION__", version.encode())
            files[path.name] = (body, content_type)
    return files


class AppView(HomeAssistantView):
    """Serve the app itself.

    No sign-in is needed here because the browser must load the page before it
    can sign in. These files hold no list data.
    """

    url = f"{APP_PATH}/{{filename}}"
    extra_urls = [f"{APP_PATH}/", APP_PATH]
    name = "family_shopping_list:app"
    requires_auth = False

    def __init__(self, files: dict[str, tuple[bytes, str]]) -> None:
        """Initialize."""
        self._files = files

    async def get(
        self, request: web.Request, filename: str = "index.html"
    ) -> web.Response:
        """Return one of the app's files."""
        if request.path == APP_PATH:
            raise web.HTTPFound(f"{APP_PATH}/")
        if filename not in self._files:
            raise web.HTTPNotFound
        body, content_type = self._files[filename]
        return web.Response(
            body=body,
            content_type=content_type,
            charset=None if content_type == "image/png" else "utf-8",
            headers=APP_HEADERS,
        )


class SyncView(HomeAssistantView):
    """Receive changes from a phone and return the current list."""

    url = SYNC_PATH
    name = "api:family_shopping_list:sync"

    async def post(self, request: web.Request) -> web.Response:
        """Sync one phone."""
        hass = request.app[KEY_HASS]
        entry = next(iter(hass.config_entries.async_entries(DOMAIN)), None)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return self.json_message(
                "Family Shopping List is not running", HTTPStatus.SERVICE_UNAVAILABLE
            )
        data: ShoppingData = entry.runtime_data

        try:
            body: Any = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON", HTTPStatus.BAD_REQUEST)
        ops = body.get("ops") if isinstance(body, dict) else None
        if (
            not isinstance(ops, list)
            or len(ops) > MAX_OPS_PER_SYNC
            or not all(isinstance(op, dict) for op in ops)
        ):
            return self.json_message("Invalid changes", HTTPStatus.BAD_REQUEST)

        user = request[KEY_HASS_USER]
        name = user.name or "Someone"
        try:
            result = await data.async_sync(ops, name)
        except InvalidOp as err:
            return self.json_message(str(err), HTTPStatus.BAD_REQUEST)
        return self.json(
            {**result, "user": name}, headers={"Cache-Control": "no-store"}
        )
