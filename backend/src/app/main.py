"""Main entry point of the EVbro application."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import signal
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import FileSystemLoader
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

from app import __version__, extensions, i18n
from app.admin_app import AdminConsole
from app.api import api_router, request_timing
from app.api.errors import install_error_handlers
from app.config import get_data_dir, settings
from app.db.session import init_db
from app.logging_setup import formatter as log_formatter
from app.logging_setup import install_error_counter, install_file_logging, mask_vins
from app.page_source import page_files
from app.paths import frontend_dir
from app.security import body_limit, offline
from app.security.auth import announce_setup_if_needed
from app.services import session_store, startup_gate, startup_pieces
from app.services.poller import VehiclePoller
from app.services.traccar import TraccarHub
from app.services.usage_reports import TelemetryService

# Every file the app creates (tokens, invoices, encryption key) is private to the user running it.
os.umask(0o077)

# Logging setup (times in UTC, and the line says so: logging_setup.py)
_console_log = logging.StreamHandler()
_console_log.setFormatter(log_formatter())
logging.basicConfig(level=logging.DEBUG if settings.DEBUG else logging.INFO, handlers=[_console_log])
_LOGGER = logging.getLogger("app")
# A request slower than this leaves a line in the log with its method, route and time (operations audit A8)
SLOW_REQUEST_S = 3.0
ICON_CACHE_S = 24 * 3600              # /static/icons/ (performance audit A4b)
# urllib3 writes every request line at DEBUG, query string included: the Ebro login sends the account's phone and the refresh token
# there (core/ebro_login.py). DEBUG is for EVbro's own messages, never for those.
logging.getLogger("urllib3").setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle: startup and shutdown."""
    # 0. a copy of the log in the data volume: Docker's goes away with the container on every deploy (logging_setup.py)
    install_file_logging(get_data_dir())
    install_error_counter()                             # «errors in 24 h», for the console of an installation that shows them
    _LOGGER.info("Arrancando EVbro Server...")
    if settings.OFFLINE_MODE:
        offline.require_stdlib_loop()                   # uvloop would go past the guard (security/offline.py)

    # 1. initialise the database schema
    try:
        await init_db()
    except Exception as e:
        # Fatal on purpose: running on an old schema looks alive but breaks every new feature quietly (2026-10-30, a rolled-back
        # migration left the app up for minutes). Docker restarts the container and the health check shows it red.
        _LOGGER.error(f"Error initialising the database: {e}")
        raise RuntimeError(f"La base de datos no se pudo migrar: {e}") from e

    # 1b. if there is no user yet, explain in the log how to create one
    try:
        await announce_setup_if_needed()
    except Exception as e:                          # noqa: BLE001 — logged; start-up goes on
        _LOGGER.error(f"Could not check the initial user: {e}")

    # 1c. the database password of deploy/docker-compose.yml's fallback: the database is not published outside Docker's network,
    # but it is the same on every install that never set it (release audit of 27-11-2026, M5). Required it would stop the update
    # of exactly those installs, whose database was created with it; said in the log instead
    if any(f":{p}@" in settings.DATABASE_URL for p in ("evbro_password", "change-me-to-a-long-random-password")):
        _LOGGER.warning("The database uses the default password of docker-compose.yml. Set POSTGRES_PASSWORD in deploy/.env "
                        "and change it in PostgreSQL too (docs/deployment.md).")

    # 1d. the Ebro sessions: the live files, in memory, rebuilt from their encrypted copy in the database (and the old files of the
    # data volume taken into it), before anything reads the cloud; then every renewal is copied back (services/session_store.py)
    try:
        await session_store.restore_sessions()
    except Exception:                               # noqa: BLE001 — bind_sessions still rebuilds each missing file from the database
        _LOGGER.exception("Could not rebuild the Ebro sessions from the database")
    session_sync = session_store.SessionSync()
    session_sync.start()

    # 2. start the polling and state engine, once this process may (services/startup_gate.py: one poller per database and a
    # sane clock); until then the web works and the gate is tried again every minute
    poller = VehiclePoller.get_instance()

    async def start_polling() -> None:
        # Every piece in its own guard (operations audit A4): a failed one is logged, retried and told to the operator, and the
        # polling loop starts all the same (services/startup_pieces.py)
        try:
            await poller.start()
        except Exception:                               # noqa: BLE001 — poller.start guards its pieces; this is the last net
            _LOGGER.exception("The polling engine did not start")
        traccar = TraccarHub.get_instance()             # live GPS from Traccar servers (cars that have one)
        await startup_pieces.run("traccar", traccar.start, traccar.stop)

    VehiclePoller.stopping = False
    if settings.BACKGROUND_TASKS:
        gate = asyncio.create_task(startup_gate.open_then(start_polling))
        for _ in range(100):                            # normally open at once: start before serving, as before
            if gate.done() or startup_gate.waiting_reason is not None:
                break
            await asyncio.sleep(0.05)
    else:
        gate = None
        _LOGGER.warning("BACKGROUND_TASKS=false: no reads, orders, schedules or notices from this process (web and console only).")

    # 3. admin console (another port, another interface); its failure (the port taken) used to stop the whole start-up
    console = AdminConsole()
    await startup_pieces.run("console", console.start, console.stop)

    # 4. anonymous reports: only collected and sent if the administrator turned them on (services/usage_reports.py)
    if settings.BACKGROUND_TASKS:
        reports = TelemetryService.get_instance()
        await startup_pieces.run("usage_reports", reports.start, reports.stop)

    # 5. from the stop signal on, new orders are refused with «EVbro se está actualizando» (operations audit A7)
    restore_signals = _refuse_orders_on_stop_signal()

    yield

    # 6. stop background tasks
    VehiclePoller.begin_stopping()
    _LOGGER.info("Deteniendo EVbro...")
    await TelemetryService.get_instance().stop()
    await console.stop()
    if gate is not None:
        gate.cancel()
    await TraccarHub.get_instance().stop()
    await poller.stop()
    await session_sync.stop()                             # the last renewals into the database: the next start rebuilds from there
    try:
        await startup_gate.release()
    except Exception as e:                                # noqa: BLE001 — the lock goes with the connection anyway
        _LOGGER.debug(f"Could not release the poller lock: {e}")
    restore_signals()
    VehiclePoller.stopping = False                        # stopped: a lifespan run again in the same process (tests) starts afresh


def _refuse_orders_on_stop_signal() -> Callable[[], None]:
    """Marks the server as stopping the moment SIGTERM/SIGINT arrives, before uvicorn waits for the requests in flight, and then
    hands the signal on to whoever had it (uvicorn). Returns how to put the previous handlers back."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    installed = {}

    def chained(previous):
        def handler(signum, frame):
            VehiclePoller.begin_stopping()
            if callable(previous):
                previous(signum, frame)
            elif previous in (signal.SIG_DFL, None):
                signal.signal(signum, signal.SIG_DFL)
                signal.raise_signal(signum)
        return handler

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous = signal.getsignal(sig)
            handler = chained(previous)
            signal.signal(sig, handler)
            installed[sig] = (handler, previous)
        except (ValueError, OSError):                     # a platform without that signal
            continue

    def restore() -> None:
        for sig, (handler, previous) in installed.items():
            if signal.getsignal(sig) is handler:          # only ours: uvicorn may already have put its own back
                signal.signal(sig, previous)
    return restore


app = FastAPI(
    title="EVbro",
    description="Servidor autoalojado de telemetría, gestión y seguimiento para vehículos Ebro",
    version=__version__,
    lifespan=lifespan,
    # The interactive docs describe the whole API: DEBUG mode only.
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)
install_error_handlers(app)


# Largest JSON body the API accepts (security/body_limit.py enforces it, with the upload limits, while the body arrives). A JSON body
# this size is never legitimate, and the login hashes whatever it gets with scrypt, so it must not be fed megabytes.
MAX_JSON_BODY_BYTES = body_limit.DEFAULT_LIMIT

# Content Security Policy of the web app. **No inline script at all**: handlers are declared with `data-on-*` attributes
# (`core/actions.js`) and the theme bootstrap is a file, so a text that slipped into the HTML can never run. No inline styles either:
# the `style=` attributes became classes (`utilities.css`) and the dynamic ones go through `data-css` (CSSOM). The page cannot load code
# from, send data to or be framed by anybody but ourselves and the map tiles' hosts (Google Fonts went on 27-11-2026: the app uses
# the system's font). **Scripts are only our own**: Leaflet is served from `static/vendor/` (a CDN that publishes anybody's packages would turn any slip in escaping into code). `connect-src` is completed per request with the WebSocket origin (older browsers do not
# count `ws(s):` as `'self'`).
_PAGE_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "font-src 'self'; "
    "img-src 'self' data: blob: {tile_origins}; "
    "connect-src 'self' {ws_origin}; "
    "worker-src 'self'; manifest-src 'self'; frame-src 'self'; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
# API responses are data: nothing may run in them. `frame-ancestors 'self'` lets the app's own viewer show an uploaded PDF in a frame.
_API_CSP = "default-src 'none'; frame-ancestors 'self'"


def tile_origins() -> str:
    """The origins the map tiles come from (MAP_TILE_URL and its fallback), for `img-src`. `{s}` (Leaflet's subdomain) becomes `*`."""
    origins = []
    for template in (settings.MAP_TILE_URL, settings.MAP_TILE_FALLBACK_URL):
        parsed = urlparse((template or "").strip().replace("{s}", "*"))
        if parsed.scheme in ("http", "https") and parsed.netloc and not any(c in parsed.netloc for c in " ;,'\""):
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin not in origins:
                origins.append(origin)
    return " ".join(origins)


def page_csp(request: Request) -> str:
    scheme = "wss" if request.url.scheme == "https" else "ws"
    return _PAGE_CSP.format(ws_origin=f"{scheme}://{request.headers.get('host', request.url.netloc)}", tile_origins=tile_origins())


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Basic security headers; API responses are not cached. Also sets the language of the request."""
    i18n.set_language(i18n.pick(request.cookies, request.headers.get("accept-language")))
    started = time.monotonic()
    response = await call_next(request)
    elapsed = time.monotonic() - started
    if elapsed >= request_timing.slow_after(request.scope, SLOW_REQUEST_S):
        _log_slow_request(request, response.status_code, elapsed)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    content_type = response.headers.get("content-type", "")
    if request.url.path.startswith("/api/"):
        # Uploaded images already carry `sandbox`; a PDF only gets the framing rule (the browser's viewer renders it).
        response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'" if content_type.startswith("application/pdf") else _API_CSP)
    elif content_type.startswith("text/html"):
        response.headers.setdefault("Content-Security-Policy", page_csp(request))
    # do NOT use `same-origin` or `no-referrer`: OpenStreetMap requires a valid Referer and, without it, answers with an
    # "Access blocked" tile (HTTP 200, so `tileerror` does not even fire). With this policy external sites
    # only get the origin, never the path.
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.url.path.startswith("/api/") and "no-store" not in response.headers.get("Cache-Control", ""):
        response.headers["Cache-Control"] = "no-store"        # uploaded files already say `private, no-store`
    elif response.status_code == 200 and request.url.path.startswith("/static/") and (
            (request.url.path in ASSET_HASHES and request.query_params.get("v") == ASSET_HASHES[request.url.path])
            or (CAR_VERSION and request.url.path.startswith("/static/car/") and request.query_params.get("v") == CAR_VERSION)):
        # The scripts and sheets the page names with `?v=` change name when their content changes: they can be kept for good.
        # Without this the browser asked again for each of them (about 190) on every opening. Only the current version: an old
        # page asking for an old `v` gets today's file, which must not be kept under that name.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.url.path.startswith("/static/icons/") and response.status_code == 200:
        # The app's icons (favicon, the installed app's, the shortcuts', the Ebro logo): no `?v=` (the manifest and the page name
        # them by a fixed path) and they hardly ever change. With no header the browser guessed for itself and asked again on most
        # openings (performance audit A4b); a day is how long a replaced icon may take to show.
        response.headers.setdefault("Cache-Control", f"public, max-age={ICON_CACHE_S}")
    elif request.url.path.startswith("/static/images/"):
        # The style sheets name these pictures without the `?v=` the scripts and sheets carry, and with no header a browser
        # keeps a picture for days on its own guess (a tenth of its age): a replaced banner kept showing the old one. `no-cache`
        # is «ask before using it»: one cheap 304 per picture.
        response.headers.setdefault("Cache-Control", "no-cache")
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response

def _log_slow_request(request: Request, status: int, elapsed: float) -> None:
    """Method, route and time of a slow request (operations audit A8). The route's template (`/api/vehicles/{vin}/commands`), not
    the path: no VIN or other identifier reaches the log, and never the query string."""
    names = {str(value): name for name, value in (request.scope.get("path_params") or {}).items()}
    path = "/".join("{%s}" % names[part] if part in names else part for part in request.url.path.split("/"))
    route = f"{request.method} {mask_vins(path)}"
    # One group per route in the anonymous reports: they group by the line that logs, and every route logs here, so the console
    # showed 87 slow requests of a dozen routes under the first one's message
    group = route.replace(" /api/vehicles/{vin}/", " car/").replace(" /api/", " ")
    _LOGGER.warning("Slow request: %s answered %s in %.1f s", route, status, elapsed, extra={"telemetry_group": group})


# Compression of what is text (the page, scripts, sheets, JSON): production sent everything as it is (1.8 MB on a first visit,
# 0.8 MB compressed). Pictures, fonts and PDF are compressed already. The sign-in routes are left alone: their answers may carry a
# token or a single-use link, and a compressed answer that also echoes what the client sent can leak it through its size (BREACH).
class _Compression:
    _SKIP = ("/api/auth", "/api/passkeys", "/api/members")      # sign-in, passkeys, the accounts a manager creates

    def __init__(self, app_) -> None:
        self.app = app_
        self.gzip = GZipMiddleware(app_, minimum_size=1024, compresslevel=6,
                                   exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/pdf"))

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and not scope.get("path", "").startswith(self._SKIP):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


app.add_middleware(_Compression)
# Outermost: body limits are checked before anything reads a byte of the body (security audit of 27-11-2026, M3)
app.add_middleware(body_limit.BodyLimitMiddleware)

# Static routes and HTML templates
FRONTEND_DIR = frontend_dir()
STATIC_DIR = os.path.join(FRONTEND_DIR, "static")
TEMPLATES_DIR = os.path.join(FRONTEND_DIR, "templates")

if os.path.exists(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

def _asset_files() -> list[Path]:
    root = Path(FRONTEND_DIR)
    return sorted([*root.joinpath("static", "js").rglob("*.js"), *root.joinpath("static", "css").rglob("*.css"),
                   *root.joinpath("static", "vendor").rglob("*.js"), *root.joinpath("static", "vendor").rglob("*.css")])


def _asset_hashes() -> dict[str, str]:
    """`/static/…` → hash of that file's content. Each script and sheet carries its own `?v=` (performance audit of 27-11-2026, A1):
    with one hash for all of them, changing one line renamed the 126 files and a phone downloaded about 500 KB after every
    deploy; now only what changed is downloaded again, and the rest stays `immutable` in the browser."""
    root = Path(FRONTEND_DIR)
    return {"/" + path.relative_to(root).as_posix(): hashlib.sha1(path.read_bytes()).hexdigest()[:10] for path in _asset_files()}


ASSET_HASHES = _asset_hashes() if os.path.isdir(STATIC_DIR) else {}


def _car_version() -> str:
    """One hash for the car's pictures and layouts (`/static/car`, about 50 files that change together when the pictures are
    rendered again). The page passes it as `?v=`; empty when this server has no pictures (performance audit of 27-11-2026, A4b)."""
    root = Path(STATIC_DIR) / "car"
    if not root.is_dir():
        return ""
    digest = hashlib.sha1()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


CAR_VERSION = _car_version()
# `/static/x.js?v={{ asset_version }}` in a template becomes `/static/x.js?v=<hash of x.js>` when the template is loaded (the source
# keeps its literal paths, which the tests read)
_ASSET_REF = re.compile(r"(/static/[^\"'?\s]+)\?v=\{\{ asset_version \}\}")


class _VersionedLoader(FileSystemLoader):
    def get_source(self, environment, template):
        source, filename, uptodate = super().get_source(environment, template)
        return _ASSET_REF.sub(lambda m: f"{m.group(1)}?v={ASSET_HASHES.get(m.group(1), ASSET_VERSION)}", source), filename, uptodate


templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.loader = _VersionedLoader(TEMPLATES_DIR)
templates.env.globals["car_version"] = CAR_VERSION


def _asset_version() -> str:
    """Hash of the JS/CSS/HTML content: it goes in `?v=` so browsers (phones above all) reload only
    when the frontend changes, without bumping numbers by hand."""
    digest = hashlib.sha1()
    root = Path(FRONTEND_DIR)
    for path in sorted([*root.joinpath("static", "js").rglob("*.js"), *root.joinpath("static", "css").rglob("*.css"),
                        *root.joinpath("static", "vendor").rglob("*.js"), *root.joinpath("static", "vendor").rglob("*.css"),
                        root / "static" / "sw.js", *page_files(root / "templates")]):    # the page and its parts (page_source.py)
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


ASSET_VERSION = _asset_version()
templates.env.globals["asset_version"] = ASSET_VERSION


def _user_extension_files() -> dict[str, str]:
    """`<module>.js` / `<module>.css` → file, for this installation's own extensions that bring a script or a sheet to the app
    (app/extensions; none in the public repository)."""
    files = {}
    for ext in extensions.discover():
        if ext.user_script_path:
            files[f"{ext.name}.js"] = ext.user_script_path
        if ext.user_style_path:
            files[f"{ext.name}.css"] = ext.user_style_path
    return files


USER_EXTENSION_FILES = _user_extension_files()


def _user_extensions() -> list[dict[str, str]]:
    """What `static/js/core/extensions.js` loads, each file with the hash of its content in `?v=` (like the page's own)."""
    def url(name: str) -> str:
        with open(USER_EXTENSION_FILES[name], "rb") as fh:
            return f"/ext/{name}?v={hashlib.sha1(fh.read()).hexdigest()[:10]}"
    out = []
    for module in sorted({name.rsplit(".", 1)[0] for name in USER_EXTENSION_FILES}):
        item = {kind: url(f"{module}.{kind}") for kind in ("css", "js") if f"{module}.{kind}" in USER_EXTENSION_FILES}
        out.append({"style": item.get("css", ""), "script": item.get("js", "")})
    return out


USER_EXTENSIONS_JSON = json.dumps(_user_extensions())

# Mount the REST API and WebSockets
app.include_router(api_router)


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    """Serves the main web dashboard without persistent caching so changes show up immediately.
    The page goes out in the language of the request (cookie of the account or the browser's) with its web dictionary inlined."""
    lang = i18n.get_language()
    page = templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"lang": lang, "i18n_json": i18n.page_dictionary_json(lang), "map_tiles": settings.MAP_TILE_URL.strip(),
                 "map_tiles_fallback": settings.MAP_TILE_FALLBACK_URL.strip(), "map_attribution": settings.MAP_ATTRIBUTION.strip(),
                 "extensions": USER_EXTENSIONS_JSON},
    )
    # `no-cache` + ETag instead of `no-store`: the browser still asks every time (a deploy shows at once), but an unchanged page
    # is a 304 of a few bytes instead of the whole page (283 KB, its dictionary inside). It holds nothing of the user.
    etag = '"' + hashlib.sha1(page.body).hexdigest()[:20] + '"'
    headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Cookie, Accept-Language"}
    if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    page.headers.update(headers)
    return page


@app.get("/ext/{name}", include_in_schema=False)
async def extension_file(name: str):
    """The script or sheet of one of this installation's own extensions (app/extensions), by its fixed name: nothing else is
    served from there (an unknown name, or a path, is a 404). Not in the service worker's precache: network first, like the page."""
    path = USER_EXTENSION_FILES.get(name)
    if path is None:
        return Response(status_code=404)
    media = "text/javascript" if name.endswith(".js") else "text/css"
    return FileResponse(path, media_type=media, headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
async def get_manifest():
    """Serves the PWA manifest."""
    manifest_path = os.path.join(STATIC_DIR, "manifest.json")
    return FileResponse(manifest_path, media_type="application/manifest+json")


@app.get("/sw.js")
async def get_service_worker():
    """Serves the Service Worker for offline support and PWA install."""
    # It carries the version of the files (`ASSET_VERSION`): it precaches exactly what the page asks for, keeps one cache per
    # version, and a deploy changes its bytes, which is what makes the browser install the new one and drop the old cache.
    return Response(
        _service_worker_source(),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache", "Expires": "0"}
    )


def _service_worker_source() -> str:
    with open(os.path.join(STATIC_DIR, "sw.js"), encoding="utf-8") as fh:
        return fh.read().replace("__ASSET_VERSION__", ASSET_VERSION).replace("__ASSET_MAP__", json.dumps(ASSET_HASHES, sort_keys=True)).replace("__CAR_VERSION__", CAR_VERSION)


@app.get("/favicon.ico")
async def get_favicon():
    """Favicon for web browsers."""
    icon_path = os.path.join(STATIC_DIR, "icons", "favicon.png")
    return FileResponse(icon_path, media_type="image/png")


@app.get("/health")
async def health_check():
    """Liveness for Docker: the process answers. It checks nothing else on purpose (a database outage must not make Docker
    restart the app in a loop); `/health/ready` is the one an outside monitor should watch."""
    return {"status": "healthy", "service": "EVbro"}


# A pass of the polling loop takes about 10 s plus the reads; this long without one means the reads of every car have stopped
POLL_LOOP_STALE_S = 300
# The parked interval is 60 min: no reading of any car for 90 means the reads themselves have stopped working
READINGS_STALE_S = 90 * 60


@app.get("/health/ready")
async def readiness_check():
    """For an outside monitor: 200 when the database answers and the polling loop has finished a pass recently, 503 otherwise.
    Says which check failed, nothing more (it is public)."""
    from sqlalchemy import text

    from app.db.session import async_session_factory
    from app.timeutil import utcnow

    # Without background tasks (a restored copy) there is no polling to check: switched off on purpose is not a failure
    checks = {"database": True, "polling": True} if settings.BACKGROUND_TASKS else {"database": True}
    try:
        async with async_session_factory() as session:
            await session.execute(text("SELECT 1"))
    except Exception:                                         # noqa: BLE001 — the answer is the check itself
        checks["database"] = False
    poller = VehiclePoller.get_instance()
    if settings.BACKGROUND_TASKS and startup_gate.waiting_reason is not None:   # held back: another process polls, or a bad clock
        checks["polling"] = False
    elif poller.running:
        beat = VehiclePoller.loop_heartbeat
        checks["polling"] = beat is not None and (utcnow() - beat).total_seconds() < POLL_LOOP_STALE_S
    # A loop can turn while every read comes back empty (the Ebro cloud down, every session lost): no reading saved for a while
    # while there are cars to read is worth a monitor's alert too (operations audit C3)
    pollable = VehiclePoller.pollable_vins       # only cars that are read: one whose manager has no Ebro account never gets readings
    if checks["database"] and poller.running and pollable:
        try:
            from sqlalchemy import func, select

            from app.db.models import TelemetrySnapshot
            async with async_session_factory() as session:
                newest = (await session.execute(select(func.max(TelemetrySnapshot.timestamp))
                                                .where(TelemetrySnapshot.vin.in_(pollable)))).scalar()
            checks["readings"] = newest is not None and (utcnow() - newest).total_seconds() < READINGS_STALE_S
        except Exception:                                     # noqa: BLE001
            checks["readings"] = False
    ok = all(checks.values())
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ok" if ok else "degraded", "checks": checks})


@app.get("/.well-known/assetlinks.json")
async def android_assetlinks():
    """Digital Asset Links for the Android app (Trusted Web Activity): Android checks it to open the site without browser bars.

    Public by nature (Google fetches it anonymously). Set ANDROID_ASSETLINKS_JSON to the JSON Bubblewrap prints; empty = 404."""
    raw = (settings.ANDROID_ASSETLINKS_JSON or "").strip()
    if not raw:
        raise HTTPException(status_code=404, detail="No configurado.")
    try:
        data = json.loads(raw)
    except ValueError as ex:
        raise HTTPException(status_code=500, detail="La configuración de la app Android de este servidor no es válida.") from ex
    return JSONResponse(data, headers={"Cache-Control": "public, max-age=3600"})


@app.get("/legal", response_class=HTMLResponse)
async def legal_page(request: Request):
    """Legal notice and privacy: what this server stores, what for, who sees it and how to request or delete your data. Public.
    In the request's language (or `?lang=`); what it says about this installation is read in services/legal_notice.py."""
    from app.services import legal_notice

    page = templates.TemplateResponse(request, "legal.html", await legal_notice.page_context(request))
    page.headers["Vary"] = "Cookie, Accept-Language"
    return page


# ───────────────────────── Alibaba Cloud's captcha (core/ebro_reset.py, «v3») ─────────────────────────
# The other brands' clouds want Alibaba's captcha solved before they send a reset code, and it only runs in the browser with
# Alibaba's script. This page is the ONLY one allowed to load it, and it is SANDBOXED: the browser gives it an origin of its own, so
# the script can neither read EVbro's cookies or storage nor call its API with the session. The reset window shows it in a frame
# (`frame-ancestors 'self'`) and gets the proof back with `postMessage`. Nothing in it is about the user: it reads what the account's
# cloud gave (`getSceneId`) from its own address. Static, so outside the API and its session.
_ALIYUN = "https://*.alicdn.com https://*.aliyuncs.com https://*.aliyun.com"
ALIYUN_CAPTCHA_CSP = (
    "sandbox allow-scripts; "
    "default-src 'none'; "
    f"script-src 'self' {_ALIYUN}; "
    f"style-src 'self' 'unsafe-inline' {_ALIYUN}; "
    f"img-src 'self' data: blob: {_ALIYUN}; "
    f"font-src data: {_ALIYUN}; "
    f"connect-src data: {_ALIYUN}; "
    f"frame-src {_ALIYUN}; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)


@app.get("/captcha/aliyun", response_class=HTMLResponse, include_in_schema=False)
async def aliyun_captcha_page():
    html = Path(FRONTEND_DIR, "templates", "captcha-aliyun.html").read_text(encoding="utf-8")
    return HTMLResponse(html, headers={"Content-Security-Policy": ALIYUN_CAPTCHA_CSP, "X-Frame-Options": "SAMEORIGIN",
                                       "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})


# ───────────────────────── shared position (services/share_links.py) ─────────────────────────
# The only page outside the session besides /legal: the token in the address is the credential. It shows the car's position on a
# map and when it was read, nothing else; `/pos` reads the database only (never the Ebro cloud). Unknown, cut and ended links all
# get the same answer.
_SHARE_ASSETS = ("/static/css/base/tokens.css", "/static/vendor/leaflet/leaflet.css", "/static/vendor/leaflet/leaflet.js",
                 "/static/share/share.css", "/static/share/share.js", "/static/share/theme.js")
_SHARE_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}


def _share_versions() -> dict:
    out = {}
    for path in _SHARE_ASSETS:
        try:
            out[path] = hashlib.sha1(Path(FRONTEND_DIR, path.lstrip("/")).read_bytes()).hexdigest()[:10]
        except OSError:
            out[path] = "0"
    return out


_SHARE_VERSIONS = _share_versions()


def _share_texts() -> dict:
    _ = i18n.translate
    return {"title": _("Dónde está el coche"), "loading": _("Buscando el coche…"), "map": _("Mapa con la posición del coche"),
            "now": _("Posición de hace menos de un minuto"), "min": _("Posición de hace {n} min"), "at": _("Posición de las {t}"),
            "until": _("El enlace termina a las {t}."), "stop": _("El enlace termina cuando el coche se pare (como tarde, a las {t})."),
            "ended": _("Este enlace no existe o ya ha terminado."), "none": _("Aún no se sabe dónde está el coche."),
            "offline": _("Sin conexión: se vuelve a intentar en un momento.")}


# The other driver's page of an accident statement (`/p/<token>`): the same idea, in its own module
from app import public_accident  # noqa: E402 — after `templates`, which its page uses (outside api/: not part of the API)

app.include_router(public_accident.router)


@app.get("/c/{token}", response_class=HTMLResponse, include_in_schema=False)
async def shared_position_page(request: Request, token: str):
    """The page of a shared position. A link that is unknown, cut or over shows «Este enlace no existe o ya ha terminado» (404)."""
    from app.db.session import async_session_factory
    from app.services import share_links

    async with async_session_factory() as session:
        alive = await share_links.resolve(session, token) is not None
    page = templates.TemplateResponse(
        request, "share.html", {"lang": i18n.get_language(), "alive": alive, "texts": _share_texts(), "v": _SHARE_VERSIONS,
                                "map_tiles": settings.MAP_TILE_URL.strip(), "map_attribution": settings.MAP_ATTRIBUTION.strip()},
        status_code=200 if alive else 404)
    page.headers.update(_SHARE_HEADERS)
    return page


@app.get("/c/{token}/pos", include_in_schema=False)
async def shared_position(token: str):
    """Where the car of a shared link is (`services/share_links.position`), and when the link ends."""
    from app.db.session import async_session_factory
    from app.services import share_links

    async with async_session_factory() as session:
        link = await share_links.resolve(session, token)
        if link is None:
            return JSONResponse({"detail": i18n.translate("Este enlace no existe o ya ha terminado.")}, status_code=404, headers=_SHARE_HEADERS)
        body = {"position": await share_links.position(session, link.vin), "expires_at": link.expires_at.isoformat() + "Z",
                "until_stop": bool(link.until_stop)}
    return JSONResponse(body, headers=_SHARE_HEADERS)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.WEB_HOST,
        port=settings.WEB_PORT,
        reload=settings.DEBUG,
    )
