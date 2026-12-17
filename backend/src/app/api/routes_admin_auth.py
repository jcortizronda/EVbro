"""Access to the admin console: first administrator (with the setup code), sign in/out and password. Served only by the admin console app."""
from __future__ import annotations

import asyncio
import hmac
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import i18n
from app.api.routes_auth import check_account_brake
from app.config import settings
from app.db.models import AppUser
from app.db.session import get_db
from app.security import auth, passwords
from app.security.throttle import AccountBrake, LoginThrottle, check_throttle
from app.services import admin_audit, catalog_remote, usage_reports

_LOGGER = logging.getLogger("app.api.admin_auth")
router = APIRouter(prefix="/auth", tags=["AdminAuth"])

# Own counters: the console and the app are different doors and must not lock each other out.
ip_throttle = LoginThrottle(max_failures=8)
pair_throttle = LoginThrottle(max_failures=5)
account_brake = AccountBrake()              # failures for one name from many addresses (E2; see routes_auth)
GENERIC_LOGIN_ERROR = "Usuario o contraseña incorrectos."


# Bounded like the app's (security audit of 27-11-2026, E11): the console hashes what it receives, so an oversized field must be
# refused before any work. The limits are far above anything valid (a username is 3–40 characters, the setup code about 12).
class Credentials(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=passwords.MAX_LENGTH)


class SetupRequest(Credentials):
    setup_code: str = Field(max_length=256)
    # The two questions of the first-run form; None = not answered (the console asks later)
    catalog: Optional[str] = Field(default=None, pattern="^(online|own)$")
    telemetry: Optional[bool] = None


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=passwords.MAX_LENGTH)
    new_password: str = Field(max_length=passwords.MAX_LENGTH)


def _normalize(raw: str) -> str:
    return (raw or "").strip().lower()


@router.get("/status")
async def status(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    found = await auth.get_session(db, auth.session_token(request, admin=True), admin=True)
    user = found[1] if found else None
    if found:                   # the cookie follows its session, like the app's (see routes_auth.auth_status)
        auth.refresh_session_cookie(response, request, found[0], admin=True)
    setup_required = (await auth.admin_count(db)) == 0
    out = {"authenticated": user is not None, "username": user.username if user else None, "setup_required": setup_required}
    if setup_required:          # what the first-run form can offer (public addresses only)
        out.update(catalog_server=catalog_remote.default_server(), telemetry_available=bool((settings.TELEMETRY_URL or "").strip()))
    return out


@router.post("/setup")
async def setup_first_admin(req: SetupRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    """Creates the first administrator. Only works while there is none, and needs the setup code (printed in the log)."""
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    check_throttle((ip_throttle, f"ip:{net}"))
    stamp = ip_throttle.begin(f"ip:{net}")           # counted before the lookup, taken back if the code is right (B2)
    if await auth.admin_count(db) > 0:
        raise HTTPException(status_code=409, detail="Ya hay un administrador configurado.")
    if not hmac.compare_digest(req.setup_code.strip().encode(), auth.get_setup_code().encode()):
        raise HTTPException(status_code=403, detail="Código de configuración incorrecto.")
    ip_throttle.forgive(f"ip:{net}", stamp)
    username = _normalize(req.username)
    if not 3 <= len(username) <= 40:
        raise HTTPException(status_code=422, detail="El usuario debe tener entre 3 y 40 caracteres.")
    problem = passwords.password_problem(req.password, username)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    user = AppUser(username=username, password_hash=await asyncio.to_thread(passwords.hash_password, req.password), role="admin", is_admin=True,
                   vehicle_limit=0, member_limit=0)        # the administrator owns nothing
    db.add(user)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        taken = (await db.execute(select(AppUser.id).where(AppUser.username == username, AppUser.is_admin.is_(True)))).first() is not None
        _LOGGER.error("Could not create the administrator '%s': %s", username, exc)
        raise HTTPException(status_code=409, detail="Ya hay un administrador con ese nombre." if taken
                            else "No se pudo crear la cuenta. Inténtalo de nuevo en un momento.") from None
    await db.refresh(user)
    await auth.open_session(db, user, request, response, admin=True)
    _LOGGER.info("Administrator '%s' created from %s.", username, ip)
    return {"status": "ok", "username": username, **await _first_run_choices(db, user, req)}


async def _first_run_choices(db: AsyncSession, user: AppUser, req: SetupRequest) -> dict:
    """Applies the answers of the first-run form. A failure here never undoes the account: it is reported and can be retried."""
    out: dict = {}
    if req.telemetry is not None and (settings.TELEMETRY_URL or "").strip():
        await usage_reports.set_enabled(db, req.telemetry)
        await admin_audit.log(db, user, "usage_reports.enabled" if req.telemetry else "usage_reports.disabled")
    if req.catalog == "own":
        await catalog_remote.mark_decided(db)
        await admin_audit.log(db, user, "catalog.source", "own")
    elif req.catalog == "online":
        try:
            await catalog_remote.connect_default(db)
            await admin_audit.log(db, user, "catalog.connect", catalog_remote.default_server() or "")
        except catalog_remote.RemoteError as ex:
            out["catalog_error"] = ex.detail
    return out


@router.post("/login")
async def login(req: Credentials, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    username = _normalize(req.username)
    pair_key = f"{net}|{username}"
    check_throttle((ip_throttle, f"ip:{net}"), (pair_throttle, pair_key))
    brake_stamp = check_account_brake(account_brake, username)
    ip_stamp = ip_throttle.begin(f"ip:{net}")             # counted before the hash, taken back if it is right (B2)
    pair_throttle.begin(pair_key)
    user = (await db.execute(select(AppUser).where(AppUser.username == username, AppUser.is_admin.is_(True)))).scalar_one_or_none()
    if user is not None:
        ok = await asyncio.to_thread(passwords.verify_password, req.password, user.password_hash)
    else:
        await asyncio.to_thread(passwords.burn_time, req.password)
        ok = False
    if ok and not await auth.account_usable(db, user):
        ok = False
    if not ok:
        _LOGGER.warning("Failed console login attempt for '%s' from %s", username[:40], ip, extra={"telemetry": False})
        raise HTTPException(status_code=401, detail=GENERIC_LOGIN_ERROR)
    ip_throttle.forgive(f"ip:{net}", ip_stamp)
    pair_throttle.reset(pair_key)
    account_brake.forgive(f"user:{username}", brake_stamp)
    await auth.open_session(db, user, request, response, admin=True)
    auth.set_language_cookie(response, request, user.language, admin=True)   # the console reloads in the administrator's language
    await admin_audit.log(db, user, "login", request=request)
    return {"status": "ok", "username": user.username, "language": user.language}


class LanguageRequest(BaseModel):
    language: str = Field(max_length=16)


@router.put("/language")
async def update_language(req: LanguageRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db),
                          user: AppUser = Depends(auth.require_admin)):
    """The language of the console for this administrator (app.i18n); the cookie mirrors it like in the app."""
    if req.language not in i18n.SUPPORTED:
        raise HTTPException(status_code=422, detail="Idioma no admitido.")
    user.language = req.language
    await db.commit()
    auth.set_language_cookie(response, request, req.language, admin=True)
    return {"status": "ok", "language": req.language}


@router.post("/logout")
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    await auth.revoke_session(db, auth.session_token(request, admin=True))
    auth.clear_session_cookie(response, auth.ADMIN_COOKIE_NAME)
    return {"status": "ok"}


@router.post("/password")
async def change_password(req: PasswordChange, request: Request, db: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_admin)):
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    check_throttle((ip_throttle, f"ip:{net}"))
    stamp = ip_throttle.begin(f"ip:{net}")           # counted before the hash, taken back if it is right (B2)
    if not await asyncio.to_thread(passwords.verify_password, req.current_password, user.password_hash):
        raise HTTPException(status_code=403, detail="La contraseña actual no es correcta.")
    ip_throttle.forgive(f"ip:{net}", stamp)
    problem = passwords.password_problem(req.new_password, user.username)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    user.password_hash = await asyncio.to_thread(passwords.hash_password, req.new_password)
    await db.commit()
    await auth.revoke_user_sessions(db, user.id, keep_token=auth.session_token(request, admin=True))
    return {"status": "ok"}
