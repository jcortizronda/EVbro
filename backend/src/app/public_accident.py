"""The other driver's page of an accident statement (`/p/<token>`, services/accident_reports.py).

Public, like the shared position (`/c/<token>`): the token in the address is the credential, made by the statement's driver and
shown to the other driver as a QR. It reaches **one statement only**, and through it the other driver may only:
  * read the statement (both sides are on the paper form too: each driver sees what the other wrote),
  * write their own side (B) while the statement is a draft,
  * sign the frozen content, and
  * download the signed PDF for a few days.
The link lives 30 minutes after the last use (3 hours at most) and ends when the driver takes over on their phone. Unknown, ended
and over links all get the same answer. Failed look-ups are counted per address (a token cannot be guessed, but nobody gets to try
forever). Not in the OpenAPI schema; the access log never shows the token (logging_setup).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from app import i18n
from app.db.session import async_session_factory
from app.paths import frontend_dir
from app.security.auth import client_ip
from app.security.throttle import LoginThrottle, check_throttle
from app.services import accident_reports as reports
from app.services import uploads
from app.validation import RequestModel

router = APIRouter()

ASSETS = ("/static/css/base/tokens.css", "/static/share/theme.js", "/static/js/core/i18n.js", "/static/css/features/accident.css",
          "/static/js/features/accident-form.js", "/static/accident/page.js")
HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}
_LOOKUPS = LoginThrottle(max_failures=40, window_s=600)       # unknown tokens per address


def _versions() -> dict:
    out = {}
    for path in ASSETS:
        try:
            out[path] = hashlib.sha1(Path(frontend_dir(), path.lstrip("/")).read_bytes()).hexdigest()[:10]
        except OSError:
            out[path] = "0"
    return out


_VERSIONS = _versions()


class SideRequest(RequestModel):
    side: reports.Side
    ready: bool = False


class SignRequest(RequestModel):
    png: str
    hash: str


def _gone() -> JSONResponse:
    return JSONResponse({"detail": i18n.translate("Este enlace no existe o ya ha terminado.")}, status_code=404, headers=HEADERS)


async def _resolve(request: Request, session, token: str):
    check_throttle((_LOOKUPS, client_ip(request)))
    row = await reports.resolve_invite(session, token)
    if row is None:
        _LOOKUPS.record_failure(client_ip(request))
    return row


def stage(row) -> str:
    """What the other driver's page shows: fill in their side, wait for the driver, sign, done, or that the driver took over."""
    if row.status == "done":
        return "done"
    if row.status == "signing":
        return "signed" if "b" in (row.signatures or {}) else "sign"
    return "wait" if row.other_side_ready else "fill"


@router.get("/p/{token}", response_class=HTMLResponse, include_in_schema=False)
async def page(request: Request, token: str):
    from app.main import templates

    async with async_session_factory() as session:
        alive = await _resolve(request, session, token) is not None
    lang = i18n.get_language()
    _ = i18n.translate
    texts = {"title": _("Parte amistoso"), "heading": _("Parte amistoso de accidente"),
             "intro": _("El otro conductor te ha pasado este enlace para que rellenes los datos de tu vehículo (el B) en tu móvil. No hace falta instalar nada ni crear una cuenta."),
             "gone": _("Este enlace ya no sirve"),
             "gone_text": _("Este enlace no existe o ya ha terminado. Si el otro conductor ha seguido el parte desde su móvil, no tienes que hacer nada más.")}
    out = templates.TemplateResponse(request, "accident.html", {"lang": lang, "alive": alive, "v": _VERSIONS, "texts": texts,
                                                                "i18n_json": i18n.page_dictionary_json(lang)},
                                     status_code=200 if alive else 404)
    out.headers.update(HEADERS)
    return out


@router.get("/p/{token}/state", include_in_schema=False)
async def state(request: Request, token: str):
    async with async_session_factory() as session:
        row = await _resolve(request, session, token)
        if row is None:
            return _gone()
        data = row.data or {}
        body = {"stage": stage(row), "data": data, "hash": await reports.content_hash(session, row),
                "signed": {s: s in (row.signatures or {}) for s in reports.SIDES},
                "photos": len(await reports.photos(session, row.id)),
                "expires_at": row.invite_expires_at.isoformat() + "Z" if row.invite_expires_at else None}
    return JSONResponse(body, headers=HEADERS)


@router.put("/p/{token}/side", include_in_schema=False)
async def save_side(request: Request, token: str, req: SideRequest):
    async with async_session_factory() as session:
        row = await _resolve(request, session, token)
        if row is None or row.status == "done":
            return _gone()
        try:
            await reports.update_side_b(session, row, req.side, req.ready)
        except ValueError as err:
            return JSONResponse({"detail": i18n.translate(str(err))}, status_code=409, headers=HEADERS)
    return JSONResponse({"status": "ok"}, headers=HEADERS)


@router.post("/p/{token}/sign", include_in_schema=False)
async def sign(request: Request, token: str, req: SignRequest):
    async with async_session_factory() as session:
        row = await _resolve(request, session, token)
        if row is None or row.status == "done":
            return _gone()
        try:
            both = await reports.sign(session, row, "b", req.png, req.hash, "link")
        except ValueError as err:
            return JSONResponse({"detail": i18n.translate(str(err))}, status_code=409, headers=HEADERS)
        if both:
            await reports.finish(session, row)
    return JSONResponse({"status": "ok"}, headers=HEADERS)


@router.get("/p/{token}/pdf", include_in_schema=False)
async def pdf(request: Request, token: str):
    async with async_session_factory() as session:
        row = await _resolve(request, session, token)
        if row is None or row.status != "done":
            return _gone()
        # the sealed PDF kept in the car's documents (drawing it again would not carry the seal of when both signed)
        from app.db.models import VehicleDocument
        doc = await session.get(VehicleDocument, row.document_id) if row.document_id else None
        if doc is None:
            return _gone()
        body = uploads.load(uploads.DOCUMENTS_FOLDER, doc.filename, missing="El fichero del documento no está en el servidor.")
        day = ((row.data or {}).get("accident") or {}).get("date") or "parte"
    headers = {**HEADERS, "Content-Disposition": uploads.content_disposition(f"parte-amistoso-{day}.pdf", True)}
    return Response(content=body, media_type="application/pdf", headers=headers)
