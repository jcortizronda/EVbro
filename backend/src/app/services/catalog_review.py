"""The review of this server's own catalogue, in the administrator's console: the queue of proposals (approve, reject, edit), adding
a part already approved and exporting the approved entries. Every installation has it: with the catalogue «Propio» (own) only what its
administrator approves is published to its accounts; connected to an online catalogue, each proposal also goes to that server's queue
(services/catalog_remote.py) and stays here too, where this administrator may approve it for this server.

Serving the catalogue to OTHER servers (their keys, the open sign-up and `/api/catalog/online/*`) is not here: it belongs to the
installation that runs a catalogue for others (an extension of that installation).

Rules: services/catalog.py's docstring. Approving an entry that duplicates an approved one adds a confirmation to that one instead.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser, CatalogEntry, CatalogFitment, VehiclePart
from app.services.catalog import MAX_FITMENTS, CatalogError, approved, fitments_of, serialize_many
from app.services.parts import CATEGORY_BY_KEY
from app.timeutil import utcnow

STATUSES = ("pending", "approved", "rejected")
EDITABLE = ("model", "make", "years", "name", "brand", "reference", "spec", "quantity", "notes", "position")   # what the admin may correct
EXPORT_FORMAT = "evbro-catalog/2"


async def for_review(session: AsyncSession, status: str = "pending") -> List[Dict[str, Any]]:
    stmt = select(CatalogEntry, AppUser.username).join(AppUser, AppUser.id == CatalogEntry.proposed_by, isouter=True).where(CatalogEntry.origin == "local")
    if status != "all":
        if status not in STATUSES:
            raise CatalogError(422, "Estado no válido.")
        stmt = stmt.where(CatalogEntry.status == status)
    rows = (await session.execute(stmt.order_by(CatalogEntry.proposed_at.desc()).limit(500))).all()
    return await serialize_many(session, [e for e, _ in rows], {e.id: proposer for e, proposer in rows})


async def duplicate_of(session: AsyncSession, e: CatalogEntry) -> Optional[CatalogEntry]:
    """The same part already approved: same brand and reference or, without a reference, the same maker's number for the same model."""
    base = select(CatalogEntry).where(CatalogEntry.status == "approved", CatalogEntry.id != e.id, CatalogEntry.category == e.category)
    if e.reference:
        stmt = base.where(func.lower(func.coalesce(CatalogEntry.brand, "")) == (e.brand or "").lower(),
                          func.lower(func.coalesce(CatalogEntry.reference, "")) == e.reference.lower())
    elif e.oem_reference:                                      # the maker's number only means something for that make and model
        fits = select(CatalogFitment.entry_id).where(func.lower(CatalogFitment.model) == e.model.lower(),
                                                     func.lower(func.coalesce(CatalogFitment.oem_reference, "")) == e.oem_reference.lower())
        stmt = base.where(func.coalesce(CatalogEntry.reference, "") == "", CatalogEntry.id.in_(fits))
    else:                                                      # nothing to match reliably
        return None
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


async def review(session: AsyncSession, entry_id: int, admin_id: int, approve: bool, reason: Optional[str] = None) -> CatalogEntry:
    e = await session.get(CatalogEntry, entry_id)
    if e is None:
        raise CatalogError(404, "Propuesta no encontrada.")
    if e.status != "pending":
        raise CatalogError(409, "Esta propuesta ya está revisada.")
    e.reviewed_by, e.reviewed_at = admin_id, utcnow()
    if approve:
        dup = await duplicate_of(session, e)
        if dup is not None:
            dup.confirmations = (dup.confirmations or 0) + 1       # the same reference again: it confirms the existing entry
            known = {(f.model or "").lower(): f for f in (await fitments_of(session, [dup.id]))[dup.id]}
            same = known.get(e.model.lower())
            if same is None:                                       # ...and, from another model, extends what the reference fits
                session.add(CatalogFitment(entry_id=dup.id, make=e.make, model=e.model, years=e.years, oem_reference=e.oem_reference))
            elif e.oem_reference and not same.oem_reference:       # ...or fills in the maker's number it was missing
                same.oem_reference = e.oem_reference
                if (dup.model or "").lower() == e.model.lower() and not dup.oem_reference:
                    dup.oem_reference = e.oem_reference
            e.status, e.reject_reason = "rejected", f"Ya estaba en el catálogo (entrada {dup.id}); cuenta como confirmación."
            # the proposer's part now points at the entry that is public
            for part in (await session.execute(select(VehiclePart).where(VehiclePart.catalog_id == e.id))).scalars():
                part.catalog_id = dup.id
        else:
            e.status, e.reject_reason = "approved", None
    else:
        e.status, e.reject_reason = "rejected", (reason or "").strip()[:255] or None
    await session.commit()
    return e


def clean_fitments(entry_id: Optional[int], fits: List[Dict[str, Any]]) -> List[CatalogFitment]:
    """The cars a reference fits, without empty rows; at least one model is required."""
    clean = []
    for f in fits[:MAX_FITMENTS]:
        model = (f.get("model") or "").strip()
        if model:
            clean.append(CatalogFitment(entry_id=entry_id, make=(f.get("make") or "").strip() or None, model=model, years=(f.get("years") or "").strip() or None,
                                        oem_reference=(f.get("oem_reference") or "").strip() or None))
    if not clean:
        raise CatalogError(422, "La pieza tiene que valer al menos para un modelo.")
    return clean


async def create(session: AsyncSession, admin_id: int, data: Dict[str, Any]) -> CatalogEntry:
    """The administrator adds a part straight to the catalogue: it is approved at once, unless the same part is already there."""
    cat = CATEGORY_BY_KEY.get(data.get("category") or "")
    if cat is None:
        raise CatalogError(422, "Categoría desconocida.")
    text = {k: ((data.get(k) or "").strip() or None) for k in ("name", "brand", "reference", "spec", "notes", "position")}
    if text["position"] is not None and text["position"] not in cat.get("positions", []):
        raise CatalogError(422, "Esa posición no vale para este tipo de pieza.")
    fits = clean_fitments(None, data.get("fitments") or [])
    main = fits[0]
    if not (text["brand"] or text["reference"] or main.oem_reference or text["spec"]):
        raise CatalogError(422, "Indica al menos la marca, una referencia o la especificación de la pieza.")
    now = utcnow()
    entry = CatalogEntry(model=main.model, make=main.make, years=main.years, category=cat["key"], position=text["position"], name=text["name"] or cat["label"],
                         brand=text["brand"], reference=text["reference"], oem_reference=main.oem_reference, spec=text["spec"], quantity=data.get("quantity"),
                         notes=text["notes"], source="manual", status="approved", proposed_by=admin_id, proposed_at=now, reviewed_by=admin_id, reviewed_at=now)
    dup = await duplicate_of(session, entry)
    if dup is not None:
        raise CatalogError(409, f"Esa pieza ya está en el catálogo (entrada {dup.id}): edítala para añadirle coches.")
    session.add(entry)
    await session.flush()
    for f in fits:
        f.entry_id = entry.id
    session.add_all(fits)
    await session.commit()
    return entry


async def edit(session: AsyncSession, entry_id: int, changes: Dict[str, Any]) -> CatalogEntry:
    """The administrator completes or corrects a proposal (pending or approved); the category never changes."""
    e = await session.get(CatalogEntry, entry_id)
    if e is None:
        raise CatalogError(404, "Propuesta no encontrada.")
    if e.status == "rejected":
        raise CatalogError(409, "Una propuesta rechazada no se edita: que el proponente la corrija y la vuelva a enviar.")
    fits = changes.pop("fitments", None)
    if fits is not None:
        clean = clean_fitments(e.id, fits)
        for old in (await fitments_of(session, [e.id]))[e.id]:
            await session.delete(old)
        session.add_all(clean)
        e.make, e.model, e.years, e.oem_reference = clean[0].make, clean[0].model, clean[0].years, clean[0].oem_reference   # the first one is the "main" car
    for field, value in changes.items():
        if field not in EDITABLE:
            continue
        if isinstance(value, str):
            value = value.strip() or None
        if field in ("model", "name") and not value:
            raise CatalogError(422, "El modelo y el nombre no pueden quedar vacíos.")
        if field == "position" and value is not None and value not in CATEGORY_BY_KEY.get(e.category, {}).get("positions", []):
            raise CatalogError(422, "Esa posición no vale para este tipo de pieza.")
        setattr(e, field, value)
    await session.commit()
    return e


async def export_approved(session: AsyncSession) -> Dict[str, Any]:
    """This server's own approved entries (never the mirrored ones: they already live on the online server)."""
    rows = await approved(session, limit=100_000, include_remote=False)
    return {"format": EXPORT_FORMAT, "exported_at": utcnow().isoformat() + "Z", "count": len(rows),
            "entries": [{k: v for k, v in d.items() if _export_key(k)}
                        for d in await serialize_many(session, rows)]}


def _export_key(k: str) -> bool:
    return k not in ("positions", "status", "reject_reason", "proposed_by", "proposed_at", "reviewed_at", "origin", "remote_note", "forwarded_at")
