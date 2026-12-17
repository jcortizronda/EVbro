"""Accident statement («parte amistoso»): the European form, filled in on the phone, signed by both drivers, kept as a PDF.

**Flow.** The car's driver (side A) opens a statement: the date, time and place come from the phone, side A from the car sheet and
from `AccidentProfile` (what they saved last time). Side B is filled in either
  * on this phone («Lo relleno yo»), or
  * by the other driver on their own phone: `invite` makes a link (shown as a QR) that opens a public page (`/p/<token>`, main.py)
    where they fill in only their side. The link is 32 random bytes, only its SHA-256 is kept; it lives `INVITE_MINUTES` after
    the other driver's last visit, never more than `INVITE_MAX_HOURS`, and ends when this phone cancels it or takes over.
Then the statement goes to `signing`: the content is frozen and each driver signs the version they see (the signature carries the
content's hash, `content_hash`). Going back to edit clears both signatures. With the two, the PDF is drawn
(services/accident_pdf.py), stored as a car document (`accident_report`), and the statement is `done`. The other driver, if they
signed on their phone, can download it from their link for `DOWNLOAD_DAYS`.

**Data.** Both sides are personal data, side B of someone who is not a user of this server: `data`, `signatures` and the photos
are encrypted columns, and drafts nobody touched for `KEEP_DRAFT_DAYS` are deleted (`purge`).
"""
from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import json
import logging
import re
import secrets
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AccidentPhoto, AccidentProfile, AccidentReport, Vehicle
from app.timeutil import utcnow

_LOGGER = logging.getLogger("app.services.accident_reports")

INVITE_MINUTES = 30
INVITE_MAX_HOURS = 3
DOWNLOAD_DAYS = 7
KEEP_DRAFT_DAYS = 30
MAX_OPEN_PER_CAR = 10
MAX_PHOTOS = 8
MAX_PHOTO_BYTES = 3 * 1024 * 1024
MAX_SIGNATURE_BYTES = 300 * 1024
TOKEN_BYTES = 32
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{40,60}$")
SIDES = ("a", "b")


# ───────────────────────── the form's content (validated: it reaches a PDF and, side B, comes from a public page) ─────────────────────────
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


def _s(n: int):
    return Field(default=None, max_length=n)


class Policyholder(_Strict):
    surname: Optional[str] = _s(80)
    name: Optional[str] = _s(80)
    address: Optional[str] = _s(160)
    postcode: Optional[str] = _s(12)
    country: Optional[str] = _s(40)
    phone_email: Optional[str] = _s(100)


class VehicleData(_Strict):
    make_model: Optional[str] = _s(80)
    plate: Optional[str] = _s(20)
    plate_country: Optional[str] = _s(40)
    trailer_plate: Optional[str] = _s(20)
    trailer_country: Optional[str] = _s(40)


class Insurer(_Strict):
    name: Optional[str] = _s(100)
    policy_number: Optional[str] = _s(60)
    green_card: Optional[str] = _s(60)
    valid_from: Optional[str] = _s(10)
    valid_to: Optional[str] = _s(10)
    agency: Optional[str] = _s(100)
    agency_address: Optional[str] = _s(160)
    agency_country: Optional[str] = _s(40)
    agency_phone_email: Optional[str] = _s(100)
    own_damage_covered: Optional[bool] = None


class Driver(_Strict):
    surname: Optional[str] = _s(80)
    name: Optional[str] = _s(80)
    birth_date: Optional[str] = _s(10)
    address: Optional[str] = _s(160)
    country: Optional[str] = _s(40)
    phone_email: Optional[str] = _s(100)
    licence_number: Optional[str] = _s(40)
    licence_category: Optional[str] = _s(20)
    licence_valid_until: Optional[str] = _s(10)


class Point(_Strict):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class Side(_Strict):
    policyholder: Policyholder = Field(default_factory=Policyholder)
    vehicle: VehicleData = Field(default_factory=VehicleData)
    insurer: Insurer = Field(default_factory=Insurer)
    driver: Driver = Field(default_factory=Driver)
    impact: Optional[Point] = None
    damage: Optional[str] = _s(400)
    circumstances: List[int] = Field(default_factory=list, max_length=17)
    remarks: Optional[str] = _s(600)


class Accident(_Strict):
    date: Optional[str] = _s(10)
    time: Optional[str] = _s(5)
    country: Optional[str] = _s(40)
    place: Optional[str] = _s(160)
    injuries: Optional[bool] = None
    other_vehicles_damaged: Optional[bool] = None
    other_objects_damaged: Optional[bool] = None
    witnesses: Optional[str] = _s(400)


class Sketch(_Strict):
    strokes: List[List[Tuple[float, float]]] = Field(default_factory=list, max_length=300)


class Report(_Strict):
    accident: Accident = Field(default_factory=Accident)
    a: Side = Field(default_factory=Side)
    b: Side = Field(default_factory=Side)
    sketch: Sketch = Field(default_factory=Sketch)


class SideProfile(_Strict):
    """What is remembered of side A for the next statement (not the accident's own data: impact, damage, circumstances)."""
    policyholder: Policyholder = Field(default_factory=Policyholder)
    vehicle: VehicleData = Field(default_factory=VehicleData)
    insurer: Insurer = Field(default_factory=Insurer)
    driver: Driver = Field(default_factory=Driver)


def clean_side(side: Side) -> Dict[str, Any]:
    out = side.model_dump(mode="json")
    out["circumstances"] = sorted({n for n in side.circumstances if 1 <= n <= 17})
    return out


def clean_report(report: Report) -> Dict[str, Any]:
    out = report.model_dump(mode="json")
    out["a"], out["b"] = clean_side(report.a), clean_side(report.b)
    # a stroke is a list of points inside the box; very long ones are cut (a finger drawing does not need more)
    out["sketch"] = {"strokes": [[[min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y)))] for x, y in s[:600]]
                                 for s in report.sketch.strokes if len(s) >= 1]}
    return out


# ───────────────────────── helpers ─────────────────────────
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def well_formed(token: str) -> bool:
    return bool(_TOKEN.match(token or ""))


def _iso(value: Optional[datetime.datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value is not None else None


async def _photo_hashes(session: AsyncSession, report_id: int) -> List[str]:
    return list((await session.execute(select(AccidentPhoto.sha256).where(AccidentPhoto.report_id == report_id)
                                       .order_by(AccidentPhoto.id))).scalars())


async def content_hash(session: AsyncSession, report: AccidentReport) -> str:
    """The SHA-256 of what is signed: the form's content and the photos. A signature is valid only for the hash it was made on."""
    body = json.dumps({"data": report.data or {}, "photos": await _photo_hashes(session, report.id)}, sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def decode_png(data_url: str) -> bytes:
    """A signature as the page sends it (`data:image/png;base64,…`): a PNG, not too big. Raises ValueError."""
    prefix = "data:image/png;base64,"
    if not isinstance(data_url, str) or not data_url.startswith(prefix) or len(data_url) > MAX_SIGNATURE_BYTES * 4 // 3 + 64:
        raise ValueError("La firma no es válida.")
    try:
        raw = base64.b64decode(data_url[len(prefix):], validate=True)
    except (binascii.Error, ValueError) as err:
        raise ValueError("La firma no es válida.") from err
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) > MAX_SIGNATURE_BYTES:
        raise ValueError("La firma no es válida.")
    return raw


# ───────────────────────── statements of a car (behind the session) ─────────────────────────
async def get(session: AsyncSession, vin: str, report_id: int) -> Optional[AccidentReport]:
    row = await session.get(AccidentReport, report_id)
    return row if row is not None and row.vin == vin else None


async def list_for(session: AsyncSession, vin: str) -> List[AccidentReport]:
    return list((await session.execute(select(AccidentReport).where(AccidentReport.vin == vin)
                                       .order_by(AccidentReport.created_at.desc(), AccidentReport.id.desc()))).scalars())


async def profile(session: AsyncSession, vin: str) -> Dict[str, Any]:
    row = await session.get(AccidentProfile, vin)
    return SideProfile.model_validate(row.data or {}).model_dump(mode="json") if row is not None else SideProfile().model_dump(mode="json")


async def save_profile(session: AsyncSession, vin: str, data: SideProfile) -> None:
    row = await session.get(AccidentProfile, vin)
    if row is None:
        row = AccidentProfile(vin=vin)
        session.add(row)
    row.data = data.model_dump(mode="json")
    row.updated_at = utcnow()
    await session.commit()


def _from_car(vehicle: Vehicle) -> Dict[str, Any]:
    """What the car sheet already knows of side A."""
    brand, model = (vehicle.brand or "").strip(), (vehicle.model or "").strip()
    make_model = model if brand and model.lower().startswith(brand.lower()) else " ".join(x for x in (brand, model) if x)
    return {"vehicle": {"make_model": make_model or None, "plate": vehicle.license_plate},
            "insurer": {"name": vehicle.insurance_company, "policy_number": vehicle.insurance_policy}}


def _merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    """`over` wins where it has a value."""
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict):
            out[k] = _merge(out.get(k) or {}, v)
        elif v not in (None, "", []):
            out[k] = v
    return out


async def create(session: AsyncSession, vehicle: Vehicle, user_id: int) -> AccidentReport:
    """A new draft with side A filled in from the saved profile and the car sheet. Raises ValueError."""
    open_count = (await session.execute(select(func.count()).select_from(AccidentReport)
                                        .where(AccidentReport.vin == vehicle.vin, AccidentReport.status != "done"))).scalar_one()
    if open_count >= MAX_OPEN_PER_CAR:
        raise ValueError("Este coche ya tiene 10 partes sin terminar: borra alguno antes de empezar otro.")
    side_a = _merge(await profile(session, vehicle.vin), _from_car(vehicle))
    report = Report.model_validate({"a": Side.model_validate(side_a).model_dump(mode="json")})
    now = utcnow()
    row = AccidentReport(vin=vehicle.vin, created_by=user_id, created_at=now, updated_at=now, status="draft",
                         data=clean_report(report), signatures={})
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


def invite_alive(row: AccidentReport, now: Optional[datetime.datetime] = None) -> bool:
    now = now or utcnow()
    return (row.invite_token_hash is not None and row.invite_ended_at is None and row.invite_expires_at is not None
            and row.invite_expires_at > now and row.status != "done")


async def update(session: AsyncSession, row: AccidentReport, report: Report) -> None:
    """Saves the form (only a draft). While the other driver has a live link, side B is theirs and is kept as it is."""
    if row.status != "draft":
        raise ValueError("El parte ya está para firmar: vuelve a editarlo antes de cambiar nada.")
    data = clean_report(report)
    if invite_alive(row):
        data["b"] = (row.data or {}).get("b") or clean_side(Side())
    row.data = data
    row.updated_at = utcnow()
    await session.commit()


async def to_signing(session: AsyncSession, row: AccidentReport) -> str:
    """Freezes the content for signing; returns the hash both drivers sign."""
    if row.status == "done":
        raise ValueError("Este parte ya está firmado.")
    row.status = "signing"
    row.signatures = {}
    row.updated_at = utcnow()
    await session.commit()
    return await content_hash(session, row)


async def back_to_edit(session: AsyncSession, row: AccidentReport) -> None:
    """Unfreezes it: the signatures made so far are dropped (they were for the old content)."""
    if row.status == "done":
        raise ValueError("Este parte ya está firmado.")
    row.status = "draft"
    row.signatures = {}
    row.updated_at = utcnow()
    await session.commit()


async def sign(session: AsyncSession, row: AccidentReport, side: Literal["a", "b"], png_data_url: str, signed_hash: str,
               where: str) -> bool:
    """One driver's signature on the content they saw (`signed_hash`). Returns True when both have signed. Raises ValueError."""
    if row.status != "signing":
        raise ValueError("El parte no está listo para firmar.")
    if signed_hash != await content_hash(session, row):
        raise ValueError("El parte ha cambiado mientras lo mirabas: revísalo otra vez antes de firmar.")
    decode_png(png_data_url)
    signatures = dict(row.signatures or {})
    signatures[side] = {"png": png_data_url, "at": _iso(utcnow()), "hash": signed_hash, "where": where}
    row.signatures = signatures
    row.updated_at = utcnow()
    await session.commit()
    return all(s in signatures for s in SIDES)


# ───────────────────────── photos ─────────────────────────
async def photos(session: AsyncSession, report_id: int) -> List[AccidentPhoto]:
    return list((await session.execute(select(AccidentPhoto).where(AccidentPhoto.report_id == report_id).order_by(AccidentPhoto.id))).scalars())


async def add_photo(session: AsyncSession, row: AccidentReport, data: bytes, content_type: str) -> AccidentPhoto:
    if row.status != "draft":
        raise ValueError("El parte ya está para firmar: vuelve a editarlo antes de cambiar nada.")
    if len(await photos(session, row.id)) >= MAX_PHOTOS:
        raise ValueError("Un parte admite 8 fotos como mucho.")
    photo = AccidentPhoto(report_id=row.id, vin=row.vin, content_type=content_type, size=len(data),
                          data=base64.b64encode(data).decode("ascii"), sha256=hashlib.sha256(data).hexdigest(), created_at=utcnow())
    session.add(photo)
    row.updated_at = utcnow()
    await session.commit()
    await session.refresh(photo)
    return photo


async def delete_photo(session: AsyncSession, row: AccidentReport, photo_id: int) -> bool:
    if row.status != "draft":
        raise ValueError("El parte ya está para firmar: vuelve a editarlo antes de cambiar nada.")
    photo = await session.get(AccidentPhoto, photo_id)
    if photo is None or photo.report_id != row.id:
        return False
    await session.delete(photo)
    row.updated_at = utcnow()
    await session.commit()
    return True


def photo_bytes(photo: AccidentPhoto) -> bytes:
    return base64.b64decode(photo.data)


# ───────────────────────── the other driver's link ─────────────────────────
async def invite(session: AsyncSession, row: AccidentReport) -> str:
    """A new link for the other driver (any previous one stops working). Returns the token; only its hash is kept."""
    if row.status != "draft":
        raise ValueError("El parte ya está para firmar: vuelve a editarlo antes de cambiar nada.")
    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = utcnow()
    row.invite_token_hash = _hash_token(token)
    row.invite_created_at = now
    row.invite_expires_at = now + datetime.timedelta(minutes=INVITE_MINUTES)
    row.invite_ended_at = None
    row.other_side_ready = False
    await session.commit()
    return token


async def end_invite(session: AsyncSession, row: AccidentReport) -> None:
    """This phone takes over side B (or cancels the link): the other driver's page says so; what they wrote stays."""
    if row.invite_token_hash is not None and row.invite_ended_at is None:
        row.invite_ended_at = utcnow()
        await session.commit()


async def resolve_invite(session: AsyncSession, token: str) -> Optional[AccidentReport]:
    """The statement a link belongs to, while the link can still be used: to fill in and sign (alive), or, after both signed with
    the other driver signing on their phone, to download the PDF for `DOWNLOAD_DAYS`. Each use while alive extends it."""
    if not well_formed(token):
        return None
    row = (await session.execute(select(AccidentReport).where(AccidentReport.invite_token_hash == _hash_token(token)))).scalar_one_or_none()
    if row is None:
        return None
    now = utcnow()
    if row.status == "done":
        signed_there = ((row.signatures or {}).get("b") or {}).get("where") == "link"
        if signed_there and row.done_at is not None and row.done_at + datetime.timedelta(days=DOWNLOAD_DAYS) > now:
            return row
        return None
    if not invite_alive(row, now):
        return None
    ceiling = row.invite_created_at + datetime.timedelta(hours=INVITE_MAX_HOURS)
    row.invite_expires_at = min(ceiling, now + datetime.timedelta(minutes=INVITE_MINUTES))
    await session.commit()
    return row


async def update_side_b(session: AsyncSession, row: AccidentReport, side: Side, ready: bool) -> None:
    if row.status != "draft":
        raise ValueError("El parte ya está para firmar: espera a que termine el otro conductor.")
    data = dict(row.data or {})
    data["b"] = clean_side(side)
    row.data = data
    row.other_side_ready = bool(ready)
    row.updated_at = utcnow()
    await session.commit()


# ───────────────────────── views ─────────────────────────
def summary(row: AccidentReport) -> Dict[str, Any]:
    data = row.data or {}
    acc = data.get("accident") or {}
    b = data.get("b") or {}
    return {"id": row.id, "status": row.status, "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
            "date": acc.get("date"), "time": acc.get("time"), "place": acc.get("place"),
            "other_plate": ((b.get("vehicle") or {}).get("plate")),
            "document_url": f"/api/documents/{row.document_id}" if row.document_id else None}


def invite_state(row: AccidentReport) -> Optional[Dict[str, Any]]:
    if row.invite_token_hash is None:
        return None
    return {"alive": invite_alive(row), "expires_at": _iso(row.invite_expires_at), "ended": row.invite_ended_at is not None,
            "ready": bool(row.other_side_ready)}


async def detail(session: AsyncSession, row: AccidentReport) -> Dict[str, Any]:
    signatures = row.signatures or {}
    return {**summary(row), "data": row.data or {}, "hash": await content_hash(session, row),
            "signed": {s: ({"at": signatures[s].get("at"), "where": signatures[s].get("where")} if s in signatures else None) for s in SIDES},
            "invite": invite_state(row),
            "photos": [{"id": p.id, "size": p.size, "url": f"/api/vehicles/{row.vin}/accident-reports/{row.id}/photos/{p.id}"}
                       for p in await photos(session, row.id)]}


# ───────────────────────── the PDF ─────────────────────────
def _when(iso: Optional[str]) -> str:
    if not iso:
        return ""
    try:
        moment = datetime.datetime.fromisoformat(iso.rstrip("Z"))
    except ValueError:
        return iso
    return moment.strftime("%d/%m/%Y %H:%M UTC")


async def render(session: AsyncSession, row: AccidentReport, draft: bool = False) -> bytes:
    """The statement as a PDF: the form, the photos and a page with when and how each driver signed and the content's hash."""
    from app.i18n import _
    from app.services import accident_pdf

    signatures = row.signatures or {}
    report = dict(row.data or {})
    report["signatures"] = {s: signatures[s]["png"] for s in SIDES if s in signatures}
    pics = [(photo_bytes(p), _("Foto {n}", n=i)) for i, p in enumerate(await photos(session, row.id), start=1)]
    where = {"here": _("en el móvil del conductor A"), "link": _("en su propio móvil")}
    evidence = {_("Creado"): _when(_iso(row.created_at))}
    for side, label in (("a", _("Firma del conductor A")), ("b", _("Firma del conductor B"))):
        sig = signatures.get(side)
        evidence[label] = f"{_when(sig.get('at'))} ({where.get(sig.get('where'), '')})" if sig else _("sin firmar")
    evidence[_("Huella SHA-256 del contenido")] = await content_hash(session, row)
    if draft:
        evidence[_("Estado")] = _("Borrador: todavía no está firmado por los dos conductores.")
    return accident_pdf.render(report, pics, evidence)


async def finish(session: AsyncSession, row: AccidentReport) -> None:
    """Both signed: the PDF goes to the car's documents and the statement is done."""
    from app.db.models import VehicleDocument
    from app.i18n import _
    from app.services import pdf_seal, uploads

    pdf = await render(session, row)
    try:          # the server's seal: any change made to the PDF afterwards shows in a PDF reader
        pdf = pdf_seal.seal(pdf, _("Parte amistoso firmado por los dos conductores en EVbro"))
    except (ValueError, OSError) as err:          # never seen with reportlab's PDFs; the statement is still kept, unsealed
        _LOGGER.warning("Could not seal the accident statement %s: %s", row.id, err)
    acc = (row.data or {}).get("accident") or {}
    day = acc.get("date") or utcnow().date().isoformat()
    stored = uploads.store(uploads.DOCUMENTS_FOLDER, pdf, ".pdf")
    doc = VehicleDocument(vin=row.vin, kind="accident_report", title=_("Parte amistoso del {p0}", p0=_day(day)), filename=stored,
                          original_name=f"parte-amistoso-{day}.pdf", content_type="application/pdf", size=len(pdf),
                          uploaded_at=utcnow(), uploaded_by=row.created_by)
    session.add(doc)
    try:
        await session.flush()
        row.document_id = doc.id
        row.status = "done"
        row.done_at = utcnow()
        await session.commit()
    except Exception:
        uploads.remove(uploads.DOCUMENTS_FOLDER, stored)
        raise


def _day(iso_day: str) -> str:
    try:
        return datetime.date.fromisoformat(iso_day).strftime("%d/%m/%Y")
    except ValueError:
        return iso_day


async def remove(session: AsyncSession, row: AccidentReport) -> None:
    """Deletes the statement and its photos (the signed PDF stays in the car's documents)."""
    await session.delete(row)
    await session.commit()


async def purge(session: AsyncSession, now: Optional[datetime.datetime] = None) -> int:
    """Drafts nobody touched for `KEEP_DRAFT_DAYS` days: they hold a third party's data that was never used."""
    now = now or utcnow()
    limit = now - datetime.timedelta(days=KEEP_DRAFT_DAYS)
    ids = list((await session.execute(select(AccidentReport.id).where(AccidentReport.status != "done",
                                                                     AccidentReport.updated_at < limit))).scalars())
    if ids:
        await session.execute(delete(AccidentPhoto).where(AccidentPhoto.report_id.in_(ids)))
        await session.execute(delete(AccidentReport).where(AccidentReport.id.in_(ids)))
        await session.commit()
    return len(ids)
