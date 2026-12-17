"""The console's «Catálogo» tab: the review of this server's own catalogue (services/catalog_review.py). Every route requires the
administrator's session (admin_app.py mounts this router behind `require_admin`, like routes_admin.py)."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser
from app.db.session import get_db
from app.security import auth
from app.services import admin_audit, catalog_remote, catalog_review
from app.services.catalog import CatalogError, serialize_one
from app.services.parts import PART_CATEGORIES, POSITIONS
from app.validation import RequestModel

router = APIRouter(prefix="/admin", tags=["Admin"], dependencies=[Depends(auth.require_admin)])


class RejectIn(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=255)


class FitmentIn(BaseModel):
    make: Optional[str] = Field(default=None, max_length=50)
    model: str = Field(min_length=1, max_length=80)
    years: Optional[str] = Field(default=None, max_length=20)
    oem_reference: Optional[str] = Field(default=None, max_length=120)     # that make's own part number


class CatalogEdit(RequestModel):
    fitments: Optional[List[FitmentIn]] = Field(default=None, max_length=20)     # every make/model the reference fits; replaces the list
    model: Optional[str] = Field(default=None, max_length=80)
    make: Optional[str] = Field(default=None, max_length=50)
    years: Optional[str] = Field(default=None, max_length=20)
    name: Optional[str] = Field(default=None, max_length=150)
    brand: Optional[str] = Field(default=None, max_length=80)
    reference: Optional[str] = Field(default=None, max_length=120)
    spec: Optional[str] = Field(default=None, max_length=120)
    quantity: Optional[float] = Field(default=None, ge=0, le=100000)
    position: Optional[str] = Field(default=None, max_length=10)
    notes: Optional[str] = Field(default=None, max_length=2000)


class CatalogCreate(RequestModel):
    category: str = Field(min_length=1, max_length=30)
    fitments: List[FitmentIn] = Field(min_length=1, max_length=20)
    name: Optional[str] = Field(default=None, max_length=150)
    brand: Optional[str] = Field(default=None, max_length=80)
    reference: Optional[str] = Field(default=None, max_length=120)
    spec: Optional[str] = Field(default=None, max_length=120)
    quantity: Optional[float] = Field(default=None, ge=0, le=100000)
    position: Optional[str] = Field(default=None, max_length=10)
    notes: Optional[str] = Field(default=None, max_length=2000)


def _http_error(ex: Exception) -> HTTPException:
    return HTTPException(status_code=ex.status_code, detail=ex.detail)          # CatalogError carries both


@router.get("/catalog")
async def catalog_queue(status: str = "pending", db: AsyncSession = Depends(get_db)):
    try:
        return await catalog_review.for_review(db, status)
    except CatalogError as ex:
        raise _http_error(ex) from ex


@router.post("/catalog/{entry_id}/approve")
async def catalog_approve(entry_id: int, admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    await admin_audit.log(db, admin, "catalog.approve", str(entry_id), commit=False)
    try:
        return await serialize_one(db, await catalog_review.review(db, entry_id, admin.id, approve=True))
    except CatalogError as ex:
        raise _http_error(ex) from ex


@router.post("/catalog/{entry_id}/reject")
async def catalog_reject(entry_id: int, req: RejectIn, admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    await admin_audit.log(db, admin, "catalog.reject", str(entry_id), req.reason or "", commit=False)
    try:
        return await serialize_one(db, await catalog_review.review(db, entry_id, admin.id, approve=False, reason=req.reason))
    except CatalogError as ex:
        raise _http_error(ex) from ex


@router.get("/catalog/categories")
async def catalog_categories():
    """Part types the console can add, with the positions and field labels of each one."""
    return [{"key": c["key"], "label": c["label"], "spec_label": c.get("spec_label") or "Especificación", "spec_hint": c.get("spec_hint") or "",
             "qty_label": c.get("qty_label") or "Cantidad", "positions": [{"key": k, "label": POSITIONS[k]} for k in c.get("positions", [])]}
            for c in PART_CATEGORIES]


@router.post("/catalog")
async def catalog_create(req: CatalogCreate, admin: AppUser = Depends(auth.require_admin), db: AsyncSession = Depends(get_db)):
    """Add a part straight to the catalogue, already approved (in online mode it is also sent to that server's queue)."""
    try:
        entry = await catalog_review.create(db, admin.id, req.model_dump())
    except CatalogError as ex:
        raise _http_error(ex) from ex
    await admin_audit.log(db, admin, "catalog.create", str(entry.id), f"{entry.category} {entry.brand or ''} {entry.reference or ''}".strip())
    await catalog_remote.maybe_forward(db, entry)
    return await serialize_one(db, entry)


@router.patch("/catalog/{entry_id}")
async def catalog_edit(entry_id: int, req: CatalogEdit, request: Request, admin: AppUser = Depends(auth.require_admin),
                       db: AsyncSession = Depends(get_db)):
    """Complete or correct a proposal before (or after) approving it. Only the fields sent change; "" empties a field."""
    await admin_audit.log(db, admin, "catalog.edit", str(entry_id), ", ".join(sorted(req.model_fields_set)), request=request, commit=False)
    try:
        return await serialize_one(db, await catalog_review.edit(db, entry_id, req.model_dump(exclude_unset=True)))
    except CatalogError as ex:
        raise _http_error(ex) from ex


@router.get("/catalog/export")
async def catalog_export(db: AsyncSession = Depends(get_db)):
    """This server's own approved entries as versioned JSON (`evbro-catalog/2`; never the mirror of an online catalogue)."""
    return await catalog_review.export_approved(db)
