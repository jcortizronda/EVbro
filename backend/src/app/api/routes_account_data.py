"""Your data: export the whole account as a ZIP and import such a ZIP (Ajustes → Cuenta → «Tus datos»); and the «my data» part alone,
which any account (a member too) can download about itself (legal audit P-7)."""
from __future__ import annotations

import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes_auth import confirm_password
from app.db.models import AppUser, Vehicle
from app.db.session import get_db
from app.security import auth, passwords
from app.services import account_transfer, uploads

router = APIRouter(prefix="/account", tags=["Account data"])


class ExportRequest(BaseModel):
    password: str = Field("", max_length=passwords.MAX_LENGTH)


@router.post("/export")
async def export_account(req: ExportRequest, request: Request, session: AsyncSession = Depends(get_db),
                         user: AppUser = Depends(auth.require_auth)):
    """Everything of the manager's cars, decrypted files included, without secrets, plus the «my data» part (the import ignores it).
    The file is the user's: no size cap (the raw readings go only for the last READINGS_DAYS days). It asks for the password (a
    POST since 28-11-2026): with a borrowed session one could take every document and every position away."""
    await confirm_password(request, user, req.password)
    data = await account_transfer.export_account(session, user.id, user.username)
    name = f"evbro-{user.username}-{datetime.date.today().isoformat()}.zip"
    return Response(content=data, media_type="application/zip", headers={"Content-Disposition": uploads.content_disposition(name)})


@router.post("/my-data")
async def export_my_data(req: ExportRequest, request: Request, session: AsyncSession = Depends(get_db),
                         user: AppUser = Depends(auth.require_auth)):
    """What this account holds about itself (account, sessions, notices, orders it sent, cars shared with it…), without secrets
    and without anything of another account. Any account: a member could not get anything of its own until 29-11-2026. Asks for
    the password like the full export: it carries the places of the notices and the IPs of the sessions."""
    await confirm_password(request, user, req.password)
    data = await account_transfer.export_my_data(session, user)
    name = f"evbro-{user.username}-mis-datos-{datetime.date.today().isoformat()}.zip"
    return Response(content=data, media_type="application/zip", headers={"Content-Disposition": uploads.content_disposition(name)})


@router.post("/import")
async def import_account(file: UploadFile = File(...), session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    # The upload is already in its temporary file (on the data volume: entrypoint.sh points TMPDIR there): the ZIP is read from it,
    # not copied into memory (security audit of 27-11-2026, M4). body_limit.py has already stopped anything over the limit.
    size = file.size if file.size is not None else 0
    if size > account_transfer.MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="El fichero es demasiado grande (máximo 500 MB).")
    if size == 0 and not (await file.read(1)):
        raise HTTPException(status_code=422, detail="El fichero está vacío.")
    owned = (await session.execute(select(func.count()).select_from(Vehicle).where(Vehicle.owner_id == user.id))).scalar_one()
    room = None if user.vehicle_limit < 0 else max(0, user.vehicle_limit - owned)
    try:
        return await account_transfer.import_account(session, user.id, file.file, room)
    except account_transfer.ImportError_ as ex:
        raise HTTPException(status_code=ex.status_code, detail=ex.detail) from ex
