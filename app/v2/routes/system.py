"""API v2 system routes: stats, health, change_log history, and restore."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from loglan_core import Author, Definition, Event, Setting, Type, Word
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import get_db
from app.models import (
    ChangeLogPage,
    HealthResponse,
    RestoreResult,
    StatsResponse,
    StatsSettingsResponse,
)
from app.v2.audit import list_changes_page, restore_change
from app.v2.auth import AuthContext
from app.v2.common import require_editor

router = APIRouter()


@router.get("/stats", response_model=StatsResponse, summary="Get database stats")
async def get_stats(  # pylint: disable=not-callable
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> StatsResponse:
    word_count = (await db.scalar(select(func.count(Word.id)))) or 0
    definition_count = (await db.scalar(select(func.count(Definition.id)))) or 0
    event_count = (await db.scalar(select(func.count(Event.id)))) or 0
    type_count = (await db.scalar(select(func.count(Type.id)))) or 0
    author_count = (await db.scalar(select(func.count(Author.id)))) or 0
    affix_count = (
        await db.scalar(
            select(func.count(Word.id))
            .join(Type, Word.type_id == Type.id)
            .where(Type.type_x == "Affix")
        )
    ) or 0
    latest_setting = (
        await db.scalars(select(Setting).order_by(Setting.id.desc()).limit(1))
    ).first()
    settings_data = (
        StatsSettingsResponse.model_validate(latest_setting)
        if latest_setting is not None
        else None
    )
    return StatsResponse(
        word_count=word_count,
        definition_count=definition_count,
        event_count=event_count,
        type_count=type_count,
        author_count=author_count,
        affix_count=affix_count,
        spelling_count=0,
        settings=settings_data,
    )


@router.get("/health", response_model=HealthResponse, summary="Health check")
async def health_check(
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> HealthResponse:
    try:
        await db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return HealthResponse(status="ok", database="ok")


@router.get(
    "/changes",
    response_model=ChangeLogPage,
    summary="List change_log audit entries (and trash)",
)
async def get_changes(
    limit: int = Query(default=50, ge=1, le=500),
    since_id: int | None = Query(default=None, ge=0),
    entity_type: str | None = None,
    action: str | None = None,
    only_unreverted: bool = False,
    _auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> ChangeLogPage | Response:
    page = await list_changes_page(
        db=db,
        limit=limit,
        since_id=since_id,
        entity_type=entity_type,
        action=action,
        only_unreverted=only_unreverted,
    )
    if isinstance(page, Response):
        return page
    return ChangeLogPage.model_validate(page)


@router.post(
    "/changes/{change_id}/restore",
    response_model=RestoreResult,
    summary="Restore a deleted or updated entity from change_log",
)
async def post_restore_change(
    change_id: int,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> RestoreResult:
    result = await restore_change(
        db=db,
        change_id=change_id,
        actor=auth.actor,
        source=auth.source,
        actor_user_id=auth.user_id,
    )
    return RestoreResult.model_validate(result)
