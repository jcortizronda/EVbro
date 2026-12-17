"""Central mobile push notification service for Android and iOS (Web Push, Telegram, Pushover, webhook)."""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import html
import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlparse

import aiohttp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AppUser, DeviceAccess, NotificationConfig, NotificationLog, PushSubscription, Vehicle
from app.db.session import async_session_factory
from app.i18n import M, Message, Num, render
from app.security.auth import account_usable
from app.security.netguard import InsideAddress, guarded_connector, host_points_inside
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

# What each category needs switched on in the ACCOUNT's own configuration (every account chooses what it receives).
CATEGORY_FLAG: Dict[str, str] = {
    "geofence_enter": "notify_geofence_enter", "geofence_exit": "notify_geofence_exit", "maintenance": "notify_maintenance_due",
    "charge_started": "notify_charge_started", "charge_completed": "notify_charge_completed", "charge_interrupted": "notify_charge_interrupted",
    "security": "notify_security_alerts", "low_battery": "notify_low_battery", "tyre_pressure": "notify_tyre_pressure",
    "renewals": "notify_renewals", "fuel_low": "notify_fuel_low", "car_message": "notify_vehicle_faults", "windows_open": "notify_windows_open",
    "month_review": "notify_month_review",
}


def webhook_url_problem(url: Optional[str]) -> Optional[str]:
    """Why a webhook URL must not be used, or None. The server makes the call, so by default it must not be made to reach its own network
    (loopback, private ranges, link-local/metadata); `ALLOW_PRIVATE_WEBHOOKS=true` lets a trusted instance call its LAN (Home Assistant...)."""
    url = (url or "").strip()
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "La URL del webhook debe empezar por http:// o https://."
    if settings.ALLOW_PRIVATE_WEBHOOKS:
        return None
    inside = host_points_inside(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    if inside is None:
        return "No se pudo resolver el nombre del webhook."
    if inside:
        return "El webhook no puede apuntar a una dirección interna."
    return None


def push_endpoint_problem(endpoint: Optional[str]) -> Optional[str]:
    """Why a Web Push endpoint must not be used, or None. The browser's push service is always a public HTTPS server (Google, Mozilla,
    Apple, Microsoft): an endpoint that points into the server's own network is somebody using the server to reach it. There is no
    switch for this one. A name that does not resolve is let through: nothing can be reached with it."""
    try:
        parsed = urlparse((endpoint or "").strip())
        hostname, port = parsed.hostname, parsed.port or 443
    except ValueError:
        return "Suscripción de Web Push no válida."
    if parsed.scheme != "https" or not hostname:
        return "Suscripción de Web Push no válida."
    if host_points_inside(hostname, port):
        return "Suscripción de Web Push no válida."
    return None


def _push_session():
    """A `requests` session for Web Push that never follows a redirect: the push service answers 201 itself, and following a
    `Location` would let whoever registered the endpoint send the server anywhere, its own network included."""
    import requests

    class NoRedirects(requests.Session):
        def request(self, method, url, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(method, url, **kwargs)

    return NoRedirects()

# One more try after this pause when a Web Push or Telegram send fails on the network or with a 5xx (operations audit M4)
RETRY_DELAY_S = 2.0
TELEGRAM_API = "https://api.telegram.org"

# Categories an account can SILENCE instead of switching off: with the flag off the notice is still kept in its notice centre
# (the bell), but nothing is sent through its channels. Messages from the administrator (an extension of the installation).
QUIET_FLAG: Dict[str, str] = {"admin_message": "notify_admin_messages"}


class NotificationService:
    """Sends alerts to mobile devices and external channels."""

    @classmethod
    async def get_or_create_config(cls, session: AsyncSession, user_id: int) -> NotificationConfig:
        """The notification configuration of ONE account (what it wants to receive and through which channels), created with defaults."""
        config = (await session.execute(select(NotificationConfig).where(NotificationConfig.user_id == user_id))).scalar_one_or_none()
        if not config:
            config = NotificationConfig(user_id=user_id)
            session.add(config)
            await session.commit()
            await session.refresh(config)
        return config

    @classmethod
    async def recipients(cls, session: AsyncSession, vin: str) -> List[AppUser]:
        """Accounts that can see the car (its owner and the members linked to it) and may still sign in."""
        owner_id = (await session.execute(select(Vehicle.owner_id).where(Vehicle.vin == vin))).scalar_one_or_none()
        if owner_id is None:
            return []
        ids = {owner_id} | {uid for (uid,) in (await session.execute(select(DeviceAccess.user_id).where(DeviceAccess.vin == vin))).all()}
        users = (await session.execute(select(AppUser).where(AppUser.id.in_(ids)))).scalars().all()
        return [u for u in users if await account_usable(session, u)]

    # ------------------------------------------------------------------------
    # Sending through a single channel
    # ------------------------------------------------------------------------
    # The public names are what other modules call (the «Probar» of each channel, the console's messages): structure audit M3,
    # they used to call the private methods. They pass through, so a test that replaces a private one still sees every call.

    @classmethod
    async def send_telegram(cls, bot_token: str, chat_id: str, title: str, message: str) -> Tuple[bool, Optional[str]]:
        return await cls._send_telegram(bot_token, chat_id, title, message)

    @classmethod
    async def send_pushover(cls, user_key: str, api_token: str, title: str, message: str) -> Tuple[bool, Optional[str]]:
        return await cls._send_pushover(user_key, api_token, title, message)

    @classmethod
    async def send_webhook(cls, webhook_url: str, payload: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        return await cls._send_webhook(webhook_url, payload)

    @classmethod
    async def dispatch_to_user(cls, session: AsyncSession, uid: int, category: str, title: Union[str, Message],
                               message: Union[str, Message], tag: Optional[str] = None) -> List[Dict[str, Any]]:
        """Sends one notice to one account through every channel it has on (see `_dispatch_to_user`)."""
        return await cls._dispatch_to_user(session, uid, category, title, message, tag=tag)

    @classmethod
    async def _send_telegram(
        cls, bot_token: str, chat_id: str, title: str, message: str
    ) -> Tuple[bool, Optional[str]]:
        """Sends a notification through the Telegram Bot API."""
        if not bot_token or not chat_id:
            return False, "Faltan credenciales de Telegram (Bot Token o Chat ID)."

        # Rich HTML format (car and geofence names are user text: escaped, or Telegram rejects the message). A notice may have
        # no body (a geofence one without readings): then the title alone.
        html_text = f"<b>{html.escape(title)}</b>" + (f"\n\n{html.escape(message)}" if message else "")
        url = f"{TELEGRAM_API}/bot{bot_token.strip()}/sendMessage"
        payload = {
            "chat_id": chat_id.strip(),
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        ok, error, transient = await cls._telegram_attempt(url, payload)
        if not ok and transient:                  # once more after a short pause (operations audit M4)
            await asyncio.sleep(RETRY_DELAY_S)
            ok, error, transient = await cls._telegram_attempt(url, payload)
        return ok, error

    @staticmethod
    async def _telegram_attempt(url: str, payload: Dict[str, Any]) -> Tuple[bool, Optional[str], bool]:
        """One send to Telegram: (ok, error, worth retrying). Retrying is worth it after a network failure or a 5xx, never after
        a 4xx (a wrong token or chat, a message refused, too many requests): asking again would get the same answer."""
        try:
            async with aiohttp.ClientSession() as client:
                async with client.post(url, json=payload, timeout=8) as resp:
                    if resp.status == 200:
                        return True, None, False
                    text = await resp.text()
                    return False, f"HTTP {resp.status}: {text}", resp.status >= 500
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:      # the network: no answer at all
            return False, str(e) or type(e).__name__, True
        except Exception as e:  # noqa: BLE001 — the error goes back to the caller
            return False, str(e), False

    @staticmethod
    def endpoint_hash(endpoint: str) -> str:
        return hashlib.sha256(endpoint.encode()).hexdigest()

    @classmethod
    def _webpush_blocking(cls, subscription: Dict[str, Any], payload: Dict[str, Any]) -> Tuple[bool, Optional[str], bool]:
        """Blocking send (pywebpush uses `requests`). Returns (ok, error, expired).

        A network failure or a 5xx of the push service is tried once more after a short pause (operations audit M4): those
        notices used to be lost. Never a 4xx: a gone subscription (404/410) is dropped as before, and the rest would only be
        refused again. The pause runs in the executor's thread, not in the event loop."""
        ok, error, expired, transient = cls._webpush_attempt(subscription, payload)
        if not ok and transient:
            time.sleep(RETRY_DELAY_S)
            ok, error, expired, transient = cls._webpush_attempt(subscription, payload)
        return ok, error, expired

    @classmethod
    def _webpush_attempt(cls, subscription: Dict[str, Any], payload: Dict[str, Any]) -> Tuple[bool, Optional[str], bool, bool]:
        """One send: (ok, error, expired, worth retrying)."""
        import requests
        from pywebpush import WebPushException, webpush

        from app.security import vapid

        if push_endpoint_problem(subscription.get("endpoint")):      # checked again at send time: the name may resolve elsewhere by now
            return False, "endpoint not allowed", False, False
        try:
            webpush(
                subscription_info=subscription,
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=vapid.get_vapid(),
                vapid_claims={"sub": settings.VAPID_SUBJECT},
                ttl=cls._push_ttl(payload),
                timeout=10,
                requests_session=_push_session(),
            )
            return True, None, False, False
        except WebPushException as e:
            response = getattr(e, "response", None)
            status = getattr(response, "status_code", None)
            # Only the status line: the body is whatever the endpoint answered, and it must not travel back to whoever registered it.
            # 404/410: the device unsubscribed or the browser revoked the subscription
            reason = (getattr(response, "reason", "") or "").strip()[:60]
            return (False, (f"HTTP {status} {reason}".strip() if status else "push failed"), status in (404, 410),
                    isinstance(status, int) and status >= 500)
        except (requests.ConnectionError, requests.Timeout) as e:        # the network: no answer at all
            return False, str(e), False, True
        except Exception as e:  # noqa: BLE001 - keys, payload, etc.: recorded, and it does not break the dispatch
            return False, str(e), False, False

    @classmethod
    async def send_webpush(
        cls, session: AsyncSession, title: str, message: str, category: str = "info", tag: Optional[str] = None, *, user_id: int,
        extra: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Sends to the devices of ONE account; drops the ones that no longer exist. Does not commit. `extra`: more fields for the
        service worker (the charge's progress: `progress`, `target`, `silent`)."""
        subs = (await session.execute(select(PushSubscription).where(PushSubscription.user_id == user_id))).scalars().all()
        if not subs:
            return []
        payload = {"title": title, "body": message, "category": category, "tag": tag or category,
                   "url": "/", "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),      # with zone: the receiver must not guess
                   **(extra or {})}
        loop = asyncio.get_running_loop()
        results = []
        for sub in subs:
            if not sub.subscription:     # could not be decrypted (key changed): useless
                await session.delete(sub)
                continue
            ok, err, expired = await loop.run_in_executor(None, cls._webpush_blocking, sub.subscription, payload)
            if ok:
                sub.last_success, sub.last_error = utcnow(), None
            elif expired:
                await session.delete(sub)
            else:
                sub.last_error = (err or "")[:500]
            results.append({"channel": "webpush", "device": sub.label or f"#{sub.id}", "success": ok, "error": err})
        return results

    @classmethod
    async def _send_pushover(
        cls, user_key: str, api_token: str, title: str, message: str
    ) -> Tuple[bool, Optional[str]]:
        """Sends a push notification through Pushover."""
        if not user_key or not api_token:
            return False, "Faltan User Key o API Token de Pushover."

        url = "https://api.pushover.net/1/messages.json"
        data = {
            "user": user_key.strip(),
            "token": api_token.strip(),
            "title": title,
            "message": message or title,          # Pushover refuses an empty message, and a notice may have no body
        }

        try:
            async with aiohttp.ClientSession() as client:
                async with client.post(url, data=data, timeout=8) as resp:
                    if resp.status == 200:
                        return True, None
                    text = await resp.text()
                    return False, f"HTTP {resp.status}: {text}"
        except Exception as e:  # noqa: BLE001 — the error goes back to the caller
            return False, str(e)

    @classmethod
    async def _send_webhook(cls, webhook_url: str, payload: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Sends the event to a generic webhook (Home Assistant, Discord, etc.)."""
        if not webhook_url:
            return False, "Falta URL del webhook."
        problem = webhook_url_problem(webhook_url)
        if problem:
            return False, problem

        try:
            # The connection goes to the addresses checked when it is made (netguard.PublicOnlyResolver): checking the name above and
            # letting aiohttp look it up again left room for a name that answers differently the second time (security audit M5).
            connector = guarded_connector(settings.ALLOW_PRIVATE_WEBHOOKS)
            async with aiohttp.ClientSession(connector=connector) as client:
                # No redirects: a public URL answering 302 to an internal address would get round the check above.
                async with client.post(webhook_url.strip(), json=payload, timeout=8, allow_redirects=False) as resp:
                    if resp.status in (200, 201, 202, 204):
                        return True, None
                    # Only the status, like Web Push: the body of an error page went back to the account and into its history
                    return False, f"HTTP {resp.status}"
        except InsideAddress:
            return False, "El webhook no puede apuntar a una dirección interna."
        except Exception as e:  # noqa: BLE001 — the error goes back to the caller
            return False, str(e)

    # ------------------------------------------------------------------------
    # Central dispatch, filtered by preferences
    # ------------------------------------------------------------------------

    @classmethod
    async def dispatch(
        cls,
        category: str,
        title: Union[str, Message],
        message: Union[str, Message],
        vin: Optional[str] = None,
        user_id: Optional[int] = None,
        tag: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Sends a notification to the accounts concerned and through THEIR channels, honouring what each one switched on.
        `tag`: on the phone, notices with the same tag replace each other (default: one per category).

        `vin`: every account that can see that car receives it (owner and linked members). `user_id`: only that account (tests, "send me
        a test"). With neither, nobody receives it: a notification is never broadcast to everyone."""
        results: List[Dict[str, Any]] = []
        async with async_session_factory() as session:
            if user_id is not None:
                targets = [user_id]
            elif vin is not None:
                targets = [u.id for u in await cls.recipients(session, vin)]
            else:
                _LOGGER.warning("Notification «%s» with no car and no recipient: not sent.", category)
                return []
            for uid in targets:
                results.extend(await cls._dispatch_to_user(session, uid, category, title, message, tag=tag))
            await session.commit()
        return results

    @classmethod
    async def _dispatch_to_user(cls, session: AsyncSession, uid: int, category: str, title: Union[str, Message],
                                message: Union[str, Message], tag: Optional[str] = None) -> List[Dict[str, Any]]:
        """`tag`: notices with the same tag replace each other on the phone (default: one per category)."""
        results: List[Dict[str, Any]] = []
        config = await cls.get_or_create_config(session, uid)
        # The texts come as `Message`s (Spanish with placeholders): each account reads them in its own language (app.i18n)
        account = await session.get(AppUser, uid)
        lang = account.language if account else None
        title, message = render(title, lang), render(message, lang)

        # 1. Does this account want this kind of notification?
        flag = CATEGORY_FLAG.get(category)
        if flag and not getattr(config, flag, True):
            _LOGGER.debug("Account %s: «%s» switched off in its settings.", uid, category)
            return []

        def log(channel: str, success: bool, error: Optional[str]) -> None:
            session.add(NotificationLog(user_id=uid, category=category, title=title, message=message, channel=channel, success=success, error=error))

        # Silenced kinds are kept in the notice centre and go no further
        quiet = QUIET_FLAG.get(category)
        if quiet and getattr(config, quiet, True) is False:
            log("app", True, None)
            return []

        # 2. Send through each of ITS active channels
        # --- Web Push (Google FCM / Mozilla / Apple) ---
        for r in await cls.send_webpush(session, title, message, category, tag, user_id=uid):
            log("webpush", r["success"], f"{r['device']}: {r['error']}" if r["error"] else None)
            results.append(r)

        # --- Telegram ---
        if config.telegram_enabled and config.telegram_bot_token and config.telegram_chat_id:
            ok, err = await cls._send_telegram(config.telegram_bot_token, config.telegram_chat_id, title, message)
            log("telegram", ok, err)
            results.append({"channel": "telegram", "success": ok, "error": err})

        # --- Pushover ---
        if config.pushover_enabled and config.pushover_user_key and config.pushover_api_token:
            ok, err = await cls._send_pushover(config.pushover_user_key, config.pushover_api_token, title, message)
            log("pushover", ok, err)
            results.append({"channel": "pushover", "success": ok, "error": err})

        # --- Webhook ---
        if config.webhook_enabled and config.webhook_url:
            payload = {"event": category, "title": title, "message": message,
                       "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()}      # with zone (Home Assistant, Discord… parse it)
            ok, err = await cls._send_webhook(config.webhook_url, payload)
            log("webhook", ok, err)
            results.append({"channel": "webhook", "success": ok, "error": err})

        # --- No channel at all: the notice is still kept in the account's history (the bell of the header shows it). An account
        #     without push, Telegram, Pushover or webhook used to lose every notice, «Cuenta Ebro desconectada» included (09-11-2026:
        #     five of seven accounts of a server had no channel, and only two had received anything in a month).
        if not results:
            log("app", True, None)
        return results

    # ------------------------------------------------------------------------
    # High-level methods for EVbro events. The texts are `M()` messages (Spanish with placeholders) that `_dispatch_to_user`
    # renders in the language of each recipient (app.i18n); `Message.join` glues parts that are translated one by one.
    # ------------------------------------------------------------------------

    @classmethod
    async def notify_geofence_enter(
        cls,
        vehicle_name: str,
        geofence_name: str,
        battery_pct: Optional[float] = None,
        odometer: Optional[float] = None,
        vin: Optional[str] = None,
    ):
        """Notifies when the vehicle enters a geofence (e.g. home, work, dealer). The title says it all (car and place); the body
        only adds the readings, and is empty without them (it used to repeat the title: texts audit, notifications row 1)."""
        await cls.dispatch(
            vin=vin,
            category="geofence_enter",
            title=M("{p0} ha entrado en {p1}", p0=vehicle_name, p1=geofence_name),
            message=cls._geofence_readings(battery_pct, odometer),
        )

    @classmethod
    async def notify_geofence_exit(
        cls,
        vehicle_name: str,
        geofence_name: str,
        battery_pct: Optional[float] = None,
        odometer: Optional[float] = None,
        vin: Optional[str] = None,
    ):
        """Notifies when the vehicle leaves a geofence."""
        await cls.dispatch(
            vin=vin,
            category="geofence_exit",
            title=M("{p0} ha salido de {p1}", p0=vehicle_name, p1=geofence_name),
            message=cls._geofence_readings(battery_pct, odometer),
        )

    @staticmethod
    def _geofence_readings(battery_pct: Optional[float], odometer: Optional[float]) -> Message:
        """The one line of a geofence notice: «Batería: 80 % · Cuentakilómetros: 12.345 km», or whichever of the two is known."""
        return Message.join(" · ", [M("Batería: {p0} %", p0=round(battery_pct)) if battery_pct is not None else None,
                                    M("Cuentakilómetros: {p0} km", p0=km_text(odometer)) if odometer is not None else None])

    @classmethod
    async def notify_renewal(cls, vehicle_name: str, label: Union[str, Message], remaining_days: int, vin: Optional[str] = None):
        """Upcoming or past due date: insurance renewal, road tax or another dated expense. `label` names the deadline without an
        article («Renovación del seguro», «Impuesto «IVTM»»): «Vencido: la renovación del seguro» broke the agreement, the label
        was fixed Spanish and «hace 1 días» had no singular (texts audit 4.1.8, notifications rows 3-5)."""
        if remaining_days < 0:
            title = M("Vencido: {p0}", p0=vehicle_name)
            msg = (M("{p0}: venció hace 1 día.", p0=label) if remaining_days == -1
                   else M("{p0}: venció hace {p1} días.", p0=label, p1=abs(remaining_days)))
        elif remaining_days == 0:
            title = M("Vence hoy: {p0}", p0=vehicle_name)
            msg = M("{p0}: vence hoy.", p0=label)
        else:
            title = M("Vence pronto: {p0}", p0=vehicle_name)
            msg = M("{p0}: falta 1 día.", p0=label) if remaining_days == 1 else M("{p0}: faltan {p1} días.", p0=label, p1=remaining_days)
        await cls.dispatch(vin=vin, category="renewals", title=title, message=msg)

    @classmethod
    async def notify_month_review(cls, vehicle_name: str, km: float, vin: Optional[str] = None):
        """«Tu mes» of the month just ended is ready (services/month_review.py): on the 1st, once per month and car."""
        await cls.dispatch(vin=vin, category="month_review", title=M("Tu resumen del mes: {p0}", p0=vehicle_name),
                           message=M("{p0} km el mes pasado. Lo tienes en Inicio y en Estadísticas.", p0=km_text(km)))

    @classmethod
    async def notify_car_timer(cls, user_id: int, vin: str, vehicle_name: str, kind: str, since: str, minutes: int):
        """«Avísame» (services/car_timers.py): the time a person asked for has passed since the car was parked or the charge began.
        To that account alone, and not one of the switchable categories: the person has just asked for it."""
        hours, mins = divmod(int(minutes), 60)
        span = M("{p0} h {p1} min", p0=hours, p1=mins) if hours and mins else M("{p0} h", p0=hours) if hours else M("{p0} min", p0=mins)
        if kind == "charging":
            message = M("Han pasado {p0} desde que empezó la carga, a las {p1}.", p0=span, p1=since)
        else:
            message = M("Han pasado {p0} desde que lo aparcaste, sobre las {p1}.", p0=span, p1=since)
        await cls.dispatch(user_id=user_id, category="timer", title=M("Temporizador: {p0}", p0=vehicle_name), message=message,
                           tag=f"timer-{vin[-6:]}-{kind}")

    @classmethod
    async def notify_maintenance_advice(cls, vehicle_name: str, text: Union[str, Message], count: int = 1, vin: Optional[str] = None):
        """One of EVbro's recommendations (outside the brand's plan) has come due, or several at once (one notice for all)."""
        # «Recomendación de mantenimiento: » took 32 characters before the car's name, which the lock screen cut off (texts audit,
        # notifications row 6); the footer already says where it belongs
        title = M("Recomendación: {p0}", p0=vehicle_name) if count == 1 else M("{p0} recomendaciones: {p1}", p0=count, p1=vehicle_name)
        footer = M("Contesta en Mantenimiento: revisado, registrar la intervención o más adelante.")
        await cls.dispatch(vin=vin, category="maintenance", title=title, message=Message.join("\n", [text, footer]))

    @classmethod
    async def notify_tyre_pressure(cls, vehicle_name: str, problems: List[Any], vin: Optional[str] = None):
        """Tyres whose pressure is outside the range set on the vehicle."""
        await cls.dispatch(
            vin=vin,
            category="tyre_pressure",
            title=M("Presión de neumáticos: {p0}", p0=vehicle_name),
            message=Message.join("\n", [*problems, M("Revísala en frío; los neumáticos calientes marcan más presión.")]),
        )

    @classmethod
    async def notify_maintenance_alert(
        cls,
        vehicle_name: str,
        revision_label: Union[str, Message],
        remaining_km: Optional[float],
        is_overdue: bool,
        replace_items: List[str],
        labor_hours: Optional[float] = None,
        remaining_days: Optional[int] = None,
        vin: Optional[str] = None,
    ):
        """Notifies upcoming and overdue maintenance (a service of the brand's official plan or a custom task)."""
        def days(n: int) -> Message:
            return M("1 día") if n == 1 else M("{p0} días", p0=n)

        def due_span(overdue: bool) -> Message:
            """Overdue: how far past it is (km and/or days). Upcoming: what is left, whichever comes first."""
            parts = []
            if overdue:
                if remaining_km is not None and remaining_km <= 0:
                    parts.append(M("{p0} km", p0=abs(round(remaining_km))))
                if remaining_days is not None and remaining_days <= 0:
                    parts.append(days(abs(remaining_days)))
            else:
                if remaining_km is not None:
                    parts.append(M("{p0} km", p0=round(remaining_km)))
                if remaining_days is not None:
                    parts.append(days(remaining_days))
            if len(parts) == 2:
                return M("{p0} y {p1}" if overdue else "{p0} o {p1}", p0=parts[0], p1=parts[1])
            return parts[0] if parts else M("")

        extra = []
        if labor_hours:
            # «Tiempo MO» was workshop jargon (texts audit 4.2d)
            extra.append(M("Mano de obra en el taller: {p0} h.", p0=Num(labor_hours) if labor_hours % 1 else int(labor_hours)))
        if replace_items:
            # each item is a name of the plan, which the dictionaries know
            extra.append(M("Incluye: {p0}.", p0=Message.join(", ", [M(i) for i in replace_items])))
        # «{Tarea} está vencida» was feminine whatever the task («Aceite», «Filtro»): the label goes first, as a heading (texts
        # audit 4.1.8). Labels are noun phrases without an article («ITV», «Revisión oficial de…», or the task's own name).
        label = M(revision_label) if isinstance(revision_label, str) else revision_label
        if is_overdue:
            title = M("Mantenimiento vencido: {p0}", p0=vehicle_name)
            msg = Message.join("\n", [M("{p0}: venció hace {p1}.", p0=label, p1=due_span(True)), *extra])
        else:
            title = M("Próximo mantenimiento: {p0}", p0=vehicle_name)
            both = remaining_km is not None and remaining_days is not None
            msg = Message.join("\n", [M("{p0}: dentro de {p1}, lo que antes llegue." if both else "{p0}: dentro de {p1}.", p0=label, p1=due_span(False)),
                                       *extra])

        await cls.dispatch(
            vin=vin,
            category="maintenance",
            title=title,
            message=msg,
        )

    # Battery points between two refreshes of the charge's progress notice. Five until 11-12-2026, when the owner asked for every
    # point: the car is read every two minutes while it charges, and a point takes longer than that on alternating current. The
    # same on every device (his decision): that Safari refreshes a notice without a sound has not been seen on an iPhone
    PROGRESS_STEP = 1
    # A refresh nobody received in half an hour is dropped by the push service: a phone that wakes up gets the last ones, not the
    # whole night's (the other notices live 24 h)
    PROGRESS_TTL_S = 30 * 60

    @classmethod
    def _push_ttl(cls, payload: Dict[str, Any]) -> int:
        """Seconds the push service keeps a notice for a device that is not reachable: 24 h, or `PROGRESS_TTL_S` for a refresh of
        the charge's progress (not its last one, which says that the charge ended)."""
        refresh = "progress" in payload and payload.get("silent") and not payload.get("done")
        return cls.PROGRESS_TTL_S if refresh else 24 * 3600

    @staticmethod
    def charge_tag(vin: Optional[str]) -> Optional[str]:
        """The phone tag of a car's charging notices: start, progress and end replace each other, so one notice tells the whole
        charge (05-12-2026). Until then each kind had its own tag, shared by every car."""
        return f"charge-{vin[-6:]}" if vin else None

    @classmethod
    async def notify_charge_progress(cls, vin: str, vehicle_name: str, battery_pct: float, target_pct: int = 100,
                                     ready_at: Optional[str] = None, done: bool = False,
                                     only_without: Optional[str] = None) -> int:
        """The charge's progress on the phone (owner's request, 05-12-2026): one notice, with the car's charging tag, that the
        service worker draws with a bar (sw.js) and the poller refreshes every `PROGRESS_STEP` points, silently. Web Push only (a
        Telegram or webhook message at every point would be noise) and nothing in the notice centre, for the accounts with
        `notify_charge_progress`. `done`: the charge ended and the account does not get the end notice (`only_without`: the flag
        of that notice), so its last bar does not stay on the phone. Returns how many devices received it."""
        sent = 0
        async with async_session_factory() as session:
            for user in await cls.recipients(session, vin):
                config = await cls.get_or_create_config(session, user.id)
                if config.notify_charge_progress is False or (only_without and getattr(config, only_without, True) is not False):
                    continue
                pct = round(battery_pct)
                if done:
                    title, body = M("Carga terminada: {p0}", p0=vehicle_name), M("Batería al {p0} %", p0=pct)
                else:
                    title = M("Cargando: {p0}", p0=vehicle_name)
                    if target_pct < 100:
                        body = (M("{p0} % de {p1} % · Termina sobre las {p2}", p0=pct, p1=target_pct, p2=ready_at) if ready_at
                                else M("{p0} % de {p1} %", p0=pct, p1=target_pct))
                    else:
                        body = M("{p0} % · Termina sobre las {p1}", p0=pct, p1=ready_at) if ready_at else M("Batería al {p0} %", p0=pct)
                results = await cls.send_webpush(
                    session, render(title, user.language), render(body, user.language), "charge_progress", cls.charge_tag(vin),
                    user_id=user.id, extra={"progress": pct, "target": target_pct, "silent": True, "done": done})
                sent += sum(1 for r in results if r["success"])
            await session.commit()
        return sent

    @classmethod
    async def notify_charging_started(
        cls,
        vehicle_name: str,
        battery_pct: Optional[float],
        range_km: Optional[float] = None,
        location: Optional[str] = None,
        vin: Optional[str] = None,
    ):
        """Notifies when a charging session starts. The body adds what the title lacks: the battery, the electric range and, when
        known, the place («El coche ha comenzado a cargar…» said the title again: texts audit, notifications row 9)."""
        await cls.dispatch(
            vin=vin,
            category="charge_started",
            tag=cls.charge_tag(vin),
            title=M("Carga iniciada: {p0}", p0=vehicle_name),
            message=Message.join("\n", [cls._battery_and_range(battery_pct, range_km), location or None]),
        )

    @staticmethod
    def _battery_and_range(battery_pct: Optional[float], range_km: Optional[float]) -> Optional[Message]:
        """«Batería al 80 % · 54 km de autonomía eléctrica», whichever of the two the reading brought; None without either (a
        reading without battery level used to say «al 0 %»)."""
        parts = [M("Batería al {p0} %", p0=round(battery_pct)) if battery_pct is not None else None,
                 M("{p0} km de autonomía eléctrica", p0=round(range_km)) if range_km is not None else None]
        return Message.join(" · ", parts) if any(parts) else None

    @classmethod
    async def notify_charging_completed(
        cls,
        vehicle_name: str,
        battery_pct: Optional[float],
        range_km: Optional[float] = None,
        duration_min: Optional[float] = None,
        energy_kwh: Optional[float] = None,
        vin: Optional[str] = None,
    ):
        """Notifies when the battery has finished charging: the battery and the electric range and, when known, how long it took
        and the energy («Carga completada al…» said the title again: texts audit, notifications row 10)."""
        hours, minutes = divmod(round(duration_min or 0), 60)
        span = M("{p0} h {p1} min", p0=hours, p1=minutes) if hours else M("{p0} min", p0=minutes)
        second = Message.join(" · ", [span if duration_min else None,
                                      M("unos {p0} kWh", p0=Num(energy_kwh)) if energy_kwh else None])
        await cls.dispatch(
            vin=vin,
            category="charge_completed",
            tag=cls.charge_tag(vin),
            title=M("Carga completada: {p0}", p0=vehicle_name),
            message=Message.join("\n", [cls._battery_and_range(battery_pct, range_km), second if second.params else None]),
        )

    @classmethod
    async def notify_security_alert(cls, vehicle_name: str, issues: List[Any], vin: Optional[str] = None):
        """Notifies when the car was left parked with doors open or unlocked (`issues`: one text or `Message` per line)."""
        await cls.dispatch(
            vin=vin,
            category="security",
            title=M("Coche abierto: {p0}", p0=vehicle_name),
            # No lead-in: «El coche está estacionado pero se han detectado…» took the only line the lock
            # screen shows (texts audit, notifications row 13)
            message=Message.join("\n", [Message.join(" ", ["•", i]) for i in issues]),
        )

    @classmethod
    async def notify_fuel_low(cls, vehicle_name: str, fuel_pct: float, range_km: Optional[float] = None, vin: Optional[str] = None):
        """Notifies when the fuel drops into the reserve. One sentence, the same as the low battery one («Se recomienda repostar
        en la próxima gasolinera» was the only impersonal advice of the application: texts audit, notifications row 16)."""
        await cls.dispatch(
            vin=vin,
            category="fuel_low",
            title=M("Poca gasolina: {p0}", p0=vehicle_name),
            message=(M("Queda un {p0} % de gasolina, para unos {p1} km.", p0=round(fuel_pct), p1=round(range_km)) if range_km is not None
                     else M("Queda un {p0} % de gasolina.", p0=round(fuel_pct))),
        )

    @classmethod
    async def notify_low_battery(cls, vehicle_name: str, battery_pct: float, range_km: Optional[float] = None, vin: Optional[str] = None):
        """Notifies when the battery goes down to the car's threshold (services/poller_alerts.py, `_alert_battery`)."""
        await cls.dispatch(
            vin=vin,
            category="low_battery",
            title=M("Batería baja: {p0}", p0=vehicle_name),
            message=(M("Queda un {p0} % de batería, para unos {p1} km.", p0=round(battery_pct), p1=round(range_km)) if range_km is not None
                     else M("Queda un {p0} % de batería.", p0=round(battery_pct))),
        )

    @classmethod
    async def notify_car_message(cls, vehicle_name: str, kind: str, minutes_ago: int = 0, vin: Optional[str] = None,
                                 tag: Optional[str] = None):
        """A message the car left in the brand's cloud (services/car_messages.py): the anti-theft alarm, a low 12 V battery or people
        or pets left inside. Read with the car's polls, so it may arrive late: past 10 minutes the notice says how long ago."""
        texts = {
            "anti_theft": (M("Alarma antirrobo: {p0}", p0=vehicle_name),
                           M("El coche avisa de que se ha activado la alarma antirrobo. Compruébalo.")),
            "low_12v": (M("Batería de 12 V baja: {p0}", p0=vehicle_name),
                        M("El coche avisa de que su batería de 12 V está baja. Ponlo en marcha un rato para que se recargue.")),
            "occupant": (M("Personas o animales: {p0}", p0=vehicle_name),
                         M("El coche avisa de que se han quedado personas o animales dentro. Compruébalo cuanto antes.")),
        }
        if kind not in texts:
            return
        title, body = texts[kind]
        await cls.dispatch(
            vin=vin,
            category="car_message",
            title=title,
            message=Message.join("\n", [body, M("La nube lo registró hace {p0} min.", p0=minutes_ago) if minutes_ago >= 10 else None]),
            tag=tag,
        )

    @classmethod
    async def notify_windows_open_alert(cls, vehicle_name: str, issues: List[Any], vin: Optional[str] = None):
        """Notifies when the windows or the sunroof were left open after parking (`issues`: one text or `Message` per window)."""
        await cls.dispatch(
            vin=vin,
            category="windows_open",
            # The notice named a «Cerrar ventanas» button that does not exist, and said the car was locked when it may only be
            # parked and off (texts audit 4.1.9, rule 7 of AGENTS.md)
            title=M("Ventanillas abiertas: {p0}", p0=vehicle_name),
            message=Message.join("\n", [M("El coche está aparcado con:"), *(Message.join(" ", ["•", i]) for i in issues),
                                        M("Puedes cerrarlas desde EVbro.")]),
        )

    @classmethod
    async def notify_charge_hold_failed(cls, vehicle_name: str, target_pct: int, detail: str, vin: Optional[str] = None):
        """EVbro reached the battery target but could not pause the charge: the car keeps charging. Not a switchable category:
        the manager asked for the target and must learn it is not being enforced."""
        await cls.dispatch(
            vin=vin,
            category="charge_control",
            title=M("No se pudo pausar la carga: {p0}", p0=vehicle_name),
            # `detail` is the plain text of services/command_messages.py (no longer the core's technical one), written in Spanish
            # because no request is behind it: as a Message it is rendered in the recipient's language when the dictionary has it.
            # «y sigue cargando» claimed what EVbro does not know (texts audit 4.1.7, rule 7 of AGENTS.md).
            message=Message.join("\n", [M("La batería ha llegado al objetivo del {p0} %, pero el coche no ha aceptado la orden de pausa: puede seguir cargando.", p0=target_pct),
                                        M(detail) if detail else None]),
        )

    @classmethod
    async def notify_departure_clock_change_failed(cls, vehicle_name: str, detail: Optional[str], vin: Optional[str] = None):
        """After a clock change EVbro could not send the car the new UTC time of the departure it had set, not even on the retry
        (services/departure.py): the battery preheating is an hour off until it is saved again. The same kind of notice as the
        failed pause at the charge target (EVbro's own order did not get through; not one an account can switch off), with its own
        tag so it does not replace a charge notice on the phone."""
        await cls.dispatch(
            vin=vin,
            category="charge_control",
            title=M("No se pudo ajustar el precalentamiento de batería: {p0}", p0=vehicle_name),
            message=Message.join("\n", [M("Tras el cambio de hora no se pudo enviar al coche la nueva hora del precalentamiento de batería programado. Guárdalo de nuevo en Confort."),
                                        M(detail) if detail else None]),
            tag="departure-clock-change",
        )

    @classmethod
    async def notify_account_session_lost(cls, user_id: int, vehicle_names: List[str]):
        """The Ebro cloud rejects the session and the stored password: only the manager who connected the account can fix it, so it
        goes to that account alone (not to the members) and is not one of the switchable categories."""
        cars = ", ".join(n for n in vehicle_names if n) or "el coche"
        await cls.dispatch(
            user_id=user_id,
            category="account",
            title=M("Cuenta del coche desconectada"),
            message=Message.join(" ", [M("La nube del coche ya no acepta la sesión ni la contraseña guardada."),
                                       M("Vuelve a conectar la cuenta en Ajustes → Cuenta para seguir viendo {p0}.", p0=cars)]),
        )

    @classmethod
    async def notify_operator(cls, user_id: int, what: Message):
        """Something of the server itself (a failed backup, a full disk, the Ebro cloud down: `services/ops_status.py`) for the
        person who runs it, the oldest manager. Not one of the switchable categories: nobody else would hear of it."""
        await cls.dispatch(
            user_id=user_id,
            category="account",
            title=M("Aviso del servidor de EVbro"),
            message=what,
        )

    @classmethod
    async def notify_security_change(cls, user_id: int, what: Message):
        """A change that weakens what protects the car (when the PIN is asked, orders that open the car over MQTT, the broker they
        come from): the manager hears of it at once on their own channels, so a change they did not make does not go unnoticed. To
        the manager alone, and not one of the switchable categories (security audit, 27-11-2026)."""
        await cls.dispatch(
            user_id=user_id,
            category="account",
            title=M("Cambio de seguridad en tu cuenta"),
            message=Message.join(" ", [what, M("Si no has sido tú, cambia tu contraseña de EVbro y revisa Ajustes → Cuenta y Conexiones.")]),
        )

    @classmethod
    async def notify_charge_interrupted(cls, vehicle_name: str, battery_pct: float, reason: Optional[str] = None, vin: Optional[str] = None):
        """Notifies when a charge in progress stops unexpectedly."""
        await cls.dispatch(
            vin=vin,
            category="charge_interrupted",
            tag=cls.charge_tag(vin),
            title=M("Carga interrumpida: {p0}", p0=vehicle_name),
            message=Message.join("\n", [M("La carga se ha parado al {p0} %, antes de terminar.", p0=round(battery_pct)),
                                        M("Motivo: {p0}", p0=reason) if reason else None,
                                        M("Comprueba el cable y el cargador.")]),
        )


def km_text(val: float) -> str:
    """Whole kilometres with a point for thousands, as Spanish writes them: «12.345». (It was called Math_round_str.)"""
    try:
        return f"{int(round(val)):,}".replace(",", ".")
    except (TypeError, ValueError, OverflowError):
        return str(val)

