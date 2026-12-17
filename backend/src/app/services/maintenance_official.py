"""Official maintenance plans of the brands and their calculation (pure functions, no DB).

**What it is.** Each plan is the table of the car's owner's manual: six steps (EBRO: 15,000 km / 12 months, 30,000 / 24 …
90,000 / 72), each one with operations to **replace (R)** and **inspect (I)**, and a labour time when the brand gives one (only
EBRO's). `PLANS` holds them by id and `plan_for(brand, model)` says which one a car follows: EBRO's for any Ebro, the one of its
model for the Omoda, Jaecoo and Chery Tiggo models EVbro knows (since 08-12-2026), None for anything else.

**How the next service is worked out.** It used to come only from the current odometer, so it did not remember when the
last one was done nor look at the months. Now:
  * the next step is the first one whose mileage is GREATER than that of the last recorded step;
  * with a step recorded, it is due **the gap between the two steps after that service** (EBRO: 15,000 km and 12 months; the
    Omoda 5 EV starts at 20,000 and then goes every 15,000), counted from the odometer and date it was actually done: a 15,000
    service done at 10,688 km makes the next one due at 25,688 km, not at 30,000 (16-11-2026, two cars on the server). The step
    only says WHAT is done (the R/I table);
  * with none recorded, at the step's km or its date (car delivery + the step's months);
  * it is due on **whichever comes first**, km or date; without a date to count from only the kilometres are watched.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from app.services import vehicle_profiles


def is_ebro(brand: Optional[str]) -> bool:
    """Whether a car's brand is Ebro (any case): every Ebro follows EBRO's plan, whatever its model."""
    return (brand or "").strip().lower() == "ebro"


WARNING_KM = 1500        # «próximo» (upcoming): fewer than these kilometres left…
WARNING_DAYS = 30        # …or fewer than these days

STEPS: List[Dict[str, Any]] = [
    {"months": 12, "km": 15000, "label": "15.000 km / 12 meses (Año 1)"},
    {"months": 24, "km": 30000, "label": "30.000 km / 24 meses (Año 2)"},
    {"months": 36, "km": 45000, "label": "45.000 km / 36 meses (Año 3)"},
    {"months": 48, "km": 60000, "label": "60.000 km / 48 meses (Año 4)"},
    {"months": 60, "km": 75000, "label": "75.000 km / 60 meses (Año 5)"},
    {"months": 72, "km": 90000, "label": "90.000 km / 72 meses (Año 6)"},
]

LABOR_HOURS = {
    "S400": {15000: 0.8, 30000: 1.2, 45000: 1.0, 60000: 1.6, 75000: 0.8, 90000: 1.4},
    "OTHER": {15000: 1.0, 30000: 1.4, 45000: 1.2, 60000: 1.8, 75000: 1.0, 90000: 1.6},
}

RULES: List[Dict[str, Any]] = [
    {"id": "aceite", "name": "Aceite (4,5 Litros) 0W-20", "category": "Motor",
     "spec": "4,5L Sintético 0W-20 (Norma Ebro / Chery)",
     "operations": {15000: "R", 30000: "R", 45000: "R", 60000: "R", 75000: "R", 90000: "R"}},
    {"id": "filtro_aceite", "name": "Filtro de aceite", "category": "Motor",
     "spec": "Cartucho filtrante original OEM",
     "operations": {15000: "R", 30000: "R", 45000: "R", 60000: "R", 75000: "R", 90000: "R"}},
    {"id": "filtro_aa", "name": "Filtro A/A (Habitáculo)", "category": "Filtros",
     "spec": "Filtro de polen y carbón activo antibacteriano",
     "operations": {15000: "I", 30000: "R", 45000: "I", 60000: "R", 75000: "I", 90000: "R"}},
    {"id": "filtro_aire", "name": "Filtro Aire (Motor)", "category": "Filtros",
     "spec": "Elemento filtrante de admisión motor térmico",
     "operations": {15000: "I", 30000: "I", 45000: "R", 60000: "I", 75000: "I", 90000: "R"}},
    {"id": "liquido_frenos", "name": "Líquido de frenos", "category": "Frenos",
     "spec": "Líquido de frenos sintético DOT 4",
     "operations": {15000: "I", 30000: "R", 45000: "I", 60000: "R", 75000: "I", 90000: "R"}},
    {"id": "bujias", "name": "Bujías de encendido", "category": "Motor",
     "spec": "Juego de bujías de iridio de alto rendimiento",
     "operations": {15000: "I", 30000: "I", 45000: "R", 60000: "I", 75000: "I", 90000: "R"}},
    {"id": "anticongelante", "name": "Anticongelante", "category": "Motor",
     "spec": "4 años / 60 mil km (+0,3h ICE+HEV, +0,5h PHEV)",
     "operations": {15000: "-", 30000: "-", 45000: "-", 60000: "R", 75000: "-", 90000: "-"}},
    {"id": "aceite_transmision", "name": "Aceite Transmisión (DCT y HCT) + Filtro", "category": "Transmisión",
     "spec": "4 años / 60 mil km - Fluido embrague doble + filtro",
     "operations": {15000: "-", 30000: "-", 45000: "-", 60000: "R", 75000: "-", 90000: "-"}},
]

# tasks offered as suggestions in custom mode (never created on their own)
SUGGESTIONS: List[Dict[str, Any]] = [
    {"key": "aceite", "name": "Aceite y filtro de aceite", "category": "Motor", "interval_km": 15000, "interval_months": 12},
    {"key": "neumaticos", "name": "Rotación de neumáticos", "category": "Neumáticos", "interval_km": 10000, "interval_months": 12},
    {"key": "frenos", "name": "Líquido de frenos", "category": "Frenos", "interval_km": 30000, "interval_months": 24},
    {"key": "filtro_aa", "name": "Filtro de habitáculo", "category": "Filtros", "interval_km": 20000, "interval_months": 12},
    {"key": "escobillas", "name": "Escobillas limpiaparabrisas", "category": "General", "interval_km": None, "interval_months": 12},
    {"key": "bateria12", "name": "Batería auxiliar de 12 V", "category": "General", "interval_km": None, "interval_months": 36},
    {"key": "itv", "name": "Inspección técnica (ITV)", "category": "Legal", "interval_km": None, "interval_months": 24},
]


# ───────────────────────── the other brands' plans (08-12-2026) ─────────────────────────
# Each one from the maintenance table of its own owner's manual. Sources (read on 08-12-2026): the Omoda and Jaecoo manuals on
# https://www.omodajaecoo.es/clientes/manuales (Omoda 5 EV pp. 274-278, Omoda 7 PHEV pp. 312-322, Omoda 9 SHS pp. 341-350,
# Jaecoo 5 EV pp. 274-278, Jaecoo 7 SHS pp. 289-300, Jaecoo 8 SHS pp. 322-330) and the Chery Tiggo 7, 8 and 9 PHEV manuals of
# Chery Austria (https://chery.at/downloadcenter/, «Wartungsplan»; the owner chose them over the Polish ones, which differ).
# Owner's rule (08-12-2026): where the manual gives «every N km / Y years» and the limit falls between two services, the part
# is REPLACED at the last service BEFORE the limit, never later. The manuals give no labour time, so these plans have none.
# docs/maintenance.md, «Planes de otras marcas», has what the manuals disagree on.


def _steps(*pairs: tuple) -> List[Dict[str, Any]]:
    """Steps from (km, months) pairs, labelled as EBRO's («20.000 km / 12 meses (Año 1)»)."""
    return [{"months": months, "km": km, "label": f"{km:,} km / {months} meses (Año {months // 12})".replace(",", ".")}
            for km, months in pairs]


PHEV_STEPS = _steps((15000, 12), (30000, 24), (45000, 36), (60000, 48), (75000, 60), (90000, 72))


def _rule(rule_id: str, name: str, category: str, spec: str, ops: str) -> Dict[str, Any]:
    """A row of a plan: `ops` holds one R, I or - per step («IRIRIR»); `_plan` ties them to the step km."""
    return {"id": rule_id, "name": name, "category": category, "spec": spec, "ops": list(ops)}


def _plan(plan_id: str, brand: str, model: Optional[str], steps: List[Dict[str, Any]], rules: List[Dict[str, Any]]) -> Dict[str, Any]:
    out = []
    for r in rules:
        ops = r.pop("ops")
        out.append({**r, "operations": {st["km"]: op for st, op in zip(steps, ops, strict=True)}})     # one per step
    return {"id": plan_id, "brand": brand, "model": model, "steps": steps, "rules": out, "labor_hours": None}


EVERY = "RRRRRR"
ALL_I = "IIIIII"
EVEN = "-R-R-R"          # every 30,000 km
TWO_YEARS = "IRIRIR"     # every 2 years (24, 48, 72 months), the last service before 2 years / 40,000 km
FOURTH = "IIIRII"        # at 60,000 km / 48 months


def _oil() -> Dict[str, Any]:
    return _rule("aceite", "Aceite del motor", "Motor", "0W-20 ACEA C5 · 4,5 L con el filtro", EVERY)


def _oil_filter() -> Dict[str, Any]:
    return _rule("filtro_aceite", "Filtro de aceite", "Motor", "Filtro de aceite del motor", EVERY)


def _hv_battery_phev() -> Dict[str, Any]:
    return _rule("bateria_alta_tension", "Batería de alta tensión", "Eléctrico",
                 "Inspección de la batería de alta tensión y su cableado", ALL_I)


def _brake_fluid(spec: str = "DOT 4 · cada 2 años o 40.000 km") -> Dict[str, Any]:
    return _rule("liquido_frenos", "Líquido de frenos", "Frenos", spec, TWO_YEARS)


def _shs_30k(spec_air: str) -> List[Dict[str, Any]]:
    """Filters and spark plugs of the Omoda 9 and the Jaecoo 7 and 8 (the same table)."""
    return [_rule("filtro_aa", "Filtro de habitáculo", "Filtros", "Filtro del aire acondicionado", EVERY),
            _rule("filtro_aire", "Filtro de aire del motor", "Filtros", spec_air, EVERY),
            _rule("bujias", "Bujías", "Motor", "Cada 30.000 km", EVEN)]


def _dht(spec: str, ops: str) -> Dict[str, Any]:
    return _rule("aceite_transmision", "Aceite de la transmisión DHT y su filtro", "Transmisión", spec, ops)


def _ev(plan_id: str, brand: str, model: str, steps: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The electric 5 of Omoda and of Jaecoo: the same table, with its own steps."""
    return _plan(plan_id, brand, model, steps, [
        _rule("filtro_aa", "Filtro de habitáculo", "Filtros", "Filtro del aire acondicionado · cada año o 10.000 km", EVERY),
        _brake_fluid(),
        _rule("refrigerante", "Refrigerante", "Eléctrico", "Circuito de la batería y del motor · cada 2 años o 40.000 km", TWO_YEARS),
        _rule("bateria_alta_tension", "Batería de alta tensión", "Eléctrico",
              "Aspecto, conectores, tensión y códigos de avería", ALL_I),
        _rule("motor_electrico", "Motor eléctrico", "Eléctrico", "Inspección; el reductor no lleva mantenimiento", ALL_I),
        _rule("bateria_12v", "Batería de 12 V", "Eléctrico", "Estado y carga", ALL_I),
    ])


def _tiggo(plan_id: str, model: str, dht_spec: str) -> Dict[str, Any]:
    """The Tiggo 7, 8 and 9 PHEV share Chery Austria's table; only the transmission oil changes."""
    return _plan(plan_id, "Chery", model, PHEV_STEPS, [
        _oil(), _oil_filter(),
        _rule("filtro_aa", "Filtro de habitáculo", "Filtros", "Filtro del aire acondicionado", EVERY),
        _rule("filtro_aire", "Filtro de aire del motor", "Filtros", "Cada 30.000 km", EVEN),
        _rule("bujias", "Bujías", "Motor", "Cada 30.000 km", EVEN),
        _brake_fluid("DOT 4"),
        _rule("anticongelante", "Refrigerante del motor y de la batería", "Motor", "Se cambia a los 60.000 km / 48 meses", FOURTH),
        _dht(dht_spec, FOURTH),
        _hv_battery_phev(),
    ])


EBRO_PLAN: Dict[str, Any] = {"id": "ebro", "brand": "Ebro", "model": None, "steps": STEPS, "rules": RULES, "labor_hours": LABOR_HOURS}

PLANS: Dict[str, Dict[str, Any]] = {
    "ebro": EBRO_PLAN,
    "omoda_5_ev": _ev("omoda_5_ev", "Omoda", "OMODA 5 EV",
                      _steps((20000, 12), (35000, 24), (50000, 36), (65000, 48), (80000, 60), (95000, 72))),
    "omoda_7_shs": _plan("omoda_7_shs", "Omoda", "OMODA 7 SHS", PHEV_STEPS, [
        _oil(), _oil_filter(),
        _rule("filtro_aa", "Filtro de habitáculo", "Filtros", "Filtro del aire acondicionado", ALL_I),
        _rule("filtro_aire", "Filtro de aire del motor", "Filtros", "Elemento filtrante de admisión", ALL_I),
        _rule("bujias", "Bujías", "Motor", "El manual no da plazo de cambio", ALL_I),
        _brake_fluid(),
        _rule("anticongelante", "Refrigerante del motor y de la batería", "Motor",
              "OAT · 8,0 L motor / 7,5 L batería · cada 4 años o 80.000 km", FOURTH),
        _dht("FUCHS TITAN DHT 5105 · 4,1 L con el filtro externo · cada 4 años o 60.000 km", FOURTH),
        _rule("filtro_combustible", "Filtro de combustible", "Motor", "Filtro externo · cada 30.000 km", EVEN),
        _hv_battery_phev(),
    ]),
    "omoda_9_shs": _plan("omoda_9_shs", "Omoda", "OMODA 9 SHS", PHEV_STEPS, [
        _oil(), _oil_filter(), *_shs_30k("Elemento filtrante de admisión"), _brake_fluid(),
        _rule("anticongelante", "Refrigerante del motor y de la batería", "Motor",
              "8,5 L motor / 7,0-8,0 L batería · cada 2 años o 40.000 km", TWO_YEARS),
        _dht("TITAN EG DHT 5105 · 5,0 L con el filtro externo · cada 4 años o 40.000 km", TWO_YEARS),
        _hv_battery_phev(),
    ]),
    "jaecoo_5_ev": _ev("jaecoo_5_ev", "Jaecoo", "JAECOO 5 EV",
                       _steps((20000, 12), (40000, 24), (60000, 36), (80000, 48), (100000, 60), (120000, 72))),
    "jaecoo_7_shs": _plan("jaecoo_7_shs", "Jaecoo", "JAECOO 7 SHS", PHEV_STEPS, [
        _oil(), _oil_filter(), *_shs_30k("Cada año o 10.000 km"), _brake_fluid(),
        _rule("anticongelante", "Refrigerante del motor y de la batería", "Motor",
              "8 L motor / 7,5 L batería · cada 2 años o 40.000 km", TWO_YEARS),
        _dht("TITAN EG DHT 5105 · 4,0 L con el filtro externo · cada 4 años o 40.000 km", TWO_YEARS),
        _hv_battery_phev(),
    ]),
    "jaecoo_8_shs": _plan("jaecoo_8_shs", "Jaecoo", "JAECOO 8 SHS", PHEV_STEPS, [
        _oil(), _oil_filter(), *_shs_30k("Cada año o 10.000 km"), _brake_fluid(),
        _rule("anticongelante", "Refrigerante del motor y de la batería", "Motor",
              "8,5 L motor / 7,0-8,0 L batería · cada 2 años o 40.000 km", TWO_YEARS),
        _dht("TITAN EG DHT 5105 · 5,0 L con el filtro externo · cada 4 años o 40.000 km", TWO_YEARS),
        _hv_battery_phev(),
    ]),
    "tiggo_7_phev": _tiggo("tiggo_7_phev", "TIGGO 7 PHEV", "4,1 L con el filtro externo · se cambia a los 60.000 km / 48 meses"),
    "tiggo_8_phev": _tiggo("tiggo_8_phev", "TIGGO 8 PHEV", "4,1 L con el filtro externo · se cambia a los 60.000 km / 48 meses"),
    "tiggo_9_phev": _tiggo("tiggo_9_phev", "TIGGO 9 PHEV", "4 L con el filtro externo · se cambia a los 60.000 km / 48 meses"),
}
# The `vehicle_profiles.SPECS` name of each model with a plan of its own
MODEL_PLANS: Dict[str, str] = {plan["model"]: plan_id for plan_id, plan in PLANS.items() if plan["model"]}


def plan_for(brand: Optional[str], model: Optional[str]) -> Optional[Dict[str, Any]]:
    """The official plan a car follows: EBRO's for any Ebro; for another brand, the one of its model when EVbro knows the model
    and the car's brand is the model's («Omoda · Jaecoo», the account kind, counts for both); None otherwise."""
    if is_ebro(brand):
        return EBRO_PLAN
    key = vehicle_profiles.normalize_model(model, brand)
    if key is None or key not in MODEL_PLANS or not vehicle_profiles.same_brand(brand, vehicle_profiles.SPECS[key]["brand"]):
        return None
    return PLANS[MODEL_PLANS[key]]


def labor_key(model: Optional[str]) -> str:
    return "S400" if "S400" in (model or "").upper() else "OTHER"


def add_months(date: datetime.datetime, months: int) -> datetime.datetime:
    """Adds calendar months (the day is clamped to the last of the month when needed)."""
    total = date.month - 1 + months
    year, month = date.year + total // 12, total % 12 + 1
    for day in (date.day, 30, 29, 28):
        try:
            return date.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    return date.replace(year=year, month=month, day=28)


def next_step(last_done_km: Optional[int], plan: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """First step of `plan` (EBRO's by default) with more km than the last recorded one; None when all are done."""
    for step in (plan or EBRO_PLAN)["steps"]:
        if last_done_km is None or step["km"] > last_done_km:
            return step
    return None


def step_detail(step_km: int, model: Optional[str], plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What is replaced/inspected at a step of `plan` (EBRO's by default) and how much labour it takes (None: the brand gives
    no labour time)."""
    plan = plan or EBRO_PLAN
    labor = plan["labor_hours"]
    base = labor[labor_key(model)].get(step_km, 1.0) if labor else None
    extra, notes = 0.0, []
    if labor and step_km == 60000:            # EBRO's extras at 60,000 km
        phev = "PHEV" in (model or "").upper()
        extra = 0.5 if phev else 0.3
        notes.append("Incluye +0,5 h de sustitución de anticongelante (PHEV)" if phev
                     else "Incluye +0,3 h de sustitución de anticongelante (ICE/HEV)")
        notes.append("Sustitución del aceite de transmisión (DCT/HCT) y su filtro")
    replace, inspect = [], []
    for rule in plan["rules"]:
        op = rule["operations"].get(step_km, "-")
        item = {"id": rule["id"], "name": rule["name"], "category": rule["category"], "spec": rule["spec"], "operation": op}
        if op == "R":
            replace.append(item)
        elif op == "I":
            inspect.append(item)
    return {"replace_items": replace, "inspect_items": inspect, "base_labor_hours": base,
            "extra_labor_hours": extra, "labor_hours": round(base + extra, 1) if base is not None else None, "extra_notes": notes}


def status_for(remaining_km: Optional[float], remaining_days: Optional[int]) -> str:
    """due (overdue) · warning (upcoming) · ok. Whichever comes first, km or days."""
    if (remaining_km is not None and remaining_km <= 0) or (remaining_days is not None and remaining_days <= 0):
        return "due"
    if (remaining_km is not None and remaining_km <= WARNING_KM) or (remaining_days is not None and remaining_days <= WARNING_DAYS):
        return "warning"
    return "ok"


# The expected date by km is only given within this horizon: further away, a few weeks of driving say nothing about it
EXPECTED_MAX_DAYS = 3 * 365


def expected_date_by_km(remaining_km: Optional[float], km_per_day: Optional[float], today: datetime.date) -> Optional[datetime.date]:
    """The day `remaining_km` run out at `km_per_day` (calculations audit A18): days = km left ÷ km per day. None without a pace,
    with the km already passed or beyond EXPECTED_MAX_DAYS. Example: 4,500 km left at 30 km/day → 150 days from today."""
    if remaining_km is None or remaining_km <= 0 or not km_per_day or km_per_day <= 0:
        return None
    days = remaining_km / km_per_day
    if days > EXPECTED_MAX_DAYS:
        return None
    return today + datetime.timedelta(days=round(days))


def official_next(
    odometer: float,
    today: datetime.date,
    last_done_km: Optional[int],
    baseline_date: Optional[datetime.datetime],
    baseline_odometer: float,
    model: Optional[str],
    last_done_odometer: Optional[float] = None,
    last_done_date: Optional[datetime.datetime] = None,
    km_per_day: Optional[float] = None,
    plan: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Next official service with its status; None when the official plan is complete. `last_done_odometer`/`last_done_date`: when
    and where the last recorded step was really done; the next one is counted from there. `km_per_day`: how much the car is driven
    (services/maintenance_status.py, `km_per_day`); with it, the day the km would run out (`expected_date_by_km`, an estimate) and
    which of the two limits comes first (`first_limit`). `plan`: the car's (`plan_for`); EBRO's by default."""
    plan = plan or EBRO_PLAN
    step = next_step(last_done_km, plan)
    if step is None:
        return None
    prev = next((s for s in reversed(plan["steps"]) if s["km"] < step["km"]), None)
    if prev is not None and last_done_odometer is not None:
        # Counted from the last service: the gap between the two steps (EBRO: 15,000 km / 12 months)
        start_km = last_done_odometer
        due_km = last_done_odometer + (step["km"] - prev["km"])
        start_date = last_done_date
        interval_months = step["months"] - prev["months"]
        since_last = True
    else:
        start_km = prev["km"] if prev else baseline_odometer
        due_km = step["km"]
        start_date = (add_months(baseline_date, prev["months"]) if prev else baseline_date) if baseline_date else None
        interval_months = step["months"]
        since_last = False
    due_date = (add_months(last_done_date, interval_months) if since_last and last_done_date
                else add_months(baseline_date, step["months"]) if not since_last and baseline_date else None)
    remaining_km = round(due_km - odometer, 1)
    remaining_days = (due_date.date() - today).days if due_date else None

    span_km = max(1.0, due_km - start_km)
    progress_km = min(100.0, max(0.0, (odometer - start_km) / span_km * 100.0))
    progress_time = None
    if due_date and start_date:
        total = max(1, (due_date.date() - start_date.date()).days)
        progress_time = min(100.0, max(0.0, (today - start_date.date()).days / total * 100.0))

    by_km = expected_date_by_km(remaining_km, km_per_day, today)
    first_limit = None
    if by_km is not None:
        first_limit = "km" if due_date is None or by_km < due_date.date() else "date"

    return {
        "km": step["km"], "months": step["months"], "label": step["label"],
        # the day the remaining km run out at the car's pace (calculations audit A18): an estimate, shown as «hacia …»
        "expected_date_by_km": by_km.isoformat() if by_km else None,
        "km_per_day": None if km_per_day is None else round(km_per_day, 1),
        "first_limit": first_limit,
        "due_km": round(due_km), "interval_km": round(due_km - start_km) if since_last else step["km"],
        "interval_months": interval_months, "since_last": since_last,
        "due_date": due_date.isoformat() if due_date else None,
        "remaining_km": remaining_km, "remaining_days": remaining_days,
        "status": status_for(remaining_km, remaining_days),
        "progress_km_pct": round(progress_km, 1),
        "progress_time_pct": None if progress_time is None else round(progress_time, 1),
        **step_detail(step["km"], model, plan),
    }


# ───────────────────────── ITV (counted from the registration date) ─────────────────────────
ITV_FIRST_YEARS = 4          # passenger cars: the first one 4 years after registration
ITV_EVERY_YEARS = 2          # …then every 2 years until the car is 10 years old
ITV_YEARLY_AFTER_YEARS = 10  # …and every year from then on
ITV_WARNING_DAYS = 60


def _years_between(a: datetime.datetime, b: datetime.datetime) -> float:
    return (b - a).days / 365.25


def itv_next_due(
    registration_date: Optional[datetime.datetime],
    last_itv_date: Optional[datetime.datetime],
    valid_until: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Next ITV. Priority: the «valid until» date of the last sticker (the official one); otherwise the age-based calculation.

    Calculation: without a previous ITV, registration + 4 years; with one, that date + 2 years (+ 1 year if the car was 10 or more
    years old when it passed). It is an estimate: the date on the sticker wins."""
    if valid_until is not None:
        return {"due_date": valid_until, "basis": "valid_until"}
    if last_itv_date is not None:
        age = _years_between(registration_date, last_itv_date) if registration_date else 0.0
        years = 1 if age >= ITV_YEARLY_AFTER_YEARS else ITV_EVERY_YEARS
        return {"due_date": add_months(last_itv_date, 12 * years), "basis": "calculated"}
    if registration_date is not None:
        return {"due_date": add_months(registration_date, 12 * ITV_FIRST_YEARS), "basis": "registration"}
    return {"due_date": None, "basis": "unknown"}


def itv_status(due_date: Optional[datetime.datetime], today: datetime.date) -> Dict[str, Any]:
    if due_date is None:
        return {"remaining_days": None, "status": "unknown"}
    days = (due_date.date() - today).days
    status = "due" if days <= 0 else ("warning" if days <= ITV_WARNING_DAYS else "ok")
    return {"remaining_days": days, "status": status}
