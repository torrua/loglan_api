from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from loglan_core import (
    Author,
    Definition,
    Event,
    Key,
    Setting,
    Syllable,
    Type,
    Word,
)
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.create_router import create_router
from app.engine import API_PATH, API_VERSION, get_db
from app.models import (
    AuthorDetailedResponse,
    AuthorResponse,
    DefinitionDetailedResponse,
    DefinitionResponse,
    EventDetailedResponse,
    EventResponse,
    HealthResponse,
    KeyDetailedResponse,
    KeyResponse,
    SettingDetailedResponse,
    SettingResponse,
    StatsResponse,
    StatsSettingsResponse,
    SyllableDetailedResponse,
    SyllableResponse,
    TypeDetailedResponse,
    TypeResponse,
    WordDetailedResponse,
    WordResponse,
)
from app.validators import (
    author_validator,
    definition_validator,
    event_validator,
    keys_validator,
    type_validator,
    word_validator,
)

routers_data = [
    (Author, AuthorResponse, AuthorDetailedResponse, author_validator),
    (Definition, DefinitionResponse, DefinitionDetailedResponse, definition_validator),
    (Event, EventResponse, EventDetailedResponse, event_validator),
    (Key, KeyResponse, KeyDetailedResponse, keys_validator),
    (Setting, SettingResponse, SettingDetailedResponse, None),
    (Syllable, SyllableResponse, SyllableDetailedResponse, None),
    (Type, TypeResponse, TypeDetailedResponse, type_validator),
    (Word, WordResponse, WordDetailedResponse, word_validator),
]

routers = [
    create_router(model, response_model, detailed_response_model, validator)
    for model, response_model, detailed_response_model, validator in routers_data
]

stats_router = APIRouter(
    prefix=f"/{API_PATH}/{API_VERSION}",
    tags=["System"],
)


@stats_router.get("/stats", response_model=StatsResponse, summary="Get database stats")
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


@stats_router.get("/health", response_model=HealthResponse, summary="Health check")
async def health_check(
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> HealthResponse:
    try:
        await db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return HealthResponse(status="ok", database="ok")


routers.append(stats_router)
