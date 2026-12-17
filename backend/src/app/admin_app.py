"""Admin console: a second web application, on its own port, for the server administrator.

It is a different door from the app on purpose: its own port (published only on the local network, never behind the public proxy),
its own cookie, its own interface (made for a computer) and only the administrator's routes. The administrator owns no cars: here they
manage manager accounts, limits and the server's settings, and see counts and health but never a manager's data.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Optional

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import __version__, build_commit, extensions, i18n
from app.api.errors import install_error_handlers
from app.api.routes_admin import router as admin_router
from app.api.routes_admin_auth import router as admin_auth_router
from app.api.routes_admin_catalog import router as admin_catalog_router
from app.api.routes_server import router as server_router
from app.api.routes_settings import router as settings_router
from app.config import settings
from app.paths import frontend_dir
from app.security.auth import require_admin, verify_origin

_LOGGER = logging.getLogger("app.admin")


# Content Security Policy of the console, at least as strict as the app's (main.py, _PAGE_CSP): only its own scripts, styles, fonts
# and pictures, no plug-ins, no `<base>` (a slipped-in one would send every relative address elsewhere), forms only to itself, no
# frames either way. It used to lack `object-src`, `base-uri` and `form-action`, which `default-src` does not cover (security audit
# of 27-11-2026, E11). The console needs no map tiles, no WebSocket and no blob: pictures, so it allows none. API answers are data.
ADMIN_PAGE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; connect-src 'self'; "
                  "frame-src 'none'; worker-src 'none'; manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
                  "frame-ancestors 'none'")
ADMIN_API_CSP = "default-src 'none'; frame-ancestors 'none'"


def create_admin_app() -> FastAPI:
    app = FastAPI(title="EVbro Admin", docs_url=None, redoc_url=None, openapi_url=None)
    install_error_handlers(app)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        i18n.set_language(i18n.pick(request.cookies, request.headers.get("accept-language")))     # same cookie as the app
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        is_api = request.url.path.startswith("/api/")
        response.headers.setdefault("Content-Security-Policy", ADMIN_API_CSP if is_api else ADMIN_PAGE_CSP)
        if is_api:
            response.headers["Cache-Control"] = "no-store"
        return response

    api = APIRouter(prefix="/api")
    api.include_router(admin_auth_router, dependencies=[Depends(verify_origin)])
    protected = APIRouter(dependencies=[Depends(verify_origin), Depends(require_admin)])
    protected.include_router(admin_router)
    protected.include_router(admin_catalog_router)            # the review of this server's own catalogue
    protected.include_router(settings_router)
    protected.include_router(server_router)
    extra = extensions.discover()                      # app/extensions: this installation's own additions (none in the public repo)
    for ext in extra:
        if ext.admin_router is not None:
            protected.include_router(ext.admin_router)
            _LOGGER.info("Admin console extension loaded: %s", ext.name)
    api.include_router(protected)
    app.include_router(api)

    root = os.path.join(frontend_dir(), "admin")
    if os.path.isdir(os.path.join(root, "assets")):
        app.mount("/assets", StaticFiles(directory=os.path.join(root, "assets")), name="admin-assets")
    static_dir = os.path.join(frontend_dir(), "static")
    if os.path.isdir(static_dir):
        app.mount("/static", StaticFiles(directory=static_dir), name="static")       # the console reuses core/i18n.js and the icons

    scripts = {f"{ext.name}.js": ext.script_path for ext in extra if ext.script_path}

    @app.get("/ext/{name}", include_in_schema=False)
    async def extension_script(name: str):
        path = scripts.get(name)
        if path is None:
            return HTMLResponse("", status_code=404)
        return FileResponse(path, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    async def index():
        """The console page in the language of the request: `<html lang>` and the web dictionary inlined, like the app (docs/i18n.md)."""
        lang = i18n.get_language()
        with open(os.path.join(root, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        html = html.replace('<html lang="es">', f'<html lang="{lang}">', 1).replace(
            "</head>", f'  <script type="application/json" id="i18nData">{i18n.page_dictionary_json(lang)}</script>\n'
                       '  <script src="/static/js/core/i18n.js"></script>\n</head>', 1)
        # The build in every asset's address: a browser that kept yesterday's admin.js would mix it with today's page (25-11-2026)
        stamp = re.sub(r"[^\w.]", "", build_commit() or __version__)[:24]      # only a cache key; «+» in a query string is a space
        html = html.replace('src="/assets/admin.js"', f'src="/assets/admin.js?v={stamp}"', 1).replace(
            'href="/assets/admin.css"', f'href="/assets/admin.css?v={stamp}"', 1)
        if scripts:                                    # after the console's own script, so they can use its helpers
            tags = "".join(f'<script src="/ext/{name}?v={stamp}"></script>\n' for name in scripts)
            html = html.replace("</body>", tags + "</body>", 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    return app


admin_app = create_admin_app()


class AdminConsole:
    """Runs the admin app inside this process (same database, same event loop) on `ADMIN_BIND:ADMIN_PORT`."""

    def __init__(self) -> None:
        self._server: Optional[uvicorn.Server] = None
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        if not settings.ADMIN_PORT:
            _LOGGER.info("Admin console disabled (ADMIN_PORT=0).")
            return
        # No logging settings of its own: uvicorn applies them to the process's loggers, not to this server, so `access_log=False`
        # and `log_level="warning"` here emptied the main app's access log and raised its level (operations audit B3). The
        # console's requests share the access log with the app's.
        config = uvicorn.Config(admin_app, host=settings.ADMIN_BIND, port=settings.ADMIN_PORT, log_config=None, log_level=None,
                                access_log=True, proxy_headers=False)
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None          # the main server owns the signals
        self._task = asyncio.create_task(self._serve(self._server))
        # A port it cannot take used to end its task with `SystemExit`, which asyncio lets out of the event loop: the whole app
        # stopped (operations audit A4). Now it is an ordinary failure of this piece, retried later (services/startup_pieces.py).
        for _ in range(100):
            if self._server.started or self._task.done():
                break
            await asyncio.sleep(0.05)
        if self._task.done():
            self._task.result()                                       # raises the reason it did not start
        _LOGGER.info("Admin console at %s:%s (local network only: do not publish it on the proxy).", settings.ADMIN_BIND, settings.ADMIN_PORT)

    @staticmethod
    async def _serve(server: uvicorn.Server) -> None:
        try:
            await server.serve()
        except SystemExit as exc:                                     # uvicorn's way of saying it could not bind the port
            raise RuntimeError(f"the admin console could not start on {settings.ADMIN_BIND}:{settings.ADMIN_PORT} (see the line above)") from exc

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except (asyncio.TimeoutError, Exception):         # noqa: BLE001 — stopping must not fail
                self._task.cancel()
