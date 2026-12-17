"""Shared catalogue of consumables: proposals from the managers' own parts and the approved list the app shows (this server's own
entries and, when it is connected to an online catalogue, the read-only mirror of that one: services/catalog_remote.py). This server's
administrator reviews the proposals in the console (services/catalog_review.py).

Rules: a part can be proposed once while its proposal is pending or approved (a rejected one can be sent again, corrected); the
proposal copies the part's fields and the car's model at that moment (editing the part later does not change the proposal), but
never its notes, which are the owner's own;
only `approved` entries are visible to everybody, matched by model (case-insensitive) and category. Approving an entry that
duplicates an approved one (same category, brand and reference; without a reference, the same maker's number for the same model)
adds a confirmation to the existing entry instead. The maker's own number («Ref. fabricante») belongs to each fitment: the same
filter has one number at Ebro and another at a different make.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CatalogEntry, CatalogFitment, Vehicle, VehiclePart
from app.services.parts import CATEGORY_BY_KEY, POSITIONS
from app.timeutil import utcnow

MAX_FITMENTS = 20


class CatalogError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


def _fit(f: CatalogFitment) -> Dict[str, Any]:
    return {"id": f.id, "make": f.make, "model": f.model, "years": f.years, "oem_reference": f.oem_reference}


def serialize(e: CatalogEntry, proposer: Optional[str] = None, fitments: Optional[List[CatalogFitment]] = None) -> Dict[str, Any]:
    cat = CATEGORY_BY_KEY.get(e.category, {})
    fits = [_fit(f) for f in (fitments if fitments is not None else [])] or [{"id": None, "make": e.make, "model": e.model, "years": e.years, "oem_reference": e.oem_reference}]
    return {"id": e.id, "model": e.model, "make": e.make, "fitments": fits, "years": e.years, "category": e.category, "category_label": cat.get("label", e.category),
            "spec_label": cat.get("spec_label") or "Especificación", "qty_label": cat.get("qty_label") or "Cantidad",
            "position": e.position, "position_label": POSITIONS.get(e.position or "", None), "positions": [{"key": k, "label": POSITIONS[k]} for k in cat.get("positions", [])], "name": e.name, "brand": e.brand, "reference": e.reference, "oem_reference": e.oem_reference, "spec": e.spec, "quantity": e.quantity,
            "notes": e.notes, "source": e.source, "status": e.status, "reject_reason": e.reject_reason, "confirmations": e.confirmations or 0,
            "proposed_by": proposer, "proposed_at": e.proposed_at.isoformat() if e.proposed_at else None,
            "reviewed_at": e.reviewed_at.isoformat() if e.reviewed_at else None,
            "origin": e.origin or "local", "remote_note": e.remote_note,
            "forwarded_at": e.forwarded_at.isoformat() if e.forwarded_at else None}


async def propose_from_part(session: AsyncSession, part: VehiclePart, user_id: int, years: Optional[str] = None,
                            source: str = "manual") -> CatalogEntry:
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == part.vin))).scalar_one()
    model = (vehicle.model or "").strip()
    if not model:
        raise CatalogError(422, "Indica el modelo del coche en su ficha antes de proponer una pieza al catálogo.")
    if not (part.brand or part.reference or part.oem_reference or part.spec):
        raise CatalogError(422, "Una propuesta necesita al menos la marca, una referencia o la especificación de la pieza.")
    if part.catalog_id:
        current = await session.get(CatalogEntry, part.catalog_id)
        if current is not None and current.status in ("pending", "approved"):
            raise CatalogError(409, "Esta pieza ya está propuesta al catálogo." if current.status == "pending" else "Esta pieza ya está en el catálogo.")
    entry = CatalogEntry(model=model, make=(vehicle.brand or "").strip() or None, years=(years or "").strip() or (str(vehicle.model_year) if vehicle.model_year else None), category=part.category,
                         position=part.position, name=part.name, brand=part.brand, reference=part.reference, oem_reference=part.oem_reference, spec=part.spec,
                         quantity=part.quantity, notes=None, source=source if source in ("manual", "invoice", "photo") else "manual",
                         status="pending", proposed_by=user_id, proposed_at=utcnow())
    session.add(entry)
    await session.flush()
    session.add(CatalogFitment(entry_id=entry.id, make=entry.make, model=entry.model, years=entry.years, oem_reference=entry.oem_reference))
    part.catalog_id = entry.id
    await session.commit()
    return entry


async def fitments_of(session: AsyncSession, entry_ids: List[int]) -> Dict[int, List[CatalogFitment]]:
    out: Dict[int, List[CatalogFitment]] = {i: [] for i in entry_ids}
    if entry_ids:
        for f in (await session.execute(select(CatalogFitment).where(CatalogFitment.entry_id.in_(entry_ids)).order_by(CatalogFitment.id))).scalars():
            out.setdefault(f.entry_id, []).append(f)
    return out


async def serialize_many(session: AsyncSession, rows, proposers: Optional[Dict[int, str]] = None) -> List[Dict[str, Any]]:
    fits = await fitments_of(session, [e.id for e in rows])
    return [serialize(e, (proposers or {}).get(e.id), fits.get(e.id, [])) for e in rows]


async def serialize_one(session: AsyncSession, e: CatalogEntry) -> Dict[str, Any]:
    return (await serialize_many(session, [e]))[0]


# What belongs to the review, not to the part: who proposed it and when, why it was rejected, and the administrator's own note
# about the key a proposal of another installation came with (`remote_note`, e.g. a person's name and «home server»)
REVIEW_FIELDS = ("proposed_by", "proposed_at", "reviewed_at", "reject_reason", "remote_note", "forwarded_at")


def for_everybody(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The approved entries as every account reads them (`GET /api/catalog`): the part and the cars it fits, without the fields
    of its review. Until 01-12-2026 that list carried them all, the administrator's note included."""
    return [{k: v for k, v in d.items() if k not in REVIEW_FIELDS} for d in entries]


async def approved(session: AsyncSession, model: Optional[str] = None, category: Optional[str] = None, limit: int = 50,
                   include_remote: bool = True) -> List[CatalogEntry]:
    """Approved entries: this server's own and, unless `include_remote` is False, the mirror of the online catalogue."""
    stmt = select(CatalogEntry).where(CatalogEntry.status == "approved")
    if not include_remote:
        stmt = stmt.where(CatalogEntry.origin == "local")
    if model:
        fits = select(CatalogFitment.entry_id).where(func.lower(CatalogFitment.model) == model.strip().lower())
        stmt = stmt.where(CatalogEntry.id.in_(fits))
    if category:
        stmt = stmt.where(CatalogEntry.category == category)
    stmt = stmt.order_by(CatalogEntry.confirmations.desc(), CatalogEntry.reviewed_at.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def mine(session: AsyncSession, user_id: int) -> List[CatalogEntry]:
    return list((await session.execute(select(CatalogEntry).where(CatalogEntry.proposed_by == user_id)
                                       .order_by(CatalogEntry.proposed_at.desc()))).scalars().all())
