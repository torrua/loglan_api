"""API v2 router unlocking all loglan_core 0.7.0 predicates, pagination, and async eager loading."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from loglan_core import (
    Author,
    Definition,
    Event,
    Key,
    Setting,
    Syllable,
    Type,
    Word,
    t_connect_authors,
)
from sqlalchemy import ScalarResult, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import API_PATH, get_db
from app.models import (
    AuthorCreate,
    AuthorResponse,
    AuthorUpdate,
    ChangeLogPage,
    DefinitionCreate,
    DefinitionResponse,
    DefinitionUpdate,
    DeleteResponse,
    EventCreate,
    EventResponse,
    EventUpdate,
    EventWordsResponse,
    HealthResponse,
    KeyCreate,
    KeyResponse,
    KeyUpdate,
    PaginatedResponse,
    RestoreResult,
    SearchHit,
    SettingResponse,
    StatsResponse,
    StatsSettingsResponse,
    SyllableCreate,
    SyllableResponse,
    SyllableUpdate,
    TypeCreate,
    TypeResponse,
    TypeUpdate,
    WordCreate,
    WordListItemResponse,
    WordResponse,
    WordUpdate,
    WordV2DetailedResponse,
)
from app.v2.audit import (
    list_changes_page,
    record_change,
    restore_change,
    snapshot_entity,
)
from app.v2.auth import AuthContext, require_role

require_editor = require_role("editor")
require_admin = require_role("admin")

v2_router = APIRouter(prefix=f"/{API_PATH}/v2", tags=["v2"])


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


@v2_router.get(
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


@v2_router.get("/words/summary", response_model=list[WordListItemResponse])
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


@v2_router.get("/words/{word_id}", response_model=WordV2DetailedResponse)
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


@v2_router.get(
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


@v2_router.get("/definitions", response_model=PaginatedResponse[DefinitionResponse])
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


@v2_router.get("/keys", response_model=PaginatedResponse[KeyResponse])
async def list_keys(
    word: str | None = None,
    language: str | None = None,
    event_id: int | None = None,
    case_sensitive: bool = False,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[KeyResponse]:
    conditions: list[Any] = []
    if word:
        conditions.append(Key.by_word(word, case_sensitive=case_sensitive))
    if language:
        conditions.append(Key.by_language(language))
    if event_id is not None:
        conditions.append(Key.by_event(event_id))

    total, items = await _paginate(
        db, Key, conditions, limit, offset, order_by=Key.word
    )
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=[KeyResponse.model_validate(k) for k in items],
    )


@v2_router.get("/types", response_model=PaginatedResponse[TypeResponse])
async def list_types(
    type_: str | None = Query(default=None, alias="type"),
    type_x: str | None = None,
    group: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[TypeResponse]:
    conditions = [Type.by_type(type_=type_, type_x=type_x, group=group)]
    total, items = await _paginate(
        db, Type, conditions, limit, offset, order_by=Type.id
    )
    counts: dict[int, int] = {}
    if items:
        ids = [t.id for t in items]
        rows = (
            await db.execute(
                select(
                    Word.type_id, func.count(Word.id)
                )  # pylint: disable=not-callable
                .where(Word.type_id.in_(ids))
                .group_by(Word.type_id)
            )
        ).all()
        counts = {row[0]: int(row[1]) for row in rows}
    data = []
    for t in items:
        item = TypeResponse.model_validate(t)
        item.word_count = counts.get(t.id, 0)
        data.append(item)
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=data,
    )


@v2_router.get("/events", response_model=PaginatedResponse[EventResponse])
async def list_events(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[EventResponse]:
    total, items = await _paginate(
        db, Event, [], limit, offset, order_by=Event.event_id
    )
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=[EventResponse.model_validate(e) for e in items],
    )


@v2_router.get("/events/latest", response_model=EventResponse)
async def get_latest_event(
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> EventResponse:
    event = await db.scalar(select(Event).where(Event.latest()))
    if event is None:
        raise HTTPException(status_code=404, detail="No events found")
    return EventResponse.model_validate(event)


async def _resolve_event(db: AsyncSession, event_id: int) -> Event | None:
    ev = await db.scalar(select(Event).where(Event.by_event(event_id)))
    if ev is None:
        ev = await db.get(Event, event_id)
    return ev


@v2_router.get("/events/{event_id}/words", response_model=EventWordsResponse)
async def get_event_words(
    event_id: int,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> EventWordsResponse:
    ev = await _resolve_event(db, event_id)
    target_ev = ev.event_id if ev else event_id

    appeared: list[Word] = list(
        (
            await db.scalars(
                select(Word).where(Word.appeared_at(target_ev)).order_by(Word.name)
            )
        ).all()
    )
    deprecated: list[Word] = list(
        (
            await db.scalars(
                select(Word).where(Word.deprecated_at(target_ev)).order_by(Word.name)
            )
        ).all()
    )
    return EventWordsResponse(
        event_id=target_ev,
        appeared=[WordResponse.model_validate(w) for w in appeared],
        deprecated=[WordResponse.model_validate(w) for w in deprecated],
    )


@v2_router.get("/search", response_model=PaginatedResponse[SearchHit])
async def search_definitions(
    query: str = Query(..., min_length=1),
    language: str | None = None,
    use_keywords: bool = True,
    use_like: bool = False,
    limit: int = Query(default=50, ge=1, le=300),
    offset: int = Query(default=0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[SearchHit]:
    results_map: dict[int, SearchHit] = {}
    q_clean = query.strip()
    if not q_clean:
        return PaginatedResponse(total=0, count=0, limit=limit, offset=offset, data=[])

    fetch_cap = offset + limit
    if use_keywords:
        key_stmt = (
            select(Definition, Word, Type, Key.word.label("matched_key"))
            .join(Word, Definition.word_id == Word.id)
            .outerjoin(Type, Word.type_id == Type.id)
            .join(Definition.keys)
            .where(Key.by_word(f"{q_clean}*"))
            .limit(fetch_cap * 3)
        )
        if language:
            key_stmt = key_stmt.where(Key.by_language(language))
        key_rows: Any = (await db.execute(key_stmt)).all()
        for d, w, t, matched_k in key_rows:
            if w.id in results_map:
                results_map[w.id].match_count += 1
                continue
            results_map[w.id] = SearchHit(
                word_id=w.id,
                word_name=w.name,
                type_name=t.type_ if t else None,
                grammar=d.grammar or None,
                language=d.language,
                snippet=f"«{matched_k}»: {d.body}",
                match_count=1,
            )
            if len(results_map) >= fetch_cap:
                break

    if use_like and len(results_map) < fetch_cap:
        body_stmt = (
            select(Definition, Word, Type)
            .join(Word, Definition.word_id == Word.id)
            .outerjoin(Type, Word.type_id == Type.id)
            .where(Definition.search(q_clean))
            .limit((fetch_cap - len(results_map)) * 3)
        )
        if language:
            body_stmt = body_stmt.where(Definition.by_language(language))
        pat = re.compile(re.escape(q_clean), re.IGNORECASE)
        body_rows: Any = (await db.execute(body_stmt)).all()
        for d, w, t in body_rows:
            if w.id in results_map:
                results_map[w.id].match_count += 1
                continue
            results_map[w.id] = SearchHit(
                word_id=w.id,
                word_name=w.name,
                type_name=t.type_ if t else None,
                grammar=d.grammar or None,
                language=d.language,
                snippet=pat.sub(lambda m: f"«{m.group(0)}»", d.body),
                match_count=1,
            )
            if len(results_map) >= fetch_cap:
                break

    hits = list(results_map.values())
    page = hits[offset : offset + limit]
    return PaginatedResponse(
        total=len(hits),
        count=len(page),
        limit=limit,
        offset=offset,
        data=page,
    )


@v2_router.get("/authors", response_model=PaginatedResponse[AuthorResponse])
async def list_authors(
    abbreviation: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[AuthorResponse]:
    conditions = [Author.by_abbreviation(abbreviation)] if abbreviation else []
    total, items = await _paginate(
        db, Author, conditions, limit, offset, order_by=Author.abbreviation
    )
    counts: dict[int, int] = {}
    if items:
        ids = [a.id for a in items]
        rows = (
            await db.execute(
                select(
                    t_connect_authors.c.AID,
                    func.count(t_connect_authors.c.WID),  # pylint: disable=not-callable
                )
                .where(t_connect_authors.c.AID.in_(ids))
                .group_by(t_connect_authors.c.AID)
            )
        ).all()
        counts = {row[0]: int(row[1]) for row in rows}
    data = []
    for a in items:
        item = AuthorResponse.model_validate(a)
        item.word_count = counts.get(a.id, 0)
        data.append(item)
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=data,
    )


@v2_router.get("/syllables", response_model=PaginatedResponse[SyllableResponse])
async def list_syllables(
    allowed_only: bool = False,
    type_: str | None = Query(default=None, alias="type"),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[SyllableResponse]:
    conditions: list[Any] = []
    if allowed_only:
        conditions.append(Syllable.allowed_only())
    if type_:
        conditions.append(Syllable.by_type(type_))
    total, items = await _paginate(
        db, Syllable, conditions, limit, offset, order_by=Syllable.name
    )
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=[SyllableResponse.model_validate(s) for s in items],
    )


@v2_router.get("/settings", response_model=PaginatedResponse[SettingResponse])
async def list_settings(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[SettingResponse]:
    total, items = await _paginate(db, Setting, [], limit, offset, order_by=Setting.id)
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=[SettingResponse.model_validate(s) for s in items],
    )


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


@v2_router.post(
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
        db, "word", word.id, "create", auth.actor, auth.source, None, after
    )
    await db.commit()
    await db.refresh(word)
    return WordResponse.model_validate(word)


@v2_router.patch(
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
        db, "word", word.id, "update", auth.actor, auth.source, before, after
    )
    await db.commit()
    await db.refresh(word)
    return WordResponse.model_validate(word)


@v2_router.delete(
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
        db, "word", word_id, "delete", auth.actor, auth.source, before, None
    )
    await db.commit()
    return DeleteResponse(change_id=change_id)


@v2_router.post(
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
    )
    await db.commit()
    await db.refresh(definition)
    return DefinitionResponse.model_validate(definition)


@v2_router.patch(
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
    )
    await db.commit()
    await db.refresh(definition)
    return DefinitionResponse.model_validate(definition)


@v2_router.delete(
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
        db, "definition", def_id, "delete", auth.actor, auth.source, before, None
    )
    await db.commit()
    return DeleteResponse(change_id=change_id)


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
            db, entity_type, obj.id, "create", auth.actor, auth.source, None, after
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
            db, entity_type, obj.id, "update", auth.actor, auth.source, before, after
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
            db, entity_type, item_id, "delete", auth.actor, auth.source, before, None
        )
        await db.commit()
        return DeleteResponse(change_id=change_id)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@v2_router.post(
    "/authors",
    response_model=AuthorResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_author(
    payload: AuthorCreate,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> AuthorResponse:
    res: AuthorResponse = await _create_entity(
        db, Author, payload, AuthorResponse, entity_type="author", auth=auth
    )
    return res


@v2_router.patch(
    "/authors/{author_id}",
    response_model=AuthorResponse,
)
async def update_author(
    author_id: int,
    payload: AuthorUpdate,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> AuthorResponse:
    res: AuthorResponse = await _patch_entity(
        db,
        Author,
        author_id,
        payload,
        AuthorResponse,
        "Author",
        entity_type="author",
        auth=auth,
    )
    return res


@v2_router.delete(
    "/authors/{author_id}",
    response_model=DeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_author(
    author_id: int,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> DeleteResponse:
    res = await _delete_entity(
        db, Author, author_id, "Author", entity_type="author", auth=auth
    )
    assert isinstance(res, DeleteResponse)
    return res


@v2_router.post(
    "/events",
    response_model=EventResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_event(
    payload: EventCreate,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> EventResponse:
    res: EventResponse = await _create_entity(
        db, Event, payload, EventResponse, entity_type="event", auth=auth
    )
    return res


@v2_router.post(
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
            db, "word", word_id, "update", auth.actor, auth.source, before, after
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@v2_router.delete(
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
            db, "word", word_id, "update", auth.actor, auth.source, before, after
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@v2_router.post(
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
            db, "word", word_id, "update", auth.actor, auth.source, before, after
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@v2_router.delete(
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
            db, "word", word_id, "update", auth.actor, auth.source, before, after
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@v2_router.patch(
    "/events/{event_id}",
    response_model=EventResponse,
)
async def update_event(
    event_id: int,
    payload: EventUpdate,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> EventResponse:
    ev = await _resolve_event(db, event_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Event not found")
    before = await snapshot_entity(db, "event", ev.id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(ev, field, value)
    await db.flush()
    after = await snapshot_entity(db, "event", ev.id)
    await record_change(
        db, "event", ev.id, "update", auth.actor, auth.source, before, after
    )
    await db.commit()
    await db.refresh(ev)
    return EventResponse.model_validate(ev)


@v2_router.delete(
    "/events/{event_id}",
    response_model=DeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_event(
    event_id: int,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> DeleteResponse:
    ev = await _resolve_event(db, event_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Event not found")
    ev_id = ev.id
    before = await snapshot_entity(db, "event", ev_id)
    await db.delete(ev)
    await db.flush()
    change_id = await record_change(
        db, "event", ev_id, "delete", auth.actor, auth.source, before, None
    )
    await db.commit()
    return DeleteResponse(change_id=change_id)


@v2_router.post(
    "/types",
    response_model=TypeResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_type(
    payload: TypeCreate,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> TypeResponse:
    res: TypeResponse = await _create_entity(
        db, Type, payload, TypeResponse, entity_type="type", auth=auth
    )
    return res


@v2_router.patch(
    "/types/{type_id}",
    response_model=TypeResponse,
)
async def update_type(
    type_id: int,
    payload: TypeUpdate,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> TypeResponse:
    res: TypeResponse = await _patch_entity(
        db, Type, type_id, payload, TypeResponse, "Type", entity_type="type", auth=auth
    )
    return res


@v2_router.delete(
    "/types/{type_id}",
    response_model=DeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_type(
    type_id: int,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> DeleteResponse:
    res = await _delete_entity(db, Type, type_id, "Type", entity_type="type", auth=auth)
    assert isinstance(res, DeleteResponse)
    return res


@v2_router.post(
    "/syllables",
    response_model=SyllableResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def create_syllable(
    payload: SyllableCreate,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> SyllableResponse:
    res: SyllableResponse = await _create_entity(
        db, Syllable, payload, SyllableResponse
    )
    return res


@v2_router.patch(
    "/syllables/{syllable_id}",
    response_model=SyllableResponse,
    dependencies=[Depends(require_admin)],
)
async def update_syllable(
    syllable_id: int,
    payload: SyllableUpdate,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> SyllableResponse:
    res: SyllableResponse = await _patch_entity(
        db, Syllable, syllable_id, payload, SyllableResponse, "Syllable"
    )
    return res


@v2_router.delete(
    "/syllables/{syllable_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin)],
)
async def delete_syllable(
    syllable_id: int,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Response:
    res = await _delete_entity(db, Syllable, syllable_id, "Syllable")
    assert isinstance(res, Response)
    return res


@v2_router.post(
    "/keys",
    response_model=KeyResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_editor)],
)
async def create_key(
    payload: KeyCreate,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> KeyResponse:
    res: KeyResponse = await _create_entity(db, Key, payload, KeyResponse)
    return res


@v2_router.patch(
    "/keys/{key_id}",
    response_model=KeyResponse,
    dependencies=[Depends(require_editor)],
)
async def update_key(
    key_id: int,
    payload: KeyUpdate,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> KeyResponse:
    res: KeyResponse = await _patch_entity(db, Key, key_id, payload, KeyResponse, "Key")
    return res


@v2_router.delete(
    "/keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin)],
)
async def delete_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Response:
    res = await _delete_entity(db, Key, key_id, "Key")
    assert isinstance(res, Response)
    return res


@v2_router.get("/stats", response_model=StatsResponse, summary="Get database stats")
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


@v2_router.get("/health", response_model=HealthResponse, summary="Health check")
async def health_check(
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> HealthResponse:
    try:
        await db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return HealthResponse(status="ok", database="ok")


@v2_router.get(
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


@v2_router.post(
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
        db=db, change_id=change_id, actor=auth.actor, source=auth.source
    )
    return RestoreResult.model_validate(result)
