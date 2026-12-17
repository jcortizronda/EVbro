"""Ajustes → Sistema: is there a newer EVbro release? Managers only (security/access.py); on unless the operator set
UPDATE_CHECK=false (services/update_check.py, release audit A2)."""
from __future__ import annotations

from fastapi import APIRouter

from app.services import update_check

router = APIRouter(tags=["System"])


@router.get("/update-check")
async def get_update_check():
    """Whether a newer release than the running one exists, and the link to its notes. Never downloads or installs anything."""
    return await update_check.status()
