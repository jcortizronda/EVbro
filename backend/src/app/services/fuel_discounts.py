"""Fuel discounts: the brand discounts a manager has (a fuel card, a brand's app), and the price each station has with them.

Owner's request (07-12-2026): «metes tus descuentos de Repsol, Cepsa y compañía una vez y te ordena por tu precio real». Each one is
a brand and an amount, in cents per litre or as a percentage of the price. They belong to the manager's space, like the geofences:
the station lists of every car of it and the price of a detected refuel (services/fuel_stations.py) use the price they leave.

A station gets a discount when its sign holds the brand's words (case and accents aside, whole words: «BP» is not in «BPETROL»).
When several discounts fit one station only the one that saves the most counts: brands do not add up their own cards.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import FuelDiscount
from app.i18n import _

KINDS = ("cents", "pct")
MAX_CENTS = 50.0               # cents per litre: a card that takes more off is a typo
MAX_PCT = 20.0
MAX_PER_SPACE = 30
# Brands offered as suggestions in the form (Spain and its neighbours); any other can be written
SUGGESTED_BRANDS = ("Repsol", "Cepsa", "Moeve", "BP", "Galp", "Shell", "Campsa", "Petronor", "Carrefour", "Alcampo", "Eroski",
                    "Plenoil", "Ballenoil", "Petroprix", "Avia", "Disa", "TotalEnergies", "Esso", "Q8", "Eni", "IP", "Aral", "Intermarché",
                    "E.Leclerc", "Prio")


def _words(text: str) -> str:
    """Upper case, without accents, every run of other characters one space: «Moeve-Cepsa» → «MOEVE CEPSA»."""
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").upper()
    return " " + " ".join(re.findall(r"[A-Z0-9]+", plain)) + " "


@dataclass(frozen=True)
class Discount:
    id: int
    brand: str
    kind: str
    amount: float
    label: Optional[str] = None

    @property
    def key(self) -> str:
        return _words(self.brand)

    def fits(self, station_name: str) -> bool:
        key = self.key.strip()
        return bool(key) and f" {key} " in _words(station_name)

    def price(self, list_price: float) -> float:
        cut = self.amount / 100.0 if self.kind == "cents" else list_price * self.amount / 100.0
        return round(max(0.0, list_price - cut), 3)

    def text(self) -> str:
        """«−5 cts» or «−3 %», as the lists show it next to the price."""
        amount = f"{self.amount:g}".replace(".", ",")
        return f"−{amount} cts" if self.kind == "cents" else f"−{amount} %"


def best(list_price: float, station_name: str, discounts: Iterable[Discount]) -> Tuple[float, Optional[Discount]]:
    """The price with the discount that saves the most at this station, and that discount (the list price and None without one)."""
    chosen: Optional[Discount] = None
    price = list_price
    for d in discounts:
        if d.fits(station_name):
            p = d.price(list_price)
            if p < price:
                price, chosen = p, d
    return price, chosen


def validate(brand: str, kind: str, amount: float, label: Optional[str]) -> Optional[str]:
    """What is wrong, in the language of the request, or None."""
    if not _words(brand).strip():
        return _("Escribe la marca de la gasolinera.")
    if kind not in KINDS:
        return _("El descuento es en céntimos por litro o en porcentaje.")
    top = MAX_CENTS if kind == "cents" else MAX_PCT
    if not (0 < amount <= top):
        return _("El descuento va de 0,1 a 50 céntimos por litro.") if kind == "cents" else _("El descuento va de 0,1 a 20 %.")
    if label is not None and len(label) > 60:
        return _("El nombre puede tener 60 caracteres como mucho.")
    return None


def as_discount(row: FuelDiscount) -> Discount:
    return Discount(id=row.id, brand=row.brand, kind=row.kind, amount=float(row.amount), label=row.label)


async def for_space(session: AsyncSession, owner_id: Optional[int]) -> List[Discount]:
    """Every discount of a manager's space (none for a car nobody owns)."""
    if owner_id is None:
        return []
    rows = (await session.execute(select(FuelDiscount).where(FuelDiscount.owner_id == owner_id).order_by(FuelDiscount.brand, FuelDiscount.id))).scalars()
    return [as_discount(r) for r in rows]


def public(d: Discount) -> Dict:
    return {"id": d.id, "brand": d.brand, "kind": d.kind, "amount": d.amount, "label": d.label, "text": d.text()}
