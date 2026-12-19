"""The admin console's own routes: manager accounts and their limits, the action log, why accounts were deleted, where the
catalogue comes from and the anonymous reports. Every route requires the admin role. An installation may add more (app/extensions)."""
from __future__ import annotations

import asyncio
import datetime
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import previews
from app.config import settings
from app.db.models import AppUser, EbroAccount, Vehicle
from app.db.session import get_db
from app.i18n import M, Message
from app.security import auth, passwords
from app.services import (
    admin_audit,
    catalog_remote,
    exit_survey,
    mailer,
    password_reset,
    storage,
    tenant,
    usage_reports,
)
from app.services.notification_service import NotificationService

STORAGE_MAX_MB = 1_000_000

router = APIRouter(prefix="/admin", tags=["Admin"], dependencies=[Depends(auth.require_admin)])


class ManagerCreate(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(max_length=passwords.MAX_LENGTH)         # scrypt never works on an enormous text (E8)
    vehicle_limit: Optional[int] = Field(default=None, ge=-1, le=1000)
    member_limit: Optional[int] = Field(default=None, ge=-1, le=1000)
    storage_limit_mb: Optional[int] = Field(default=None, ge=-1, le=STORAGE_MAX_MB)     # MB of files; -1 unlimited, 0 none, None = server default


class UserUpdate(BaseModel):
    is_active: Optional[bool] = None
    new_password: Optional[str] = Field(default=None, max_length=passwords.MAX_LENGTH)
    read_only: Optional[bool] = None
    vehicle_limit: Optional[int] = Field(default=None, ge=-1, le=1000)
    member_limit: Optional[int] = Field(default=None, ge=-1, le=1000)
    storage_limit_mb: Optional[int] = Field(default=None, ge=-1, le=STORAGE_MAX_MB)     # MB of files; -1 unlimited, 0 none, None = server default
    expires_at: Optional[datetime.datetime] = None          # null removes the expiry
    # Managers only: the preview features this account (and its members) may use, the whole list each time ([] = none; app/previews.py)
    previews: Optional[List[str]] = Field(default=None, max_length=20)

    @field_validator("previews")
    @classmethod
    def _known_previews(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        wrong = previews.unknown(value or [])
        if wrong:
            raise ValueError(f"Función en vista previa desconocida: {', '.join(sorted(set(wrong)))[:120]}.")
        return value


async def _user_out(db: AsyncSession, u: AppUser) -> dict:
    """What the admin may know about an account: counts and health, never the cars themselves (no VIN, plate, position, history)."""
    vehicles = (await db.execute(select(func.count()).select_from(Vehicle).where(Vehicle.owner_id == u.id))).scalar_one()
    members = (await db.execute(select(func.count()).select_from(AppUser).where(AppUser.parent_id == u.id))).scalar_one()
    ebro = (await db.execute(select(EbroAccount.last_login).where(EbroAccount.user_id == u.id, EbroAccount.is_active.is_(True)))).first()
    return {"id": u.id, "username": u.username, "role": u.role, "is_active": u.is_active, "read_only": u.read_only, "invited_by": u.invited_by,
            "vehicle_limit": u.vehicle_limit, "member_limit": u.member_limit, "expires_at": u.expires_at.isoformat() if u.expires_at else None,
            "vehicle_count": vehicles, "member_count": members, "ebro_connected": ebro is not None,
            "storage_limit_mb": u.storage_limit_mb, "storage_limit_effective_mb": storage.effective_limit_mb(u),
            "storage_used_bytes": await storage.storage_usage(db, u.id),
            "previews": previews.known(u.previews) if u.role == "manager" else [],
            "ebro_last_login": ebro[0].isoformat() if ebro and ebro[0] else None,
            "created_at": u.created_at.isoformat() if u.created_at else None, "last_login": u.last_login.isoformat() if u.last_login else None}


def _sign_in_limiters() -> tuple:
    """The limits on signing in to the app (api/routes_auth.py and the fingerprint's, api/routes_passkey_login.py). Not the console's
    own: an administrator locked out of the console cannot reach this button anyway."""
    from app.api import routes_auth, routes_passkey_login
    return (routes_auth.ip_throttle, routes_auth.pair_throttle, routes_auth.account_brake, routes_passkey_login.options_throttle)


@router.get("/sign-in-brakes")
async def sign_in_brakes():
    """How many addresses or usernames have to wait before trying to sign in to the app again (Gestores → «Quitar bloqueos de
    entrada»). They live in memory: a restart also clears them."""
    return {"braked": sum(limiter.braked() for limiter in _sign_in_limiters())}


@router.post("/sign-in-brakes/clear")
async def clear_sign_in_brakes(request: Request, admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """Lets everybody try to sign in again at once (18-12-2026: a user who typed his phone instead of his username was held 15
    minutes, and the only way out was restarting the server). The next failures count again from zero."""
    cleared = sum(limiter.clear() for limiter in _sign_in_limiters())
    await admin_audit.log(db, admin, "signin.brakes.clear", "", f"{cleared}", request=request)
    return {"cleared": cleared}


@router.get("/audit")
async def audit_log(limit: int = 200, db: AsyncSession = Depends(get_db)):
    """What the administrators did in the console, newest first."""
    return await admin_audit.recent(db, min(max(limit, 1), 1000))


@router.post("/managers")
async def create_manager(req: ManagerCreate, request: Request, admin: AppUser = Depends(auth.require_admin),
                         db: AsyncSession = Depends(get_db)):
    """Creates a manager account directly (the administrator hands over the username and password). The administrator owns no cars."""
    await admin_audit.log(db, admin, "manager.create", req.username, request=request, commit=False)
    username = req.username.strip().lower()
    problem = passwords.username_problem(username) or passwords.password_problem(req.password, username)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    if (await db.execute(select(AppUser.id).where(AppUser.username == username, AppUser.is_admin.is_(False)))).first() is not None:
        raise HTTPException(status_code=409, detail="Ese nombre de usuario ya está en uso.")
    manager = AppUser(username=username, password_hash=await asyncio.to_thread(passwords.hash_password, req.password), role="manager",
                      vehicle_limit=req.vehicle_limit if req.vehicle_limit is not None else settings.DEFAULT_VEHICLE_LIMIT,
                      member_limit=req.member_limit if req.member_limit is not None else settings.DEFAULT_MEMBER_LIMIT,
                      storage_limit_mb=req.storage_limit_mb)
    db.add(manager)
    await db.commit()
    await db.refresh(manager)
    return await _user_out(db, manager)


@router.get("/users")
async def list_users(db: AsyncSession = Depends(get_db)):
    """Admin and manager accounts. Member accounts belong to their manager's space and are not shown here."""
    rows = (await db.execute(select(AppUser).where(AppUser.role.in_(("admin", "manager"))).order_by(AppUser.id))).scalars().all()
    return [await _user_out(db, u) for u in rows]


@router.patch("/users/{user_id}")
async def update_user(user_id: int, req: UserUpdate, request: Request, background: BackgroundTasks,
                      admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """Deactivate/reactivate an account or set a new password (the user is signed out everywhere, and told: see below)."""
    await admin_audit.log(db, admin, "user.update", str(user_id), ", ".join(sorted(req.model_fields_set - {"new_password"})) + (" + contraseña" if req.new_password else ""), request=request, commit=False)
    user = await db.get(AppUser, user_id)
    if user is None or user.role == "member":                # members are managed by their manager, not by the admin
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if req.previews is not None and user.role != "manager":   # a member has its manager's; the administrator uses no app
        raise HTTPException(status_code=422, detail="Las funciones en vista previa solo se activan en cuentas de gestor.")
    if req.is_active is False:
        if user.id == admin.id:
            raise HTTPException(status_code=409, detail="No puedes desactivar tu propia cuenta.")
        if user.role == "admin":
            admins = (await db.execute(select(func.count()).select_from(AppUser).where(AppUser.role == "admin", AppUser.is_active.is_(True)))).scalar_one()
            if admins <= 1:
                raise HTTPException(status_code=409, detail="Debe quedar al menos un administrador activo.")
    if req.new_password is not None:
        problem = passwords.password_problem(req.new_password, user.username)
        if problem:
            raise HTTPException(status_code=422, detail=problem)
        user.password_hash = await asyncio.to_thread(passwords.hash_password, req.new_password)
    if req.is_active is not None:
        user.is_active = req.is_active
    sent = req.model_fields_set
    if req.read_only is not None:
        user.read_only = req.read_only
    if req.vehicle_limit is not None:
        user.vehicle_limit = req.vehicle_limit
    if req.member_limit is not None:
        user.member_limit = req.member_limit
    if "storage_limit_mb" in sent:                          # null puts the account back on the server default
        user.storage_limit_mb = req.storage_limit_mb
    if "expires_at" in sent:
        user.expires_at = req.expires_at.replace(tzinfo=None) if req.expires_at else None
    if req.previews is not None:
        user.previews = previews.known(req.previews)
    await db.commit()
    if req.new_password is not None or req.is_active is False:
        keep = auth.session_token(request, admin=True) if user.id == admin.id else None
        await auth.revoke_user_sessions(db, user.id, keep_token=keep)
    if req.new_password is not None and user.id != admin.id and user.role != "admin":
        # Whoever sets a manager's password can sign in as that manager. It stays in the console's log, but the manager never
        # knew (security audit of 27-11-2026, E5): now the account is told on its own channels, and by e-mail when this server
        # sends e-mail and the account has an address. The console cannot switch this off.
        await NotificationService.dispatch(
            user_id=user.id, category="account", title=M("Cambio de seguridad en tu cuenta"),
            message=Message.join(" ", [M("El administrador de este servidor ha cambiado la contraseña de tu cuenta de EVbro y ha cerrado tus sesiones."),
                                       M("Si no se lo has pedido tú, cámbiala en cuanto entres y revisa Ajustes → Cuenta → «Qué tiene acceso a tu cuenta».")]))
        if user.email and mailer.can_send():
            background.add_task(mailer.send, user.email, *password_reset.compose_password_set_by_admin(user))
    return await _user_out(db, user)


@router.delete("/users/{user_id}")
async def delete_manager(user_id: int, confirm: str = "", admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """Deletes a manager's whole space (cars, history, member accounts, geofences, Ebro account, files). Irreversible: `confirm` must be the username."""
    await admin_audit.log(db, admin, "manager.delete", str(user_id), commit=False)
    user = await db.get(AppUser, user_id)
    if user is None or user.role != "manager":
        raise HTTPException(status_code=404, detail="Gestor no encontrado.")
    if confirm.strip().lower() != user.username:
        raise HTTPException(status_code=409, detail="Para borrar el espacio escribe el nombre de usuario exacto en «confirm».")
    vins = await tenant.vins_of(db, user.id)
    removed = await tenant.delete_manager_space(db, user.id)
    await db.commit()
    await tenant.release_manager_runtime(user_id, vins)
    return {"ok": True, "removed": removed}


@router.get("/exit-surveys")
async def exit_surveys(db: AsyncSession = Depends(get_db)):
    """Why managers deleted their own accounts: who, the reasons they ticked and what they wrote."""
    return await exit_survey.summary(db)


# ───────────────────────── where this server takes its catalogue from (services/catalog_remote.py) ─────────────────────────
class CatalogSourceIn(BaseModel):
    source: str = Field(pattern="^(own|remote)$")
    link: Optional[str] = Field(default=None, max_length=600)    # None = keep the stored link; "" = remove it


def _remote_http(ex: catalog_remote.RemoteError) -> HTTPException:
    return HTTPException(status_code=ex.status_code, detail=ex.detail)


@router.get("/catalog/source")
async def catalog_source(db: AsyncSession = Depends(get_db)):
    return await catalog_remote.config_state(db)


@router.post("/catalog/source/connect")
async def catalog_source_connect(admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """One click: sign up to the project's catalogue and switch to online (services/catalog_remote.connect_default)."""
    try:
        await catalog_remote.connect_default(db)
    except catalog_remote.RemoteError as ex:
        raise _remote_http(ex) from ex
    await admin_audit.log(db, admin, "catalog.connect", catalog_remote.default_server() or "")
    return await catalog_remote.config_state(db)


@router.post("/catalog/source/keep-own")
async def catalog_source_keep_own(admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """The administrator answered «only this server's catalogue»: stop asking."""
    await catalog_remote.mark_decided(db)
    await admin_audit.log(db, admin, "catalog.source", "own")
    return await catalog_remote.config_state(db)


@router.put("/catalog/source")
async def catalog_source_set(req: CatalogSourceIn, admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """Own catalogue, or the online one behind a link (`https://servidor#clave`, stored encrypted and never returned)."""
    try:
        await catalog_remote.set_config(db, req.source, req.link)
    except catalog_remote.RemoteError as ex:
        raise _remote_http(ex) from ex
    await admin_audit.log(db, admin, "catalog.source", req.source)
    return await catalog_remote.config_state(db)


@router.post("/catalog/source/sync")
async def catalog_source_sync(admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """Downloads the online catalogue now and reports how many entries the mirror holds."""
    try:
        result = await catalog_remote.sync(db)
    except catalog_remote.RemoteError as ex:
        raise _remote_http(ex) from ex
    await admin_audit.log(db, admin, "catalog.sync", str(result["entries"]))
    return {**result, **catalog_remote.serialize_config(await catalog_remote.get_config(db))}


# ───────────────────────── anonymous reports (services/usage_reports.py, docs/telemetry.md) ─────────────────────────
class TelemetryIn(BaseModel):
    enabled: bool


@router.get("/telemetry")
async def telemetry_state(db: AsyncSession = Depends(get_db)):
    """Whether this server sends its anonymous reports, where to, and how the last one went."""
    return await usage_reports.state(db)


@router.put("/telemetry")
async def telemetry_set(req: TelemetryIn, admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    if req.enabled and not (settings.TELEMETRY_URL or "").strip():
        raise HTTPException(status_code=409, detail="Este servidor no tiene dirección para los informes (TELEMETRY_URL vacía).")
    await usage_reports.set_enabled(db, req.enabled)
    await admin_audit.log(db, admin, "telemetry.enabled" if req.enabled else "telemetry.disabled")
    return await usage_reports.state(db)


@router.get("/telemetry/preview")
async def telemetry_preview(db: AsyncSession = Depends(get_db)):
    """Exactly the report that would be sent now (also while the reports are off, to decide)."""
    return await usage_reports.build_report(db)


@router.post("/telemetry/send")
async def telemetry_send(admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    if not await usage_reports.load_enabled(db):
        raise HTTPException(status_code=409, detail="Activa los informes antes de enviar uno.")
    result = await usage_reports.send(db)
    await admin_audit.log(db, admin, "telemetry.send", "ok" if result["ok"] else (result.get("error") or "error"))
    return {**result, "state": await usage_reports.state(db)}


@router.post("/telemetry/new-id")
async def telemetry_new_id(admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """A new random installation id: the reports from now on cannot be linked to the earlier ones."""
    await usage_reports.reset_install_id(db)
    await admin_audit.log(db, admin, "telemetry.new_id")
    return await usage_reports.state(db)
