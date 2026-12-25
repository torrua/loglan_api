"""API v2 routes for words, definitions, and word M2M links."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from loglan_core import Author, Definition, Type, Word
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import get_db
from app.models import (
    DefinitionCreate,
    DefinitionResponse,
    DefinitionUpdate,
    DeleteResponse,
    PaginatedResponse,
    WordCreate,
    WordListItemResponse,
    WordResponse,
    WordUpdate,
    WordV2DetailedResponse,
)
from app.v2.audit import record_change, snapshot_entity
from app.v2.auth import AuthContext
from app.v2.common import (
    _paginate,
    _resolve_keys,
    _sync_definition_keys,
    require_admin,
    require_editor,
)

router = APIRouter()


@router.get(
    "/words", response_model=PaginatedResponse[WordV2DetailedResponse | WordResponse]
)
async def list_words(
    name: str | None = None,
    type_: str | None = Query(default=None, alias="type"),
    type_x: str | None = None,
    group: str | None = None,
    key: str | None = None,
    language: str | None = None,
    event_id: int | None = None,
    author: str | None = None,
    origin: str | None = None,
    origin_x: str | None = None,
    q: str | None = None,
    case_sensitive: bool = False,
    detailed: bool = False,
    sort_by: str | None = None,
    order: str = Query(default="asc", pattern="^(asc|desc)$"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[Any]:
    conditions: list[Any] = []
    if name:
        conditions.append(Word.by_name(name, case_sensitive=case_sensitive))
    if type_ or type_x or group:
        conditions.append(Word.by_type(type_=type_, type_x=type_x, group=group))
    if key:
        conditions.append(
            Word.by_key(key, language=language, case_sensitive=case_sensitive)
        )
    if event_id is not None:
        conditions.append(Word.by_event(event_id))
    if author:
        conditions.append(Word.by_author(author))
    if origin:
        conditions.append(Word.by_origin(origin, case_sensitive=case_sensitive))
    if origin_x:
        conditions.append(Word.by_origin_x(origin_x, case_sensitive=case_sensitive))
    if q:
        conditions.append(Word.search(q, case_sensitive=case_sensitive))

    options = Word.eager_options() if detailed else None
    sort_col = getattr(Word, sort_by) if sort_by and hasattr(Word, sort_by) else Word.id
    order_expr = sort_col.desc() if order == "desc" else sort_col.asc()
    total, items = await _paginate(
        db, Word, conditions, limit, offset, options=options, order_by=order_expr
    )
    dto: Any = WordV2DetailedResponse if detailed else WordResponse
    data = [dto.model_validate(w) for w in items]
    if detailed:
        for item in data:
            item.definitions.sort(key=lambda d: d.position)
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=data,
    )


@router.get("/words/summary", response_model=list[WordListItemResponse])
async def list_words_summary(
    event_id: int | None = None,
    q: str | None = None,
    type_: str | None = Query(default=None, alias="type"),
    group: str | None = None,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> list[WordListItemResponse]:
    stmt = (
        select(
            Word.id,
            Word.name,
            Type.type_.label("type_name"),
            func.count(Definition.id).label("def_count"),
        )
        .outerjoin(Type, Word.type_id == Type.id)
        .outerjoin(Definition, Definition.word_id == Word.id)
        .group_by(Word.id, Word.name, Type.type_)
        .order_by(Word.name)
    )
    if event_id is not None:
        stmt = stmt.where(Word.by_event(event_id))
    if q:
        stmt = stmt.where(Word.by_name(q, case_sensitive=False))
    if type_ or group:
        stmt = stmt.where(Word.by_type(type_=type_, group=group))
    rows = (await db.execute(stmt)).all()
    return [
        WordListItemResponse(
            id=r.id,
            name=r.name,
            type_name=r.type_name,
            def_count=int(r.def_count or 0),
        )
        for r in rows
    ]


@router.get("/words/{word_id}", response_model=WordV2DetailedResponse)
async def get_word(
    word_id: int,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> WordV2DetailedResponse:
    stmt = select(Word).where(Word.id == word_id).options(*Word.eager_options())
    word = await db.scalar(stmt)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    result = WordV2DetailedResponse.model_validate(word)
    result.definitions.sort(key=lambda d: d.position)
    return result


@router.get(
    "/words/{word_id}/derivatives", response_model=PaginatedResponse[WordResponse]
)
async def get_word_derivatives(
    word_id: int,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[WordResponse]:
    total, items = await _paginate(
        db, Word, [Word.by_derivatives(word_id)], limit, offset, order_by=Word.name
    )
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=[WordResponse.model_validate(w) for w in items],
    )


@router.get("/definitions", response_model=PaginatedResponse[DefinitionResponse])
async def list_definitions(
    key: str | None = None,
    language: str | None = None,
    event_id: int | None = None,
    q: str | None = None,
    case_sensitive: bool = False,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[DefinitionResponse]:
    conditions: list[Any] = []
    if key:
        conditions.append(
            Definition.by_key(key, language=language, case_sensitive=case_sensitive)
        )
    if language:
        conditions.append(Definition.by_language(language))
    if event_id is not None:
        conditions.append(Definition.by_event(event_id))
    if q:
        conditions.append(Definition.search(q, case_sensitive=case_sensitive))

    total, items = await _paginate(
        db, Definition, conditions, limit, offset, order_by=Definition.id
    )
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=[DefinitionResponse.model_validate(d) for d in items],
    )


@router.post(
    "/words",
    response_model=WordResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_word(
    payload: WordCreate,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> WordResponse:
    word = Word(**payload.model_dump())
    db.add(word)
    await db.flush()
    after = await snapshot_entity(db, "word", word.id)
    await record_change(
        db,
        "word",
        word.id,
        "create",
        auth.actor,
        auth.source,
        None,
        after,
        actor_user_id=auth.user_id,
    )
    await db.commit()
    await db.refresh(word)
    return WordResponse.model_validate(word)


@router.patch(
    "/words/{word_id}",
    response_model=WordResponse,
)
async def update_word(
    word_id: int,
    payload: WordUpdate,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> WordResponse:
    word = await db.get(Word, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    before = await snapshot_entity(db, "word", word.id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(word, field, value)
    await db.flush()
    after = await snapshot_entity(db, "word", word.id)
    await record_change(
        db,
        "word",
        word.id,
        "update",
        auth.actor,
        auth.source,
        before,
        after,
        actor_user_id=auth.user_id,
    )
    await db.commit()
    await db.refresh(word)
    return WordResponse.model_validate(word)


@router.delete(
    "/words/{word_id}",
    response_model=DeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_word(
    word_id: int,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> DeleteResponse:
    word = await db.get(Word, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    before = await snapshot_entity(db, "word", word.id)
    await db.delete(word)
    await db.flush()
    change_id = await record_change(
        db,
        "word",
        word_id,
        "delete",
        auth.actor,
        auth.source,
        before,
        None,
        actor_user_id=auth.user_id,
    )
    await db.commit()
    return DeleteResponse(change_id=change_id)


@router.post(
    "/words/{word_id}/definitions",
    response_model=DefinitionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_definition(
    word_id: int,
    payload: DefinitionCreate,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> DefinitionResponse:
    word = await db.get(Word, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    data = payload.model_dump(exclude={"keys"})
    keys = await _resolve_keys(
        db, str(data.get("body", "")), data.get("language"), payload.keys
    )
    definition = Definition(word_id=word_id, keys=keys, **data)
    db.add(definition)
    await db.flush()
    after = await snapshot_entity(db, "definition", definition.id)
    await record_change(
        db,
        "definition",
        definition.id,
        "create",
        auth.actor,
        auth.source,
        None,
        after,
        actor_user_id=auth.user_id,
    )
    await db.commit()
    await db.refresh(definition)
    return DefinitionResponse.model_validate(definition)


@router.patch(
    "/definitions/{def_id}",
    response_model=DefinitionResponse,
)
async def update_definition(
    def_id: int,
    payload: DefinitionUpdate,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> DefinitionResponse:
    definition = await db.get(Definition, def_id)
    if definition is None:
        raise HTTPException(status_code=404, detail="Definition not found")
    before = await snapshot_entity(db, "definition", definition.id)
    updates = payload.model_dump(exclude_unset=True, exclude={"keys"})
    for field, value in updates.items():
        setattr(definition, field, value)
    if payload.keys is not None or "body" in updates:
        await _sync_definition_keys(db, definition, payload.keys)
    await db.flush()
    after = await snapshot_entity(db, "definition", definition.id)
    await record_change(
        db,
        "definition",
        definition.id,
        "update",
        auth.actor,
        auth.source,
        before,
        after,
        actor_user_id=auth.user_id,
    )
    await db.commit()
    await db.refresh(definition)
    return DefinitionResponse.model_validate(definition)


@router.delete(
    "/definitions/{def_id}",
    response_model=DeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_definition(
    def_id: int,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> DeleteResponse:
    definition = await db.get(Definition, def_id)
    if definition is None:
        raise HTTPException(status_code=404, detail="Definition not found")
    before = await snapshot_entity(db, "definition", definition.id)
    await db.delete(definition)
    await db.flush()
    change_id = await record_change(
        db,
        "definition",
        def_id,
        "delete",
        auth.actor,
        auth.source,
        before,
        None,
        actor_user_id=auth.user_id,
    )
    await db.commit()
    return DeleteResponse(change_id=change_id)


@router.post(
    "/words/{word_id}/authors/{author_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def link_word_author(
    word_id: int,
    author_id: int,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Response:
    word = await db.get(Word, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    author = await db.get(Author, author_id)
    if author is None:
        raise HTTPException(status_code=404, detail="Author not found")
    authors: list[Author] = await word.awaitable_attrs.authors
    if all(a.id != author_id for a in authors):
        before = await snapshot_entity(db, "word", word_id)
        authors.append(author)
        await db.flush()
        after = await snapshot_entity(db, "word", word_id)
        await record_change(
            db,
            "word",
            word_id,
            "update",
            auth.actor,
            auth.source,
            before,
            after,
            actor_user_id=auth.user_id,
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/words/{word_id}/authors/{author_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def unlink_word_author(
    word_id: int,
    author_id: int,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Response:
    word = await db.get(Word, word_id)
    if word is None:
        raise HTTPException(status_code=404, detail="Word not found")
    authors: list[Author] = await word.awaitable_attrs.authors
    new_authors = [a for a in authors if a.id != author_id]
    if len(new_authors) != len(authors):
        before = await snapshot_entity(db, "word", word_id)
        word.authors = new_authors
        await db.flush()
        after = await snapshot_entity(db, "word", word_id)
        await record_change(
            db,
            "word",
            word_id,
            "update",
            auth.actor,
            auth.source,
            before,
            after,
            actor_user_id=auth.user_id,
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/words/{word_id}/derivatives/{child_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def link_word_derivative(
    word_id: int,
    child_id: int,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Response:
    if word_id == child_id:
        raise HTTPException(status_code=400, detail="Word cannot derive from itself")
    parent = await db.get(Word, word_id)
    if parent is None:
        raise HTTPException(status_code=404, detail="Parent word not found")
    child = await db.get(Word, child_id)
    if child is None:
        raise HTTPException(status_code=404, detail="Child word not found")
    derivatives: list[Word] = await parent.awaitable_attrs.derivatives
    if all(d.id != child_id for d in derivatives):
        before = await snapshot_entity(db, "word", word_id)
        derivatives.append(child)
        await db.flush()
        after = await snapshot_entity(db, "word", word_id)
        await record_change(
            db,
            "word",
            word_id,
            "update",
            auth.actor,
            auth.source,
            before,
            after,
            actor_user_id=auth.user_id,
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/words/{word_id}/derivatives/{child_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def unlink_word_derivative(
    word_id: int,
    child_id: int,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Response:
    parent = await db.get(Word, word_id)
    if parent is None:
        raise HTTPException(status_code=404, detail="Parent word not found")
    derivatives: list[Word] = await parent.awaitable_attrs.derivatives
    new_derivatives = [d for d in derivatives if d.id != child_id]
    if len(new_derivatives) != len(derivatives):
        before = await snapshot_entity(db, "word", word_id)
        parent.derivatives = new_derivatives
        await db.flush()
        after = await snapshot_entity(db, "word", word_id)
        await record_change(
            db,
            "word",
            word_id,
            "update",
            auth.actor,
            auth.source,
            before,
            after,
            actor_user_id=auth.user_id,
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
