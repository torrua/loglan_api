"""API v2 router aggregator combining modular route groups."""

from __future__ import annotations

from fastapi import APIRouter

from app.engine import API_PATH
from app.v2.routes import catalog, me, system, users, words

v2_router = APIRouter(prefix=f"/{API_PATH}/v2", tags=["v2"])
v2_router.include_router(me.router)
v2_router.include_router(users.router)
v2_router.include_router(words.router)
v2_router.include_router(catalog.router)
v2_router.include_router(system.router)
