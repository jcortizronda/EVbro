"""The car's MQTT channel: instant events and command confirmations.

**What the car sends here** (documented in the Home Assistant integration):
  * `5A02` — state: doors, lock, boot, roof, charging cable, engine…
  * `110x` — command confirmation: the car acknowledges it has run it.
  * `1301` — position. **This car never sends it**; if it ever arrives, it is merged all the same.
  Battery, range and odometer do NOT come this way: they still come from the poll.

**What it is for in EVbro**
  * Door/lock/cable/engine telemetry updates instantly (WebSocket), without waiting
    for the poll. The push wins over the poll when both carry the same key.
  * Waking up, a driving burst and plugging/unplugging the cable trigger an immediate poll, which
    is what saves the snapshot and feeds the trip and charge detectors.
  * Confirmations reach the web as `command_result`.

**Limitations that matter**
  * It only exists for the OWNER account: with a delegated one the broker accepts the subscription but
    publishes nothing (state `subscribed` with no messages).
  * The topic belongs to the account and messages carry no VIN: they are attributed to ONE vehicle (the
    `EBRO_VIN` one or the first). With several vehicles on the account it is an approximation.
  * **clientId clash.** The clientId (`app_<channel>_<tuserid>`) is the same the Home Assistant integration
    uses, and MQTT kicks out the previous client when another one joins with the same id. That is why the
    service is off by default and, if it sees connections lasting seconds one after another,
    it STOPS (`conflict`) instead of entering a reconnection war against Chery's broker.

paho callbacks arrive on paho's thread: here they ALWAYS hop to the event loop before
touching anything, so only one thread changes this service's state.
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import logging
import os
import re
import time
from typing import Any, Callable, Optional

import requests
from sqlalchemy import select

from app.config import get_data_dir, settings
from app.core.wake import _bff_login
from app.db.models import CommandAudit
from app.db.session import async_session_factory
from app.services import car_results, cloud_brand
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.timeutil import utcnow
from app.vehicle import certificates
from app.vehicle.constants import DEFAULT_AWAKE_WINDOW, SERVICE_TYPE_POSITION, SERVICE_TYPE_TELEMETRY
from app.vehicle.mqtt_client import EbroMqttClient, MqttConfig, MqttConnectError
from app.vehicle.poll_policy import BurstTracker
from app.vehicle.state import VehicleState
from app.vehicle.telemetry import command_outcome, format_command_result, parse_car_message

_LOGGER = logging.getLogger("app.services.car_events")

# The message types this channel is known to carry: state and position (`vehicle/constants.py`); a command's answer is told by its
# fields (`CarMessage.is_confirmation`). Whether the cloud also sends here what it writes in the account's «Mensajes del vehículo»
# (the anti-theft alarm, the 12 V battery, people inside: services/car_messages.py) is not known (15-12-2026): a message of any other
# type leaves one line in the log with its type and the NAMES of its fields, never their values, so the first one can be studied.
_KNOWN_TYPES = frozenset({SERVICE_TYPE_TELEMETRY, SERVICE_TYPE_POSITION})
_UNKNOWN_SEEN: set = set()


def _note_unknown(payload: bytes | str, service_type: str) -> None:
    """One log line per new shape of an unknown message: its type and its field names (two levels deep)."""
    try:
        obj = json.loads(payload.decode("utf-8") if isinstance(payload, bytes) else payload)
    except Exception:  # noqa: BLE001
        return
    if not isinstance(obj, dict):
        return
    content = obj.get("content") if isinstance(obj.get("content"), dict) else {}
    data = content.get("data") if isinstance(content.get("data"), dict) else {}
    shape = (service_type, tuple(sorted(obj)), tuple(sorted(content)), tuple(sorted(data)))
    if shape in _UNKNOWN_SEEN or len(_UNKNOWN_SEEN) >= 50:
        return
    _UNKNOWN_SEEN.add(shape)
    _LOGGER.info("Car MQTT channel: message of an unknown type %r, fields %s / content %s / data %s",
                 service_type, list(shape[1])[:30], list(shape[2])[:30], list(shape[3])[:30])

# Anti-loop guard: a connection lasting less than FLAP_MIN_UPTIME_S counts as «ephemeral»; if
# FLAP_MAX_EPHEMERAL happen in a row within FLAP_WINDOW_S, another client is using the same
# account (or the broker rejects us) and we stop trying.
FLAP_MIN_UPTIME_S = 20.0
FLAP_MAX_EPHEMERAL = 3
FLAP_WINDOW_S = 300.0

# A connection that failed for the network (no DNS, a timeout, the broker unreachable) is tried again after these waits, the
# last one repeated: one login to the cloud every half hour at most while it lasts. Without it a hiccup at start-up left the
# channel off until «Reconectar» or the next restart. Conflict, an expired session or missing
# certificates are not retried: they need someone to act.
RETRY_DELAYS_S = (60, 300, 900, 1800)

# The live channel is always on (owner's decision, 18-12-2026: without it no order is confirmed). Only the tests switch it off
# (tests/conftest.py); no setting of the installation does.
ENABLED = True

# States shown on the web (stable key) and their explanation.
CONFLICT_TEXT = "Parado: otra app usa la cuenta del coche. Cuando la cierres, toca «Reconectar»."

# States in which the channel is up or on its way: «Sincronizar» leaves these alone and restarts any other
CHANNEL_RUNNING = frozenset({"disabled", "connecting", "connected", "subscribed"})

# The car's confirmation echoes the `seq` of the order (`<vin>-<ms when it was sent>`, core/commands.py). The audit row takes its
# time when the cloud has answered (it is written before sending and completed then), so at most this much after that moment.
RESULT_MATCH_BEFORE = datetime.timedelta(seconds=5)
RESULT_MATCH_AFTER = datetime.timedelta(seconds=90)
_RESULT_TASKS: set = set()


_BROKER_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")


def certs_dir_for(host: str) -> str:
    """The folder of the mutual-TLS certificates of one broker: each broker has its own (a client certificate only opens its own
    broker), so accounts of two brands can live on one server. Ebro's broker keeps the folder it has always had, `data/certs`, with
    whatever certificates are already in it; any other gets `data/certs/<host>`. ValueError for a host that cannot name a folder."""
    root = os.path.join(get_data_dir(), "certs")
    host = (host or "").strip().lower()
    if host == (cloud_brand.profile(None).mqtt_host or "").strip().lower():
        return root
    if not _BROKER_HOST.fullmatch(host) or ".." in host:
        raise ValueError("invalid broker host")
    return os.path.join(root, host)


def sent_at_from_seq(vin: str, seq: Any) -> Optional[datetime.datetime]:
    """When EVbro sent the order a confirmation answers (naive UTC), or None when the `seq` is not one of ours."""
    prefix = f"{vin}-"
    if not isinstance(seq, str) or not seq.startswith(prefix) or not seq[len(prefix):].isdigit():
        return None
    try:
        return datetime.datetime.fromtimestamp(int(seq[len(prefix):]) / 1000, datetime.timezone.utc).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return None


async def save_car_result(vin: Optional[str], seq: Any, text: str) -> Optional[str]:
    """Keeps what the car answered next to the order it answers in the audit log (the row's own `message` is only the cloud
    accepting it) and returns that order's key. Orders sent from another app have no row here and are left alone (None). Never
    raises: it runs beside the channel."""
    try:
        sent_at = sent_at_from_seq(vin or "", seq)
        if sent_at is None:
            return None
        async with async_session_factory() as session:
            row = (await session.execute(
                select(CommandAudit).where(CommandAudit.vin == vin, CommandAudit.success.is_(True),
                                           CommandAudit.timestamp >= sent_at - RESULT_MATCH_BEFORE,
                                           CommandAudit.timestamp <= sent_at + RESULT_MATCH_AFTER)
                .order_by(CommandAudit.timestamp).limit(1))).scalar_one_or_none()
            if row is None:
                return None
            command = row.command
            row.car_result, row.car_result_at = text, utcnow()        # «running» first, then the final answer over it
            await session.commit()
            return command
    except Exception:                                                 # noqa: BLE001
        _LOGGER.warning("Could not keep the car's answer to an order of %s", (vin or "")[-6:], exc_info=True)
        return None

STATE_TEXT = {
    "disabled": "Desactivado",
    "no_account": "Sin cuenta del coche conectada",
    "no_certs": "La conexión directa con el coche no está preparada en este servidor",
    "connecting": "Conectando con el broker del coche…",
    "connected": "Conectado, suscribiendo…",
    "subscribed": "Escuchando al coche",
    "rejected": "El broker ha rechazado la conexión",
    "error": "Error de conexión",
    "conflict": "Parado: otra app usa la cuenta del coche",
}


class CarEventService:
    _instance: Optional["CarEventService"] = None

    @classmethod
    def get_instance(cls) -> "CarEventService":
        if cls._instance is None:
            cls._instance = CarEventService()
        return cls._instance

    def __init__(self, client_factory: Callable[..., Any] = EbroMqttClient, owner_id: int | None = None) -> None:
        self._client_factory = client_factory
        self.owner_id = owner_id                     # the manager whose Ebro account this service listens for (None = single-account use)
        self._vins: list[str] | None = None          # cars of that manager: the messages are attributed to one of them
        self._poller = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client = None
        self.vin: str | None = None
        self.state = "disabled"
        self.detail = ""
        self.vehicle_state = VehicleState(awake_window=DEFAULT_AWAKE_WINDOW)
        self._burst = BurstTracker()
        self._plugged: bool | None = None
        self.messages = 0
        self.last_message_at: float | None = None
        self.connected_since: float | None = None
        self.last_command_result: str | None = None
        self._ephemeral: list[float] = []
        self._topic: str | None = None
        self._retry_task: asyncio.Task | None = None
        self._retries = 0

    # ───────────────────────── life cycle ─────────────────────────
    async def start(self, poller, vins: list[str] | None = None) -> None:
        """Connects if enabled and there is an account. Never raises: the outcome is left in `self.state`."""
        self._poller = poller
        if vins is not None:
            self._vins = list(vins)
        self._loop = asyncio.get_running_loop()
        if not ENABLED:
            self._set("disabled")
            return
        if self.stopped_by_conflict():
            self._set("conflict", CONFLICT_TEXT)
            return
        target = self._pick_vehicle(poller, self._vins)
        if target is None:
            self._set("no_account", "Todavía no hay ningún coche en la cuenta.")
            return
        self.vin, ctx = target
        self._set("connecting")
        try:
            await self._loop.run_in_executor(CLOUD_EXECUTOR, self._connect_blocking, ctx)
        except _ServiceError as err:
            self._set(err.state, str(err))
            _LOGGER.warning("Car MQTT channel: %s", err, extra={"telemetry": False})     # network or the cloud's broker, not the code
            if err.state == "error":
                self._schedule_retry()
        except (requests.RequestException, OSError) as err:     # no DNS, a timeout, the cloud unreachable: the network, not the code
            self._set("error", f"{type(err).__name__}: {err}")
            _LOGGER.warning("Car MQTT channel: no connection with the cloud (%s)", type(err).__name__, extra={"telemetry": False})
            self._schedule_retry()
        except Exception as err:                     # noqa: BLE001 — the service must not bring down start-up
            self._set("error", f"{type(err).__name__}: {err}")
            _LOGGER.exception("Car MQTT channel: unexpected failure")
        else:
            self._retries = 0

    def _schedule_retry(self) -> None:
        """Tries the connection again later (RETRY_DELAYS_S) while it is still failing and nobody has stopped or restarted it."""
        if self._loop is None or (self._retry_task is not None and not self._retry_task.done()):
            return
        delay = RETRY_DELAYS_S[min(self._retries, len(RETRY_DELAYS_S) - 1)]
        self._retries += 1
        self._retry_task = self._loop.create_task(self._retry_after(delay))

    async def _retry_after(self, delay: float) -> None:
        await asyncio.sleep(delay)
        self._retry_task = None
        if self.state == "error" and self._client is None and not self.stopped_by_conflict():
            await self.start(self._poller, self._vins)

    async def stop(self) -> None:
        task, self._retry_task = self._retry_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        self._retries = 0
        client, self._client = self._client, None
        if client is not None and self._loop is not None:
            await self._loop.run_in_executor(None, client.disconnect)
        self.connected_since = None
        if self.state not in ("disabled", "conflict"):
            self._set("disabled" if not ENABLED else "no_account",
                      "" if not ENABLED else "Cuenta desconectada.")

    async def restart(self, poller, vins: list[str] | None = None) -> None:
        """The manager's «Reconectar», «Sincronizar» or a new login: also lifts the stop left by another app."""
        await self.stop()
        self._ephemeral.clear()
        self._mark_stopped(False)
        await self.start(poller, vins)

    # Stopped because another app took the account (official app, Home Assistant): kept in a file so that EVbro never reconnects on
    # its own, not even after a restart; it would throw the other app out (owner's decision, 14-11-2026)
    def _stopped_path(self) -> str:
        return os.path.join(get_data_dir(), "car_channel", f"stopped-{self.owner_id if self.owner_id is not None else 0}")

    def stopped_by_conflict(self) -> bool:
        return os.path.exists(self._stopped_path())

    def _mark_stopped(self, stopped: bool) -> None:
        path = self._stopped_path()
        try:
            if stopped:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(datetime.datetime.now(datetime.timezone.utc).isoformat())
            elif os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            _LOGGER.warning("Car MQTT channel: could not keep the stop mark: %s", exc)

    @staticmethod
    def _pick_vehicle(poller, vins: list[str] | None = None):
        contexts = poller.contexts()
        if vins is not None:                          # only the cars of this service's manager
            contexts = {v: c for v, c in contexts.items() if v in vins}
        if not contexts:
            return None
        vin = settings.EBRO_VIN if settings.EBRO_VIN in contexts else sorted(contexts)[0]
        if len(contexts) > 1:
            _LOGGER.warning(
                "There are %d vehicles on the account and MQTT messages carry no VIN: they are attributed to %s.",
                len(contexts), vin)
        return vin, contexts[vin]

    def _connect_blocking(self, ctx) -> None:
        """Certificates + tUserId + connection. Blocking: runs in the executor."""
        # The broker of the car's brand (core/brands.py); for Ebro, CAR_MQTT_HOST/CAR_MQTT_PORT as always
        brand = cloud_brand.profile(getattr(ctx, "brand", None))
        if not brand.mqtt_host or not brand.mqtt_port:
            _LOGGER.warning("Car MQTT channel: the broker of brand %s is not known", brand.key)
            raise _ServiceError("no_certs", "")
        try:
            certs_dir = certs_dir_for(brand.mqtt_host)
        except ValueError:
            _LOGGER.warning("Car MQTT channel: the broker host of brand %s cannot name a folder", brand.key)
            raise _ServiceError("no_certs", "") from None
        ok, detail = certificates.provision(certs_dir, brand.mqtt_host, settings.CAR_MQTT_CERTS_SRC)
        if not ok:
            raise _ServiceError("no_certs", detail)

        _user_token, tuserid = _bff_login(ctx)
        if not tuserid:
            raise _ServiceError("no_account", "La sesión de la cuenta del coche ha caducado: vuelve a conectarla.")
        ctx.tuserid = str(tuserid)

        config = MqttConfig(host=brand.mqtt_host, port=brand.mqtt_port, tuserid=str(tuserid),
                            channel_id=ctx.channel_id, certs_dir=certs_dir)
        self._topic = config.topic
        client = self._client_factory(
            config,
            on_message=self._from_thread(self._handle_message),
            on_connected=self._from_thread(self._on_connected),
            on_disconnected=self._from_thread(self._on_disconnected),
            on_subscribed=self._from_thread(self._on_subscribed),
        )
        try:
            client.connect()
        except MqttConnectError as err:
            raise _ServiceError("error", str(err)) from err
        self._client = client

    def _from_thread(self, fn):
        """Wraps a paho callback so it runs on the event loop."""
        def _call(*args):
            loop = self._loop
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(fn, *args)
        return _call

    # ───────────────────────── connection events (on the loop) ─────────────────────────
    def _set(self, state: str, detail: str = "") -> None:
        self.state = state
        self.detail = detail or STATE_TEXT.get(state, "")

    def _on_connected(self, ok: bool, rc) -> None:
        if ok:
            self.connected_since = time.monotonic()
            self._set("connected")
        else:
            self._set("rejected", f"Código de rechazo: {rc}")
            self._note_ephemeral()

    def _on_subscribed(self, ok: bool, detail: str, topic: str = "") -> None:
        if ok:
            self._set("subscribed", f"Suscrito a {topic or self._topic} (QoS {detail})")
        else:
            self._set("rejected", f"Suscripción rechazada ({detail}): ¿es la cuenta propietaria?")

    def _on_disconnected(self, rc) -> None:
        uptime = time.monotonic() - self.connected_since if self.connected_since else None
        self.connected_since = None
        if self.state == "conflict":
            return
        self._set("connecting", f"Desconectado (rc={rc}); reintentando…")
        if uptime is not None and uptime < FLAP_MIN_UPTIME_S:
            self._note_ephemeral()

    def _note_ephemeral(self) -> None:
        now = time.monotonic()
        self._ephemeral = [t for t in self._ephemeral if now - t < FLAP_WINDOW_S] + [now]
        if len(self._ephemeral) >= FLAP_MAX_EPHEMERAL:
            client, self._client = self._client, None
            self._set("conflict", CONFLICT_TEXT)
            self._mark_stopped(True)                 # a restart of the server must not reconnect it either: only the manager does
            # Another client on the same account (the official app, Home Assistant): the account's matter, not the code's, so it stays
            # out of the project's reports and is a warning, not an error (228 «errors» of this kind hid the real ones in the server's
            # log, 29-11-2026); the manager sees it in the web and in the local log
            _LOGGER.warning("Car MQTT channel: %s", self.detail, extra={"telemetry": False})
            if client is not None and self._loop is not None:
                self._loop.run_in_executor(None, client.disconnect)

    # ───────────────────────── messages from the car (on the loop) ─────────────────────────
    def _handle_message(self, payload: bytes, topic: str | None = None) -> None:
        if topic is not None and self._topic is not None and topic != self._topic:
            return                                    # a topic we do not know how to read
        message = parse_car_message(payload)
        if message is not None and not message.is_confirmation and message.service_type not in _KNOWN_TYPES:
            _note_unknown(payload, message.service_type)
        if message is None or self._poller is None or self.vin is None:
            return
        now = time.time()
        self.messages += 1
        self.last_message_at = now

        fields, was_awake = self.vehicle_state.record_message(message.state_fields, now)
        if message.geo:
            self.vehicle_state.set_position(message.geo)

        if message.is_confirmation:
            self.last_command_result = format_command_result(message.data)
            outcome = command_outcome(message.data)          # data, not the sentence: a reworded text must not change the result
            applied = outcome == "applied"
            task = asyncio.ensure_future(self._announce_result(self.vin, message.data, self.last_command_result, outcome))
            _RESULT_TASKS.add(task)
            task.add_done_callback(_RESULT_TASKS.discard)
            if applied:
                # The read made right after sending can come before the cloud has the change: on 23-11-2026 a departure plan
                # read 1 s after the order still had the old one, the car confirmed 6 s later, and the panel showed it as not
                # applied. Reading again once the car confirms brings what it now has.
                self._poller.request_poll(self.vin, force=True)
            return                                    # a confirmation is not telemetry

        if message.meaningful:
            self._poller.apply_car_fields(self.vin, fields, message.geo or None)

        # Poll triggers (free: they come from the push). The wake-up edge respects the probe's
        # cooldown; driving and the cable force it.
        was_bursting = self._burst.is_active(now)
        bursting = self._burst.record(now)
        trigger_force = bursting and not was_bursting
        if "chargeGunState" in message.data:
            plugged = str(message.data["chargeGunState"]).strip() in ("1", "1.0", "true")
            if plugged != self._plugged:
                trigger_force = trigger_force or self._plugged is not None
            self._plugged = plugged
        if trigger_force:
            self._poller.request_poll(self.vin, force=True)
        elif not was_awake:
            self._poller.request_poll(self.vin, force=False)

    async def _announce_result(self, vin: str, data: dict, text: str, outcome: str) -> None:
        """Keeps the car's answer next to its order and tells the open pages, with the order it answers: the page that sent it
        turns its notice into «ejecutado y confirmado» or «el coche no ha podido» (services/car_results.py), and the others stay quiet. `command`
        is None for an order EVbro did not send (another app); `codes`, why the car could not (the page gets them in words,
        api/routes_ws.py). `message` stays for a page loaded before 12-12-2026."""
        command = await save_car_result(vin, data.get("seq"), text)
        poller = self._poller
        if poller is None:
            return
        poller.broadcast_event({
            "type": "command_result", "vin": vin, "message": text, "command": command,
            "applied": outcome == car_results.APPLIED, "failed": outcome == car_results.FAILED,
            "running": outcome == car_results.RUNNING, "codes": car_results.reason_codes(data),
        })

    # ───────────────────────── query ─────────────────────────
    def fields_for(self, vin: str) -> dict[str, str]:
        """Latest known 5A02 telemetry of that vehicle (empty if it is not the one MQTT listens for)."""
        return self.vehicle_state.fields() if vin == self.vin else {}

    def status(self) -> dict:
        now = time.time()
        return {
            "enabled": ENABLED,
            "state": self.state,
            "detail": self.detail or STATE_TEXT.get(self.state, ""),
            "vin": self.vin,
            "messages": self.messages,
            "last_message_at": (datetime.datetime.fromtimestamp(self.last_message_at, datetime.timezone.utc).isoformat()
                                if self.last_message_at else None),
            "awake": self.vehicle_state.is_awake(now),
            "moving": self._burst.is_active(now),
            "last_command_result": self.last_command_result,
        }


class CarEventHub:
    """One MQTT channel per manager: every Ebro account has its own broker session (and, on Chery's side, only one client per account).

    The hub only routes: it keeps a `CarEventService` per manager, starts them for the managers that have connected cars, and answers
    for a given car or manager. A service never sees the cars of another manager."""

    _instance: Optional["CarEventHub"] = None

    @classmethod
    def get_instance(cls) -> "CarEventHub":
        if cls._instance is None:
            cls._instance = CarEventHub()
        return cls._instance

    def __init__(self, service_factory: Callable[..., "CarEventService"] = None) -> None:
        self._factory = service_factory or CarEventService
        self._services: dict[int, CarEventService] = {}

    def service_for(self, owner_id: int) -> "CarEventService":
        if owner_id not in self._services:
            self._services[owner_id] = self._factory(owner_id=owner_id)
        return self._services[owner_id]

    @staticmethod
    async def _vins_of(owner_id: int) -> list[str]:
        from sqlalchemy import select

        from app.db.models import Vehicle
        from app.db.session import async_session_factory
        async with async_session_factory() as session:
            return [v for (v,) in (await session.execute(
                select(Vehicle.vin).where(Vehicle.owner_id == owner_id, Vehicle.is_manual.is_(False)))).all()]

    @staticmethod
    async def _owners_with_cars() -> list[int]:
        from sqlalchemy import select

        from app.db.models import EbroAccount, Vehicle
        from app.db.session import async_session_factory
        async with async_session_factory() as session:
            owners = {o for (o,) in (await session.execute(select(Vehicle.owner_id).where(Vehicle.is_manual.is_(False)))).all() if o is not None}
            with_account = {u for (u,) in (await session.execute(select(EbroAccount.user_id).where(EbroAccount.is_active.is_(True)))).all()}
        return sorted(owners & with_account)

    async def start(self, poller) -> None:
        """Starts the channel of every manager that has an Ebro account with cars. One at a time: connecting is slow and talks to Chery."""
        for owner_id in await self._owners_with_cars():
            await self.service_for(owner_id).start(poller, await self._vins_of(owner_id))

    async def stop(self) -> None:
        for service in list(self._services.values()):
            await service.stop()

    async def restart_owner(self, owner_id: int, poller) -> None:
        """Only for something the manager did (Reconectar, Sincronizar, connecting the account)."""
        await self.service_for(owner_id).restart(poller, await self._vins_of(owner_id))

    async def resume_owner(self, owner_id: int, poller) -> None:
        """After EVbro reopened the account's session on its own: the channel needs it too, unless another app stopped it."""
        service = self.service_for(owner_id)
        if service.state != "conflict" and not service.stopped_by_conflict():
            await service.restart(poller, await self._vins_of(owner_id))

    async def stop_owner(self, owner_id: int) -> None:
        if owner_id in self._services:
            await self._services[owner_id].stop()

    async def forget_vehicles(self, vins: list[str], poller) -> None:
        """Cars deleted (data review of 01-12-2026, D4). A channel that put its messages on one of them (they carry no VIN) let
        each push of the car rebuild its memory and ask the cloud for a read of a car that no longer exists: it is reconnected for
        the manager's other cars, or left without one. A channel another app stopped stays stopped (that is its owner's call)."""
        gone = set(vins)
        for owner_id, service in list(self._services.items()):
            if service._vins is not None:
                service._vins = [v for v in service._vins if v not in gone]
            if service.vin not in gone:
                continue
            await service.stop()
            service.vin = None
            if service.state != "conflict" and not service.stopped_by_conflict():
                await service.start(poller, await self._vins_of(owner_id))

    def forget_owner(self, owner_id: int) -> None:
        """Drops the (stopped) channel of a manager whose space was deleted (services/tenant.py, which used to reach into
        `_services`: structure audit M3)."""
        self._services.pop(owner_id, None)

    def fields_for(self, vin: str) -> dict[str, str]:
        """Latest 5A02 telemetry of that car, from the service that listens for it (empty if none does)."""
        for service in self._services.values():
            if service.vin == vin:
                return service.fields_for(vin)
        return {}

    def status_for(self, owner_id: int) -> dict:
        return self.service_for(owner_id).status()

    def listening(self, vin: str) -> bool:
        """True when the live channel of that car is subscribed AND the car has already been heard on it since it connected:
        a channel that is subscribed but silent (an account that is not the owner's gets nothing) proves nothing."""
        return any(s.vin == vin and s.state == "subscribed" and s.messages > 0 for s in self._services.values())


@dataclasses.dataclass
class _ServiceError(Exception):
    state: str
    message: str

    def __str__(self) -> str:
        return self.message
