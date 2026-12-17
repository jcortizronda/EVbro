"""Vehicle cost balance (Costes): the figures come from services/costs.py."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services import costs

router = APIRouter(tags=["Costs"])


@router.get("/vehicles/{vin}/costs")
async def get_costs(vin: str, period: str = Query("all"), frm: Optional[str] = Query(None, alias="from", max_length=10),
                    to: Optional[str] = Query(None, max_length=10), session: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """Cost summary: totals per type, per month, per 100 km and the latest entries (`period` or `from`/`to`, services/periods.py)."""
    data = await costs.summary(session, vin, period, frm, to)
    if data is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    return data
