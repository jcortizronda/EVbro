"""Factory figures of the Ebro models (and, since 08-12-2026, the electric and plug-in Omoda, Jaecoo and Chery Tiggo ones), applied to a car's sheet when its owner has not filled them in.

Every connected car used to start with the same sheet (19.27 kWh of battery, 50 l of tank): the kWh of charges and trips of an
S900 came out at half until its owner corrected the capacity, and the litres of every model were off by a fifth. The cloud names
the model («S900 PHEV») and the VIN carries the model year, so the sheet can start right; the owner can still change anything.

Figures from the public data sheets (2025-2026 range; the S800 battery is the least confirmed one). A model year that changes a
figure would get its own entry in `YEARS`; so far the three models keep the same figures across years.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# The values a sheet carries before anyone touches it (db/models.py). Only these are replaced.
DEFAULT_BATTERY_KWH = 19.27
DEFAULT_TANK_LITERS = 50.0

SPECS: Dict[str, Dict[str, Any]] = {
    "S700 PHEV": {"brand": "Ebro", "battery_capacity_kwh": 18.3, "fuel_tank_liters": 60.0, "seats": 5, "electric_range_km": 90, "env_label": "0", "fuel_type": "phev"},
    "S800 PHEV": {"brand": "Ebro", "battery_capacity_kwh": 18.3, "fuel_tank_liters": 60.0, "seats": 7, "electric_range_km": 90, "env_label": "0", "fuel_type": "phev"},
    "S900 PHEV": {"brand": "Ebro", "battery_capacity_kwh": 34.5, "fuel_tank_liters": 70.0, "seats": 7, "electric_range_km": 140, "env_label": "0", "fuel_type": "phev"},
    # The other brands of the same platform (owner's decision of 08-12-2026: only the electric and plug-in models; Omoda and
    # Jaecoo as sold in Spain, Chery's Tiggo as sold in Europe, where it is not sold as Chery in Spain). Figures from the
    # brands' Spanish technical sheets (omodajaecoo.es), km77, Carwow (.es, .co.uk) and Chery UK, read on 08-12-2026; the
    # battery is the published one (the sources seldom say gross or usable) and the label of the Tiggos follows the DGT rule
    # (none is homologated in Spain). Two figures that disagree: the Jaecoo 7 SHS was 18.3 kWh/90 km at launch (18.4/91 on
    # today's sheet) and the Tiggo 9 is 140 km for Chery UK, 146 km in its launch press. The Jaecoo 8 has 5- and 7-seat versions.
    "OMODA 5 EV": {"brand": "Omoda", "battery_capacity_kwh": 61.0, "fuel_tank_liters": None, "seats": 5, "electric_range_km": 430, "env_label": "0", "fuel_type": "ev"},
    "OMODA 7 SHS": {"brand": "Omoda", "battery_capacity_kwh": 18.4, "fuel_tank_liters": 60.0, "seats": 5, "electric_range_km": 92, "env_label": "0", "fuel_type": "phev"},
    "OMODA 9 SHS": {"brand": "Omoda", "battery_capacity_kwh": 34.46, "fuel_tank_liters": 70.0, "seats": 5, "electric_range_km": 145, "env_label": "0", "fuel_type": "phev"},
    "JAECOO 5 EV": {"brand": "Jaecoo", "battery_capacity_kwh": 60.9, "fuel_tank_liters": None, "seats": 5, "electric_range_km": 402, "env_label": "0", "fuel_type": "ev"},
    "JAECOO 7 SHS": {"brand": "Jaecoo", "battery_capacity_kwh": 18.4, "fuel_tank_liters": 60.0, "seats": 5, "electric_range_km": 91, "env_label": "0", "fuel_type": "phev"},
    "JAECOO 8 SHS": {"brand": "Jaecoo", "battery_capacity_kwh": 34.46, "fuel_tank_liters": 70.0, "seats": 7, "electric_range_km": 134, "env_label": "0", "fuel_type": "phev"},
    "TIGGO 7 PHEV": {"brand": "Chery", "battery_capacity_kwh": 18.4, "fuel_tank_liters": 60.0, "seats": 5, "electric_range_km": 90, "env_label": "0", "fuel_type": "phev"},
    "TIGGO 8 PHEV": {"brand": "Chery", "battery_capacity_kwh": 18.4, "fuel_tank_liters": 60.0, "seats": 7, "electric_range_km": 90, "env_label": "0", "fuel_type": "phev"},
    "TIGGO 9 PHEV": {"brand": "Chery", "battery_capacity_kwh": 34.46, "fuel_tank_liters": 70.0, "seats": 7, "electric_range_km": 140, "env_label": "0", "fuel_type": "phev"},
    # Lepas (Chery group) as listed for Spain by Carwow (carwow.es/lepas, read on 18-12-2026): the plug-in L8 and L6, both the
    # 1.5 TGDI 1DHT with an 18.4 kWh LFP battery and a 60 L tank, 5 seats. Carwow's pages disagree on the range (L8: 90 km in its
    # spec sheet, 100 and 123 km elsewhere; L6: 92 km in its spec sheet, 90 km in its text): the spec sheet's is kept. The
    # electric L6 EV (67.1 kWh) is announced but has no version listed yet, so it is not here.
    "LEPAS L8 PHEV": {"brand": "Lepas", "battery_capacity_kwh": 18.4, "fuel_tank_liters": 60.0, "seats": 5, "electric_range_km": 90, "env_label": "0", "fuel_type": "phev"},
    "LEPAS L6 PHEV": {"brand": "Lepas", "battery_capacity_kwh": 18.4, "fuel_tank_liters": 60.0, "seats": 5, "electric_range_km": 92, "env_label": "0", "fuel_type": "phev"},
}
# The owner's manual of each model: the PDF its maker publishes (Ebro: linked from ebroauto.com/posventa; Omoda and Jaecoo: from
# omodajaecoo.es/clientes/manuales). EVbro only links to it: the document is the maker's, and its own copy is always the current
# one. Sizes in MB as served on 26-11-2026 (Ebro; the S700's is very large) and on 14-12-2026 (Omoda and Jaecoo; the Jaecoo 8's
# is close to 1 GB). The Chery Tiggo have no manual published for Spain.
MANUALS: Dict[str, Dict[str, Any]] = {
    "S700 PHEV": {"manual_url": "https://manuales.ebroauto.com/manuales/EBRO%20s700%20PHEV.pdf", "manual_mb": 359},
    "S800 PHEV": {"manual_url": "https://manuales.ebroauto.com/manuales/EBRO%20s800%20PHEV.pdf", "manual_mb": 54},
    "S900 PHEV": {"manual_url": "https://manuales.ebroauto.com/manuales/EBRO%20s900%20PHEV.pdf", "manual_mb": 91},
    "OMODA 5 EV": {"manual_url": "https://sanity.cdn.drivvn.tech/files/tol8quqm/production/d6ef88c94b2bc62825d7da44e6874edb78b61837.pdf", "manual_mb": 133},
    "OMODA 7 SHS": {"manual_url": "https://cdn.sanity.io/files/tol8quqm/production/9cbbf3715d22b698ee859f076475dfc52b1e0d26.pdf", "manual_mb": 229},
    "OMODA 9 SHS": {"manual_url": "https://sanity.cdn.drivvn.tech/files/tol8quqm/production/181766448b814af14217d760c561adacc86d4de1.pdf", "manual_mb": 16},
    "JAECOO 5 EV": {"manual_url": "https://sanity.cdn.drivvn.tech/files/tol8quqm/production/87c9c19721f219ecbec109bdfaef22501e8f36ee.pdf", "manual_mb": 18},
    "JAECOO 7 SHS": {"manual_url": "https://sanity.cdn.drivvn.tech/files/tol8quqm/production/04c4ea5e248a65e17a226e27246fa3501d4007ad.pdf", "manual_mb": 39},
    "JAECOO 8 SHS": {"manual_url": "https://cdn.sanity.io/files/tol8quqm/production/d7ab794ccc0374e1ac8430c8a7a234dcc79026a4.pdf", "manual_mb": 906},
}
# (model, first year, last year) -> figures that differ from `SPECS` for those years. Empty so far.
YEARS: List[tuple] = []

_MODEL = re.compile(r"S\s*([789]00)\s*PHEV", re.IGNORECASE)
# ISO 3779 model-year code (10th character of the VIN): I, O, Q, U, Z and 0 are never used
_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"
_FIRST_YEAR = 2010


# A self-charging hybrid of the same family (Jaecoo 7 SHS-H, Omoda 5 SHS-H, Tiggo 7 HEV): never one of the plug-in entries
_HYBRID = re.compile(r"(?<![a-z])(?:hev|shs-?h|hybrid hev)(?![a-z])")
_PLUG_IN = re.compile(r"phev|shs-?p\b|csh|super ?hybrid|plug")
_ELECTRIC = re.compile(r"(?<![a-z])(?:ev|bev|electric|el[eé]ctrico)(?![a-z])")


def normalize_model(model: Optional[str], brand: Optional[str] = None) -> Optional[str]:
    """The `SPECS` name of a model however the cloud or a person writes it, or None for anything else: «Ebro s900 phev» →
    «S900 PHEV», «JAECOO 7 SHS-P» → «JAECOO 7 SHS», «Tiggo 9 Super Hybrid» → «TIGGO 9 PHEV». The brand settles the names two
    brands share («E5» is the electric 5 of Omoda and of Jaecoo) and a model written without it («9 SHS»)."""
    m = _MODEL.search(model or "")
    if m:
        return f"S{m.group(1)} PHEV"
    text = " ".join(str(model or "").lower().replace("_", " ").split())
    if not text:
        return None
    make = " ".join(str(brand or "").lower().split())
    hybrid = bool(_HYBRID.search(text)) and not _PLUG_IN.search(text.replace("shs-h", ""))
    if "lepas" in text or make == "lepas":
        # Lepas: «LEPAS L8», «L6 PHEV»… Only the plug-in ones are known (the L8 is only sold as one); an electric L6 is not
        lepas = re.search(r"(?<![a-z0-9])l\s*([68])(?![0-9])", text)
        if not lepas or hybrid or _ELECTRIC.search(text):
            return None
        return f"LEPAS L{lepas.group(1)} PHEV"
    number = re.search(r"(?<![0-9])([5789])(?![0-9])", text)
    jaecoo = "jaecoo" in text or ("omoda" not in text and make == "jaecoo")
    omoda = "omoda" in text or ("jaecoo" not in text and make in ("omoda", "omoda · jaecoo"))
    if re.search(r"(?<![a-z])e5(?![0-9])", text) or (number and number.group(1) == "5" and _ELECTRIC.search(text)):
        return "JAECOO 5 EV" if jaecoo else "OMODA 5 EV" if omoda else None
    if hybrid or not number:
        return None
    n = number.group(1)
    if "tiggo" in text or (make == "chery" and not (jaecoo or omoda)):
        # Europe's Tiggo 9 is only sold as a plug-in; a Tiggo 7 or 8 says it (PHEV, CSH, Super Hybrid)
        return f"TIGGO {n} PHEV" if n == "9" or (n in "78" and _PLUG_IN.search(text)) else None
    if jaecoo:
        return {"7": "JAECOO 7 SHS", "8": "JAECOO 8 SHS"}.get(n) if (n == "8" or _PLUG_IN.search(text) or "shs" in text) else None
    if omoda:
        return {"7": "OMODA 7 SHS", "9": "OMODA 9 SHS"}.get(n)
    return None


def model_year_from_vin(vin: Optional[str]) -> Optional[int]:
    """The model year coded in the VIN (its 10th character), for a 17-character VIN; None otherwise or for a manual car's id."""
    v = (vin or "").strip().upper()
    if len(v) != 17 or v[9] not in _YEAR_CODES:
        return None
    year = _FIRST_YEAR + _YEAR_CODES.index(v[9])
    return year


def spec_for(model: Optional[str], year: Optional[int] = None, brand: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The factory figures of a model (and year), or None when the model is not one we know."""
    key = normalize_model(model, brand)
    if key is None or key not in SPECS:
        return None
    spec = dict(SPECS[key])
    for name, first, last, extra in YEARS:
        if name == key and year is not None and first <= year <= last:
            spec.update(extra)
    return spec


def is_ebro(brand: Optional[str]) -> bool:
    return (brand or "").strip().lower() == "ebro"


def same_brand(brand: Optional[str], spec_brand: str) -> bool:
    """Whether a car's brand is the spec's: «EBRO» and «Ebro», «CHERY» and «Chery»; Omoda and Jaecoo share one account kind."""
    mine = (brand or "").strip().lower()
    return mine == spec_brand.lower() or (mine == "omoda · jaecoo" and spec_brand in ("Omoda", "Jaecoo"))


def fill_defaults(vehicle) -> List[str]:
    """Writes on `vehicle` the figures its owner has not set: the model year from the VIN, and the battery, tank and environmental
    label of the model while they still carry the generic default (and «eléctrico» for an electric model). Returns the names of
    the fields changed. Nothing is written on a car of another make or an unknown model."""
    changed: List[str] = []
    if getattr(vehicle, "model_year", None) is None and not getattr(vehicle, "is_manual", False):
        year = model_year_from_vin(vehicle.vin)
        if year is not None:
            vehicle.model_year = year
            changed.append("model_year")
    spec = spec_for(vehicle.model, vehicle.model_year, vehicle.brand)
    if spec is None or not same_brand(vehicle.brand, spec["brand"]):
        return changed
    untouched = vehicle.battery_capacity_kwh in (None, DEFAULT_BATTERY_KWH)
    if untouched and vehicle.battery_capacity_kwh != spec["battery_capacity_kwh"]:
        vehicle.battery_capacity_kwh = spec["battery_capacity_kwh"]
        changed.append("battery_capacity_kwh")
    # An electric model: «eléctrico» on a sheet nobody touched (the generic one says «phev»), so the app drops what is petrol
    if untouched and spec["fuel_type"] != "phev" and getattr(vehicle, "fuel_type", None) in (None, "phev"):
        vehicle.fuel_type = spec["fuel_type"]
        changed.append("fuel_type")
    if spec["fuel_tank_liters"] is not None and vehicle.fuel_tank_liters in (None, DEFAULT_TANK_LITERS) \
            and vehicle.fuel_tank_liters != spec["fuel_tank_liters"]:
        vehicle.fuel_tank_liters = spec["fuel_tank_liters"]
        changed.append("fuel_tank_liters")
    if not getattr(vehicle, "env_label", None):
        vehicle.env_label = spec["env_label"]
        changed.append("env_label")
    return changed
