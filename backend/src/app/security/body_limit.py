"""Request body limits, enforced while the body arrives (security audit of 27-11-2026, M3).

FastAPI reads and parses the whole body (JSON or multipart, spooled to a temporary file) *before* the route's dependencies run, so
`require_auth` and `uploads.read_limited` came too late: an 80 MB multipart sent without a session was read in full and then answered
401, and with `Transfer-Encoding: chunked` (no Content-Length) the old 1 MB check in main.py did not apply at all. In the Compose
deployment /tmp is a tmpfs counted against the container's memory, so a few large uploads could bring the server down.

This pure ASGI middleware sits in front of everything:
* a declared Content-Length above the limit is refused with 413 before a byte is read;
* otherwise the bytes are counted as they arrive and the request stops with 413 at the limit;
* the large limits (uploads, the account import) and anything over UNAUTHENTICATED_LIMIT are only for a live session. Until
  29-11-2026 the mere presence of the cookie was enough, so a made-up `evbro_session=x` had an upload read in full before the 401
  (20 MB, and 501 MB on the import). The cookie is now looked up (`auth.session_is_live`: one query by the token's indexed hash,
  nothing written, no password hashing), and only when it matters: a body that says it fits the small limit is not looked up.
  Without a live session an upload, or a body too large for a public route, is refused before it is read: 401 where the route
  needs a session anyway, 413 on the public ones (security audit of 27-11-2026, M3).
"""
from __future__ import annotations

import json
from typing import Awaitable, Callable

from app import i18n
from app.security import auth

DEFAULT_LIMIT = 1024 * 1024                 # JSON and anything else: 1 MB
UPLOAD_LIMIT = 20 * 1024 * 1024             # multipart: the largest single file allowed is 15 MB (documents, invoices)
IMPORT_PATH = "/api/account/import"         # the account import: its own limit (account_transfer.MAX_IMPORT_BYTES)
MULTIPART_OVERHEAD = 1024 * 1024
# Without a live session: the public forms (sign-in, registration, passkey sign-in, password reset) send well under 8 kB.
UNAUTHENTICATED_LIMIT = 64 * 1024
# Routes that answer without a session: a body too large for them is a 413, not a «sign in» 401. An installation's extensions may
# add public routes of their own, some with a larger limit (app/extensions: `public_prefixes`, `anonymous_body_limit`).
PUBLIC_PREFIXES = ("/api/auth/",)
_BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

Scope = dict
Receive = Callable[[], Awaitable[dict]]
Send = Callable[[dict], Awaitable[None]]


def limit_for(path: str, content_type: str) -> int:
    """The limit for a request with a live session."""
    if path == IMPORT_PATH:
        from app.services.account_transfer import MAX_IMPORT_BYTES
        return MAX_IMPORT_BYTES + MULTIPART_OVERHEAD
    if content_type.startswith("multipart/form-data"):
        return UPLOAD_LIMIT
    return DEFAULT_LIMIT


def anonymous_limit_for(path: str) -> int:
    """The limit for a request without one."""
    from app import extensions
    return extensions.anonymous_body_limit(path) or UNAUTHENTICATED_LIMIT


def _cookies(headers: dict[bytes, bytes]) -> dict[str, str]:
    out = {}
    for part in headers.get(b"cookie", b"").decode("latin-1").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep:
            out[name] = value
    return out


class BodyLimitMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in _BODY_METHODS or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        headers = dict(scope.get("headers") or [])
        content_type = headers.get(b"content-type", b"").decode("latin-1").lower()
        multipart = content_type.startswith("multipart/form-data")
        limit = limit_for(path, content_type)
        length = headers.get(b"content-length", b"").decode("latin-1")
        declared = int(length) if length.isdigit() else None
        if declared is not None and declared > limit:
            await _reply(send, 413, "La petición es demasiado grande.", headers)
            return
        small = anonymous_limit_for(path)
        # More than a public form needs a live session. Not looked up when the body says it fits anyway (every ordinary request
        # of the app), always for an upload (every upload route needs a session).
        if (multipart or path == IMPORT_PATH or declared is None or declared > small) \
                and not await auth.session_is_live(auth.session_token_from(_cookies(headers))):
            from app import extensions
            if not path.startswith(PUBLIC_PREFIXES + extensions.public_prefixes()):
                await _reply(send, 401, "No has iniciado sesión.", headers)          # the route would say so after reading it all
                return
            if declared is not None and declared > small:
                await _reply(send, 413, "La petición es demasiado grande.", headers)
                return
            limit = small                   # a body of unknown size on a public route: counted against the small limit

        received = 0
        started = False                          # the app has begun its own answer
        cut = False                              # we answered 413: the app is told the client left, and what it sends is dropped

        async def counted_receive() -> dict:
            nonlocal received, cut
            if cut:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Raising here does not work: Starlette's BaseHTTPMiddleware wraps it in an ExceptionGroup and FastAPI turns
                    # that into a 400. So the 413 is sent from here and the app sees a disconnected client.
                    cut = True
                    if not started:
                        await _reply(send, 413, "La petición es demasiado grande.", headers)
                    return {"type": "http.disconnect"}
            return message

        async def tracked_send(message: dict) -> None:
            nonlocal started
            if cut:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except Exception:                        # noqa: BLE001 — after a cut the app may fail on the disconnect; the 413 is out
            if not cut:
                raise


async def _reply(send: Send, status: int, detail: str, headers: dict[bytes, bytes]) -> None:
    # in front of main.py's middleware, which sets the request's language: picked here the same way
    lang = i18n.pick(_cookies(headers), headers.get(b"accept-language", b"").decode("latin-1") or None)
    body = json.dumps({"detail": i18n.translate(detail, lang)}, ensure_ascii=False).encode("utf-8")
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"x-content-type-options", b"nosniff"),
        (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})
