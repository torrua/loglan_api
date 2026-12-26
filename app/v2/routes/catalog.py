"""API v2 routes for catalog entities (types, authors, events, keys, syllables, settings)."""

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
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import get_db
from app.models import (
    AuthorCreate,
    AuthorResponse,
    AuthorUpdate,
    DeleteResponse,
    EventCreate,
    EventResponse,
    EventUpdate,
    EventWordsResponse,
    KeyCreate,
    KeyResponse,
    KeyUpdate,
    PaginatedResponse,
    SearchHit,
    SettingResponse,
    SyllableCreate,
    SyllableResponse,
    SyllableUpdate,
    TypeCreate,
    TypeResponse,
    TypeUpdate,
    WordResponse,
)
from app.v2.audit import record_change, snapshot_entity
from app.v2.auth import AuthContext
from app.v2.common import (
    _create_entity,
    _delete_entity,
    _paginate,
    _patch_entity,
    _resolve_event,
    build_keyword_like_pattern,
    normalize_grammar,
    normalize_language,
    normalized_def_language_expr,
    require_admin,
    require_editor,
)

router = APIRouter()


@router.get("/keys", response_model=PaginatedResponse[KeyResponse])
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


@router.get("/types", response_model=PaginatedResponse[TypeResponse])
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


@router.get("/events", response_model=PaginatedResponse[EventResponse])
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


@router.get("/events/latest", response_model=EventResponse)
async def get_latest_event(
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> EventResponse:
    event = await db.scalar(select(Event).where(Event.latest()))
    if event is None:
        raise HTTPException(status_code=404, detail="No events found")
    return EventResponse.model_validate(event)


@router.get("/events/{event_id}/words", response_model=EventWordsResponse)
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


@router.get("/languages", response_model=list[str], summary="List definition languages")
async def list_languages(
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> list[str]:
    norm_lang = normalized_def_language_expr()
    rows = (await db.execute(select(norm_lang).distinct().order_by(norm_lang))).all()
    return [str(row[0]) for row in rows if row[0]]


@router.get("/search", response_model=PaginatedResponse[SearchHit])
async def search_definitions(
    query: str = Query(..., min_length=1, max_length=128),
    language: list[str] | None = Query(default=None),
    use_keywords: bool = True,
    use_like: bool = False,
    limit: int = Query(default=50, ge=1, le=300),
    offset: int = Query(default=0, ge=0, le=5000),
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[SearchHit]:
    q_clean = query.strip()
    if not q_clean:
        return PaginatedResponse(total=0, count=0, limit=limit, offset=offset, data=[])

    norm_langs = sorted(
        {normalize_language(item) for item in (language or []) if item and item.strip()}
    )
    norm_lang_expr = normalized_def_language_expr()

    page: list[SearchHit] = []
    seen_word_ids: set[int] = set()
    total_count = 0

    if use_keywords:
        if not q_clean.replace("*", "").replace("?", "").strip():
            return PaginatedResponse(
                total=0, count=0, limit=limit, offset=offset, data=[]
            )
        q_low, like_pat, prefix_pat = build_keyword_like_pattern(q_clean)
        key_low = func.lower(Key.word)
        rank_expr = case(
            (key_low == q_low, 0),
            (key_low.like(prefix_pat, escape="\\"), 1),
            else_=2,
        )
        exact_key_expr = case((key_low == q_low, Key.word), else_=None)

        def_matches_stmt = (
            select(
                Word.id.label("word_id"),
                Word.name.label("word_name"),
                Definition.id.label("def_id"),
                Definition.position.label("position"),
                func.min(rank_expr).label("match_rank"),
                func.coalesce(func.min(exact_key_expr), func.min(Key.word)).label(
                    "matched_key"
                ),
            )
            .join(Word, Definition.word_id == Word.id)
            .join(Definition.keys)
            .where(key_low.like(like_pat, escape="\\"))
            .group_by(Word.id, Word.name, Definition.id, Definition.position)
        )
        if norm_langs:
            def_matches_stmt = def_matches_stmt.where(norm_lang_expr.in_(norm_langs))
        def_matches = def_matches_stmt.cte("def_matches")

        word_stats = (
            select(
                def_matches.c.word_id,
                func.count().label("match_count"),  # pylint: disable=not-callable
            )
            .group_by(def_matches.c.word_id)
            .cte("word_stats")
        )

        ranked = select(
            def_matches.c.word_id,
            def_matches.c.word_name,
            def_matches.c.def_id,
            def_matches.c.match_rank,
            def_matches.c.matched_key,
            func.row_number()
            .over(
                partition_by=def_matches.c.word_id,
                order_by=(
                    def_matches.c.match_rank,
                    def_matches.c.word_name,
                    def_matches.c.position,
                    def_matches.c.def_id,
                ),
            )
            .label("rn"),
        ).cte("ranked")

        total_count = int(
            (
                await db.scalar(
                    select(func.count())
                    .select_from(ranked)  # pylint: disable=not-callable
                    .where(ranked.c.rn == 1)
                )
            )
            or 0
        )

        kw_query = (
            select(
                Definition,
                Word,
                Type,
                ranked.c.matched_key,
                word_stats.c.match_count,
            )
            .select_from(ranked)
            .join(word_stats, word_stats.c.word_id == ranked.c.word_id)
            .join(Definition, Definition.id == ranked.c.def_id)
            .join(Word, Word.id == ranked.c.word_id)
            .outerjoin(Type, Word.type_id == Type.id)
            .where(ranked.c.rn == 1)
            .order_by(ranked.c.match_rank, ranked.c.word_name, ranked.c.word_id)
            .limit(limit)
            .offset(offset)
        )
        kw_rows: Any = (await db.execute(kw_query)).all()
        for d, w, t, matched_k, match_cnt in kw_rows:
            seen_word_ids.add(w.id)
            page.append(
                SearchHit(
                    word_id=w.id,
                    word_name=w.name,
                    type_name=t.type_ if t else None,
                    grammar=normalize_grammar(d.grammar),
                    language=normalize_language(d.language),
                    snippet=f"«{matched_k}»: {d.body}",
                    match_count=int(match_cnt),
                )
            )

    if use_like and len(page) < limit:
        remaining_limit = limit - len(page)
        like_offset = max(0, offset - total_count) if use_keywords else offset
        body_stmt = (
            select(Definition, Word, Type)
            .join(Word, Definition.word_id == Word.id)
            .outerjoin(Type, Word.type_id == Type.id)
            .where(Definition.search(q_clean))
            .order_by(Word.name, Definition.position, Definition.id)
            .limit((remaining_limit + like_offset) * 3)
        )
        if norm_langs:
            body_stmt = body_stmt.where(norm_lang_expr.in_(norm_langs))
        if use_keywords and total_count > 0:
            # Exclude words already matched via keywords
            q_low, like_pat, _ = build_keyword_like_pattern(q_clean)
            kw_word_ids_subq = (
                select(Definition.word_id)
                .join(Definition.keys)
                .where(func.lower(Key.word).like(like_pat, escape="\\"))
            )
            if norm_langs:
                kw_word_ids_subq = kw_word_ids_subq.where(
                    norm_lang_expr.in_(norm_langs)
                )
            body_stmt = body_stmt.where(Word.id.notin_(kw_word_ids_subq))

        pat = re.compile(re.escape(q_clean), re.IGNORECASE)
        body_map: dict[int, SearchHit] = {}
        body_rows: Any = (await db.execute(body_stmt)).all()
        for d, w, t in body_rows:
            if w.id in seen_word_ids:
                continue
            if w.id in body_map:
                body_map[w.id].match_count += 1
                continue
            body_map[w.id] = SearchHit(
                word_id=w.id,
                word_name=w.name,
                type_name=t.type_ if t else None,
                grammar=normalize_grammar(d.grammar),
                language=normalize_language(d.language),
                snippet=pat.sub(lambda m: f"«{m.group(0)}»", d.body),
                match_count=1,
            )
        body_hits = list(body_map.values())
        total_count += len(body_hits)
        page.extend(body_hits[like_offset : like_offset + remaining_limit])

    return PaginatedResponse(
        total=total_count,
        count=len(page),
        limit=limit,
        offset=offset,
        data=page,
    )


@router.get("/authors", response_model=PaginatedResponse[AuthorResponse])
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


@router.get("/syllables", response_model=PaginatedResponse[SyllableResponse])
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


@router.get("/settings", response_model=PaginatedResponse[SettingResponse])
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


@router.post(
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


@router.patch(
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


@router.delete(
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


@router.post(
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


@router.patch(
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
        db,
        "event",
        ev.id,
        "update",
        auth.actor,
        auth.source,
        before,
        after,
        actor_user_id=auth.user_id,
    )
    await db.commit()
    await db.refresh(ev)
    return EventResponse.model_validate(ev)


@router.delete(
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
        db,
        "event",
        ev_id,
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


@router.patch(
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


@router.delete(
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


@router.post(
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


@router.patch(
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


@router.delete(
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


@router.post(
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


@router.patch(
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


@router.delete(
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
