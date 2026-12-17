"""Telemetry route (services/usage_reports.py, docs/telemetry.md): the web app of a signed-in user reports one of its JavaScript
errors (core/error-report.js). Protected; it only counts while this server's reports are on."""
from __future__ import annotations

import json
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.services import usage_reports

client_router = APIRouter(prefix="/telemetry", tags=["Telemetry"])

MAX_CLIENT_BODY = 8 * 1024


@client_router.post("/client-error")
async def client_error(request: Request) -> Dict[str, Any]:
    """A JavaScript error of the web app; stored (scrubbed) only while the reports are on."""
    body = await request.body()
    if len(body) > MAX_CLIENT_BODY:
        raise HTTPException(status_code=413, detail="Demasiado grande.")
    try:
        data = json.loads(body or b"null")
    except ValueError as ex:
        raise HTTPException(status_code=422, detail="No es JSON.") from ex
    usage_reports.record_web_error(data if isinstance(data, dict) else {})
    return {"ok": True, "collecting": usage_reports.is_collecting()}
