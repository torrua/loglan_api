"""Shared helpers and auth dependencies for API v2 route modules."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Response, status
from loglan_core import Definition, Event, Key
from sqlalchemy import ScalarResult, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DeleteResponse
from app.v2.audit import record_change, snapshot_entity
from app.v2.auth import AuthContext, require_role

require_editor = require_role("editor")
require_admin = require_role("admin")


def normalize_language(raw: str | None) -> str:
    """Normalize a definition language code: trim, lowercase, default empty/NULL to 'en'."""
    return (raw or "").strip().lower() or "en"


def normalized_def_language_expr() -> Any:
    """SQL expression matching COALESCE(NULLIF(LOWER(TRIM(definitions.language)), ''), 'en')."""
    return func.coalesce(
        func.nullif(func.lower(func.trim(Definition.language)), ""), "en"
    )


def normalize_grammar(raw: str | None) -> str | None:
    """Strip outer balanced parentheses from Definition.grammar (e.g. '(2n)' -> '2n')."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("(") and cleaned.endswith(")"):
        depth = 0
        wraps_all = True
        for idx, ch in enumerate(cleaned):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(cleaned) - 1:
                    wraps_all = False
                    break
        if wraps_all and depth == 0:
            inner = cleaned[1:-1].strip()
            return inner or None
    return cleaned


def build_keyword_like_pattern(query: str) -> tuple[str, str, str]:
    """Build (q_low, like_pat, prefix_pat) for wildcard-aware SQL LIKE matching.

    Escapes '\\', '%', '_' literally, converts '*' -> '%' and '?' -> '_'.
    When no wildcard is present, appends '%' for prefix matching.
    """
    q_low = query.strip().lower()
    escaped = q_low.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    prefix_pat = f"{escaped}%"
    has_wildcard = "*" in escaped or "?" in escaped
    if has_wildcard:
        like_pat = escaped.replace("*", "%").replace("?", "_")
    else:
        like_pat = prefix_pat
    return q_low, like_pat, prefix_pat


async def _paginate(
    db: AsyncSession,
    model: type[Any],
    conditions: list[Any],
    limit: int,
    offset: int,
    options: list[Any] | None = None,
    order_by: Any = None,
) -> tuple[int, list[Any]]:
    count_stmt = select(func.count()).select_from(model).where(*conditions)
    total = int((await db.scalar(count_stmt)) or 0)

    stmt = select(model).where(*conditions)
    if options:
        stmt = stmt.options(*options)
    if order_by is not None:
        stmt = stmt.order_by(order_by)
    stmt = stmt.limit(limit).offset(offset)

    result: ScalarResult[Any] = await db.scalars(stmt)
    items = list((result.unique() if options else result).all())
    return total, items


async def _resolve_event(db: AsyncSession, event_id: int) -> Event | None:
    ev = await db.scalar(select(Event).where(Event.by_event(event_id)))
    if ev is None:
        ev = await db.get(Event, event_id)
    return ev


async def _resolve_keys(
    db: AsyncSession,
    body: str,
    language: str | None,
    key_words: list[str] | None,
) -> list[Key]:
    words = key_words if key_words is not None else Definition.extract_keys(body)
    lang = language or "en"
    unique_words = list(dict.fromkeys(w.strip() for w in words if w.strip()))
    if not unique_words:
        return []
    existing: list[Key] = list(
        (
            await db.scalars(
                select(Key).where(Key.language == lang, Key.word.in_(unique_words))
            )
        ).all()
    )
    existing_by_word = {k.word: k for k in existing}
    to_link: list[Key] = []
    for w in unique_words:
        key_obj = existing_by_word.get(w)
        if key_obj is None:
            key_obj = Key(word=w, language=lang)
            db.add(key_obj)
        to_link.append(key_obj)
    return to_link


async def _sync_definition_keys(
    db: AsyncSession,
    definition: Definition,
    key_words: list[str] | None,
) -> None:
    to_link = await _resolve_keys(db, definition.body, definition.language, key_words)
    if not to_link and key_words is None:
        return
    await db.flush()
    await definition.awaitable_attrs.keys
    definition.keys = to_link


async def _create_entity(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: AsyncSession,
    model: type[Any],
    payload: Any,
    dto: Any,
    entity_type: str | None = None,
    auth: AuthContext | None = None,
) -> Any:
    obj = model(**payload.model_dump())
    db.add(obj)
    await db.flush()
    if entity_type and auth is not None:
        after = await snapshot_entity(db, entity_type, obj.id)
        await record_change(
            db,
            entity_type,
            obj.id,
            "create",
            auth.actor,
            auth.source,
            None,
            after,
            actor_user_id=auth.user_id,
        )
    await db.commit()
    await db.refresh(obj)
    return dto.model_validate(obj)


async def _patch_entity(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: AsyncSession,
    model: type[Any],
    item_id: int,
    payload: Any,
    dto: Any,
    label: str,
    entity_type: str | None = None,
    auth: AuthContext | None = None,
) -> Any:
    obj = await db.get(model, item_id)
    if obj is None:
        raise HTTPException(status_code=404, detail=f"{label} not found")
    before = (
        await snapshot_entity(db, entity_type, obj.id)
        if entity_type and auth is not None
        else None
    )
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(obj, field, value)
    await db.flush()
    if entity_type and auth is not None:
        after = await snapshot_entity(db, entity_type, obj.id)
        await record_change(
            db,
            entity_type,
            obj.id,
            "update",
            auth.actor,
            auth.source,
            before,
            after,
            actor_user_id=auth.user_id,
        )
    await db.commit()
    await db.refresh(obj)
    return dto.model_validate(obj)


async def _delete_entity(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: AsyncSession,
    model: type[Any],
    item_id: int,
    label: str,
    entity_type: str | None = None,
    auth: AuthContext | None = None,
) -> Response | DeleteResponse:
    obj = await db.get(model, item_id)
    if obj is None:
        raise HTTPException(status_code=404, detail=f"{label} not found")
    before = (
        await snapshot_entity(db, entity_type, obj.id)
        if entity_type and auth is not None
        else None
    )
    await db.delete(obj)
    await db.flush()
    if entity_type and auth is not None:
        change_id = await record_change(
            db,
            entity_type,
            item_id,
            "delete",
            auth.actor,
            auth.source,
            before,
            None,
            actor_user_id=auth.user_id,
        )
        await db.commit()
        return DeleteResponse(change_id=change_id)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
