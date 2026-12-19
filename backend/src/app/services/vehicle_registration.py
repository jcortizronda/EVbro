"""Registers the cars an Ebro account lists, in one place (structure audit A1, 28-11-2026).

Connecting an account («Conectar cuenta», `routes_account.py`) and discovering its cars again (the poller's start-up and
«Sincronizar», `VehiclePoller.discover_vehicles`) used to carry their own copy of these rules, and a fix reached only one of them
(27-11-2026: a car imported without an account stayed «sin cuenta de Ebro» when the account was connected). Each caller keeps what
is its own (the PIN of a new account, the cars' contexts) and commits.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Iterable, List, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Vehicle
from app.security.access import within_vehicle_limit
from app.services import admin_audit, tenant, vehicle_profiles, vehicle_runtime
from app.services.accounts import valid_vin

_LOGGER = logging.getLogger(__name__)

DEMO_VIN = "LSJA8888888888888"                                   # the car `seed_demo.py` creates before any account is connected


@dataclass
class Registered:
    vehicle: Vehicle
    is_new: bool


def fallback_brand(account_brand: Optional[str], model: Optional[str] = None) -> str:
    """The brand a car gets when the cloud does not name it: the brand of its account, never «Ebro» for another brand's car (a
    Chery would otherwise show the Ebro models in its sheet). Omoda and Jaecoo share one account kind: the model's own words
    tell them apart («JAECOO 7 SHS»); without them, «Omoda» (the brand of that app)."""
    if account_brand == "chery":
        return "Chery"
    if account_brand == "lepas":
        return "Lepas"
    if account_brand == "omoda_jaecoo":
        return "Jaecoo" if "jaecoo" in str(model or "").lower() else "Omoda"
    return "Ebro"


def keeps_chosen_model(vehicle: Vehicle, cloud_model: Optional[str], cloud_brand_name: Optional[str]) -> bool:
    """Whether the car keeps the model its sheet has instead of the cloud's. A cloud that only names the make («JAECOO», seen on a
    real Jaecoo 7 on 13-12-2026) says nothing EVbro can use: once the manager has chosen the model in the sheet, the next listing
    must not write the bare make over it (the manual, the factory figures and the maintenance plan hang from the model)."""
    known = vehicle_profiles.normalize_model
    return known(cloud_model, cloud_brand_name) is None and known(vehicle.model, vehicle.brand) is not None


# What a listed car says about its model, by name: recorded with its value when EVbro cannot tell the model (see `note_unknown_model`)
_MODEL_CONTEXT_KEYS = ("modelName", "fullName", "seriesName", "brandName", "vehicleType", "powerType", "typeCode")
_noted_unknown: set = set()


def note_unknown_model(item: Mapping[str, Any], vin: str, model: Optional[str], brand: Optional[str]) -> None:
    """One log line, once per car and process, for a listed car whose model EVbro cannot tell: the few fields that describe the
    model with their values (enums and commercial names, nothing that identifies the car or its owner) and only the NAMES of the
    rest, so the field that does tell the model can be found without anyone sending a capture."""
    if vin in _noted_unknown or vehicle_profiles.normalize_model(model, brand) is not None:
        return
    _noted_unknown.add(vin)
    context = {k: item[k] for k in _MODEL_CONTEXT_KEYS if item.get(k) not in (None, "")}
    _LOGGER.info("Car %s listed with a model EVbro does not know: %s; fields: %s", vin[-6:], context, sorted(str(k) for k in item))


async def register_account_vehicles(session: AsyncSession, cars: Iterable[Mapping[str, Any]], owner_id: Optional[int],
                                    account_brand: Optional[str] = None) -> List[Registered]:
    """Creates or updates the account's cars for the manager `owner_id`. Flushes, does not commit.

    A car connected by somebody else is never touched. One without an Ebro account that only says it has the VIN (an imported file)
    gives the VIN up, because the account proves the car. The manager's vehicle limit holds, a new car gets its model's defaults and
    an existing one becomes a connected car. When any car was registered, the demo car goes.
    """
    registered: List[Registered] = []
    for item in cars:
        vin = item.get("vin")
        if not vin:
            continue
        if not valid_vin(vin):
            # The VIN names the car's data folder and travels in URLs: one the cloud lists with a slash or a reserved name used to be
            # stored here and fail later, when its context was built, after the commit (structure audit M11)
            _LOGGER.warning("Vehicle with an unusable VIN left out: %r", str(vin)[-6:])
            continue
        model_name = item.get("fullName") or item.get("modelName")
        brand = item.get("brandName") or fallback_brand(account_brand, model_name)
        nickname = item.get("nickname") or model_name or brand
        model = model_name or ("Ebro Auto" if brand == "Ebro" else brand)
        note_unknown_model(item, vin, model_name, brand)

        existing = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
        if existing is not None and existing.owner_id not in (None, owner_id):
            if not existing.is_manual or owner_id is None or not await within_vehicle_limit(session, owner_id):
                _LOGGER.warning("Vehicle %s already belongs to another account: left alone.", vin[-6:])
                continue
            moved_to = await tenant.release_vin(session, existing)
            await admin_audit.log(session, None, "car.vin_released", target=vin, detail=f"proved by the Ebro account of manager #{owner_id}; "
                                  f"the car without account is now {moved_to}", commit=False)
            existing = None
        if existing is None and (owner_id is None or not await within_vehicle_limit(session, owner_id)):
            _LOGGER.warning("Vehicle %s not registered: the account's vehicle limit was reached.", vin[-6:])
            continue

        if existing is None:
            vehicle = Vehicle(owner_id=owner_id, vin=vin, name=nickname, model=model, brand=brand)
            vehicle_profiles.fill_defaults(vehicle)               # battery, tank and label of the model; the owner can change them
            session.add(vehicle)
            await session.flush()                                 # the next car of this same answer counts it against the limit
            registered.append(Registered(vehicle, True))
            vehicle_runtime.revive(vin)                           # deleted a moment ago and listed again: a car like any other
            _LOGGER.info("Vehicle registered: %s (VIN ending %s)", nickname, vin[-6:])
        else:
            existing.owner_id = existing.owner_id or owner_id
            existing.name = nickname
            if not keeps_chosen_model(existing, model, brand):
                existing.model = model
            # The manager's own car brought in without an account (an imported file, or typed by hand) is now proved by this
            # account: it becomes a connected car. It used to stay «sin cuenta de Ebro» and was never read (26-11-2026).
            existing.is_manual = False
            registered.append(Registered(existing, False))

    if registered:
        demo = (await session.execute(select(Vehicle).where(Vehicle.vin == DEMO_VIN))).scalar_one_or_none()
        if demo is not None and demo.owner_id in (None, owner_id):
            await session.delete(demo)
    await session.flush()
    return registered
