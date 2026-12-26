"""API v2 system routes: stats, health, change_log history, and restore."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from loglan_core import Author, Definition, Event, Key, Setting, Type, Word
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
from app.v2.export_db import get_export_metadata_only, prepare_export_db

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
    def_lang_expr = func.lower(func.coalesce(Definition.language, "en"))
    def_lang_rows: list[Any] = list(
        (
            await db.execute(
                select(def_lang_expr, func.count(Definition.id))
                .group_by(def_lang_expr)
                .order_by(def_lang_expr)
            )
        ).all()
    )
    definitions_by_language = {str(lang): int(cnt) for lang, cnt in def_lang_rows}
    key_lang_expr = func.lower(func.coalesce(Key.language, "en"))
    key_lang_rows: list[Any] = list(
        (
            await db.execute(
                select(key_lang_expr, func.count(Key.id))
                .group_by(key_lang_expr)
                .order_by(key_lang_expr)
            )
        ).all()
    )
    keys_by_language = {str(lang): int(cnt) for lang, cnt in key_lang_rows}
    key_count = sum(keys_by_language.values())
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
        definitions_by_language=definitions_by_language,
        key_count=key_count,
        keys_by_language=keys_by_language,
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


@router.get(
    "/export/db",
    summary="Download a consistent SQLite snapshot (loglan_core schema)",
    response_class=Response,
)
async def export_sqlite_db(
    request: Request,
    language: list[str] | None = Query(default=None),
    export_format: str = Query(default="sqlite", alias="format"),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Response:
    if export_format.lower() != "sqlite":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported export format '{export_format}'. Only 'sqlite' is supported.",
        )

    latest_change_id, db_version, db_release, _, etag = await get_export_metadata_only(
        db, language
    )
    if_none_match = request.headers.get("If-None-Match", "").strip()
    if if_none_match and if_none_match == etag:
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={
                "ETag": etag,
                "Cache-Control": "private, max-age=60",
                "X-LOD-Latest-Change-Id": str(latest_change_id),
                "X-LOD-DB-Version": str(db_version),
                "X-LOD-DB-Release": db_release,
            },
        )

    meta = await prepare_export_db(db, language)
    return FileResponse(
        path=str(meta.path),
        media_type="application/vnd.sqlite3",
        filename=meta.filename,
        headers={
            "X-LOD-Latest-Change-Id": str(meta.latest_change_id),
            "X-LOD-DB-Version": str(meta.db_version),
            "X-LOD-DB-Release": meta.db_release,
            "X-LOD-Generated-At": meta.generated_at,
            "ETag": meta.etag,
            "Cache-Control": "private, max-age=60",
        },
    )
