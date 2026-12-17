"""«Novedades»: what is new for the person using EVbro (services/news.py). Any signed-in account; nothing about a car."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser
from app.db.session import get_db
from app.security import auth
from app.services import news

router = APIRouter(tags=["News"])


@router.get("/news")
async def get_news(user: AppUser = Depends(auth.require_auth), session: AsyncSession = Depends(get_db)):
    """The entries this account may see, in its language, newest first."""
    return await news.for_user(session, user)
