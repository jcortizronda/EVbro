"""Vehicle and live telemetry routes."""
from __future__ import annotations

import asyncio
import datetime
import logging
import re
import uuid
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import ebro_errors
from app.api.request_timing import waits_for_ebro
from app.core import ebro_account
from app.db.models import AppUser, EbroAccount, TelemetrySnapshot, Vehicle
from app.db.session import get_db
from app.i18n import _
from app.security import auth
from app.security.access import accessible_vehicles, within_vehicle_limit
from app.services import energy_recalc, fuse_boxes, last_position, storage, uploads, vehicle_profiles
from app.services.accounts import active_account, rename_car_in_ebro
from app.services.car_events import CHANNEL_RUNNING, CarEventHub
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.services.poller import LoginFailed, VehiclePoller, connected_owner_ids, pollable
from app.services.snapshots import SNAPSHOT_FIELDS, without_filler_temperatures
from app.validation import RequestModel

_LOGGER = logging.getLogger("app.api.vehicles")
router = APIRouter(prefix="/vehicles", tags=["Vehicles"])


class VehicleOut(BaseModel):
    id: int
    vin: str
    name: str
    model: str
    brand: str
    license_plate: Optional[str] = None
    chassis_number: Optional[str] = None          # manual cars: the real chassis number, informative (their `vin` is internal)
    state: str
    battery_level: Optional[float] = None
    electric_range_km: Optional[float] = None
    total_range_km: Optional[float] = None
    odometer: Optional[float] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    # vehicle profile
    model_year: Optional[int] = None
    registration_date: Optional[datetime.datetime] = None
    delivery_date: Optional[datetime.datetime] = None
    purchase_price: Optional[float] = None
    purchase_odometer: Optional[float] = None
    insurance_company: Optional[str] = None
    insurance_policy: Optional[str] = None
    insurance_coverage: Optional[str] = None
    insurance_renewal_date: Optional[datetime.datetime] = None
    insurance_assistance_phone: Optional[str] = None
    trim: Optional[str] = None
    color: Optional[str] = None
    env_label: Optional[str] = None
    tyre_front_size: Optional[str] = None
    tyre_rear_size: Optional[str] = None
    tyre_front_pressure_bar: Optional[float] = None
    tyre_rear_pressure_bar: Optional[float] = None
    tyre_pressure_tolerance_pct: Optional[float] = None
    fuel_low_threshold: Optional[int] = None
    low_battery_threshold: Optional[int] = None
    battery_capacity_kwh: Optional[float] = None
    fuel_tank_liters: Optional[float] = None
    charge_loss_pct: Optional[float] = None
    fuel_type: Optional[str] = None               # gasoline | diesel | phev | ev
    photo_url: Optional[str] = None
    is_manual: bool = False
    access_level: Optional[str] = None            # what the signed-in account may do with it: view/edit/control/owner
    # Whether the car can be read: "ok", "disconnected" (its manager has no Ebro account connected: no new readings, no orders) or
    # "expired" (the cloud rejects the stored session and password: the manager has to reconnect). None for a manual car.
    account_state: Optional[str] = None
    reported_keys: Optional[List[str]] = None     # raw keys the cloud has ever sent for this car (None/empty = not known yet: show everything)
    rejected_commands: Optional[List[str]] = None # commands the cloud refused with A00084 on this car (the controls say so; nothing is hidden)
    # commands this car cannot do, as its cloud's permission list says (Vehicle.unsupported_commands): their controls are hidden.
    # Empty while the list is unknown: everything is shown.
    unsupported_commands: List[str] = []

    model_config = ConfigDict(from_attributes=True)

    @computed_field
    @property
    def model_key(self) -> Optional[str]:
        """The model as EVbro's own table names it («Chery T7Phev» → «TIGGO 7 PHEV», services/vehicle_profiles.normalize_model),
        or None for one it does not know: what the sheet looks up the owner's manual and the fuse boxes by."""
        return vehicle_profiles.normalize_model(self.model, self.brand)


class VehicleUpdate(RequestModel):
    """Fields sent as `null` (or empty text) clear the value; fields not sent are left alone. Lengths are the columns' (security
    audit of 27-11-2026, E8: name, model and plate had none)."""
    name: Optional[str] = Field(default=None, max_length=100)
    model: Optional[str] = Field(default=None, max_length=100)
    brand: Optional[str] = Field(default=None, max_length=50)
    license_plate: Optional[str] = Field(default=None, max_length=20)
    chassis_number: Optional[str] = Field(default=None, max_length=32)
    model_year: Optional[int] = Field(default=None, ge=1990, le=2100)
    registration_date: Optional[datetime.datetime] = None
    delivery_date: Optional[datetime.datetime] = None
    purchase_price: Optional[float] = Field(default=None, ge=0, le=10_000_000)
    purchase_odometer: Optional[float] = Field(default=None, ge=0, le=2_000_000)
    insurance_company: Optional[str] = Field(default=None, max_length=100)
    insurance_policy: Optional[str] = Field(default=None, max_length=60)
    insurance_coverage: Optional[str] = Field(default=None, max_length=40)
    insurance_renewal_date: Optional[datetime.datetime] = None
    insurance_assistance_phone: Optional[str] = Field(default=None, max_length=30)
    trim: Optional[str] = Field(default=None, max_length=60)
    color: Optional[str] = Field(default=None, max_length=40)
    env_label: Optional[str] = Field(default=None, max_length=10)
    tyre_front_size: Optional[str] = Field(default=None, max_length=30)
    tyre_rear_size: Optional[str] = Field(default=None, max_length=30)
    tyre_front_pressure_bar: Optional[float] = Field(default=None, ge=0.5, le=6)
    tyre_rear_pressure_bar: Optional[float] = Field(default=None, ge=0.5, le=6)
    tyre_pressure_tolerance_pct: Optional[float] = Field(default=None, ge=1, le=50)
    fuel_low_threshold: Optional[int] = Field(default=None, ge=1, le=100)
    low_battery_threshold: Optional[int] = Field(default=None, ge=1, le=100)
    battery_capacity_kwh: Optional[float] = Field(default=None, gt=1, le=500)
    fuel_tank_liters: Optional[float] = Field(default=None, ge=5, le=200)
    charge_loss_pct: Optional[float] = Field(default=None, ge=0, le=40)
    fuel_type: Optional[str] = Field(default=None, pattern="^(gasoline|diesel|phev|ev)$")

    @field_validator("chassis_number")
    @classmethod
    def _chassis(cls, value: Optional[str]) -> Optional[str]:
        """11 to 17 letters and digits, stored in upper case; empty clears it."""
        if value is None:
            return None
        clean = value.strip().replace(" ", "").upper()
        if not clean:
            return None
        if not re.fullmatch(r"[A-Z0-9]{11,17}", clean):
            raise ValueError("El número de bastidor debe tener entre 11 y 17 letras o números.")
        return clean


# These can be cleared by sending null. The rest (name, model, brand, capacities, tolerance) always has a value.
_CLEARABLE_TEXT = ("license_plate", "chassis_number", "insurance_company", "insurance_policy", "insurance_coverage", "insurance_assistance_phone", "trim", "color", "env_label", "tyre_front_size", "tyre_rear_size")
_CLEARABLE = ("registration_date", "delivery_date", "insurance_renewal_date", "purchase_price", "model_year",
              "tyre_front_pressure_bar", "tyre_rear_pressure_bar")

PHOTO_MAX_BYTES = 6 * 1024 * 1024


async def _get_vehicle(session: AsyncSession, vin: str) -> Vehicle:
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if not vehicle:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    return vehicle


@router.get("", response_model=List[VehicleOut])
async def list_vehicles(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """The cars this account can see (its own and the ones shared with it), with its level on each."""
    levels = await accessible_vehicles(session, user)
    if not levels:
        return []
    rows = (await session.execute(select(Vehicle).where(Vehicle.vin.in_(levels)).order_by(Vehicle.id))).scalars().all()
    states = await account_states(session, rows)
    for v in rows:
        v.access_level = levels[v.vin]
        v.account_state = states.get(v.vin)
    return rows


async def account_states(session: AsyncSession, vehicles: List[Vehicle]) -> Dict[str, Optional[str]]:
    """{vin: account_state} for `VehicleOut` (see the field). Manual cars have none."""
    poller = VehiclePoller.get_instance()
    connected = await connected_owner_ids(session)
    accounts = {a.user_id: a for a in (await session.execute(select(EbroAccount).where(EbroAccount.is_active == True))).scalars().all()}
    out: Dict[str, Optional[str]] = {}
    for v in vehicles:
        if v.is_manual:
            out[v.vin] = None
        elif not pollable(v, connected):
            out[v.vin] = "disconnected"
        else:
            acc = accounts.get(v.owner_id)
            out[v.vin] = "expired" if acc is not None and poller.session_lost(acc.id, acc.last_login) else "ok"
    return out


@router.get("/specs")
async def model_specs():
    """Factory figures per Ebro model (battery, tank, seats, range, label): the sheet fills them in when the model is chosen and the
    server applies them to a new car (services/vehicle_profiles.py). Each model also carries the link to its owner's manual on
    maker's own site, when it publishes one (`manual_url`, `manual_mb`)."""
    return {model: {**spec, **vehicle_profiles.MANUALS.get(model, {}), "fuses": fuse_boxes.has(model)} for model, spec in vehicle_profiles.SPECS.items()}


@router.get("/{vin}/fuses")
async def vehicle_fuses(vin: str, lang: str = Query("es", max_length=5), session: AsyncSession = Depends(get_db)):
    """The fuse boxes of the car's model: each position with its rating and what it feeds (services/fuse_boxes.py). 404 for a
    model nothing is known about. The answer says whether the table has been checked against a real car (`verified`)."""
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    data = fuse_boxes.for_model(vehicle.model, lang) if vehicle_profiles.is_ebro(vehicle.brand) else None
    if data is None:
        raise HTTPException(status_code=404, detail=_("No hay datos de fusibles de este modelo."))
    return data


@router.delete("/{vin}")
async def delete_vehicle(vin: str, session: AsyncSession = Depends(get_db)):
    """Removes a car and everything recorded about it (owner only). A connected car comes back if the Ebro account is discovered again."""
    from app.services import tenant
    owner_id = (await session.execute(select(Vehicle.owner_id).where(Vehicle.vin == vin))).scalar()
    await tenant.delete_vehicles(session, [vin])
    await session.commit()
    await tenant.release_vehicle_runtime(owner_id, [vin])       # memory, Home Assistant, live channel and Traccar (D4)
    return {"ok": True}


class ManualVehicle(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    model: str = Field(default="Ebro Auto", max_length=100)
    brand: str = Field(default="EBRO", max_length=50)
    fuel_type: Optional[str] = Field(default=None, pattern="^(gasoline|diesel|phev|ev)$")    # None = phev for an Ebro, gasoline otherwise


@router.post("", response_model=VehicleOut)
async def create_manual_vehicle(req: ManualVehicle, session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """A car without an Ebro account: sheet, expenses, maintenance, costs and parts work; there is no polling and no commands.

    The VIN is generated on purpose (alphanumeric, like real ones): a user-chosen VIN could squat the VIN of somebody else's car."""
    if not await within_vehicle_limit(session, user.id):
        raise HTTPException(status_code=409, detail="Has alcanzado el límite de coches de tu cuenta.")
    vehicle = Vehicle(owner_id=user.id, vin=f"MAN{uuid.uuid4().hex[:14].upper()}", name=req.name.strip(), model=req.model.strip() or "Ebro Auto",
                      brand=req.brand.strip() or "EBRO", is_manual=True, state="parked",
                      fuel_type=req.fuel_type or ("phev" if (req.brand.strip() or "EBRO").lower() == "ebro" else "gasoline"))
    vehicle_profiles.fill_defaults(vehicle)
    session.add(vehicle)
    await session.commit()
    await session.refresh(vehicle)
    vehicle.access_level = "owner"
    return vehicle


@router.put("/{vin}", response_model=VehicleOut)
async def update_vehicle(vin: str, payload: VehicleUpdate, session: AsyncSession = Depends(get_db)):
    """Updates the vehicle profile (identity, purchase, paperwork, tyres, energy and fuel). A new battery capacity
    re-estimates the energy of every past drive and charge, and new charging losses the cost of the charges priced by a geofence's
    tariff (services/energy_recalc.py)."""
    vehicle = await _get_vehicle(session, vin)
    previous_capacity, previous_tank, previous_loss = vehicle.battery_capacity_kwh, vehicle.fuel_tank_liters, vehicle.charge_loss_pct
    sent = payload.model_fields_set
    if "chassis_number" in sent and payload.chassis_number and not vehicle.is_manual:
        raise HTTPException(status_code=409, detail="El número de bastidor de un coche conectado se lee de la cuenta del coche.")

    for field in ("name", "model", "brand"):
        value = getattr(payload, field)
        if value is not None and value.strip():
            setattr(vehicle, field, value.strip())
    for field in _CLEARABLE_TEXT:
        if field in sent:
            value = getattr(payload, field)
            setattr(vehicle, field, value.strip() or None if isinstance(value, str) else None)
    for field in _CLEARABLE:
        if field in sent:
            value = getattr(payload, field)
            setattr(vehicle, field, value.replace(tzinfo=None) if isinstance(value, datetime.datetime) else value)
    for field in ("purchase_odometer", "tyre_pressure_tolerance_pct", "battery_capacity_kwh", "fuel_tank_liters", "charge_loss_pct", "fuel_low_threshold", "low_battery_threshold", "fuel_type"):
        value = getattr(payload, field)
        if value is not None:
            setattr(vehicle, field, value)

    if vehicle.battery_capacity_kwh != previous_capacity:
        await energy_recalc.recalculate_for_capacity(session, vehicle)       # it applies the charging losses too
    elif vehicle.charge_loss_pct != previous_loss:
        await energy_recalc.recalculate_for_charge_loss(session, vehicle)
    if vehicle.fuel_tank_liters != previous_tank:
        await energy_recalc.recalculate_for_tank(session, vehicle)
    await session.commit()
    await session.refresh(vehicle)
    vehicle.access_level = "owner"           # only the owner reaches this route
    return vehicle


class EbroNameIn(RequestModel):
    name: str = Field(min_length=1, max_length=ebro_account.NICKNAME_MAX_LENGTH)


@router.put("/{vin}/ebro-name", dependencies=[Depends(waits_for_ebro)])
async def rename_in_ebro(vin: str, payload: EbroNameIn, session: AsyncSession = Depends(get_db)):
    """Changes the car's name (its nickname) in the Ebro account too, and keeps it as the name in EVbro: «Sincronizar» takes the
    car's name from the account, so a name changed only here would be replaced by the account's one. Not yet tried against the
    real cloud (docs/ebro-protocol.md)."""
    vehicle = await _get_vehicle(session, vin)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail=_("Escribe un nombre para el coche."))
    ctx = VehiclePoller.get_instance().context(vehicle.vin)
    loop = asyncio.get_running_loop()
    try:
        async with VehiclePoller.get_instance().cloud_lock(vehicle.vin):     # one conversation with the cloud per account at a time
            outcome = await loop.run_in_executor(CLOUD_EXECUTOR, rename_car_in_ebro, ctx, name)
    except RuntimeError as e:
        raise ebro_errors.no_session(e) from e
    except Exception as e:
        _LOGGER.error("Network error renaming %s in Ebro: %s", vehicle.vin[-6:], type(e).__name__)
        raise ebro_errors.unreachable() from e
    if not outcome["changed"]:
        if outcome["unconfirmed"]:
            raise HTTPException(status_code=424, detail=_("La nube del coche aceptó el nombre, pero la cuenta todavía muestra el anterior; puede que lo revise antes de aplicarlo. EVbro no lo ha cambiado."))
        raise HTTPException(status_code=424, detail=_("La nube del coche no ha cambiado el nombre: {p0}", p0=outcome["reason"] or "sin motivo"))
    vehicle.name = name
    await session.commit()
    _LOGGER.info("Car %s renamed in Ebro", vehicle.vin[-6:])
    return {"status": "ok", "name": name}


@router.post("/{vin}/photo", response_model=VehicleOut)
async def upload_vehicle_photo(vin: str, file: UploadFile = File(...), session: AsyncSession = Depends(get_db)):
    """Uploads the car photo (JPG, PNG or WebP, up to 6 MB), replacing the previous one. Type from the content, stored encrypted
    (`services/uploads.py`); it counts towards the owner's storage."""
    vehicle = await _get_vehicle(session, vin)
    data = await uploads.read_limited(file, PHOTO_MAX_BYTES, "La foto pesa más de 6 MB.")
    sniffed = uploads.sniff_type(data, allowed=uploads.IMAGE_TYPES)
    if sniffed is None:
        raise HTTPException(status_code=415, detail="El fichero no es una imagen válida: la foto debe ser JPG, PNG o WebP.")
    replacing = (vehicle.photo_size or 0) if vehicle.photo_filename else 0
    await storage.check_quota(session, vehicle.owner_id, len(data), replacing_bytes=replacing)

    name = uploads.store(uploads.PHOTOS_FOLDER, data, sniffed[1], prefix=f"{vin}-")
    old = vehicle.photo_filename
    vehicle.photo_filename = name
    vehicle.photo_size = len(data)
    try:
        await session.commit()
    except Exception:
        uploads.remove(uploads.PHOTOS_FOLDER, name)
        raise
    uploads.remove(uploads.PHOTOS_FOLDER, old)
    await session.refresh(vehicle)
    return vehicle


@router.get("/{vin}/photo")
async def get_vehicle_photo(vin: str, session: AsyncSession = Depends(get_db)):
    vehicle = await _get_vehicle(session, vin)
    if not vehicle.photo_filename:
        raise HTTPException(status_code=404, detail="Este coche no tiene foto.")
    data = uploads.load(uploads.PHOTOS_FOLDER, vehicle.photo_filename, missing="Foto no encontrada.")
    sniffed = uploads.sniff_type(data, allowed=uploads.IMAGE_TYPES)
    if sniffed is None:
        raise HTTPException(status_code=404, detail="Foto no encontrada.")
    return uploads.file_response(data, sniffed[0], f"foto{sniffed[1]}")


@router.delete("/{vin}/photo", response_model=VehicleOut)
async def delete_vehicle_photo(vin: str, session: AsyncSession = Depends(get_db)):
    vehicle = await _get_vehicle(session, vin)
    if vehicle.photo_filename:
        old = vehicle.photo_filename
        vehicle.photo_filename = None
        vehicle.photo_size = None
        await session.commit()
        uploads.remove(uploads.PHOTOS_FOLDER, old)
        await session.refresh(vehicle)
    return vehicle


@router.post("/discover", dependencies=[Depends(waits_for_ebro)])
async def discover_vehicles(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """Connects to the Ebro cloud with THIS user's account and discovers its new vehicles."""
    account = await active_account(session, user.id)
    if account is None:
        raise HTTPException(status_code=409, detail="Conecta primero la cuenta del coche en Ajustes → Cuenta.")
    poller = VehiclePoller.get_instance()
    try:
        vehicles = await poller.discover_vehicles(account=account, strict=True)
    except LoginFailed as exc:
        # «No new car» and «the cloud refuses the password» are not the same answer (09-11-2026: a manager was told there were none)
        if exc.rejected:
            raise HTTPException(status_code=424, detail=_("La nube del coche rechaza la contraseña guardada. Vuelve a conectar la cuenta en Ajustes → Cuenta.")) from exc
        raise HTTPException(status_code=502, detail=_("No se pudo conectar con la nube del coche. Vuelve a intentarlo en unos minutos.")) from exc
    # The account works again, so the car's live channel should too: a manager does not tell one from the other (14-11-2026: after
    # using the official app, «Sincronizar» brought commands back but the channel stayed stopped until «Reconectar» in Conexiones)
    hub = CarEventHub.get_instance()
    if hub.status_for(user.id).get("state") not in CHANNEL_RUNNING:
        asyncio.create_task(hub.restart_owner(user.id, poller))
    return {"status": "ok", "count": len(vehicles), "vehicles": [v.vin for v in vehicles]}


@router.get("/{vin}/latest")
async def get_latest_telemetry(vin: str, session: AsyncSession = Depends(get_db)):
    """Gets the vehicle's most recent telemetry snapshot (with the last known position when it came without one:
    services/last_position.py)."""
    poller = VehiclePoller.get_instance()
    mem_latest = poller.get_latest(vin)
    if mem_latest:
        return await last_position.with_last_known(session, vin, mem_latest)

    # if it is not in memory, read the last snapshot from the DB and normalise it
    stmt = (
        select(TelemetrySnapshot)
        .where(TelemetrySnapshot.vin == vin)
        .order_by(desc(TelemetrySnapshot.timestamp))
        .limit(1)
    )
    result = await session.execute(stmt)
    snap = result.scalar_one_or_none()

    if not snap:
        raise HTTPException(status_code=404, detail="Todavía no hay lecturas de este coche.")

    if snap.raw_data:
        from app.core.telemetry import parse_telemetry_data
        return await last_position.with_last_known(session, vin, without_filler_temperatures(parse_telemetry_data(snap.raw_data)))

    return await last_position.with_last_known(session, vin, without_filler_temperatures({name: getattr(snap, name) for name in SNAPSHOT_FIELDS}))


@router.post("/{vin}/poll", dependencies=[Depends(waits_for_ebro)])
async def poll_vehicle_now(vin: str, session: AsyncSession = Depends(get_db)):
    """Forces an immediate telemetry poll of the Ebro cloud."""
    poller = VehiclePoller.get_instance()
    data = await poller.poll_vehicle(vin, force=True)
    if not data and (await session.execute(select(Vehicle.id).where(Vehicle.vin == vin))).first() is None:
        # deleted while the read was under way (data review of 01-12-2026, D1)
        raise HTTPException(status_code=404, detail=_("Coche no encontrado."))
    if not data:
        raise HTTPException(status_code=502, detail="Ni el coche ni su nube han respondido. Vuelve a intentarlo en unos minutos.")
    return {"status": "ok", "telemetry": data}
