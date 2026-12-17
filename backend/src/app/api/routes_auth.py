"""Access to EVbro: login and logout, password change and reset, the account's e-mail and language."""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import entitlements, previews
from app.db.models import AppUser
from app.db.session import async_session_factory, get_db
from app.i18n import _
from app.security import auth, passwords
from app.security.throttle import AccountBrake, LoginThrottle, check_throttle
from app.services import mailer, password_reset
from app.timeutil import utcnow

_LOGGER = logging.getLogger("app.api.auth")
router = APIRouter(prefix="/auth", tags=["Auth"])

# Per IP (any user) and per IP+user; an IPv6 address counts by its /64 (E2). There is no lockout per user: that way whoever
# guesses your username cannot lock you out from anywhere. Only a brake: past ten failures in 15 minutes from wherever, each new
# attempt for that name waits a little after the last one (a minute at most; security audit of 27-11-2026, E2).
ip_throttle = LoginThrottle(max_failures=8)
pair_throttle = LoginThrottle(max_failures=5)
account_brake = AccountBrake()
# «¿Olvidaste la contraseña?»: every request counts per IP; each account gets three links an hour at most (more are dropped silently)
reset_ip_throttle = LoginThrottle(max_failures=5, window_s=900)
reset_account_throttle = LoginThrottle(max_failures=3, window_s=3600)

GENERIC_LOGIN_ERROR = "Usuario o contraseña incorrectos."


# Bounded on purpose: these routes are public and hash what they receive, so an oversized field must be refused before any work.
class Credentials(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=passwords.MAX_LENGTH)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=passwords.MAX_LENGTH)
    new_password: str = Field(max_length=passwords.MAX_LENGTH)


class EmailChange(BaseModel):
    email: str | None = Field(default=None, max_length=mailer.EMAIL_MAX_LENGTH)     # empty or null = take it away
    current_password: str = Field(max_length=passwords.MAX_LENGTH)


class ResetRequest(BaseModel):
    login: str = Field(max_length=mailer.EMAIL_MAX_LENGTH)                          # the username or the account's e-mail


class ResetConfirm(BaseModel):
    token: str = Field(max_length=200)
    new_password: str = Field(max_length=passwords.MAX_LENGTH)


def _normalize_username(raw: str) -> str:
    return (raw or "").strip().lower()


def check_account_brake(brake: AccountBrake, username: str) -> float:
    """Refuses with 429 while the account name is braked; otherwise writes the attempt down and returns its stamp (to `forgive`
    it if the password is right). Every name gets the same treatment, existing or not: the brake tells nothing about accounts."""
    key = f"user:{username}"
    check_throttle((brake, key))               # the usual answer («espera 1 min»: a minute at most) and the exact Retry-After
    return brake.begin(key)


async def confirm_password(request: Request, user: AppUser, password: str, detail: str | None = None) -> None:
    """The account's own password, typed again before something that outlives a password change or takes everything away (a new
    member account, the full export, a passkey, the recovery e-mail, deleting the account): whoever borrows an open session must
    not be able to do it (security audit of 27-11-2026, M2). Failures count against the same per-IP limit as the sign-in, and
    the attempt is counted before the slow hash, so the ones still in flight count too (B2)."""
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    check_throttle((ip_throttle, f"ip:{net}"))
    stamp = ip_throttle.begin(f"ip:{net}")
    if not await asyncio.to_thread(passwords.verify_password, password or "", user.password_hash):
        raise HTTPException(status_code=403, detail=detail or _("La contraseña no es correcta."))
    ip_throttle.forgive(f"ip:{net}", stamp)


async def _hash(password: str) -> str:
    return await asyncio.to_thread(passwords.hash_password, password)


@router.get("/status")
async def auth_status(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    """Access status, so the web app knows which screen to show. The page asks every time it loads, so this is also where the
    cookie follows its session: a new expiry, and the `__Host-` name when it still had the old one (security/auth.py)."""
    found = await auth.get_session(db, auth.session_token(request))
    user = found[1] if found else None
    if found:
        auth.refresh_session_cookie(response, request, found[0])
    return {
        "authenticated": user is not None,
        "username": user.username if user else None,
        "role": user.role if user else None,
        "language": user.language if user else None,
        "vehicle_limit": user.vehicle_limit if user and user.role == "manager" else None,
        "member_limit": user.member_limit if user and user.role == "manager" else None,
        # No manager account yet: the login screen says that the administrator creates them (from the admin console)
        "no_accounts": (await db.execute(select(func.count(AppUser.id)).where(AppUser.role != "admin"))).scalar_one() == 0,
        "password_reset": mailer.enabled(),              # «¿Olvidaste la contraseña?» only when this server can send e-mail
        "email": user.email if user else None,
        # Areas this installation does not let the account use (app/entitlements.py); empty unless the installation has a rule
        "disabled_features": await entitlements.disabled_for(db, user) if user else [],
        # Preview features the administrator turned on for this account (a member: its manager's); app/previews.py
        "previews": await previews.for_account(db, user) if user else [],
        **entitlements.describe(),
    }


@router.post("/login")
async def login(req: Credentials, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    username = _normalize_username(req.username)
    pair_key = f"{net}|{username}"
    check_throttle((ip_throttle, f"ip:{net}"), (pair_throttle, pair_key))
    brake_stamp = check_account_brake(account_brake, username)
    ip_stamp = ip_throttle.begin(f"ip:{net}")             # counted before the hash, taken back if it is right (B2)
    pair_throttle.begin(pair_key)

    user = (await db.execute(select(AppUser).where(AppUser.username == username, AppUser.is_admin.is_(False)))).scalar_one_or_none()
    if user is not None:
        ok = await asyncio.to_thread(passwords.verify_password, req.password, user.password_hash)
    else:
        await asyncio.to_thread(passwords.burn_time, req.password)
        ok = False

    if ok and not await auth.account_usable(db, user):
        ok = False                              # deactivated, expired or frozen with its manager: same answer as a wrong password
    if not ok:
        # somebody (a person or a bot) typed a wrong password: for the local log and the ban tools, not a fault to report
        _LOGGER.warning("Failed login attempt for '%s' from %s", username[:40], ip, extra={"telemetry": False})
        raise HTTPException(status_code=401, detail=GENERIC_LOGIN_ERROR)

    ip_throttle.forgive(f"ip:{net}", ip_stamp)
    pair_throttle.reset(pair_key)
    account_brake.forgive(f"user:{username}", brake_stamp)
    await auth.open_session(db, user, request, response)
    auth.set_language_cookie(response, request, user.language)       # the page reloads in the account's language
    return {"status": "ok", "username": user.username, "language": user.language}


@router.post("/logout")
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    await auth.revoke_session(db, auth.session_token(request))
    auth.clear_session_cookie(response)
    return {"status": "ok"}


@router.post("/password")
async def change_password(req: PasswordChange, request: Request, db: AsyncSession = Depends(get_db),
                          user: AppUser = Depends(auth.require_auth)):
    """Changes the password and closes every other session (not the current one)."""
    await confirm_password(request, user, req.current_password, detail=_("La contraseña actual no es correcta."))
    problem = passwords.password_problem(req.new_password, user.username)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    user.password_hash = await _hash(req.new_password)
    await db.commit()
    await auth.revoke_user_sessions(db, user.id, keep_token=auth.session_token(request))
    return {"status": "ok"}


# ───────────────────────── the account's e-mail and «¿Olvidaste la contraseña?» ─────────────────────────
@router.put("/email")
async def change_email(req: EmailChange, request: Request, background: BackgroundTasks, db: AsyncSession = Depends(get_db),
                       user: AppUser = Depends(auth.require_auth)):
    """The address the reset links go to. Asks for the password: whoever borrows an open session must not be able to take the
    account over by pointing it at their own address. The old address is told (when this server sends e-mail)."""
    await confirm_password(request, user, req.current_password)
    try:
        email = mailer.normalize_email(req.email)
    except ValueError:
        raise HTTPException(status_code=422, detail=_("Ese email no parece válido.")) from None
    old = user.email
    user.email = email
    await db.commit()
    if old and old != email and mailer.enabled():
        background.add_task(mailer.send, old, *password_reset.compose_email_changed(user, email))
    _LOGGER.info("Account %s %s its recovery e-mail.", user.id, "set" if email else "removed")
    return {"status": "ok", "email": email}


async def _send_reset_links(login: str, ip: str) -> None:
    """After the answer has gone (so its timing says nothing): a link to each account the login names."""
    async with async_session_factory() as db:
        for user in await password_reset.accounts_for(db, login):
            key = f"user:{user.id}"
            if reset_account_throttle.retry_after(key) or not await auth.account_usable(db, user):
                continue
            reset_account_throttle.record_failure(key)
            link = await password_reset.issue(db, user, ip)
            subject, body, html = password_reset.compose(user, link)
            sent = await asyncio.to_thread(mailer.send, user.email, subject, body, html)
            _LOGGER.info("Password reset link for account %s %s.", user.id, "sent" if sent else "NOT sent")


@router.post("/password-reset")
async def request_password_reset(req: ResetRequest, request: Request, background: BackgroundTasks):
    """Public. Always the same answer: whoever asks learns nothing about which accounts exist or have an address."""
    if not mailer.enabled():
        raise HTTPException(status_code=404, detail=_("Este servidor no envía correos: pide al administrador que te cambie la contraseña."))
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    check_throttle((reset_ip_throttle, f"ip:{net}"))
    reset_ip_throttle.record_failure(f"ip:{net}")
    if req.login.strip():
        background.add_task(_send_reset_links, req.login, ip)
    return {"status": "ok"}


@router.post("/password-reset/confirm")
async def confirm_password_reset(req: ResetConfirm, request: Request, db: AsyncSession = Depends(get_db)):
    """Public. The new password with the link's token; every session of the account is closed."""
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    check_throttle((ip_throttle, f"ip:{net}"))
    stamp = ip_throttle.begin(f"ip:{net}")           # counted before the lookup and the hash, taken back if the link is good (B2)
    found = await password_reset.find(db, req.token.strip())
    if found is None or not await auth.account_usable(db, found[1]):
        raise HTTPException(status_code=410, detail=_("El enlace no es válido o ha caducado. Pide otro."))
    ip_throttle.forgive(f"ip:{net}", stamp)
    link, user = found
    problem = passwords.password_problem(req.new_password, user.username)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    user.password_hash = await _hash(req.new_password)
    link.used_at = utcnow()
    await db.commit()
    await auth.revoke_user_sessions(db, user.id)
    _LOGGER.info("Password of account %s reset with an e-mailed link (%s).", user.id, ip)
    return {"status": "ok", "username": user.username}
