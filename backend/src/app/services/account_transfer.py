"""Export everything a manager's account holds as a ZIP, and import such a ZIP into an account (another server, or after a wipe).

The ZIP has `evbro-export.json` (format `evbro-account/1`) and `files/…` with the decrypted documents, invoices and photos.
Rows are exported column by column (SQLAlchemy inspection), so nothing is forgotten when a table grows; secrets never travel:
no Ebro credentials, no API tokens, no notification channels, no passkeys. Importing creates **manual cars** (no Ebro account
attached; connecting the account later links them by VIN) and skips VINs that already exist on the server, remapping every
internal id (drives, charges, geofences, maintenance items...) to the new ones.

Since 29-11-2026 the ZIP also carries a separate **«my data»** part (`my-data.json` and `my-data/readings-<vin>.jsonl`; legal audit
P-7): what the account itself holds beyond its cars (the account, its open sessions, passkeys and push devices, its notices and
their settings, the orders, the member accounts and their permissions, the Ebro account's phone, the MQTT and Traccar links) and
the cars' raw readings of the last `READINGS_DAYS` days. Never a secret, never another account's data. The import reads only
`evbro-export.json`, so this part never goes back into a server. A member account downloads its own part alone (`export_my_data`).
An installation's own extensions (app/extensions; none in the public repository) add what they keep about the account with
`add_my_data_part`: each part goes under its own name in `my-data.json`.
"""
from __future__ import annotations

import asyncio
import contextvars
import datetime
import io
import json
import logging
import re
import zipfile
from typing import Any, Awaitable, BinaryIO, Callable, Dict, List, Optional, Tuple, Union

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AppUser,
    AuthSession,
    ChargePoint,
    ChargingSession,
    ClimateSchedule,
    CommandAudit,
    DeviceAccess,
    Drive,
    DrivePosition,
    EbroAccount,
    Expense,
    Geofence,
    GeofenceEvent,
    GpsPosition,
    Journey,
    MaintenanceAdvice,
    MaintenanceItem,
    MaintenanceLog,
    MaintenancePlan,
    MqttLink,
    NotificationConfig,
    NotificationLog,
    PasskeyCredential,
    PushSubscription,
    Refuel,
    TelemetrySnapshot,
    TraccarLink,
    Vehicle,
    VehicleDocument,
    VehicleLoanEvent,
    VehiclePart,
)
from app.services import climate_schedule, storage, uploads, vehicle_runtime
from app.services.accounts import valid_vin
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)
FORMAT = "evbro-account/1"
EXPORT_FILE = "evbro-export.json"
MAX_IMPORT_BYTES = 500 * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024
# evbro-export.json once unpacked (security audit of 27-11-2026, M4). The container has 1 GB for everybody, and what a parsed JSON
# takes depends on its shape, not on its size: an export (rows of numbers, written with indentation) takes about 3.3 times its size,
# but 4 MB of `[[],[],…]` took 90 MB (×22) and that shape compresses about 1000 to 1, so the 40 MB allowed until 29-11-2026 were
# ≈ 0.9 GB from a 40 kB ZIP. Two limits, then:
# * bytes: 32 MB. Measured on rows like the export's, a drive position is about 340 bytes and a charge point about 200; a car polled
#   by the cloud (a point a minute while driving, every two minutes while charging) writes some 11–15 MB a year. 32 MB is two such
#   car-years with margin. A car whose trips are built from Traccar fixes can write several times that: its owner would see «demasiado
#   grande» and import car by car (an export per account; the owner of the server can raise the limit here).
# * values: every element of every list and object counts (the old ceiling counted only objects, so a JSON of lists passed). The
#   export has about 26 bytes per value, so 32 MB of it is ≈ 1.3 M values; 2 M leaves room for an export written without
#   indentation and caps the worst shape at ≈ 100 bytes per value (≈ 200 MB, one import at a time).
MAX_EXPORT_JSON_BYTES = 32 * 1024 * 1024
MAX_EXPORT_VALUES = 2_000_000
_IMPORT_LOCK = asyncio.Lock()                       # one import at a time on the whole server
_JSON_STRING = re.compile(rb'"[^"\\]*(?:\\.[^"\\]*)*"')          # a JSON string, escapes included (unrolled: linear and fast)


class _TooManyValues(Exception):
    pass
# Not exported: car_token and tuserid are the car's cached Ebro credentials (exported until 29-11-2026, against «no secrets travel»)
VEHICLE_SKIP = {"id", "owner_id", "photo_filename", "photo_size", "state", "last_seen", "car_token", "tuserid"}
TRACCAR_SKIP = {"id", "vin", "api_token", "last_error"}

# What an import may take from the file, model by model, and what it refuses (security audit of 27-11-2026, B7). Until 29-11-2026
# `_parse` copied every column it was not told to skip, so a column added to a model later (a token, a flag, an owner) would have
# been written from whatever the file said. Every column of an imported model is in exactly one of the two lists:
# test_every_column_of_an_imported_model_is_listed_as_taken_or_refused fails when a model grows a column nobody has classified.
_ID_VIN = frozenset({"id", "vin"})
IMPORTABLE: Dict[type, frozenset] = {
    Geofence: frozenset({"name", "latitude", "longitude", "radius_meters", "notify_enter", "notify_exit", "is_charging_spot",
                         "cost_mode", "cost_per_kwh", "cost_valle", "cost_llano", "cost_punta", "pvpc_zone", "cost_margin",
                         "cost_fallback", "created_at"}),
    Vehicle: frozenset({"vin", "name", "model", "brand", "license_plate", "chassis_number", "registration_date", "delivery_date",
                        "battery_capacity_kwh", "fuel_tank_liters", "charge_loss_pct", "fuel_type", "model_year", "purchase_price",
                        "purchase_odometer", "loan_amount", "loan_rate_pct", "loan_months", "loan_first_payment", "loan_signed", "loan_payment",
                        "loan_balloon", "loan_opening_fee", "loan_opening_fee_pct", "loan_linked_costs", "insurance_company", "insurance_policy", "insurance_coverage", "insurance_renewal_date",
                        "insurance_assistance_phone", "trim", "color", "env_label", "tyre_front_size", "tyre_rear_size",
                        "tyre_front_pressure_bar", "tyre_rear_pressure_bar", "tyre_pressure_tolerance_pct", "fuel_low_threshold",
                        "low_battery_threshold", "odometer", "battery_level", "electric_range_km", "total_range_km", "latitude",
                        "longitude", "address", "created_at", "updated_at"}),
    MaintenancePlan: frozenset({"mode", "baseline_date", "baseline_odometer", "updated_at"}),
    MaintenanceAdvice: frozenset({"key", "checked_at", "checked_odometer", "snooze_until", "snooze_odometer", "enabled"}),
    MaintenanceItem: frozenset({"name", "category", "last_service_date", "last_service_odometer", "interval_km", "interval_months",
                                "next_due_odometer", "next_due_date", "notes", "origin", "created_at"}),
    MaintenanceLog: frozenset({"service_date", "odometer", "cost", "workshop", "notes", "revision_km", "title", "category",
                               "parts_used", "invoice_original_name"}),
    VehiclePart: frozenset({"category", "position", "name", "brand", "reference", "oem_reference", "spec", "quantity", "attrs",
                            "notes", "installed_at", "installed_odometer"}),
    Drive: frozenset({"start_time", "end_time", "start_address", "end_address", "start_lat", "start_lon", "end_lat", "end_lon",
                      "distance_km", "duration_seconds", "speed_max_kmh", "speed_avg_kmh", "start_battery_pct", "end_battery_pct",
                      "battery_used_pct", "energy_consumed_kwh", "start_fuel", "end_fuel", "fuel_used_l", "fuel_refuelled_pct",
                      "outside_temp_avg", "max_power_kw", "climate_used", "notes", "start_odometer", "end_odometer",
                      "start_ev_odometer", "end_ev_odometer", "engine_seen", "start_estimated", "unseen"}),
    DrivePosition: frozenset({"timestamp", "latitude", "longitude", "altitude", "heading", "speed_kmh", "battery_pct", "fuel_pct",
                              "engine_on", "power_kw"}),
    ChargingSession: frozenset({"start_time", "end_time", "address", "latitude", "longitude", "start_battery_pct", "end_battery_pct",
                                "start_range_km", "end_range_km", "kwh_added", "kwh_used", "duration_seconds", "max_charge_power_kw",
                                "charge_cost", "cost_mode", "cost_typed", "charge_type", "effective_cost_per_kwh", "manual", "date_unknown",
                                "battery_gain_pct", "import_batch"}),
    ChargePoint: frozenset({"timestamp", "battery_pct", "voltage", "current", "power_kw", "range_km"}),
    Refuel: frozenset({"timestamp", "odometer", "fuel_before_pct", "fuel_after_pct", "liters", "price_per_liter", "total_cost",
                       "station", "address", "latitude", "longitude", "notes", "detected", "full_tank", "liters_entered",
                       "import_batch"}),
    Expense: frozenset({"date", "category", "title", "amount", "notes", "next_due_date"}),
    GeofenceEvent: frozenset({"geofence_name", "kind", "timestamp", "latitude", "longitude", "battery_pct", "odometer_km"}),
    GpsPosition: frozenset({"timestamp", "latitude", "longitude", "altitude", "speed_kmh", "course", "accuracy_m", "ignition",
                            "motion", "battery_pct"}),
    ClimateSchedule: frozenset({"time_local", "days", "temperature", "actions", "enabled", "label", "created_at"}),
    Journey: frozenset({"name", "start_time", "end_time", "notes", "created_at"}),
    VehicleLoanEvent: frozenset({"date", "kind", "amount", "fee", "fee_pct", "reduce", "created_at"}),     # early repayments of the car's loan
    VehicleDocument: frozenset({"kind", "title", "original_name", "uploaded_at"}),
}
# Refused: set by the importer (ids, the car, the owner, what is remapped to the new rows), worked out from the files' bytes, or
# state that belongs to the server that wrote the file.
REFUSED: Dict[type, frozenset] = {
    Geofence: frozenset({"id", "owner_id"}),
    Vehicle: frozenset({"id", "owner_id",
                        "is_manual",                                      # always a car without an Ebro account
                        "photo_filename", "photo_size",                   # from the photo's bytes
                        "state", "last_seen", "reported_keys", "rejected_commands",   # what that server learned from the car
                        "denied_permissions", "permissions_at",           # and from its cloud (read again by this server)
                        "car_token", "tuserid"}),                         # the car's Ebro credentials
    MaintenancePlan: frozenset({"vin"}),
    MaintenanceAdvice: frozenset({"vin"}),
    MaintenanceItem: _ID_VIN,
    MaintenanceLog: frozenset({"id", "item_id", "invoice_filename", "invoice_content_type", "invoice_filesize"}),
    VehiclePart: _ID_VIN | {"catalog_id",                                 # an entry of that server's catalogue
                            "source_log_id"},                             # remapped to the imported intervention
    Drive: _ID_VIN | {"start_geofence_id", "end_geofence_id"},           # remapped to the imported geofences
    DrivePosition: frozenset({"id", "drive_id"}),
    ChargingSession: _ID_VIN | {"geofence_id"},
    ChargePoint: frozenset({"id", "charging_session_id"}),
    Refuel: _ID_VIN,
    Expense: _ID_VIN,
    GeofenceEvent: _ID_VIN | {"geofence_id"},
    GpsPosition: _ID_VIN,
    ClimateSchedule: _ID_VIN | {"last_run_on", "last_result",           # that server's runner
                                "changed_at"},                            # here it is the moment it arrives (_schedule_fields)
    Journey: _ID_VIN,
    VehicleLoanEvent: _ID_VIN,
    VehicleDocument: _ID_VIN | {"filename", "content_type", "size", "uploaded_by"},   # from the file's bytes and the importer
}


def row(obj, skip: Tuple[str, ...] = ("id",)) -> Dict[str, Any]:
    out = {}
    for c in obj.__table__.columns:
        if c.name in skip:
            continue
        v = getattr(obj, c.name)
        out[c.name] = v.isoformat() if isinstance(v, (datetime.datetime, datetime.date)) else v
    return out


def _parse(model, data: Dict[str, Any]) -> Dict[str, Any]:
    """The importable columns of a row (IMPORTABLE), with ISO dates parsed back. Anything else in the file is ignored."""
    out = {}
    for c in model.__table__.columns:
        if c.name not in IMPORTABLE[model] or c.name not in data:
            continue
        v = data[c.name]
        if v is not None and isinstance(v, str) and c.type.python_type in (datetime.datetime, datetime.date):
            try:
                v = datetime.datetime.fromisoformat(v) if c.type.python_type is datetime.datetime else datetime.date.fromisoformat(v)
            except ValueError:
                v = None
        out[c.name] = v
    return out


MAX_FEE_PCT = 10.0                  # an early repayment fee as a percentage (api/routes_loan.py)


def _money(value: Any, empty_ok: bool) -> bool:
    """A sum of money from a file: a number that is not negative (or nothing, where that is allowed)."""
    if value is None:
        return empty_ok
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 10_000_000


def _schedule_fields(fields: Dict[str, Any]) -> Dict[str, Any]:
    """An imported schedule switches on only what the API would have taken (climate_schedule.check_actions); anything else in the
    file (an unknown order, a text too long for the column, «calentar todo» with more) leaves the climate alone, as before 02-12-2026."""
    actions = fields.get("actions")
    try:
        fields["actions"] = ",".join(climate_schedule.check_actions(actions.split(","))) if isinstance(actions, str) else None
    except ValueError:
        fields["actions"] = None
    fields["changed_at"] = utcnow()                       # it exists here from now: a time already past today was not missed
    return fields


def _cost_typed(fields: Dict[str, Any]) -> Optional[str]:
    """What an imported charge says the user typed when pricing it, when it is one of the values the rest of the code knows and
    the figure it stands for is there: «total» with a cost, «price» with a price per kWh. Anything else is dropped, and the
    charge is then like one priced before 01-12-2026. The column came in unchecked: a longer text failed the whole import on
    PostgreSQL (the column holds 8 characters) and «total» without a cost could break the next change of capacity (audit of 01-12-2026)."""
    typed = fields.get("cost_typed")
    figure = {"total": "charge_cost", "price": "effective_cost_per_kwh"}.get(typed) if isinstance(typed, str) else None
    value = fields.get(figure) if figure else None
    return typed if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# ───────────────────────── «my data» (legal audit P-7) ─────────────────────────
MY_DATA_FORMAT = "evbro-my-data/1"
MY_DATA_FILE = "my-data.json"
READINGS_DAYS = 90                  # raw readings of the last 90 days (the default retention): a year of them can be hundreds of MB
READINGS_BATCH = 2000               # rows read and written at a time: the readings are streamed into the ZIP, never held as one list
# What of the account itself goes out, column by column (an allow-list: a column added later to app_users stays out until it is
# put here on purpose; password_hash never).
ACCOUNT_FIELDS = ("username", "role", "email", "language", "timezone", "created_at", "last_login", "privacy_accepted_at", "privacy_version",
                  "shared_notice_at", "pin_policy",
                  "read_only", "expires_at", "vehicle_limit", "member_limit", "storage_limit_mb", "home_layout",
                  "notifications_seen_at", "previews")
# Notification settings without the channels' secrets (bot token, Pushover keys, the webhook address that carries a token)
NOTIFY_SECRETS = {"id", "user_id", "telegram_bot_token", "pushover_user_key", "pushover_api_token", "webhook_url"}
SECRET_WORDS = ("pin", "password", "token", "secret", "key")


# What an installation's own extensions keep about an account (app/extensions; empty in the public repository): `{name: async
# fn(session, user) -> data}`, each part under its name in `my-data.json`, only the account's own.
MyDataPart = Callable[[AsyncSession, AppUser], Awaitable[Any]]
_MY_DATA_PARTS: Dict[str, MyDataPart] = {}


def add_my_data_part(name: str, part: MyDataPart) -> None:
    """Adds an extension's own part to «my data» (a name the core part does not use)."""
    _MY_DATA_PARTS[name] = part


async def _extension_parts(session: AsyncSession, user: AppUser, out: Dict[str, Any]) -> None:
    for name, part in sorted(_MY_DATA_PARTS.items()):
        if name in out:
            _LOGGER.error("My-data part %s not added: the name is taken", name)
            continue
        try:
            async with session.begin_nested():           # a failing part leaves the rest of the export readable
                out[name] = await part(session, user)
        except Exception as ex:                          # noqa: BLE001 — the account still gets the rest, and is told what is missing
            _LOGGER.error("My-data part %s failed: %s", name, type(ex).__name__)
            out[name] = {"error": "Esta parte no se ha podido incluir. Vuelve a intentarlo más tarde."}


def _iso(value):
    return value.isoformat() if isinstance(value, (datetime.datetime, datetime.date)) else value


def _no_secrets(params: Any) -> Any:
    """An order's parameters went through the command whitelist; still, nothing that looks like a secret goes out."""
    if not isinstance(params, dict):
        return params
    return {k: v for k, v in params.items() if not any(w in str(k).lower() for w in SECRET_WORDS)}


async def my_data(session: AsyncSession, user: AppUser) -> Dict[str, Any]:
    """What this account holds besides its cars, without secrets and without anything of another account."""
    uid = user.id
    space_owner = user.id if user.role == "manager" else user.parent_id
    account = {f: _iso(getattr(user, f, None)) for f in ACCOUNT_FIELDS}
    if user.role == "member" and user.parent_id:
        account["manager"] = (await session.execute(select(AppUser.username).where(AppUser.id == user.parent_id))).scalar_one_or_none()
    out: Dict[str, Any] = {"format": MY_DATA_FORMAT, "exported_at": utcnow().isoformat() + "Z", "account": account}

    # where the account is signed in: dates, IP and browser (the token is only kept as a hash, and that does not go out either)
    out["sessions"] = [{"created_at": _iso(a.created_at), "last_seen": _iso(a.last_seen), "expires_at": _iso(a.expires_at),
                        "ip": a.ip, "user_agent": a.user_agent}
                       for a in (await session.execute(select(AuthSession).where(AuthSession.user_id == uid).order_by(AuthSession.id))).scalars()]
    out["passkeys"] = [{"label": p.label, "created_at": _iso(p.created_at), "last_used_at": _iso(p.last_used_at)}
                       for p in (await session.execute(select(PasskeyCredential).where(PasskeyCredential.user_id == uid))).scalars()]
    out["push_devices"] = [{"label": d.label, "created_at": _iso(d.created_at), "last_success": _iso(d.last_success)}
                           for d in (await session.execute(select(PushSubscription).where(PushSubscription.user_id == uid))).scalars()]
    config = (await session.execute(select(NotificationConfig).where(NotificationConfig.user_id == uid))).scalar_one_or_none()
    out["notification_settings"] = row(config, tuple(NOTIFY_SECRETS)) if config else None
    out["notifications"] = [row(n, ("id", "user_id")) for n in (await session.execute(
        select(NotificationLog).where(NotificationLog.user_id == uid).order_by(NotificationLog.timestamp))).scalars()]

    # orders: those this account sent, on cars of its own space; a manager also gets the ones sent to its cars by schedules,
    # MQTT or its member accounts (who sent them, as the app shows), but another account's IP never goes out
    space_vins = select(Vehicle.vin).where(Vehicle.owner_id == space_owner)
    stmt = select(CommandAudit).where(CommandAudit.vin.in_(space_vins))
    if user.role != "manager":
        stmt = stmt.where(CommandAudit.actor == user.username)
    out["orders"] = [{"vin": c.vin, "timestamp": _iso(c.timestamp), "command": c.command, "params": _no_secrets(c.params),
                      "success": c.success, "code": c.code, "message": c.message, "sent_by": c.actor,
                      "ip": c.client_ip if c.actor == user.username else None,
                      "car_result": c.car_result, "car_result_at": _iso(c.car_result_at)}
                     for c in (await session.execute(stmt.order_by(CommandAudit.timestamp))).scalars()]

    # cars another account shares with this one, and with what permission
    out["shared_with_me"] = [{"vin": vin, "car": name, "level": level, "since": _iso(created)} for vin, name, level, created in (await session.execute(
        select(DeviceAccess.vin, Vehicle.name, DeviceAccess.level, DeviceAccess.created_at).join(Vehicle, Vehicle.vin == DeviceAccess.vin)
        .where(DeviceAccess.user_id == uid))).all()]
    if user.role == "manager":
        # the member accounts it created, with what it already sees of them in Ajustes → Compartir (routes_members._member_out)
        members = (await session.execute(select(AppUser).where(AppUser.parent_id == uid).order_by(AppUser.id))).scalars().all()
        links: Dict[int, List[Dict[str, Any]]] = {m.id: [] for m in members}
        if members:
            for member_id, vin, name, level in (await session.execute(
                    select(DeviceAccess.user_id, DeviceAccess.vin, Vehicle.name, DeviceAccess.level).join(Vehicle, Vehicle.vin == DeviceAccess.vin)
                    .where(DeviceAccess.user_id.in_(list(links))))).all():
                links[member_id].append({"vin": vin, "car": name, "level": level})
        out["members"] = [{"username": m.username, "is_active": m.is_active, "read_only": m.read_only, "created_at": _iso(m.created_at),
                           "last_login": _iso(m.last_login), "access": links[m.id]} for m in members]
        # the Ebro account: the phone and its state; never the password, the PIN or the session
        out["ebro_accounts"] = [{"phone": a.phone, "area_code": a.area_code, "brand": a.brand, "login_type": a.login_type,
                                 "email": a.email, "is_active": a.is_active,
                                 "pin_saved": bool((a.pin or "").strip()),
                                 "last_login": _iso(a.last_login), "created_at": _iso(a.created_at)}
                                for a in (await session.execute(select(EbroAccount).where(EbroAccount.user_id == uid))).scalars()]
        link = (await session.execute(select(MqttLink).where(MqttLink.user_id == uid))).scalar_one_or_none()
        out["mqtt"] = {**row(link, ("id", "user_id", "password")), "password_saved": bool(link.password)} if link else None
        out["traccar"] = [{**row(t, tuple(TRACCAR_SKIP)), "vin": t.vin} for t in (await session.execute(
            select(TraccarLink).where(TraccarLink.vin.in_(space_vins)))).scalars()]
    await _extension_parts(session, user, out)
    return out


async def _write_readings(zf: zipfile.ZipFile, session: AsyncSession, vins: List[str]) -> Dict[str, Any]:
    """The raw readings of the account's own cars since `READINGS_DAYS` ago, one JSON object per line, streamed in batches."""
    since = utcnow() - datetime.timedelta(days=READINGS_DAYS)
    files: Dict[str, int] = {}
    for vin in vins:
        name, last_id, count = f"my-data/readings-{vin}.jsonl", 0, 0
        with zf.open(name, "w") as fh:
            while True:
                batch = (await session.execute(
                    select(TelemetrySnapshot).where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.timestamp >= since,
                                                    TelemetrySnapshot.id > last_id)
                    .order_by(TelemetrySnapshot.id).limit(READINGS_BATCH))).scalars().all()
                if not batch:
                    break
                fh.write("".join(json.dumps(row(r, ("id", "vin")), ensure_ascii=False) + "\n" for r in batch).encode("utf-8"))
                last_id, count = batch[-1].id, count + len(batch)
                for done in batch:                           # what was written leaves the session: memory stays flat
                    session.expunge(done)
        files[name] = count
    return {"days": READINGS_DAYS, "files": files}


def _my_data_note(user: AppUser) -> str:
    if user.role == "manager":
        return ("Tus datos personales en este servidor, aparte de tus coches: la cuenta, las sesiones abiertas, las huellas y los "
                "dispositivos con avisos, tus avisos y su configuración, las órdenes enviadas a tus coches, tus cuentas asociadas y sus "
                "permisos, la cuenta del coche (solo el teléfono o el correo), el enlace MQTT y los de Traccar, y las lecturas en bruto de tus coches "
                f"de los últimos {READINGS_DAYS} días (en my-data/, una por línea). Sin contraseñas, PIN, tokens, claves ni sesiones, "
                "y sin la IP de otras cuentas. Importar este ZIP en otro servidor no toma nada de esta parte.")
    return ("Tus datos personales en este servidor: la cuenta, las sesiones abiertas, las huellas y los dispositivos con avisos, tus "
            "avisos y su configuración, las órdenes que has mandado y los coches que te comparten con su permiso. Sin contraseñas, "
            "tokens ni claves. El historial de los coches es de la cuenta que los tiene: pídeselo a ella.")


async def write_my_data(zf: zipfile.ZipFile, session: AsyncSession, user: AppUser) -> None:
    payload = await my_data(session, user)
    if user.role == "manager":
        vins = [v for (v,) in (await session.execute(select(Vehicle.vin).where(Vehicle.owner_id == user.id).order_by(Vehicle.id))).all()]
        payload["readings"] = await _write_readings(zf, session, vins)
    payload["note"] = _my_data_note(user)
    zf.writestr(MY_DATA_FILE, json.dumps(payload, ensure_ascii=False, indent=1))


async def export_my_data(session: AsyncSession, user: AppUser) -> bytes:
    """The «my data» part alone: what any account (a member too) can download about itself."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        await write_my_data(zf, session, user)
    _LOGGER.info("Personal data export of account %s", user.id)
    return buf.getvalue()


# ───────────────────────── export ─────────────────────────
async def export_account(session: AsyncSession, user_id: int, username: str) -> bytes:
    vehicles = (await session.execute(select(Vehicle).where(Vehicle.owner_id == user_id).order_by(Vehicle.id))).scalars().all()
    geofences = (await session.execute(select(Geofence).where(Geofence.owner_id == user_id))).scalars().all()
    buf = io.BytesIO()
    missing: List[str] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        def put(folder: str, stored: Optional[str], zip_name: str) -> Optional[str]:
            if not stored:
                return None
            try:
                zf.writestr(zip_name, uploads.load(folder, stored))
                return zip_name
            except Exception:                              # noqa: BLE001 — a lost file is noted, the export goes on
                missing.append(zip_name)
                return None

        out_vehicles = []
        for v in vehicles:
            vin = v.vin
            items = (await session.execute(select(MaintenanceItem).where(MaintenanceItem.vin == vin))).scalars().all()
            item_ids = [i.id for i in items]
            logs = (await session.execute(select(MaintenanceLog).where(MaintenanceLog.item_id.in_(item_ids)))).scalars().all() if item_ids else []
            drives = (await session.execute(select(Drive).where(Drive.vin == vin).order_by(Drive.start_time))).scalars().all()
            drive_ids = [d.id for d in drives]
            positions = (await session.execute(select(DrivePosition).where(DrivePosition.drive_id.in_(drive_ids)))).scalars().all() if drive_ids else []
            charges = (await session.execute(select(ChargingSession).where(ChargingSession.vin == vin).order_by(ChargingSession.start_time))).scalars().all()
            charge_ids = [c.id for c in charges]
            points = (await session.execute(select(ChargePoint).where(ChargePoint.charging_session_id.in_(charge_ids)))).scalars().all() if charge_ids else []
            docs = (await session.execute(select(VehicleDocument).where(VehicleDocument.vin == vin))).scalars().all()
            plan = await session.get(MaintenancePlan, vin)
            traccar = (await session.execute(select(TraccarLink).where(TraccarLink.vin == vin))).scalar_one_or_none()
            out_vehicles.append({
                "vehicle": row(v, tuple(VEHICLE_SKIP)),
                "photo": put(uploads.PHOTOS_FOLDER, v.photo_filename, f"files/photos/{vin}.jpg"),
                "maintenance_plan": row(plan, ("vin",)) if plan else None,
                "maintenance_advice": [row(a, ("vin",)) for a in (await session.execute(select(MaintenanceAdvice).where(MaintenanceAdvice.vin == vin))).scalars()],
                "maintenance_items": [{**row(i, ("vin",)), "id": i.id} for i in items],
                "maintenance_logs": [{**row(log, ("invoice_filename",)), "invoice_file": put(uploads.INVOICES_FOLDER, log.invoice_filename, f"files/invoices/{vin}/{log.id}")} for log in logs],
                "parts": [row(p, ("id", "vin", "catalog_id")) for p in (await session.execute(select(VehiclePart).where(VehiclePart.vin == vin))).scalars()],
                "drives": [{**row(d, ("vin",)), "id": d.id} for d in drives],
                "drive_positions": [row(p) for p in positions],
                "charges": [{**row(c, ("vin",)), "id": c.id} for c in charges],
                "charge_points": [row(p) for p in points],
                "refuels": [row(r, ("id", "vin")) for r in (await session.execute(select(Refuel).where(Refuel.vin == vin))).scalars()],
                "expenses": [row(e, ("id", "vin")) for e in (await session.execute(select(Expense).where(Expense.vin == vin))).scalars()],
                "geofence_events": [row(e, ("id", "vin")) for e in (await session.execute(select(GeofenceEvent).where(GeofenceEvent.vin == vin))).scalars()],
                "gps_positions": [row(p, ("id", "vin")) for p in (await session.execute(select(GpsPosition).where(GpsPosition.vin == vin))).scalars()],
                "climate_schedules": [row(s, ("id", "vin")) for s in (await session.execute(select(ClimateSchedule).where(ClimateSchedule.vin == vin))).scalars()],
                # named trips (operations audit M5: they were left out); the charge plan is not exported, it is control of a car
                # with an Ebro account and an imported car has none
                "journeys": [row(j, ("id", "vin")) for j in (await session.execute(select(Journey).where(Journey.vin == vin))).scalars()],
                "loan_events": [row(e, ("id", "vin")) for e in (await session.execute(select(VehicleLoanEvent).where(VehicleLoanEvent.vin == vin))).scalars()],
                "traccar": row(traccar, tuple(TRACCAR_SKIP)) if traccar else None,
                "documents": [{**row(d, ("id", "vin", "filename")), "file": put(uploads.DOCUMENTS_FOLDER, d.filename, f"files/documents/{vin}/{d.id}")} for d in docs],
            })
        payload = {"format": FORMAT, "exported_at": utcnow().isoformat() + "Z", "username": username,
                   "geofences": [{**row(g, ("owner_id",)), "id": g.id} for g in geofences], "vehicles": out_vehicles,
                   "missing_files": missing,
                   "note": "Sin secretos: ni credenciales de la cuenta del coche, ni tokens, ni canales de aviso. Los coches se importan como coches sin cuenta. "
                           "Tus datos personales (cuenta, sesiones, avisos, órdenes, cuentas asociadas, lecturas en bruto) van aparte, en "
                           "my-data.json y my-data/, y no se importan."}
        zf.writestr(EXPORT_FILE, json.dumps(payload, ensure_ascii=False, indent=1))
        user = await session.get(AppUser, user_id)
        if user is not None:
            await write_my_data(zf, session, user)               # the separate «my data» part, which the import ignores (P-7)
    _LOGGER.info("Export of account %s: %d cars, %d missing files", username, len(vehicles), len(missing))
    return buf.getvalue()


# ───────────────────────── import ─────────────────────────
class ImportError_(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


def count_values(raw: bytes) -> int:
    """An upper bound of the values a JSON text holds, counted before parsing it (nothing is built): every list and object opened
    and every comma, outside strings. json.loads has no hook for lists, so counting while it parses (an `object_hook`) only saw the
    objects, and a JSON of lists went through (security audit of 27-11-2026, M4)."""
    bare = _JSON_STRING.sub(b'""', raw)              # brackets and commas inside a string are text, not structure
    return bare.count(b"[") + bare.count(b"{") + bare.count(b",") + 1


def _load_export(raw: bytes) -> Any:
    """json.loads, after checking that what it would build stays under MAX_EXPORT_VALUES."""
    if count_values(raw) > MAX_EXPORT_VALUES:
        raise _TooManyValues()
    return json.loads(raw)


async def import_account(session: AsyncSession, user_id: int, source: Union[bytes, BinaryIO], vehicle_room: Optional[int]) -> Dict[str, Any]:
    """`source`: the ZIP, as bytes or as a seekable file (the upload's temporary file: a 500 MB upload is not copied into memory).
    `vehicle_room`: how many more cars the account may hold (None = unlimited). Returns a report of what was imported/skipped."""
    if _IMPORT_LOCK.locked():
        raise ImportError_(429, "Hay otra importación en curso en el servidor. Prueba dentro de un momento.")
    async with _IMPORT_LOCK:
        return await _import(session, user_id, source, vehicle_room)


class _ZipFiles:
    """The files inside the ZIP, read against the account's space like any upload: what does not fit is left out and counted in
    the report (until the 26-11-2026 they went in without looking, so one compressible ZIP could fill the server's disk)."""

    def __init__(self, zf: zipfile.ZipFile, space: Optional[int], report: Dict[str, Any]) -> None:
        self._zf, self._names, self._space, self._report = zf, set(zf.namelist()), space, report

    def read(self, name: Optional[str]) -> Optional[bytes]:
        if not name or name not in self._names:
            return None
        size = self._zf.getinfo(name).file_size
        if size > MAX_FILE_BYTES:
            return None
        if self._space is not None:
            if size > self._space:
                self._report["files_skipped"] += 1
                return None
            self._space -= size
        return self._zf.read(name)


# The files an import has written so far (folder, stored name), so a failed import can take them back. A context variable, not a
# module list: other requests store photos and invoices at the same time.
_STORED: contextvars.ContextVar[Optional[List[Tuple[str, str]]]] = contextvars.ContextVar("evbro_import_stored", default=None)


def _store(folder: str, data: bytes, ext: str) -> str:
    name = uploads.store(folder, data, ext)
    stored = _STORED.get()
    if stored is not None:
        stored.append((folder, name))
    return name


async def _import(session: AsyncSession, user_id: int, source: Union[bytes, BinaryIO], vehicle_room: Optional[int]) -> Dict[str, Any]:
    """All or nothing: a row the database refuses (a part without its category, a date that is not one: a broken or edited file)
    undoes the whole import and the files it had written, and says so with a 422. Until the 30-11-2026 it was a 500 and those files
    stayed on the volume, belonging to nobody (audit item 42)."""
    stored: List[Tuple[str, str]] = []
    token = _STORED.set(stored)
    try:
        return await _import_all(session, user_id, source, vehicle_room)
    except (SQLAlchemyError, ValueError, TypeError, KeyError, AttributeError) as ex:
        await session.rollback()
        for folder, name in stored:
            uploads.remove(folder, name)
        _LOGGER.warning("Import of user %s undone: %s", user_id, type(ex).__name__)
        raise ImportError_(422, "La copia tiene datos incompletos o dañados: no se ha importado nada.") from ex
    finally:
        _STORED.reset(token)


async def _import_all(session: AsyncSession, user_id: int, source: Union[bytes, BinaryIO], vehicle_room: Optional[int]) -> Dict[str, Any]:
    """The import in steps (structure audit M1: this was one function of 182 lines): open and check the file, the geofences, then
    each car that may come in with everything that belongs to it."""
    zf, payload = await _open_export(source)

    # The files of the ZIP count against the account's space (`_ZipFiles`)
    owner = await session.get(AppUser, user_id)
    limit_mb = storage.effective_limit_mb(owner)
    space: Optional[int] = None if limit_mb < 0 else max(0, limit_mb * storage.MB - await storage.storage_usage(session, user_id))

    report: Dict[str, Any] = {"vehicles": [], "skipped": [], "geofences": 0, "files": 0, "files_skipped": 0, "errors": []}
    read = _ZipFiles(zf, space, report).read
    geofence_map = await _import_geofences(session, user_id, payload, report)

    known_vins = {v for (v,) in (await session.execute(select(Vehicle.vin))).all()}
    own_vins = {v for (v,) in (await session.execute(select(Vehicle.vin).where(Vehicle.owner_id == user_id))).all()}
    room = vehicle_room
    for entry in payload.get("vehicles", []):
        vdata = entry.get("vehicle") or {}
        vin = (vdata.get("vin") or "").strip()
        if not vin:
            continue
        if not valid_vin(vin):      # it comes from the file: it names a folder of the data volume and travels in URLs
            report["skipped"].append({"vin": vin[:40], "reason": "El bastidor no es válido."})
            continue
        if vin in known_vins:
            # Only your own car is named as such: «it is on this server» told any manager that a given car (its VIN is behind the
            # windscreen) has an account here (security audit of 27-11-2026, B7)
            reason = "Ya tienes un coche con ese bastidor." if vin in own_vins else "No se puede importar este coche en este servidor."
            report["skipped"].append({"vin": vin, "reason": reason})
            continue
        if room is not None and room <= 0:
            report["skipped"].append({"vin": vin, "reason": "La cuenta no admite más coches."})
            continue
        v = Vehicle(owner_id=user_id, is_manual=True, **_parse(Vehicle, vdata))
        session.add(v)
        await session.flush()
        vehicle_runtime.revive(vin)                               # a VIN deleted a moment ago, brought back by the file
        known_vins.add(vin)
        if room is not None:
            room -= 1
        counts = await _import_car_contents(session, user_id, vin, v, entry, read, geofence_map, report)
        report["vehicles"].append({"vin": vin, "name": v.name, **counts})
    if report["files_skipped"]:
        report["errors"].append(f"No queda espacio en tu cuenta: {report['files_skipped']} fichero(s) de la copia no se han guardado.")
    await session.commit()
    return report


async def _open_export(source: Union[bytes, BinaryIO]) -> Tuple[zipfile.ZipFile, Dict[str, Any]]:
    """The ZIP and its parsed `evbro-export.json`, after checking sizes and format (raises ImportError_ with the reason)."""
    if isinstance(source, (bytes, bytearray)):
        size, fileobj = len(source), io.BytesIO(source)
    else:
        fileobj = source
        fileobj.seek(0, io.SEEK_END)
        size = fileobj.tell()
        fileobj.seek(0)
    if size > MAX_IMPORT_BYTES:
        raise ImportError_(413, "El fichero es demasiado grande.")
    try:
        zf = zipfile.ZipFile(fileobj)
        too_big = zf.getinfo(EXPORT_FILE).file_size > MAX_EXPORT_JSON_BYTES     # zipfile never reads past the declared size
        # off the event loop: counting and parsing 32 MB take a couple of seconds, and the other accounts are being served meanwhile
        payload = None if too_big else await asyncio.to_thread(lambda: _load_export(zf.read(EXPORT_FILE)))
    except _TooManyValues as ex:
        raise ImportError_(413, "El fichero es demasiado grande.") from ex
    except (zipfile.BadZipFile, KeyError, ValueError, RecursionError) as ex:      # RecursionError: `[[[[…]]]]` nested past the limit
        raise ImportError_(422, "No es una exportación de EVbro (falta evbro-export.json).") from ex
    if too_big:
        raise ImportError_(413, "El fichero es demasiado grande.")
    if not isinstance(payload, dict):
        raise ImportError_(422, "No es una exportación de EVbro (falta evbro-export.json).")
    if payload.get("format") != FORMAT:
        raise ImportError_(422, f"Formato no reconocido: {payload.get('format')!r}.")
    return zf, payload


async def _import_geofences(session: AsyncSession, user_id: int, payload: Dict[str, Any], report: Dict[str, Any]) -> Dict[int, int]:
    """The file's geofences, matched by name within the account. Returns old id → id here."""
    # geofences: by name within the account
    existing = {g.name.lower(): g.id for g in (await session.execute(select(Geofence).where(Geofence.owner_id == user_id))).scalars()}
    geofence_map: Dict[int, int] = {}
    for g in payload.get("geofences", []):
        old_id = g.get("id")
        name = (g.get("name") or "").strip()
        if not name:
            continue
        if name.lower() in existing:
            geofence_map[old_id] = existing[name.lower()]
            continue
        obj = Geofence(owner_id=user_id, **_parse(Geofence, g))
        session.add(obj)
        await session.flush()
        existing[name.lower()] = obj.id
        geofence_map[old_id] = obj.id
        report["geofences"] += 1

    return geofence_map


async def _import_car_contents(session: AsyncSession, user_id: int, vin: str, v: Vehicle, entry: Dict[str, Any],
                               read: Callable[[Optional[str]], Optional[bytes]], geofence_map: Dict[int, int],
                               report: Dict[str, Any]) -> Dict[str, int]:
    """Everything that belongs to one imported car (`v`, just added as `vin`): photo, maintenance, history and documents. Returns
    how many of each."""
    counts = {"drives": 0, "charges": 0, "refuels": 0, "expenses": 0, "maintenance": 0, "parts": 0, "documents": 0}
    photo = read(entry.get("photo"))
    if photo and uploads.sniff_type(photo, uploads.IMAGE_TYPES):
        v.photo_filename = _store(uploads.PHOTOS_FOLDER, photo, ".jpg")
        v.photo_size = len(photo)
        report["files"] += 1
    await _import_maintenance(session, vin, entry, read, report, counts)
    drive_map: Dict[int, int] = {}
    for d in entry.get("drives", []):
        fields = _parse(Drive, d)
        fields["start_geofence_id"] = geofence_map.get(d.get("start_geofence_id"))
        fields["end_geofence_id"] = geofence_map.get(d.get("end_geofence_id"))
        obj = Drive(vin=vin, **fields)
        session.add(obj)
        await session.flush()
        drive_map[d.get("id")] = obj.id
        counts["drives"] += 1
    session.add_all([DrivePosition(**{**_parse(DrivePosition, p), "drive_id": drive_map[p["drive_id"]]})
                     for p in entry.get("drive_positions", []) if p.get("drive_id") in drive_map])
    charge_map: Dict[int, int] = {}
    for c in entry.get("charges", []):
        fields = _parse(ChargingSession, c)
        fields["cost_typed"] = _cost_typed(fields)
        fields["geofence_id"] = geofence_map.get(c.get("geofence_id"))
        obj = ChargingSession(vin=vin, **fields)
        session.add(obj)
        await session.flush()
        charge_map[c.get("id")] = obj.id
        counts["charges"] += 1
    session.add_all([ChargePoint(**{**_parse(ChargePoint, p), "charging_session_id": charge_map[p["charging_session_id"]]})
                     for p in entry.get("charge_points", []) if p.get("charging_session_id") in charge_map])
    for r in entry.get("refuels", []):
        session.add(Refuel(vin=vin, **_parse(Refuel, r)))
        counts["refuels"] += 1
    for e in entry.get("expenses", []):
        session.add(Expense(vin=vin, **_parse(Expense, e)))
        counts["expenses"] += 1
    for e in entry.get("geofence_events", []):
        fields = _parse(GeofenceEvent, e)
        fields["geofence_id"] = geofence_map.get(e.get("geofence_id"))
        session.add(GeofenceEvent(vin=vin, **fields))
    session.add_all([GpsPosition(vin=vin, **_parse(GpsPosition, p)) for p in entry.get("gps_positions", [])])
    session.add_all([ClimateSchedule(vin=vin, **_schedule_fields(_parse(ClimateSchedule, s))) for s in entry.get("climate_schedules", [])])
    session.add_all([Journey(vin=vin, **_parse(Journey, j)) for j in entry.get("journeys", [])])
    # early repayments of the loan: only the two kinds there are (anything else in an edited file is left out)
    session.add_all([VehicleLoanEvent(vin=vin, **fields) for fields in (_parse(VehicleLoanEvent, e) for e in entry.get("loan_events", []))
                     if fields.get("kind") in ("partial", "cancel") and fields.get("date") is not None
                     and fields.get("reduce") in (None, "payment", "term") and _money(fields.get("amount"), True) and _money(fields.get("fee"), False)
                     and (fields.get("fee_pct") is None or (_money(fields.get("fee_pct"), False) and fields["fee_pct"] <= MAX_FEE_PCT))])
    await _import_documents(session, user_id, vin, entry, read, report, counts)
    return counts


async def _import_maintenance(session: AsyncSession, vin: str, entry: Dict[str, Any], read: Callable[[Optional[str]], Optional[bytes]],
                              report: Dict[str, Any], counts: Dict[str, int]) -> None:
    """The car's maintenance: plan, recommendations, tasks, interventions with their invoices, and parts."""
    if entry.get("maintenance_plan"):
        session.add(MaintenancePlan(vin=vin, **_parse(MaintenancePlan, entry["maintenance_plan"])))
    for a in entry.get("maintenance_advice", []):
        if a.get("key"):
            session.add(MaintenanceAdvice(vin=vin, **_parse(MaintenanceAdvice, a)))
    item_map: Dict[int, int] = {}
    for i in entry.get("maintenance_items", []):
        obj = MaintenanceItem(vin=vin, **_parse(MaintenanceItem, i))
        session.add(obj)
        await session.flush()
        item_map[i.get("id")] = obj.id
    log_map: Dict[int, int] = {}
    for log in entry.get("maintenance_logs", []):
        if log.get("item_id") not in item_map:
            continue
        fields = _parse(MaintenanceLog, log)
        obj = MaintenanceLog(item_id=item_map[log["item_id"]], **fields)
        data = read(log.get("invoice_file"))
        sniffed = uploads.sniff_type(data) if data else None          # what the bytes are, not what the file says (B7)
        if sniffed:
            obj.invoice_content_type, ext = sniffed
            obj.invoice_filename = _store(uploads.INVOICES_FOLDER, data, ext)
            obj.invoice_filesize = len(data)             # what was really stored, not what the file says: it counts against the space
            report["files"] += 1
        else:
            obj.invoice_filesize = obj.invoice_content_type = obj.invoice_original_name = None
        session.add(obj)
        await session.flush()
        if log.get("id") is not None:
            log_map[log["id"]] = obj.id
        counts["maintenance"] += 1
    for p in entry.get("parts", []):
        # the intervention it came from, as imported here: the file's number is another server's (it used to be copied as
        # it was, and pointed at whatever has that number here, maybe somebody else's)
        session.add(VehiclePart(vin=vin, source_log_id=log_map.get(p.get("source_log_id")), **_parse(VehiclePart, p)))
        counts["parts"] += 1


async def _import_documents(session: AsyncSession, user_id: int, vin: str, entry: Dict[str, Any],
                            read: Callable[[Optional[str]], Optional[bytes]], report: Dict[str, Any], counts: Dict[str, int]) -> None:
    """The car's documents (purchase invoice, policy…), typed by their bytes."""
    for d in entry.get("documents", []):
        data = read(d.get("file"))
        # Only PDFs and images, typed by their bytes: a document declared `text/html` in the file used to be served as HTML
        # (security audit of 27-11-2026, B7). Whoever imports is who uploaded it.
        sniffed = uploads.sniff_type(data) if data else None
        if not sniffed:
            continue
        content_type, ext = sniffed
        fields = _parse(VehicleDocument, d)
        fields.update(size=len(data), content_type=content_type, uploaded_by=user_id,
                      original_name=str(fields.get("original_name") or f"documento{ext}")[:255])
        session.add(VehicleDocument(vin=vin, filename=_store(uploads.DOCUMENTS_FOLDER, data, ext), **fields))
        counts["documents"] += 1
        report["files"] += 1
