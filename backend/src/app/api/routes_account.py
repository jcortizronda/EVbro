"""Routes to manage and authenticate Ebro / Chery accounts from the web interface."""
from __future__ import annotations

import asyncio
import functools
import hmac
import logging
import re
import time
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import entitlements
from app.api import ebro_errors
from app.api.request_timing import waits_for_ebro
from app.api.routes_auth import ip_throttle
from app.config import settings
from app.core import brands, ebro_account, ebro_login, ebro_reset
from app.core.brands import BrandIncomplete
from app.core.errors import CommandError
from app.db.models import AppUser, EbroAccount, MqttLink, Vehicle, email_index_of, phone_index_of
from app.db.session import get_db
from app.i18n import M, _, get_language
from app.security import auth, passwords
from app.security.access import foreign_vins, is_root, space_owner_id
from app.security.netguard import private_link_problem
from app.security.throttle import LoginThrottle, check_throttle
from app.services import (
    cloud_brand,
    command_policy,
    exit_survey,
    mqtt_hub,
    storage,
    tenant,
    vehicle_permissions,
    vehicle_registration,
    zones,
)
from app.services.accounts import (
    account_ctx,
    active_account,
    change_account_password,
    change_account_pin,
    ebro_language,
    fetch_account_vehicles,
    reset_captcha,
    reset_password_with_code,
    reset_pin_with_code,
    reset_scene,
    reset_send_code,
    reset_send_sms,
)
from app.services.car_events import CarEventHub
from app.services.cloud_brand import DefaultEnvError
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.services.command_policy import pin_throttle, pin_throttle_key
from app.services.ebro_sessions import account_session_path, remove_account_session, remove_car_session
from app.services.mqtt_hub import MqttHub, MqttLinkConfig
from app.services.notification_service import NotificationService
from app.services.poller import VehiclePoller
from app.timeutil import utcnow
from app.validation import RequestModel

_LOGGER = logging.getLogger("app.api.account")
router = APIRouter(prefix="/account", tags=["Account"])
HOME_WIDGET_KEY = re.compile(r"[a-z][a-z_]{0,23}")


class EbroLoginRequest(BaseModel):
    phone: str = Field(default="", max_length=32)
    password: str = Field(max_length=128)
    pin: Optional[str] = Field(default=None, max_length=32)
    area_code: str = Field(default="34", max_length=5)
    # The brand of the car's cloud (core/brands.py) and what the account signs in with; the brands offered, and how each signs
    # in, are in `GET /status` (`brands`; services/cloud_brand.py).
    brand: str = Field(default="ebro", max_length=32)
    login_type: Literal["phone", "email"] = "phone"
    email: Optional[str] = Field(default=None, max_length=254)


EMAIL_FORMAT = re.compile(r"[^@\s]{1,64}@[^@\s]{1,251}\.[^@\s.]{2,63}")


def mask_phone(phone: str) -> str:
    """Masks the phone number for visual privacy (e.g. +34 6** *** 890)."""
    clean = phone.strip()
    if len(clean) >= 9:
        return f"{clean[:3]} {'*' * (len(clean) - 6)} {clean[-3:]}"
    return clean


def mask_email(email: str) -> str:
    """Masks an e-mail like the phone: the first letter and the domain (e.g. a***@example.org)."""
    user, _, domain = (email or "").strip().partition("@")
    return f"{user[:1]}***@{domain}" if user and domain else "***"


def _reset_kind(account: EbroAccount) -> Optional[str]:
    """How this account resets its password or PIN with a code (core/ebro_reset.py): "puzzle" (Ebro: the cloud's slide puzzle, then
    an SMS), "aliyun_sms" / "aliyun_email" (the other brands: Alibaba's captcha, then the code by SMS or by e-mail), or None."""
    try:
        flow = brands.get(account.brand).reset_flow
    except KeyError:
        return None
    if flow == "v2":
        return "puzzle" if account.login_type == "phone" else None
    if flow == "v3":
        return "aliyun_email" if account.login_type == "email" else "aliyun_sms"
    return None


def _account_login_label(account: EbroAccount) -> dict:
    """What the account card shows of what the account signs in with, masked."""
    if account.login_type == "email":
        return {"phone": None, "email": mask_email(account.email or "")}
    return {"phone": mask_phone(account.phone or ""), "email": None}


@router.get("/status")
async def get_account_status(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Returns the connection status of this user's official Ebro account."""
    account = await active_account(session, user.id)

    # Only the cars this account owns that come from the Ebro account (cars added by hand are not part of it)
    v_stmt = select(Vehicle).where(Vehicle.owner_id == user.id, Vehicle.is_manual == False)
    vehicles = (await session.execute(v_stmt)).scalars().all()

    # The brands an account can be connected with here (services/cloud_brand.py), for the connection form's brand choice
    brands_offered = cloud_brand.offered()
    if account:
        return {
            "connected": True,
            # False while the cloud rejects the stored session and password: the manager has to connect the account again
            "session_ok": not VehiclePoller.get_instance().session_lost(account.id, account.last_login),
            "source": "web_login",
            **_account_login_label(account),
            "brand": account.brand,
            "login_type": account.login_type,
            "reset": _reset_kind(account),
            "brands": brands_offered,
            "area_code": account.area_code,
            "has_pin": bool(account.pin) or bool(settings.EBRO_PIN),
            "pin_policy": user.pin_policy or command_policy.DEFAULT_POLICY,
            "last_login": account.last_login.isoformat() if account.last_login else None,
            "vehicles_count": len(vehicles),
            "vehicles": [{"vin": v.vin, "name": v.name, "model": v.model} for v in vehicles],
        }

    # if there is none in the DB, check whether it was set through an environment variable (the server account belongs to the administrator)
    if user.role == "admin" and settings.EBRO_PHONE and settings.EBRO_PASSWORD:
        return {
            "connected": True,
            "source": "env_variables",
            "phone": mask_phone(settings.EBRO_PHONE),
            "brand": "ebro",
            "login_type": "phone",
            "brands": brands_offered,
            "area_code": settings.EBRO_AREA_CODE,
            "has_pin": bool(settings.EBRO_PIN),
            "pin_policy": user.pin_policy or command_policy.DEFAULT_POLICY,
            "last_login": None,
            "vehicles_count": len(vehicles),
            "vehicles": [{"vin": v.vin, "name": v.name, "model": v.model} for v in vehicles],
        }

    return {
        "connected": False, "pin_policy": user.pin_policy or command_policy.DEFAULT_POLICY,
        "source": None,
        "phone": None,
        "brands": brands_offered,
        "vehicles_count": len(vehicles),
        "vehicles": [{"vin": v.vin, "name": v.name, "model": v.model} for v in vehicles],
    }


@router.get("/storage")
async def get_storage(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Space taken by the files (documents, invoices, photos) of the manager's cars and their limit in MB (-1 = unlimited).
    A member sees the numbers of their manager, whose space they upload to."""
    owner_id = space_owner_id(user)
    owner = await session.get(AppUser, owner_id) if owner_id is not None else None
    if owner is None or not is_root(owner):
        return {"used_bytes": 0, "limit_mb": 0}
    return {"used_bytes": await storage.storage_usage(session, owner.id), "limit_mb": storage.effective_limit_mb(owner)}


def cloud_refusal(text: str) -> str:
    """The reason the Ebro cloud gives for refusing a login, without the «HTTP 401: » prefix and without anything that could be a
    token (the text is shown to the manager)."""
    reason = text.split("access_token")[0].strip()
    if reason.upper().startswith("HTTP ") and ":" in reason:
        reason = reason.split(":", 1)[1].strip()
    return (reason or "credenciales rechazadas")[:160]


async def _own_vins(session: AsyncSession, user_id: int) -> set:
    return {v for (v,) in (await session.execute(select(Vehicle.vin).where(Vehicle.owner_id == user_id))).all()}


def _forget_credentials(account: EbroAccount) -> None:
    """An Ebro account that stops being this manager's connected one keeps nothing to sign in with: no password, no PIN, no
    session. The row stays (its phone is the key a later reconnection finds), switched off."""
    account.is_active = False
    account.password = ""                                    # the column cannot be empty of a value: an empty one is no password
    account.pin = None
    account.token_data = None


def _remove_session_files(account_ids: List[int], vins: set) -> None:
    """The session files of accounts just emptied: each account's own file and the per-car ones of the manager's cars (and what is
    left of them on the data volume from before 30-11-2026). They are live credentials, in clear."""
    for account_id in account_ids:
        remove_account_session(account_id)
    for vin in vins:
        remove_car_session(vin)


# Connecting an Ebro account tries a phone and a password against the car maker's cloud. Without a limit a manager could use the
# server to try other people's accounts: the cloud locks the victim's account after a few failures, and the IP it remembers is the
# server's, the one everybody depends on (security audit of 27-11-2026, B3). Per manager and per phone.
ebro_login_user_throttle = LoginThrottle(max_failures=5, window_s=600)
ebro_login_phone_throttle = LoginThrottle(max_failures=3, window_s=600)


@router.post("/login", dependencies=[Depends(waits_for_ebro)])
async def login_ebro_account(req: EbroLoginRequest, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Logs in with the official Ebro account, stores the credentials in the DB and discovers vehicles. In steps (structure audit
    M1: this was one function of 140 lines): sign in, store the account, register its cars, start them."""
    brand = _login_brand(req)
    phone_clean = req.phone.strip().replace(" ", "").replace("-", "")
    area = req.area_code.strip().replace("+", "")
    pin = (req.pin or "").strip()
    if pin and brand.key == "ebro" and not ebro_account.pin_format_ok(pin):
        raise HTTPException(status_code=422, detail=_("El PIN del coche tiene {p0} dígitos.", p0=ebro_account.PIN_LENGTH))
    if pin and brand.key != "ebro" and not (pin.isdigit() and len(pin) == brand.pin_length):
        raise HTTPException(status_code=422, detail=_("El PIN del coche tiene {p0} dígitos.", p0=brand.pin_length))

    if req.login_type == "email":
        email = (req.email or "").strip()
        if not EMAIL_FORMAT.fullmatch(email):
            raise HTTPException(status_code=422, detail=_("Escribe un correo electrónico válido."))
        login_id, phone_clean = email, ""
        user_key, phone_key = f"user:{user.id}", f"email:{email.lower()}"
        _LOGGER.info("Trying to log in to the %s cloud by e-mail: %s", brand.name, mask_email(email))
    else:
        # if the user typed the phone with the +34 prefix in front, normalise it
        if phone_clean.startswith(f"+{area}"):
            phone_clean = phone_clean[len(area) + 1 :]
        elif phone_clean.startswith(area) and len(phone_clean) > 9:
            phone_clean = phone_clean[len(area) :]
        if not phone_clean:                                  # the field has a default now (an e-mail login leaves it empty)
            raise HTTPException(status_code=422, detail=_("Escribe el teléfono y la contraseña."))
        login_id = phone_clean
        user_key, phone_key = f"user:{user.id}", f"phone:{area}{phone_clean}"
        if brand.key == "ebro":
            _LOGGER.info(f"Trying to log in to the Ebro cloud for phone: +{area} {mask_phone(phone_clean)}")
        else:
            _LOGGER.info("Trying to log in to the %s cloud for phone: +%s %s", brand.name, area, mask_phone(phone_clean))

    check_throttle((ebro_login_user_throttle, user_key), (ebro_login_phone_throttle, phone_key))
    env = await _cloud_env(brand, area)
    token_data = await _ebro_sign_in(login_id, req.password, area, user, user_key, phone_key, brand.key, req.login_type)
    account_obj = await _store_ebro_account(session, req, user, phone_clean, area, token_data, brand.key, env)
    poller = VehiclePoller.get_instance()
    discovered = await _register_account_cars(session, poller, account_obj, token_data, user, req.pin)

    # every car of the account on its session before anything reads the cloud with it
    await poller.bind_sessions()
    # new account: the car's MQTT channel reconnects with it (in the background: it takes a while)
    asyncio.create_task(CarEventHub.get_instance().restart_owner(account_obj.user_id, poller))

    # if there are vehicles, trigger an initial poll
    if discovered:
        asyncio.create_task(_first_read(poller, discovered[0]["vin"]))

    return {
        "status": "ok",
        "message": f"Sesión iniciada con éxito. Se han vinculado {len(discovered)} vehículo(s).",
        "account": {
            **_account_login_label(account_obj),
            "brand": account_obj.brand,
            "area_code": area,
            "has_pin": bool(req.pin),
        },
        "vehicles": discovered,
    }


def _login_brand(req: EbroLoginRequest):
    """The brand the account is being connected with, refused with a 422 the manager can read when this server does not offer it
    (an unknown brand, or one without a known password login) or not by e-mail."""
    try:
        return cloud_brand.check_login(req.brand, req.login_type)
    except BrandIncomplete as e:
        raise HTTPException(status_code=422, detail=_("Esa marca no se puede conectar todavía en este servidor.")) from e
    except ValueError as e:
        if req.brand in brands.BRANDS:                       # a known brand that does not sign in that way
            raise HTTPException(status_code=422, detail=_("Esa cuenta no permite entrar con correo electrónico: usa el teléfono.")) from e
        raise HTTPException(status_code=422, detail=_("Esa marca no se puede conectar todavía en este servidor.")) from e


async def _cloud_env(brand, area: str) -> Optional[dict]:
    """The channel and country of a brand that takes them from its cloud (Chery: `defaultEnv`, read before the password is tried,
    as its app does at its first start; services/cloud_brand.py). None, without asking anything, for Ebro and Omoda/Jaecoo. When the
    cloud does not give them the connection stops here with a 424: nothing is stored and the password is not tried."""
    if not brand.needs_default_env:
        return None
    try:
        return await asyncio.get_running_loop().run_in_executor(CLOUD_EXECUTOR, cloud_brand.read_default_env, brand.key, area)
    except DefaultEnvError as e:
        _LOGGER.warning("The %s cloud gave no channel and country (defaultEnv): %s", brand.name, str(e)[:120])
        raise HTTPException(status_code=424, detail=_("No se pudo leer la configuración de la nube del coche. Inténtalo de nuevo en unos minutos.")) from e


def _refused_login_text(login_type: str, reason: str) -> str:
    """The 424 the manager reads when the cloud refused the login, naming what to check."""
    if login_type == "email":
        return _("No se pudo iniciar sesión: {p0}. Verifica tu correo electrónico y tu contraseña.", p0=reason)
    return _("No se pudo iniciar sesión: {p0}. Verifica tu teléfono, código de país y contraseña.", p0=reason)


async def _ebro_sign_in(phone_clean: str, password: str, area: str, user: AppUser, user_key: str, phone_key: str,
                        brand: str = "ebro", login_type: str = "phone") -> dict:
    """The password login against the car's cloud: its session, or the HTTP error the manager sees (a refusal counts against the
    throttles). `phone_clean` is what the account signs in with: the phone number, or the e-mail when `login_type` is "email"."""
    def _do_auth():
        return cloud_brand.login_with_password(brand, phone_clean, password, area, login_type)

    loop = asyncio.get_running_loop()
    try:
        token_data = await loop.run_in_executor(CLOUD_EXECUTOR, _do_auth)
    except RuntimeError as e:
        # The cloud answered and said no (`login_with_password` raises with its text, e.g. «HTTP 401: El nombre de usuario no
        # existe o la contraseña es incorrecta»): a typo of the manager, not a failure of EVbro — it used to come out as a 502
        # «could not connect» and an error in the log (09-11-2026)
        _LOGGER.warning("The Ebro cloud refused the login of user %s: %s", user.id, cloud_refusal(str(e)),
                        extra={"telemetry": False})          # a mistyped password is not a fault to report to the project
        ebro_login_user_throttle.record_failure(user_key)
        ebro_login_phone_throttle.record_failure(phone_key)
        # 424, never 401: a 401 means «no EVbro session» (the page went back to its sign-in screen) and, in front of the
        # internet, a few mistyped Ebro passwords looked like brute force to CrowdSec, which banned the manager's IP (25-11-2026)
        raise HTTPException(
            status_code=424,
            detail=_refused_login_text(login_type, cloud_refusal(str(e))),
        ) from e
    except ebro_login.LoginUnavailable as e:
        # The login server answered, but not about the credentials (a 5xx, a 429, a gateway's page): Ebro's side, not EVbro's.
        # Only «HTTP 503»: the page it sent may repeat the request, which carries the phone. One group per status in the reports,
        # so an Ebro login that changed shape (always the same status) stands apart from a server that was down for a while
        status = str(e).split(":", 1)[0][:20]
        _LOGGER.warning("The Ebro login server gave no answer about the credentials (%s)", status, extra={"telemetry_group": status})
        raise ebro_errors.unreachable() from e
    except Exception as e:
        # Only the type: a `requests` error carries the URL, and the login puts the account's phone in its query string
        _LOGGER.error("Network or cryptography error on Ebro login: %s", type(e).__name__)
        # The exception text can name internal hosts or library internals: it stays in the log.
        raise ebro_errors.unreachable() from e

    if not token_data or "access_token" not in token_data:
        err_msg = token_data.get("msg") or token_data.get("error_description") or "Credenciales incorrectas"
        ebro_login_user_throttle.record_failure(user_key)
        ebro_login_phone_throttle.record_failure(phone_key)
        raise HTTPException(
            status_code=424,
            detail=_refused_login_text(login_type, err_msg),
        )

    return token_data


async def _store_ebro_account(session: AsyncSession, req: EbroLoginRequest, user: AppUser, phone_clean: str, area: str,
                              token_data: dict, brand: str = "ebro", env: Optional[dict] = None) -> EbroAccount:
    """Saves (or updates) the manager's Ebro account and empties the one it replaces. Commits. `env`: the channel and country its
    cloud gave (`_cloud_env`), None for a brand whose record has them."""
    channel_id, country_id = (env["channel_id"], env["country_id"]) if env else (None, None)
    # 1. save or update the account in the database
    # The phone and the e-mail are encrypted: the account is found by its blind index (area code + number, models.phone_index_of;
    # or the e-mail, models.email_index_of). The index does not hold the brand: the same phone connected again with another brand
    # is the same row, which takes the new brand (one account per manager anyway)
    by_email = req.login_type == "email"
    email = (req.email or "").strip()
    acc_stmt = (select(EbroAccount).where(EbroAccount.email_index == email_index_of(email)) if by_email
                else select(EbroAccount).where(EbroAccount.phone_index == phone_index_of(area, phone_clean)))
    existing_acc = (await session.execute(acc_stmt)).scalar_one_or_none()
    if existing_acc is not None and existing_acc.user_id not in (None, user.id):
        raise HTTPException(status_code=409, detail="Esa cuenta del coche ya está conectada por otro usuario de este servidor.")

    now = utcnow()
    if existing_acc:
        existing_acc.password = req.password
        existing_acc.pin = req.pin
        existing_acc.area_code = area
        existing_acc.is_active = True
        existing_acc.token_data = token_data
        existing_acc.last_login = now
        existing_acc.user_id = existing_acc.user_id or user.id
        existing_acc.brand = brand
        existing_acc.channel_id, existing_acc.country_id = channel_id, country_id
        if by_email:
            existing_acc.email = email                       # its case as typed this time; the index does not change
        account_obj = existing_acc
    else:
        account_obj = EbroAccount(
            phone=phone_clean,
            password=req.password,
            pin=req.pin,
            area_code=area,
            is_active=True,
            token_data=token_data,
            last_login=now,
            user_id=user.id,
            brand=brand,
            login_type=req.login_type,
            email=email if by_email else None,
            channel_id=channel_id,
            country_id=country_id,
        )
        session.add(account_obj)
    await session.flush()
    # One Ebro account per manager: the session and the PIN of a manager's cars come from one account, so the previous one is
    # switched off instead of staying active next to it (with two, the last one's session and PIN went to every car). And it is
    # emptied, as «Desconectar» does: it used to stay inactive with its password, PIN and session inside (security audit of
    # 27-11-2026, M6).
    previous = (await session.execute(select(EbroAccount).where(EbroAccount.user_id == account_obj.user_id, EbroAccount.id != account_obj.id,
                                                                 EbroAccount.is_active == True))).scalars().all()
    for old_account in previous:
        _forget_credentials(old_account)
    previous_ids = [a.id for a in previous]

    await session.commit()
    await session.refresh(account_obj)
    if previous_ids:
        _remove_session_files(previous_ids, await _own_vins(session, account_obj.user_id))

    return account_obj


async def _register_account_cars(session: AsyncSession, poller: VehiclePoller, account_obj: EbroAccount, token_data: dict,
                                 user: AppUser, pin: Optional[str]) -> List[dict]:
    """Lists the account's cars with the session just obtained and registers them, each with the account's PIN. Commits."""
    loop = asyncio.get_running_loop()
    # 2. discover vehicles with the session just obtained, kept in the account's file that all its cars share (ebro_sessions.py)
    try:
        cars_list = await loop.run_in_executor(CLOUD_EXECUTOR, cloud_brand.with_account_env(fetch_account_vehicles, account_obj),
                                               token_data, await foreign_vins(session, user.id), account_session_path(account_obj.id),
                                               account_obj.brand, account_obj.area_code)
    except Exception as e:                          # noqa: BLE001 — logged; the login itself succeeded
        _LOGGER.error(f"Error listing vehicles after login: {e}")
        cars_list = []

    registered = await vehicle_registration.register_account_vehicles(session, cars_list, account_obj.user_id, account_obj.brand)
    discovered = [{"vin": r.vehicle.vin, "name": r.vehicle.name, "model": r.vehicle.model, "is_new": r.is_new} for r in registered]
    for r in registered:
        v_ctx = poller.context(r.vehicle.vin)
        # the PIN of the newly connected account replaces the previous one (empty if none is given) and the
        # anti-lockout is reset: these are new credentials, not retries of the old ones.
        v_ctx.pin = (pin or "").strip()
        v_ctx.reset_pin_lockout()

    await session.commit()

    return discovered


FIRST_READ_RETRY_S = 20


async def _first_read(poller: VehiclePoller, vin: str) -> None:
    """The first read of a car just connected. A token the cloud has just issued is sometimes refused for a few seconds (A00000 on
    the three endpoints 2 s after connecting, fine 20 s later; 08-11-2026): an empty first read is tried once more."""
    if await poller.poll_vehicle(vin, force=True) is None:
        await asyncio.sleep(FIRST_READ_RETRY_S)
        await poller.poll_vehicle(vin, force=True)
    await vehicle_permissions.refresh(poller, vin)      # what the car may do, as its cloud says (never raises)


class UpdatePinRequest(BaseModel):
    pin: str = Field(max_length=32)
    current_pin: Optional[str] = Field(default=None, max_length=32)    # the stored one: needed to replace it (not to delete it)


async def _confirm_stored_pin(session: AsyncSession, user: AppUser, typed: Optional[str]) -> None:
    """The typed PIN must be the stored one before something that weakens the PIN's protection: lowering when it is asked,
    opening orders over MQTT, replacing it. A session alone (a phone left unlocked, a stolen cookie, an administrator who reset the
    password) knows the EVbro password at most, never the PIN (security audit, 27-11-2026). Compared locally, with the same retry
    limit as an order."""
    account = await active_account(session, user.id)
    stored = ((account.pin if account else None) or "").strip()
    if not stored:
        raise HTTPException(status_code=409, detail=_("Guarda primero el PIN en Ajustes → Cuenta."))
    key = f"pin-confirm:{user.id}"
    wait = pin_throttle.retry_after(key)
    if wait:
        raise HTTPException(status_code=429, headers={"Retry-After": str(wait)},
                            detail=_("Demasiados PIN incorrectos. Espera {p0} min antes de reintentar.", p0=max(1, wait // 60)))
    typed = (typed or "").strip()
    if not typed:
        raise HTTPException(status_code=422, detail=_("Escribe el PIN para confirmar este cambio."))
    if not hmac.compare_digest(typed.encode(), stored.encode()):
        pin_throttle.record_failure(key)
        raise HTTPException(status_code=403, detail=_("El PIN no coincide con el guardado."))
    pin_throttle.reset(key)


@router.post("/pin")
async def update_account_pin(req: UpdatePinRequest, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Saves or updates the remote control PIN of the active account."""
    account = await active_account(session, user.id)
    if not account:
        raise HTTPException(status_code=404, detail="No hay ninguna cuenta del coche conectada.")

    clean_pin = req.pin.strip() if req.pin else None
    if clean_pin and not ebro_account.pin_format_ok(clean_pin):
        raise HTTPException(status_code=422, detail=_("El PIN del coche tiene {p0} dígitos.", p0=ebro_account.PIN_LENGTH))
    replacing = bool(clean_pin and (account.pin or "").strip() and clean_pin != (account.pin or "").strip())
    if replacing:
        await _confirm_stored_pin(session, user, req.current_pin)       # deleting it needs nothing: that takes power away
    # Deleting the PIN takes with it what was allowed by proving it: «never ask for the PIN» and opening orders over MQTT. Otherwise
    # a session alone could delete it, store a made-up one, «confirm» with that one, and leave the car open to orders without a PIN
    # for the day the owner stores the good PIN again (audit review of 28-11-2026).
    deleting = bool(not clean_pin and (account.pin or "").strip())
    link = None
    if deleting:
        db_user = await session.get(AppUser, user.id)
        if db_user is not None and db_user.pin_policy == "never":
            db_user.pin_policy = command_policy.DEFAULT_POLICY
        link = await _mqtt_link(session, user.id)
        if link is not None and link.allow_open_commands:
            link.allow_open_commands = False
        else:
            link = None
    account.pin = clean_pin
    await session.commit()
    if replacing:
        await NotificationService.notify_security_change(user.id, M("Se ha cambiado el PIN guardado en EVbro."))
    if deleting:
        await NotificationService.notify_security_change(user.id, M("Se ha borrado el PIN guardado en EVbro. Las órdenes que abren el coche vuelven a pedirlo."))
        if link is not None:
            await MqttHub.get_instance().reload_user(user.id)

    # changing the PIN is an explicit remedy: the anti-lockout and the cached taskId (tied to the
    # previous PIN) are reset, just as the integration did when the PIN was reconfigured.
    poller = VehiclePoller.get_instance()
    own = await _own_vins(session, user.id)
    for vin, ctx in poller.contexts().items():
        if vin in own:                                       # a PIN only reaches the cars of the account it belongs to
            ctx.pin = clean_pin or ""
            ctx.reset_pin_lockout()
    for vin in own:                                          # the retry limit is per car: only this account's cars are released
        pin_throttle.reset(pin_throttle_key(vin))

    return {
        "status": "ok",
        "has_pin": bool(clean_pin),
        "message": "PIN de control remoto actualizado con éxito."
    }


class EbroPasswordChange(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: str = Field(max_length=128)


# Failed changes per Ebro account: the cloud blocks the account after a few wrong passwords (5 minutes after five, docs/security.md)
ebro_password_throttle = LoginThrottle(max_failures=2, window_s=600)


@router.post("/ebro-password", dependencies=[Depends(waits_for_ebro)])
async def change_ebro_password(req: EbroPasswordChange, session: AsyncSession = Depends(get_db),
                               user: AppUser = Depends(auth.require_auth)):
    """Changes the password of the connected Ebro account in the Ebro cloud (the one the official app uses) and keeps the new one,
    with a new session for every car of the account. Tried against the real cloud on 24-11-2026 (docs/ebro-protocol.md)."""
    account = await active_account(session, user.id)
    if not account:
        raise HTTPException(status_code=404, detail="No hay ninguna cuenta del coche conectada.")
    key = f"ebro-password:{account.id}"
    check_throttle((ebro_password_throttle, key))
    if not ebro_account.password_format_ok(req.new_password):
        raise HTTPException(status_code=422, detail=_("La contraseña nueva debe tener de 8 a 16 caracteres, con letras, números y algún carácter especial."))
    if req.new_password == req.current_password:
        raise HTTPException(status_code=422, detail=_("La contraseña nueva es igual que la actual."))
    # The one EVbro keeps is the one that works (the session opens with it): a different one is a typo, refused here without
    # spending one of the attempts the cloud allows before blocking the account
    if account.password and not hmac.compare_digest(req.current_password.encode(), account.password.encode()):
        ebro_password_throttle.record_failure(key)
        raise HTTPException(status_code=422, detail=_("La contraseña actual no coincide con la de la cuenta del coche conectada."))

    loop = asyncio.get_running_loop()
    try:
        async with VehiclePoller.get_instance().session_cloud_lock(account_session_path(account.id)):
            outcome = await loop.run_in_executor(CLOUD_EXECUTOR, cloud_brand.with_account_env(change_account_password, account),
                                                 account_session_path(account.id),
                                                 account.login_id, account.area_code or "34", req.current_password, req.new_password,
                                                 account.brand, account.login_type)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        _LOGGER.error("Network error changing the Ebro password of account %s: %s", account.id, type(e).__name__)
        raise ebro_errors.unreachable() from e

    if not outcome["changed"]:
        ebro_password_throttle.record_failure(key)
        _LOGGER.warning("The Ebro cloud refused the password change of account %s: %s", account.id, outcome["reason"],
                        extra={"telemetry": False})
        raise HTTPException(status_code=424, detail=_("La nube del coche no ha cambiado la contraseña: {p0}", p0=outcome["reason"]) if outcome["reason"]
                            else _("La nube del coche no ha cambiado la contraseña y no ha dicho por qué."))

    ebro_password_throttle.reset(key)
    account.password = req.new_password
    if outcome["token_data"]:
        account.token_data = outcome["token_data"]
        account.last_login = utcnow()
    await session.commit()
    _LOGGER.info("Ebro password changed for account %s (new session: %s)", account.id, bool(outcome["token_data"]))
    if outcome["token_data"]:
        poller = VehiclePoller.get_instance()
        await poller.bind_sessions()
        asyncio.create_task(CarEventHub.get_instance().restart_owner(account.user_id, poller))
    return {"status": "ok", "session_renewed": bool(outcome["token_data"])}


class EbroPinChange(BaseModel):
    vin: str = Field(max_length=32)
    current_pin: str = Field(max_length=8)
    new_pin: str = Field(max_length=8)


# Failed PIN changes per Ebro account (on top of the core's own wrong-PIN lockout, which counts the cloud's refusals per car)
ebro_pin_throttle = LoginThrottle(max_failures=2, window_s=600)


@router.post("/ebro-pin", dependencies=[Depends(waits_for_ebro)])
async def change_ebro_pin(req: EbroPinChange, request: Request, session: AsyncSession = Depends(get_db),
                          user: AppUser = Depends(auth.require_auth)):
    """Changes the car-control PIN of the connected Ebro account IN THE EBRO CLOUD (the one the official app asks for), through one
    of the account's cars. Not the PIN stored in EVbro (`POST /pin`), which is only EVbro's copy: that copy, if there is one, is
    replaced by the new PIN once the cloud accepts it. Worked against the real cloud on 24-11-2026 (docs/ebro-protocol.md)."""
    account = await active_account(session, user.id)
    if not account:
        raise HTTPException(status_code=404, detail="No hay ninguna cuenta del coche conectada.")
    car = (await session.execute(select(Vehicle).where(Vehicle.vin == req.vin, Vehicle.owner_id == user.id,
                                                       Vehicle.is_manual == False))).scalar_one_or_none()
    if car is None:
        raise HTTPException(status_code=404, detail=_("Ese coche no es de la cuenta conectada."))
    key = f"ebro-pin:{account.id}"
    check_throttle((ebro_pin_throttle, key))
    current, new = req.current_pin.strip(), req.new_pin.strip()
    if not ebro_account.pin_format_ok(new):
        raise HTTPException(status_code=422, detail=_("El PIN nuevo tiene que tener 6 dígitos."))
    if not current.isdigit():
        raise HTTPException(status_code=422, detail=_("Escribe el PIN actual."))
    if new == current:
        raise HTTPException(status_code=422, detail=_("El PIN nuevo es igual que el actual."))
    # The current PIN is checked by the Ebro cloud (`checkPassword`), as the official app does; EVbro's stored copy is not required
    # to match it (24-11-2026: it was, and it got in the way). The wrong-PIN lockout and the throttle below keep the account safe.

    poller = VehiclePoller.get_instance()
    ctx = poller.context(car.vin)
    ip = auth.client_ip(request)
    loop = asyncio.get_running_loop()
    try:
        async with poller.cloud_lock(car.vin):
            outcome = await loop.run_in_executor(CLOUD_EXECUTOR, change_account_pin, ctx, current, new)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except CommandError as e:
        ebro_pin_throttle.record_failure(key)
        await poller.audit_command(car.vin, "cambiar_pin_ebro", None, False, e.code or e.reason, str(e), ip)
        raise HTTPException(status_code=424, detail=_("La nube del coche no ha aceptado el PIN actual: {p0}", p0=str(e))) from e
    except Exception as e:
        _LOGGER.error("Network error changing the Ebro PIN of account %s: %s", account.id, type(e).__name__)
        raise ebro_errors.unreachable() from e

    if not outcome["changed"]:
        ebro_pin_throttle.record_failure(key)
        await poller.audit_command(car.vin, "cambiar_pin_ebro", None, False, str(outcome["code"]), outcome["reason"], ip)
        if outcome["unconfirmed"]:
            raise HTTPException(status_code=424, detail=_("La nube del coche respondió sin error, pero todavía no acepta el PIN nuevo. Prueba en unos minutos una orden con el PIN de siempre; EVbro no ha cambiado el PIN guardado."))
        raise HTTPException(status_code=424, detail=_("La nube del coche no ha cambiado el PIN: {p0}", p0=outcome["reason"]) if outcome["reason"]
                            else _("La nube del coche no ha cambiado el PIN y no ha dicho por qué."))

    ebro_pin_throttle.reset(key)
    await poller.audit_command(car.vin, "cambiar_pin_ebro", None, True, str(outcome["code"]), "PIN de la cuenta cambiado", ip)
    stored = await _adopt_new_pin(session, account, user, poller, new)
    _LOGGER.info("Ebro PIN changed for account %s through %s (stored copy updated: %s)", account.id, car.vin[-6:], stored)
    return {"status": "ok", "stored_pin_updated": stored}


async def _adopt_new_pin(session: AsyncSession, account: EbroAccount, user: AppUser, poller: VehiclePoller, new: str) -> bool:
    """The cloud has a new PIN: EVbro's copy (if there is one) becomes it, and the account's cars drop their lockout and the taskId
    minted with the old one. Returns whether there was a copy."""
    stored = bool(account.pin)
    if stored:
        account.pin = new
        await session.commit()
    for vin in await _own_vins(session, user.id):
        own_ctx = poller.known_context(vin)
        if own_ctx is not None:
            if stored:
                own_ctx.pin = new
            own_ctx.reset_pin_lockout()
        pin_throttle.reset(pin_throttle_key(vin))
    return stored


# ───────────────────────── Resetting the Ebro password or PIN with a code by SMS ─────────────────────────
# The cloud only sends the SMS after a puzzle captcha (core/ebro_reset.py). The puzzle waiting for an answer is kept here, per
# manager, with its secret key (never sent to the browser); each one is good for one try.
RESET_PURPOSES = {"pin": ebro_reset.MODULE_PIN, "password": ebro_reset.MODULE_PASSWORD}
CAPTCHA_MAX_AGE_S = 300
_pending_captcha: Dict[int, Dict[str, Any]] = {}
SMS_RESEND_S = 60                                                      # the official app waits a minute between two SMS
ebro_sms_throttle = LoginThrottle(max_failures=5, window_s=600)       # SMS sent per account: five in ten minutes at most
ebro_sms_gap = LoginThrottle(max_failures=1, window_s=SMS_RESEND_S)   # and a minute between two
ebro_code_throttle = LoginThrottle(max_failures=3, window_s=600)      # wrong SMS codes per account


async def _reset_account(session: AsyncSession, user: AppUser, kinds: tuple = ("puzzle", "aliyun_sms", "aliyun_email")) -> EbroAccount:
    """The account to reset, if it resets in one of `kinds` (`_reset_kind`): Ebro's puzzle and SMS, or the other brands' Alibaba
    captcha and their code by SMS or e-mail."""
    account = await active_account(session, user.id)
    if not account:
        raise HTTPException(status_code=404, detail="No hay ninguna cuenta del coche conectada.")
    if _reset_kind(account) not in kinds:
        raise HTTPException(status_code=409, detail=_("Esta cuenta no se puede restablecer con un código desde EVbro."))
    return account


def _reset_ctx(account: EbroAccount, user: AppUser):
    """The account's context, speaking the user's language: Ebro writes the SMS and its messages in it (it used to be Italian)."""
    ctx = account_ctx(account_session_path(account.id), account.brand, account.area_code)
    ctx.accept_language = ebro_language(user.language or get_language())
    return ctx


def _check_sms_allowed(key: str) -> None:
    """A minute between two SMS, as the official app, and five in ten minutes at most (EVbro's own cap: it may face the internet)."""
    gap, cap = ebro_sms_gap.retry_after(key), ebro_sms_throttle.retry_after(key)
    if cap:
        raise HTTPException(status_code=429, headers={"Retry-After": str(cap)},
                            detail=_("Has pedido muchos SMS seguidos. Espera {p0} min antes de pedir otro.", p0=max(1, -(-cap // 60))))
    if gap:
        raise HTTPException(status_code=429, headers={"Retry-After": str(gap)},
                            detail=_("Espera {p0} s antes de pedir otro SMS.", p0=gap))


def _network(e: Exception, what: str) -> HTTPException:
    _LOGGER.error("Network error in the Ebro reset (%s): %s", what, type(e).__name__)
    return ebro_errors.unreachable()


class ResetCaptchaIn(BaseModel):
    purpose: Literal["pin", "password"]


@router.post("/ebro-reset/captcha", dependencies=[Depends(waits_for_ebro)])
async def reset_captcha_route(req: ResetCaptchaIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """A puzzle from the Ebro cloud: the background, the piece and the width `x` is measured on."""
    account = await _reset_account(session, user, ("puzzle",))
    _check_sms_allowed(f"sms:{account.id}")
    ctx = _reset_ctx(account, user)
    try:
        async with VehiclePoller.get_instance().session_cloud_lock(ctx.token_path):
            puzzle = await asyncio.get_running_loop().run_in_executor(CLOUD_EXECUTOR, reset_captcha, ctx)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        raise _network(e, "captcha") from e
    if not puzzle:
        raise HTTPException(status_code=424, detail=_("Ebro no ha dado el captcha. Inténtalo de nuevo en unos minutos."))
    _pending_captcha[user.id] = {"token": puzzle["token"], "secret_key": puzzle["secret_key"], "purpose": req.purpose, "at": time.monotonic()}
    return {"background": puzzle["background"], "piece": puzzle["piece"], "width": ebro_reset.CAPTCHA_WIDTH}


class ResetSmsIn(RequestModel):
    x: float = Field(ge=0, le=ebro_reset.CAPTCHA_WIDTH)


@router.post("/ebro-reset/sms", dependencies=[Depends(waits_for_ebro)])
async def reset_sms_route(req: ResetSmsIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Where the piece was left: if it fits, Ebro sends the code by SMS to the account's phone. Each puzzle is good for one try."""
    account = await _reset_account(session, user, ("puzzle",))
    pending = _pending_captcha.pop(user.id, None)
    if not pending or time.monotonic() - pending["at"] > CAPTCHA_MAX_AGE_S:
        raise HTTPException(status_code=409, detail=_("El captcha ha caducado: pide otro."))
    key = f"sms:{account.id}"
    _check_sms_allowed(key)
    ctx = _reset_ctx(account, user)
    try:
        async with VehiclePoller.get_instance().session_cloud_lock(ctx.token_path):
            outcome = await asyncio.get_running_loop().run_in_executor(
                CLOUD_EXECUTOR, reset_send_sms, ctx, account.phone, account.area_code or "34", RESET_PURPOSES[pending["purpose"]],
                pending["token"], pending["secret_key"], req.x)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        raise _network(e, "sms") from e
    if outcome["captcha_failed"]:
        raise HTTPException(status_code=422, detail=_("No has colocado bien la pieza. Prueba con otro captcha."))
    ebro_sms_throttle.record_failure(key)                    # every SMS asked for counts
    ebro_sms_gap.record_failure(key)
    if not outcome["sent"]:
        raise HTTPException(status_code=424, detail=_("Ebro no ha enviado el SMS: {p0}", p0=outcome["reason"]) if outcome["reason"]
                            else _("Ebro no ha enviado el SMS y no ha dicho por qué."))
    return {"status": "ok", "phone": mask_phone(account.phone), "resend_in": SMS_RESEND_S}


@router.post("/ebro-reset/scene", dependencies=[Depends(waits_for_ebro)])
async def reset_scene_route(req: ResetCaptchaIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The other brands: what Alibaba's captcha starts with, from the account's cloud (`getSceneId`). The browser solves it in the
    captcha page (`/captcha/aliyun`) and sends the proof to `/ebro-reset/send`. Never tried against those clouds."""
    account = await _reset_account(session, user, ("aliyun_sms", "aliyun_email"))
    _check_sms_allowed(f"sms:{account.id}")
    ctx = _reset_ctx(account, user)
    try:
        async with VehiclePoller.get_instance().session_cloud_lock(ctx.token_path):
            scene = await asyncio.get_running_loop().run_in_executor(CLOUD_EXECUTOR, reset_scene, ctx)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        raise _network(e, "scene") from e
    if not scene:
        raise HTTPException(status_code=424, detail=_("La nube del coche no ha dado el captcha. Inténtalo de nuevo en unos minutos."))
    _pending_captcha[user.id] = {"purpose": req.purpose, "at": time.monotonic(), "aliyun": True}
    return {"scene_id": scene["scene_id"], "prefix": scene["prefix"], "encrypted_scene_id": scene["encrypted_scene_id"],
            "region": ebro_reset.CAPTCHA_REGION}


class ResetSendIn(RequestModel):
    # Alibaba's `captchaVerifyParam`, passed on as it is (a JSON text of a few hundred characters)
    verification: str = Field(min_length=1, max_length=8192)


@router.post("/ebro-reset/send", dependencies=[Depends(waits_for_ebro)])
async def reset_send_route(req: ResetSendIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The other brands: with Alibaba's captcha solved, the cloud sends the code by SMS, or by e-mail to an account that signs in
    with one. Each captcha is good for one try. Never tried against those clouds."""
    account = await _reset_account(session, user, ("aliyun_sms", "aliyun_email"))
    pending = _pending_captcha.pop(user.id, None)
    if not pending or not pending.get("aliyun") or time.monotonic() - pending["at"] > CAPTCHA_MAX_AGE_S:
        raise HTTPException(status_code=409, detail=_("El captcha ha caducado: pide otro."))
    key = f"sms:{account.id}"
    _check_sms_allowed(key)
    ctx = _reset_ctx(account, user)
    by_email = account.login_type == "email"
    module = ebro_reset.MODULE_PIN if pending["purpose"] == "pin" else ebro_reset.password_module(ctx)
    try:
        async with VehiclePoller.get_instance().session_cloud_lock(ctx.token_path):
            outcome = await asyncio.get_running_loop().run_in_executor(
                CLOUD_EXECUTOR, functools.partial(reset_send_code, ctx, module, req.verification, phone=account.phone,
                                                  area_code=account.area_code or "", email=account.email if by_email else None))
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        raise _network(e, "send") from e
    ebro_sms_throttle.record_failure(key)                    # every code asked for counts
    ebro_sms_gap.record_failure(key)
    if not outcome["sent"]:
        raise HTTPException(status_code=424, detail=_("La nube del coche no ha enviado el código: {p0}", p0=outcome["reason"]) if outcome["reason"]
                            else _("La nube del coche no ha enviado el código y no ha dicho por qué."))
    if by_email:
        return {"status": "ok", "channel": "email", "email": mask_email(account.email or ""), "resend_in": SMS_RESEND_S}
    return {"status": "ok", "channel": "sms", "phone": mask_phone(account.phone or ""), "resend_in": SMS_RESEND_S}


def _by_email(fn, account: EbroAccount):
    """`fn` as it is for an account that signs in by phone; for one that signs in by e-mail, with its e-mail (the code went there)."""
    return functools.partial(fn, email=account.email) if account.login_type == "email" else fn


class ResetPinIn(BaseModel):
    vin: str = Field(max_length=32)
    code: str = Field(min_length=4, max_length=8)
    new_pin: str = Field(max_length=8)


@router.post("/ebro-reset/pin", dependencies=[Depends(waits_for_ebro)])
async def reset_pin_route(req: ResetPinIn, request: Request, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The new PIN with the SMS code. Not yet tried against the real cloud (docs/ebro-protocol.md)."""
    account = await _reset_account(session, user)
    car = (await session.execute(select(Vehicle).where(Vehicle.vin == req.vin, Vehicle.owner_id == user.id,
                                                       Vehicle.is_manual == False))).scalar_one_or_none()
    if car is None:
        raise HTTPException(status_code=404, detail=_("Ese coche no es de la cuenta conectada."))
    new, code = req.new_pin.strip(), req.code.strip()
    if not ebro_account.pin_format_ok(new):
        raise HTTPException(status_code=422, detail=_("El PIN nuevo tiene que tener 6 dígitos."))
    key = f"code:{account.id}"
    check_throttle((ebro_code_throttle, key))
    poller = VehiclePoller.get_instance()
    ctx = poller.context(car.vin)
    try:
        async with poller.cloud_lock(car.vin):
            outcome = await asyncio.get_running_loop().run_in_executor(CLOUD_EXECUTOR, _by_email(reset_pin_with_code, account), ctx,
                                                                       account.phone, account.area_code or "34", code, new)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        raise _network(e, "pin") from e
    ip = auth.client_ip(request)
    if not outcome["changed"]:
        ebro_code_throttle.record_failure(key)
        await poller.audit_command(car.vin, "restablecer_pin_ebro", None, False, None, outcome["reason"], ip)
        if account.brand != "ebro":
            if outcome["unconfirmed"]:
                raise HTTPException(status_code=424, detail=_("La nube del coche respondió sin error, pero todavía no acepta el PIN nuevo. Prueba en unos minutos una orden con el PIN nuevo; EVbro no ha cambiado el PIN guardado."))
            raise HTTPException(status_code=424, detail=_("La nube del coche no ha restablecido el PIN: {p0}", p0=outcome["reason"]) if outcome["reason"]
                                else _("La nube del coche no ha restablecido el PIN y no ha dicho por qué."))
        if outcome["unconfirmed"]:
            raise HTTPException(status_code=424, detail=_("Ebro respondió sin error, pero todavía no acepta el PIN nuevo. Prueba en unos minutos una orden con el PIN nuevo; EVbro no ha cambiado el PIN guardado."))
        raise HTTPException(status_code=424, detail=_("Ebro no ha restablecido el PIN: {p0}", p0=outcome["reason"]) if outcome["reason"]
                            else _("Ebro no ha restablecido el PIN y no ha dicho por qué."))
    ebro_code_throttle.reset(key)
    await poller.audit_command(car.vin, "restablecer_pin_ebro", None, True, None, "PIN de la cuenta restablecido", ip)
    stored = await _adopt_new_pin(session, account, user, poller, new)
    _LOGGER.info("Ebro PIN reset for account %s through %s (stored copy updated: %s)", account.id, car.vin[-6:], stored)
    return {"status": "ok", "stored_pin_updated": stored}


class ResetPasswordIn(BaseModel):
    code: str = Field(min_length=4, max_length=8)
    new_password: str = Field(max_length=128)


@router.post("/ebro-reset/password", dependencies=[Depends(waits_for_ebro)])
async def reset_password_route(req: ResetPasswordIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The new password with the SMS code; EVbro keeps it and signs in with it. Not yet tried against the real cloud."""
    account = await _reset_account(session, user)
    if not ebro_account.password_format_ok(req.new_password):
        raise HTTPException(status_code=422, detail=_("La contraseña nueva debe tener de 8 a 16 caracteres, con letras, números y algún carácter especial."))
    key = f"code:{account.id}"
    check_throttle((ebro_code_throttle, key))
    path = account_session_path(account.id)
    try:
        async with VehiclePoller.get_instance().session_cloud_lock(path):
            outcome = await asyncio.get_running_loop().run_in_executor(CLOUD_EXECUTOR, _by_email(reset_password_with_code, account),
                                                                       _reset_ctx(account, user), path, account.phone,
                                                                       account.area_code or "34", req.code.strip(), req.new_password)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        raise _network(e, "password") from e
    if not outcome["changed"]:
        ebro_code_throttle.record_failure(key)
        if account.brand != "ebro":
            raise HTTPException(status_code=424, detail=_("La nube del coche no ha restablecido la contraseña: {p0}", p0=outcome["reason"]) if outcome["reason"]
                                else _("La nube del coche no ha restablecido la contraseña y no ha dicho por qué."))
        raise HTTPException(status_code=424, detail=_("Ebro no ha restablecido la contraseña: {p0}", p0=outcome["reason"]) if outcome["reason"]
                            else _("Ebro no ha restablecido la contraseña y no ha dicho por qué."))
    ebro_code_throttle.reset(key)
    account.password = req.new_password
    if outcome["token_data"]:
        account.token_data = outcome["token_data"]
        account.last_login = utcnow()
    await session.commit()
    _LOGGER.info("Ebro password reset for account %s (new session: %s)", account.id, bool(outcome["token_data"]))
    if outcome["token_data"]:
        poller = VehiclePoller.get_instance()
        await poller.bind_sessions()
        asyncio.create_task(CarEventHub.get_instance().restart_owner(account.user_id, poller))
    return {"status": "ok", "session_renewed": bool(outcome["token_data"])}


class LanguageRequest(BaseModel):
    language: str = Field(pattern="^(es|en|pt)$")


@router.put("/language")
async def update_language(req: LanguageRequest, request: Request, response: Response, session: AsyncSession = Depends(get_db),
                          user: AppUser = Depends(auth.require_auth)):
    """The language of the app and of the notices for this account (Ajustes → Sistema). The cookie mirrors it so the page is
    served in that language from the next load (app.i18n)."""
    db_user = await session.get(AppUser, user.id)
    db_user.language = req.language
    await session.commit()
    auth.set_language_cookie(response, request, req.language)
    return {"status": "ok", "language": req.language}


class TimezoneRequest(BaseModel):
    timezone: Optional[str] = Field(default=None, max_length=64)       # an IANA name; None or "" = the server's


async def _timezone_state(session: AsyncSession, user: AppUser) -> Dict[str, Any]:
    name = await zones.name_of_user(session, user)
    return {"timezone": name if zones.chosen(name) is not None else None, "effective": str(zones.resolve(name)),
            "server": str(zones.server()), "can_change": is_root(user)}


@router.get("/timezone")
async def get_timezone_setting(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The time zone the account's months, days, tariff hours and schedules are counted with (Ajustes → Sistema): the one its
    manager chose (`timezone`, None = none chosen), the one in force (`effective`: that one, else the server's) and the names to
    choose from. A member account sees its manager's and cannot change it."""
    return {**await _timezone_state(session, user), "common": list(zones.COMMON), "zones": zones.names()}


@router.put("/timezone")
async def update_timezone(req: TimezoneRequest, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The manager chooses the zone of its space (services/zones.py); empty goes back to the server's. Nothing stored is rewritten:
    times are kept in UTC and months, days and tariff hours are worked out when they are asked for. A charge schedule lives in the
    car in UTC, so it keeps its real hour and is shown at the hour that is in the new zone (`schedules_moved`); no order is sent."""
    wanted = (req.timezone or "").strip() or None
    if wanted is not None and not zones.is_valid(wanted):
        raise HTTPException(status_code=422, detail="Zona horaria no válida.")
    db_user = await session.get(AppUser, user.id)
    before, after = zones.resolve(db_user.timezone), zones.resolve(wanted)
    db_user.timezone = wanted
    await session.commit()
    moved: List[Dict[str, Any]] = []
    if str(before) != str(after):
        from app.services.charge_manager import ChargeManager
        cars = (await session.execute(select(Vehicle.vin, Vehicle.name).where(Vehicle.owner_id == user.id).order_by(Vehicle.id))).all()
        for vin, name in cars:
            change = await ChargeManager.get_instance().rezone(vin, before, after)
            if change is not None:
                moved.append({"vin": vin, "name": name or vin[-6:], "from": change[0], "to": change[1]})
    return {"status": "ok", **await _timezone_state(session, db_user), "schedules_moved": moved}


class HomeLayoutRequest(BaseModel):
    widgets: List[str] = Field(max_length=40)
    page: Literal["overview", "charges", "climate", "dock"] = "overview"      # «dock»: the phone's bottom bar (features/dock.js)


def _with_page(layout: Optional[dict], page: str, widgets: Optional[List[str]]) -> Optional[dict]:
    """A new layout dict with one page set (or back to its default when `widgets` is None); None when every page is the default."""
    out = {"widgets": list(layout["widgets"])} if layout and isinstance(layout.get("widgets"), list) else {}
    pages = dict(layout.get("pages") or {}) if layout else {}
    if page == "overview":
        out.pop("widgets", None)
        if widgets is not None:
            out["widgets"] = widgets
    else:
        pages.pop(page, None)
        if widgets is not None:
            pages[page] = widgets
    if pages:
        out["pages"] = pages
    return out or None


@router.get("/home-layout")
async def get_home_layout(user: AppUser = Depends(auth.require_auth)):
    """The blocks this account shows, in order: `widgets` for Inicio and `pages.charges` / `pages.climate` for Energía and
    Confort; a missing one (or `null` for all) is that page's default layout (features/home-widgets.js)."""
    return {"layout": user.home_layout}


@router.put("/home-layout")
async def put_home_layout(req: HomeLayoutRequest, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """A personal choice of every account, also of read-only ones: it changes only how its own pages look."""
    widgets: List[str] = []
    for key in req.widgets:
        if not HOME_WIDGET_KEY.fullmatch(key or ""):
            raise HTTPException(status_code=422, detail="Widget no válido.")
        if key not in widgets:
            widgets.append(key)
    db_user = await session.get(AppUser, user.id)
    db_user.home_layout = _with_page(db_user.home_layout, req.page, widgets)       # a new dict: the JSON column sees the change
    await session.commit()
    return {"layout": db_user.home_layout}


@router.delete("/home-layout")
async def reset_home_layout(page: Literal["overview", "charges", "climate", "dock"] = "overview", session: AsyncSession = Depends(get_db),
                            user: AppUser = Depends(auth.require_auth)):
    """One page back to its default layout; the others keep theirs."""
    db_user = await session.get(AppUser, user.id)
    db_user.home_layout = _with_page(db_user.home_layout, page, None)
    await session.commit()
    return {"layout": db_user.home_layout}


class PinPolicyRequest(BaseModel):
    policy: str = Field(pattern="^(open|always|never)$")
    pin: Optional[str] = Field(default=None, max_length=32)          # needed to ask for it less often than now


# How strict each policy is: going down this list asks for the PIN
_POLICY_STRICTNESS = {"always": 2, "open": 1, "never": 0}


@router.put("/pin-policy")
async def update_pin_policy(req: PinPolicyRequest, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """When orders ask for the PIN: only the ones that open the car (default), every order, or none while a PIN is saved."""
    if req.policy == "never":
        account = await active_account(session, user.id)
        if not (account and (account.pin or "").strip()):
            raise HTTPException(status_code=409, detail="Para no pedir nunca el PIN hay que tener el PIN guardado en la cuenta.")
    db_user = await session.get(AppUser, user.id)
    current = db_user.pin_policy or "open"
    lowering = _POLICY_STRICTNESS[req.policy] < _POLICY_STRICTNESS.get(current, 1)
    if lowering:
        await _confirm_stored_pin(session, user, req.pin)
    db_user.pin_policy = req.policy
    await session.commit()
    if lowering:
        await NotificationService.notify_security_change(user.id, M("EVbro ya no pedirá el PIN para abrir el coche.") if req.policy == "never"
                                                         else M("EVbro ya solo pedirá el PIN para abrir el coche."))
    return {"status": "ok", "pin_policy": req.policy}


# ───────────────────────── the manager's own MQTT broker (Home Assistant) ─────────────────────────
class MqttLinkIn(RequestModel):
    host: str = Field(min_length=1, max_length=255)
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    username: Optional[str] = Field(default=None, max_length=120)
    password: Optional[str] = Field(default=None, max_length=200)     # empty on an existing link: the stored one is kept
    use_tls: bool = False
    topic_prefix: str = Field(default="evbro", min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
    ha_discovery: bool = True
    ha_prefix: str = Field(default="homeassistant", min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
    allow_open_commands: Optional[bool] = None      # orders that open the car: switching it on asks for `pin`; None = as it was
    pin: Optional[str] = Field(default=None, max_length=32)
    enabled: bool = True


def _mqtt_out(link: Optional[MqttLink], user_id: int) -> Dict[str, Any]:
    if link is None:
        return {"link": None}
    return {"link": {"host": link.host, "port": link.port, "username": link.username, "has_password": bool(link.password), "use_tls": link.use_tls,
                     "topic_prefix": link.topic_prefix, "ha_discovery": link.ha_discovery, "ha_prefix": link.ha_prefix, "enabled": link.enabled,
                     "allow_open_commands": bool(link.allow_open_commands),
                     **(MqttHub.get_instance().status(user_id) or {"connected": False, "last_error": None, "connected_at": None, "cars": []})}}


def _same_broker(link: MqttLink, req: "MqttLinkIn") -> bool:
    port = req.port or (8883 if req.use_tls else 1883)
    stored_port = link.port or (8883 if link.use_tls else 1883)
    return ((link.host or "").strip().lower(), stored_port, link.username or None) == (req.host.strip().lower(), port, (req.username or "").strip() or None)


async def _mqtt_link(session: AsyncSession, user_id: int) -> Optional[MqttLink]:
    return (await session.execute(select(MqttLink).where(MqttLink.user_id == user_id))).scalar_one_or_none()


@router.get("/mqtt", dependencies=[Depends(entitlements.require("integrations"))])
async def get_mqtt_link(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The manager's broker and whether EVbro is connected to it (never the password)."""
    return _mqtt_out(await _mqtt_link(session, user.id), user.id)


@router.put("/mqtt", dependencies=[Depends(entitlements.require("integrations"))])
async def save_mqtt_link(req: MqttLinkIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Saves the broker (password encrypted) and reconnects: from then on this manager's cars are published there."""
    problem = await asyncio.to_thread(private_link_problem, req.host.strip(), req.port or (8883 if req.use_tls else 1883), user.id)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    link = await _mqtt_link(session, user.id)
    new_broker = link is None or not _same_broker(link, req)
    if link is not None and new_broker and link.password and not req.password:
        # The stored password only goes to the broker it was saved for (security audit, 27-11-2026)
        raise HTTPException(status_code=422, detail=_("Al cambiar de servidor, usuario o puerto hay que volver a escribir la contraseña del broker."))
    was_open = bool(link and link.allow_open_commands and not new_broker)
    wants_open = was_open if req.allow_open_commands is None else bool(req.allow_open_commands)
    if wants_open and not was_open:
        await _confirm_stored_pin(session, user, req.pin)
    if link is None:
        link = MqttLink(user_id=user.id, host=req.host.strip())
        session.add(link)
    link.host, link.port, link.username = req.host.strip(), req.port, (req.username or "").strip() or None
    if req.password is not None and req.password != "":
        link.password = req.password
    link.use_tls, link.topic_prefix, link.ha_discovery, link.ha_prefix, link.enabled = req.use_tls, req.topic_prefix, req.ha_discovery, req.ha_prefix, req.enabled
    link.allow_open_commands = wants_open
    await session.commit()
    await session.refresh(link)
    if wants_open and not was_open:
        await NotificationService.notify_security_change(user.id, M("Home Assistant (MQTT) puede abrir el coche desde {p0}.", p0=link.host))
    elif new_broker:
        await NotificationService.notify_security_change(user.id, M("Tus coches se publican ahora por MQTT en {p0}.", p0=link.host))
    await MqttHub.get_instance().reload_user(user.id)
    await asyncio.sleep(0.3)                                   # give the first connection attempt a moment so the answer can say «conectado»
    return _mqtt_out(link, user.id)


@router.delete("/mqtt")
async def delete_mqtt_link(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    link = await _mqtt_link(session, user.id)
    if link is not None:
        await session.delete(link)
        await session.commit()
    await MqttHub.get_instance().reload_user(user.id)
    return {"link": None}


@router.post("/mqtt/test", dependencies=[Depends(entitlements.require("integrations"))])
async def test_mqtt_link(req: MqttLinkIn, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Connects once to the broker given (or the stored password when none is typed) and reports the outcome."""
    problem = await asyncio.to_thread(private_link_problem, req.host.strip(), req.port or (8883 if req.use_tls else 1883), user.id)
    if problem:
        return {"ok": False, "error": problem}
    password = req.password or None
    if not password:
        link = await _mqtt_link(session, user.id)
        password = link.password if link and _same_broker(link, req) else None      # never sent to another broker
    # `guarded`: the test connects only where this manager's links may go, to the address it checks (security audit, M5)
    config = MqttLinkConfig(host=req.host.strip(), port=req.port or (8883 if req.use_tls else 1883), username=(req.username or "").strip() or None,
                            password=password, use_tls=req.use_tls, guarded=True, owner_id=user.id, topic_prefix=req.topic_prefix,
                            client_id=f"evbro_{user.id}")
    return await mqtt_hub.test_connection(config)


class AccountDelete(BaseModel):
    confirm: str = Field(max_length=80)        # the username, typed by hand
    password: str = Field(max_length=256)
    # Optional: why it leaves (services/exit_survey.py). Kept with the username, for the administrator. Any value is taken
    # and the unknown ones are dropped there: a mangled survey must never stop somebody from deleting their account.
    reasons: List[Any] = Field(default_factory=list, max_length=20)
    comment: Optional[str] = Field(default=None, max_length=exit_survey.COMMENT_MAX)


@router.post("/delete")
async def delete_own_account(req: AccountDelete, request: Request, response: Response, session: AsyncSession = Depends(get_db),
                             user: AppUser = Depends(auth.require_auth)):
    """The manager deletes its own account and everything in its space: cars with their history, member accounts, geofences, the
    Ebro account and its session, notification channels and the stored files. It cannot be undone, so it asks twice: the
    username typed by hand (against a slip) and the password (against somebody else at an open session)."""
    user_id, username, created_at = user.id, user.username, user.created_at
    ip = auth.client_group(auth.client_ip(request))      # counted by /64 for IPv6, like the sign-in (E2)
    check_throttle((ip_throttle, f"ip:{ip}"))
    if req.confirm.strip().lower() != username:
        raise HTTPException(status_code=409, detail="Escribe tu nombre de usuario exacto para confirmar.")
    stamp = ip_throttle.begin(f"ip:{ip}")           # counted before the hash, taken back if it is right (security audit B2)
    if not await asyncio.to_thread(passwords.verify_password, req.password, user.password_hash):
        raise HTTPException(status_code=403, detail="La contraseña no es correcta.")
    ip_throttle.forgive(f"ip:{ip}", stamp)
    vins = await tenant.vins_of(session, user_id)
    removed = await tenant.delete_manager_space(session, user_id)
    await exit_survey.record(session, username, req.reasons, req.comment, created_at, removed)      # why it leaves, if it said so
    await session.commit()
    await tenant.release_manager_runtime(user_id, vins)
    auth.clear_session_cookie(response)
    _LOGGER.info("Manager #%s deleted its own account from %s.", user_id, ip)
    return {"status": "ok", "removed": removed}


@router.post("/logout")
async def logout_ebro_account(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Unlinks this user's active Ebro account and deletes its credentials: the password, the PIN and the session (in the
    database and on disk). It used to switch the account off only, while `/legal` said the credentials were deleted (security
    audit, 27-11-2026). Connecting it again asks for the password, as the first time."""
    stmt = select(EbroAccount).where(EbroAccount.is_active == True, EbroAccount.user_id == user.id)
    accounts = (await session.execute(stmt)).scalars().all()

    for a in accounts:
        _forget_credentials(a)

    await session.commit()
    _remove_session_files([a.id for a in accounts], await _own_vins(session, user.id))

    await CarEventHub.get_instance().stop_owner(user.id)

    # Without a connected account no PIN may remain in memory (only the cars of this user)
    own = await _own_vins(session, user.id)
    for vin, ctx in VehiclePoller.get_instance().contexts().items():
        if vin in own:
            ctx.pin = ""
            ctx.reset_pin_lockout()
    return {"status": "ok", "message": "Cuenta del coche desconectada."}

