"""Accident statements («parte amistoso») of a car: the driver's side of the flow (services/accident_reports.py).

The other driver's page is public and lives in main.py (`/p/<token>`). Everything here is behind the session; the statements hold
a third party's personal data, so even reading them needs the `edit` level (security/access.py), the one of someone who drives the
car, not of whoever was only allowed to look at it.
"""
from __future__ import annotations

import base64
import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser, Vehicle
from app.db.session import get_db
from app.security import auth
from app.services import accident_reports as reports
from app.services import uploads
from app.validation import RequestModel

router = APIRouter(tags=["Accident reports"])


class SignRequest(RequestModel):
    side: Literal["a", "b"]
    png: str
    hash: str


def _invite_url(request: Request, token: str) -> str:
    return str(request.base_url).rstrip("/") + f"/p/{token}"


def qr_svg(text: str) -> str:
    """A QR code of `text` as an SVG (reportlab's encoder: no new dependency). Dark modules on white, with the quiet zone."""
    from reportlab.graphics.barcode.qr import QrCodeWidget

    widget = QrCodeWidget(text, barLevel="M")
    widget.draw()
    qr = widget.qr
    n = qr.getModuleCount()
    quiet = 4
    size = n + 2 * quiet
    path = "".join(f"M{c + quiet} {r + quiet}h1v1h-1z" for r in range(n) for c in range(n) if qr.isDark(r, c))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges">'
            f'<rect width="{size}" height="{size}" fill="#fff"/><path d="{path}" fill="#000"/></svg>')


async def _report(session: AsyncSession, vin: str, report_id: int):
    row = await reports.get(session, vin, report_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Parte no encontrado.")
    return row


def _fail(err: ValueError) -> HTTPException:
    return HTTPException(status_code=409, detail=str(err))


@router.get("/vehicles/{vin}/accident-reports")
async def list_reports(vin: str, session: AsyncSession = Depends(get_db)):
    """The car's statements, newest first (without their content)."""
    return [reports.summary(r) for r in await reports.list_for(session, vin)]


@router.post("/vehicles/{vin}/accident-reports")
async def create_report(vin: str, user: AppUser = Depends(auth.require_auth), session: AsyncSession = Depends(get_db)):
    """A new draft with side A already filled in."""
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    try:
        row = await reports.create(session, vehicle, user.id)
    except ValueError as err:
        raise _fail(err) from err
    return await reports.detail(session, row)


@router.get("/vehicles/{vin}/accident-profile")
async def get_profile(vin: str, session: AsyncSession = Depends(get_db)):
    """«Your side» as it was saved for the next statement."""
    return await reports.profile(session, vin)


@router.put("/vehicles/{vin}/accident-profile")
async def put_profile(vin: str, req: reports.SideProfile, session: AsyncSession = Depends(get_db)):
    await reports.save_profile(session, vin, req)
    return {"status": "ok"}


@router.get("/vehicles/{vin}/accident-reports/{report_id}")
async def get_report(vin: str, report_id: int, session: AsyncSession = Depends(get_db)):
    return await reports.detail(session, await _report(session, vin, report_id))


@router.put("/vehicles/{vin}/accident-reports/{report_id}")
async def put_report(vin: str, report_id: int, req: reports.Report, session: AsyncSession = Depends(get_db)):
    """Saves the form (a draft only). While the other driver's link is alive, side B is theirs and is not overwritten."""
    row = await _report(session, vin, report_id)
    try:
        await reports.update(session, row, req)
    except ValueError as err:
        raise _fail(err) from err
    return await reports.detail(session, row)


@router.delete("/vehicles/{vin}/accident-reports/{report_id}")
async def delete_report(vin: str, report_id: int, session: AsyncSession = Depends(get_db)):
    """Deletes the statement and its photos; a signed PDF already in the car's documents stays there."""
    await reports.remove(session, await _report(session, vin, report_id))
    return {"status": "ok"}


@router.post("/vehicles/{vin}/accident-reports/{report_id}/invite")
async def invite_other_driver(vin: str, report_id: int, request: Request, session: AsyncSession = Depends(get_db)):
    """A link (and its QR) for the other driver to fill in their side on their phone. Shown once; a new one replaces it."""
    row = await _report(session, vin, report_id)
    try:
        token = await reports.invite(session, row)
    except ValueError as err:
        raise _fail(err) from err
    url = _invite_url(request, token)
    svg = qr_svg(url)
    return {"url": url, "qr": "data:image/svg+xml;base64," + base64.b64encode(svg.encode("ascii")).decode("ascii"),
            "invite": reports.invite_state(row)}


@router.delete("/vehicles/{vin}/accident-reports/{report_id}/invite")
async def take_over(vin: str, report_id: int, session: AsyncSession = Depends(get_db)):
    """This phone goes on with side B: the link stops working; what the other driver wrote stays."""
    row = await _report(session, vin, report_id)
    await reports.end_invite(session, row)
    return await reports.detail(session, row)


@router.post("/vehicles/{vin}/accident-reports/{report_id}/signing")
async def start_signing(vin: str, report_id: int, session: AsyncSession = Depends(get_db)):
    """Freezes the content: from now on each driver signs what they see."""
    row = await _report(session, vin, report_id)
    try:
        await reports.to_signing(session, row)
    except ValueError as err:
        raise _fail(err) from err
    return await reports.detail(session, row)


@router.delete("/vehicles/{vin}/accident-reports/{report_id}/signing")
async def stop_signing(vin: str, report_id: int, session: AsyncSession = Depends(get_db)):
    """Back to editing: the signatures made so far are dropped."""
    row = await _report(session, vin, report_id)
    try:
        await reports.back_to_edit(session, row)
    except ValueError as err:
        raise _fail(err) from err
    return await reports.detail(session, row)


@router.post("/vehicles/{vin}/accident-reports/{report_id}/sign")
async def sign_here(vin: str, report_id: int, req: SignRequest, session: AsyncSession = Depends(get_db)):
    """A signature made on this phone (side A, or side B when the other driver signs here). With both, the PDF is made."""
    row = await _report(session, vin, report_id)
    if req.side == "b" and reports.invite_alive(row):
        raise HTTPException(status_code=409, detail="El otro conductor firma en su móvil, con su enlace.")
    try:
        both = await reports.sign(session, row, req.side, req.png, req.hash, "here")
    except ValueError as err:
        raise _fail(err) from err
    if both:
        await reports.finish(session, row)
    return await reports.detail(session, row)


@router.get("/vehicles/{vin}/accident-reports/{report_id}/pdf")
async def report_pdf(vin: str, report_id: int, session: AsyncSession = Depends(get_db)):
    """The PDF as it is now (a draft says so on its last page). The signed one is in the car's documents."""
    row = await _report(session, vin, report_id)
    pdf = await reports.render(session, row, draft=row.status != "done")
    name = f"parte-amistoso-{datetime.date.today().isoformat()}.pdf"
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": uploads.content_disposition(name, False),
                                                                        "Cache-Control": "no-store"})


@router.post("/vehicles/{vin}/accident-reports/{report_id}/photos")
async def add_photo(vin: str, report_id: int, file: UploadFile = File(...), session: AsyncSession = Depends(get_db)):
    """A photo of the accident (JPG, PNG or WebP; the page scales it down before sending it)."""
    row = await _report(session, vin, report_id)
    data = await uploads.read_limited(file, reports.MAX_PHOTO_BYTES, "La foto pesa demasiado.")
    sniffed = uploads.sniff_type(data, uploads.IMAGE_TYPES)
    if sniffed is None:
        raise HTTPException(status_code=415, detail="Solo se admiten fotos JPG, PNG o WebP.")
    try:
        await reports.add_photo(session, row, data, sniffed[0])
    except ValueError as err:
        raise _fail(err) from err
    return await reports.detail(session, row)


@router.get("/vehicles/{vin}/accident-reports/{report_id}/photos/{photo_id}")
async def get_photo(vin: str, report_id: int, photo_id: int, session: AsyncSession = Depends(get_db)):
    row = await _report(session, vin, report_id)
    photo = next((p for p in await reports.photos(session, row.id) if p.id == photo_id), None)
    if photo is None:
        raise HTTPException(status_code=404, detail="Foto no encontrada.")
    return Response(content=reports.photo_bytes(photo), media_type=photo.content_type, headers={"Cache-Control": "private, no-store"})


@router.delete("/vehicles/{vin}/accident-reports/{report_id}/photos/{photo_id}")
async def delete_photo(vin: str, report_id: int, photo_id: int, session: AsyncSession = Depends(get_db)):
    row = await _report(session, vin, report_id)
    try:
        found = await reports.delete_photo(session, row, photo_id)
    except ValueError as err:
        raise _fail(err) from err
    if not found:
        raise HTTPException(status_code=404, detail="Foto no encontrada.")
    return await reports.detail(session, row)
