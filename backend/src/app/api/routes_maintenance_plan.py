"""Maintenance plan of a car: the brand's official one (EBRO's, or the one of an Omoda, Jaecoo or Chery Tiggo model) or a custom one.

A single plan per car with a switch (`mode`). The intervention history and the invoices are shared by both
modes (see `routes_maintenance.py`). The logic of the official table lives in `services/maintenance_official.py`.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes_parts import record_parts
from app.db.models import MaintenanceItem, MaintenanceLog, MaintenancePlan, Vehicle
from app.db.session import get_db
from app.i18n import _
from app.services import maintenance_advice
from app.services import maintenance_official as official
from app.services.maintenance_status import calculate_item_health, itv_status, km_per_day, official_logs
from app.services.parts import PartIn
from app.timeutil import utcnow
from app.validation import COST_MAX, KM_MAX, NOTES_MAX, RequestModel

PARTS_MAX = 50                 # parts recorded with one intervention (as in routes_maintenance.py)

router = APIRouter(tags=["Maintenance plan"])

OFFICIAL_ITEM_NAME = "Revisión oficial de Ebro"
NO_PLAN = "El plan oficial solo está disponible para los coches de Ebro y los modelos de Omoda, Jaecoo y Chery que EVbro conoce."


class PlanUpdate(RequestModel):
    """Plan mode and delivery odometer. The delivery and registration DATES are set on the vehicle
    (`PUT /vehicles/{vin}`); `baseline_date` is accepted for compatibility and writes the vehicle's delivery date."""
    mode: Optional[str] = Field(default=None, pattern="^(official|custom)$")
    baseline_date: Optional[datetime.datetime] = None
    baseline_odometer: Optional[float] = Field(default=None, ge=0, le=KM_MAX)
    clear_baseline_date: bool = False


class ItvCompleteRequest(RequestModel):
    service_date: Optional[datetime.datetime] = None
    valid_until: Optional[datetime.datetime] = None        # "valid until" from the sticker; otherwise it is computed
    odometer: Optional[float] = Field(default=None, ge=0, le=KM_MAX)
    cost: float = Field(default=0.0, ge=0, le=COST_MAX)
    workshop: Optional[str] = Field(default=None, max_length=150)
    notes: Optional[str] = Field(default=None, max_length=NOTES_MAX)


class EventRequest(RequestModel):
    """One-off intervention, with no interval (brake pads, repairing a tyre…)."""
    title: str = Field(min_length=2, max_length=150)
    category: str = Field(default="General", max_length=50)
    service_date: Optional[datetime.datetime] = None
    odometer: Optional[float] = Field(default=None, ge=0, le=KM_MAX)
    cost: float = Field(default=0.0, ge=0, le=COST_MAX)
    workshop: Optional[str] = Field(default=None, max_length=150)
    notes: Optional[str] = Field(default=None, max_length=NOTES_MAX)
    parts: Optional[List[PartIn]] = Field(default=None, max_length=PARTS_MAX)
    update_parts: bool = True                                # also update the car sheet with these parts
    # the EVbro recommendation this intervention answers (services/maintenance_advice.py): it counts again from its day and km
    advice_key: Optional[str] = Field(default=None, max_length=30)


class OfficialCompleteRequest(RequestModel):
    step_km: int = Field(ge=1, le=KM_MAX)                    # step being recorded (15000, 30000…)
    odometer: Optional[float] = Field(default=None, ge=0, le=KM_MAX)
    cost: float = Field(default=0.0, ge=0, le=COST_MAX)
    workshop: Optional[str] = Field(default=None, max_length=150)          # none: «Taller Oficial <brand>»
    notes: Optional[str] = Field(default="", max_length=NOTES_MAX)
    service_date: Optional[datetime.datetime] = None
    parts: Optional[List[PartIn]] = Field(default=None, max_length=PARTS_MAX)
    update_parts: bool = True


async def _vehicle(session: AsyncSession, vin: str) -> Vehicle:
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    return vehicle


async def get_or_create_plan(session: AsyncSession, vin: str) -> MaintenancePlan:
    plan = await session.get(MaintenancePlan, vin)
    if plan is None:
        plan = MaintenancePlan(vin=vin, mode="official", baseline_odometer=0.0)
        session.add(plan)
        await session.flush()
    return plan


async def _holder(session: AsyncSession, vin: str, origin: str, name: str, category: str) -> MaintenanceItem:
    """'Container' for the records of one source (official service, ITV, one-off interventions): not a task of the user's own."""
    item = (await session.execute(
        select(MaintenanceItem).where(MaintenanceItem.vin == vin, MaintenanceItem.origin == origin)
    )).scalars().first()
    if item is None:
        item = MaintenanceItem(vin=vin, name=name, category=category, origin=origin)
        session.add(item)
        await session.flush()
    return item


async def _official_item(session: AsyncSession, vin: str, plan: Dict[str, Any]) -> MaintenanceItem:
    name = OFFICIAL_ITEM_NAME if plan["id"] == "ebro" else f"Revisión oficial de {plan['brand']}"
    item = await _holder(session, vin, "official", name, "Oficial")
    if item.interval_km is None:
        item.interval_km, item.interval_months = float(plan["steps"][0]["km"]), plan["steps"][0]["months"]
    return item




def _matrix(done_by_km: Dict[int, MaintenanceLog], next_km: Optional[int], model: Optional[str],
            plan: Dict[str, Any]) -> Dict[str, Any]:
    """The plan's full table. `labor_hours` is None in every column when the brand gives no labour time (only EBRO does)."""
    labor = plan["labor_hours"][official.labor_key(model)] if plan["labor_hours"] else None
    columns = [{
        "km": st["km"], "months": st["months"], "km_label": f"{st['km'] // 1000}k", "label": st["label"],
        "labor_hours": labor.get(st["km"], 1.0) if labor else None,
        "is_done": st["km"] in done_by_km, "is_next": st["km"] == next_km,
    } for st in plan["steps"]]
    rows = [{
        "id": r["id"], "name": r["name"], "category": r["category"], "spec": r["spec"],
        "operations": {st["km"]: r["operations"].get(st["km"], "-") for st in plan["steps"]},
    } for r in plan["rules"]]
    return {"columns": columns, "rows": rows, "has_labor": labor is not None}


async def build_plan(session: AsyncSession, vin: str, today: Optional[datetime.date] = None) -> Dict[str, Any]:
    vehicle = await _vehicle(session, vin)
    plan = await get_or_create_plan(session, vin)
    odo = vehicle.odometer or 0.0
    now = utcnow()
    today = today or now.date()

    logs = await official_logs(session, vin)
    done_by_km = {log.revision_km: log for log in logs}
    last_done = max(done_by_km) if done_by_km else None
    delivery = vehicle.delivery_date or plan.baseline_date          # (plan.baseline_date: data from before the date moved to the vehicle)
    last_log = done_by_km.get(last_done) if last_done is not None else None
    car_plan = official.plan_for(vehicle.brand, vehicle.model)
    official_available = car_plan is not None
    shown = car_plan or official.EBRO_PLAN          # another brand: the official part is not shown, but keeps its shape
    nxt = official.official_next(odo, today, last_done, delivery, plan.baseline_odometer or 0.0, vehicle.model,
                                 last_log.odometer if last_log else None, last_log.service_date if last_log else None,
                                 km_per_day=await km_per_day(session, vehicle, now), plan=shown)

    items = (await session.execute(
        select(MaintenanceItem).where(MaintenanceItem.vin == vin, MaintenanceItem.origin == "custom").order_by(MaintenanceItem.id)
    )).scalars().all()
    existing = {i.name.strip().lower() for i in items}

    return {
        "mode": plan.mode if official_available else "custom",      # another brand: always the custom plan
        "official_available": official_available,
        "vehicle": {"vin": vin, "name": vehicle.name, "model": vehicle.model, "odometer": odo},
        "baseline": {
            "date": delivery.isoformat() if delivery else None,
            "odometer": plan.baseline_odometer or 0.0,
            "configured": delivery is not None,
            "registration_date": vehicle.registration_date.isoformat() if vehicle.registration_date else None,
        },
        "itv": await itv_status(session, vehicle, today),
        "official": {
            "plan_id": car_plan["id"] if car_plan else None,
            "brand": shown["brand"],
            "next": nxt,
            "finished": nxt is None,
            "history": [{
                "log_id": log.id, "step_km": log.revision_km, "date": log.service_date.isoformat(),
                "odometer": log.odometer, "cost": log.cost, "workshop": log.workshop,
            } for log in logs],
            "matrix": _matrix(done_by_km, nxt["km"] if nxt else None, vehicle.model, shown),
        },
        "custom": {
            "items": [calculate_item_health(i, odo, now) for i in items],
            "suggestions": [s for s in official.SUGGESTIONS if s["name"].strip().lower() not in existing],
        },
    }




@router.get("/vehicles/{vin}/maintenance/plan")
async def get_maintenance_plan(vin: str, session: AsyncSession = Depends(get_db)):
    """The car's plan: mode, starting point, next official service, own tasks and suggestions."""
    data = await build_plan(session, vin)
    await session.commit()          # (the plan is created the first time it is read)
    return data


@router.put("/vehicles/{vin}/maintenance/plan")
async def update_maintenance_plan(vin: str, req: PlanUpdate, session: AsyncSession = Depends(get_db)):
    """Changes the mode (official/custom) and/or the starting point of the official plan (delivery date and odometer)."""
    vehicle = await _vehicle(session, vin)
    if req.mode == "official" and official.plan_for(vehicle.brand, vehicle.model) is None:
        raise HTTPException(status_code=409, detail=NO_PLAN)
    plan = await get_or_create_plan(session, vin)
    if req.mode is not None:
        plan.mode = req.mode
    if req.clear_baseline_date:
        vehicle.delivery_date = None
        plan.baseline_date = None
    elif req.baseline_date is not None:
        vehicle.delivery_date = req.baseline_date.replace(tzinfo=None)
    if req.baseline_odometer is not None:
        plan.baseline_odometer = req.baseline_odometer
    await session.commit()
    return await build_plan(session, vin)


@router.post("/vehicles/{vin}/maintenance/official/complete")
async def complete_official_step(vin: str, req: OfficialCompleteRequest, session: AsyncSession = Depends(get_db)):
    """Records an official service as done: the plan moves on to the next step."""
    vehicle = await _vehicle(session, vin)
    car_plan = official.plan_for(vehicle.brand, vehicle.model)
    if car_plan is None:
        raise HTTPException(status_code=409, detail=NO_PLAN)
    step = next((s for s in car_plan["steps"] if s["km"] == req.step_km), None)
    if step is None:
        raise HTTPException(status_code=422, detail=_("El escalón {p0} km no existe en el plan oficial.", p0=req.step_km))
    already = (await session.execute(
        select(func.count()).select_from(MaintenanceLog)
        .join(MaintenanceItem, MaintenanceLog.item_id == MaintenanceItem.id)
        .where(MaintenanceItem.vin == vin, MaintenanceLog.revision_km == req.step_km)
    )).scalar_one()
    if already:
        raise HTTPException(status_code=409, detail=_("La revisión de {p0} km ya está registrada.", p0=format(req.step_km, ',')).replace(",", "."))

    holder = await _official_item(session, vin, car_plan)
    detail = official.step_detail(req.step_km, vehicle.model, car_plan)
    summary = [f"Reemplazo: {i['name']}" for i in detail["replace_items"]] + [f"Inspección: {i['name']}" for i in detail["inspect_items"]]
    notes = f"Revisión oficial {step['label']}. Operaciones: {', '.join(summary)}."
    if req.notes:
        notes += f" Observaciones: {req.notes}"

    log = MaintenanceLog(
        item_id=holder.id,
        service_date=(req.service_date or utcnow()).replace(tzinfo=None),
        odometer=req.odometer if req.odometer is not None else (vehicle.odometer or 0.0),
        cost=req.cost, workshop=req.workshop or f"Taller Oficial {car_plan['brand']}", notes=notes, revision_km=req.step_km,
    )
    session.add(log)
    holder.last_service_date, holder.last_service_odometer = log.service_date, log.odometer
    await record_parts(session, vin, log, req.parts, req.update_parts)
    await session.commit()
    return {"status": "ok", "log_id": log.id, "message": f"Revisión de {step['label']} registrada."}


@router.post("/vehicles/{vin}/maintenance/itv/complete")
async def complete_itv(vin: str, req: ItvCompleteRequest, session: AsyncSession = Depends(get_db)):
    """Records a passed ITV. With `valid_until` (the one on the sticker) that is the next one; otherwise it is computed from the car's age."""
    vehicle = await _vehicle(session, vin)
    when = (req.service_date or utcnow()).replace(tzinfo=None)
    holder = await _holder(session, vin, "itv", "Inspección técnica (ITV)", "Legal")
    nxt = official.itv_next_due(vehicle.registration_date, when, req.valid_until.replace(tzinfo=None) if req.valid_until else None)
    log = MaintenanceLog(
        item_id=holder.id, service_date=when, odometer=req.odometer if req.odometer is not None else (vehicle.odometer or 0.0),
        cost=req.cost, workshop=req.workshop or "Estación ITV", notes=req.notes or "", title="ITV", category="Legal",
    )
    session.add(log)
    holder.last_service_date, holder.next_due_date = when, nxt["due_date"]
    await session.commit()
    return {"status": "ok", "log_id": log.id, "next_due_date": nxt["due_date"].isoformat() if nxt["due_date"] else None}


@router.post("/vehicles/{vin}/maintenance/events")
async def add_event(vin: str, req: EventRequest, session: AsyncSession = Depends(get_db)):
    """Records a one-off intervention (no interval): brake pads, tyre repair…"""
    vehicle = await _vehicle(session, vin)
    holder = await _holder(session, vin, "oneoff", "Intervenciones puntuales", "Puntual")
    log = MaintenanceLog(
        item_id=holder.id, service_date=(req.service_date or utcnow()).replace(tzinfo=None),
        odometer=req.odometer if req.odometer is not None else (vehicle.odometer or 0.0),
        cost=req.cost, workshop=req.workshop, notes=req.notes, title=req.title.strip(), category=req.category,
    )
    session.add(log)
    await record_parts(session, vin, log, req.parts, req.update_parts)
    if req.advice_key in maintenance_advice.ADVICE:
        await maintenance_advice.mark_checked(session, vehicle, req.advice_key, log.service_date, log.odometer)
    await session.commit()
    return {"status": "ok", "log_id": log.id}
