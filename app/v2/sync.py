"""Two-way sync endpoints (/api/v2/sync/*): status, pull, and idempotent push."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from loglan_core import (
    Author,
    Definition,
    Event,
    Setting,
    Type,
    t_connect_authors,
    t_connect_keys,
    t_connect_words,
)
from sqlalchemy import delete, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import API_PATH, get_db
from app.models import (
    ChangeLogPage,
    SyncOperation,
    SyncOpResult,
    SyncPushRequest,
    SyncPushResponse,
    SyncStatusResponse,
)
from app.v2.audit import (
    ENTITY_TABLES,
    change_log_table,
    deserialize_row,
    get_change_bounds,
    insert_ignore_m2m,
    list_changes_page,
    now_iso,
    record_change,
    serialize_row,
    snapshot_entity,
    sync_pg_sequence,
    upsert_row,
)
from app.v2.auth import AuthContext, require_role

require_editor = require_role("editor")

sync_router = APIRouter(prefix=f"/{API_PATH}/v2/sync", tags=["sync"])

_ENTITY_ORDER: dict[str, int] = {
    "type": 0,
    "event": 1,
    "author": 2,
    "word": 3,
    "definition": 4,
}


def _compute_conflict_fields(
    entity_type: str,
    local: dict[str, Any] | None,
    remote: dict[str, Any] | None,
) -> list[str]:
    if not isinstance(local, dict) or not isinstance(remote, dict):
        return [entity_type]
    local_inner = local.get(entity_type)
    remote_inner = remote.get(entity_type)
    if not isinstance(local_inner, dict) or not isinstance(remote_inner, dict):
        return [entity_type]
    fields: list[str] = []
    all_keys = set(local_inner.keys()) | set(remote_inner.keys())
    for key in sorted(all_keys):
        if key in ("id", "created", "updated"):
            continue
        if local_inner.get(key) != remote_inner.get(key):
            fields.append(key)
    return fields


def _remap_id(id_map: dict[str, dict[str, int]], entity_type: str, raw_id: Any) -> Any:
    if raw_id is None:
        return None
    mapping = id_map.get(entity_type)
    if not mapping:
        return raw_id
    return mapping.get(str(raw_id), raw_id)


def _remap_m2m_rows(
    id_map: dict[str, dict[str, int]],
    table_name: str,
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    remapped: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if table_name == "connect_words":
            item["parent_id"] = _remap_id(id_map, "word", item.get("parent_id"))
            item["child_id"] = _remap_id(id_map, "word", item.get("child_id"))
        elif table_name == "connect_authors":
            item["WID"] = _remap_id(id_map, "word", item.get("WID"))
            item["AID"] = _remap_id(id_map, "author", item.get("AID"))
        elif table_name == "connect_keys":
            item["DID"] = _remap_id(id_map, "definition", item.get("DID"))
        remapped.append(item)
    return remapped


async def _find_unique_conflict(
    db: AsyncSession, entity_type: str, data: dict[str, Any]
) -> int | None:
    if entity_type == "type" and data.get("type"):
        row_id = await db.scalar(
            select(Type.__table__.c.id).where(Type.__table__.c.type == data["type"])
        )
        return int(row_id) if row_id is not None else None
    if entity_type == "author" and data.get("abbreviation"):
        row_id = await db.scalar(
            select(Author.__table__.c.id).where(
                Author.__table__.c.abbreviation == data["abbreviation"]
            )
        )
        return int(row_id) if row_id is not None else None
    if entity_type == "event":
        if data.get("event_id") is not None:
            row_id = await db.scalar(
                select(Event.__table__.c.id).where(
                    Event.__table__.c.event_id == data["event_id"]
                )
            )
            if row_id is not None:
                return int(row_id)
        if data.get("name"):
            row_id = await db.scalar(
                select(Event.__table__.c.id).where(
                    Event.__table__.c.name == data["name"]
                )
            )
            if row_id is not None:
                return int(row_id)
    return None


@sync_router.get("/status", response_model=SyncStatusResponse)
async def get_sync_status(
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> SyncStatusResponse:
    min_id, latest_id = await get_change_bounds(db)
    latest_setting: Any = (
        await db.scalars(select(Setting).order_by(Setting.id.desc()).limit(1))
    ).first()
    return SyncStatusResponse(
        latest_change_id=latest_id,
        min_available_change_id=min_id,
        server_time=now_iso(),
        db_version=latest_setting.db_version if latest_setting is not None else None,
        db_release=latest_setting.db_release if latest_setting is not None else None,
    )


@sync_router.get("/pull", response_model=ChangeLogPage)
async def sync_pull(
    since_id: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    entity_type: str | None = None,
    action: str | None = None,
    _auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> ChangeLogPage | JSONResponse:
    page = await list_changes_page(
        db=db,
        limit=limit,
        since_id=since_id,
        entity_type=entity_type,
        action=action,
    )
    if isinstance(page, JSONResponse):
        return page
    return ChangeLogPage.model_validate(page)


async def _apply_create(  # pylint: disable=too-many-locals
    db: AsyncSession,
    op: SyncOperation,
    id_map: dict[str, dict[str, int]],
    auth: AuthContext,
) -> SyncOpResult:
    if not isinstance(op.after, dict):
        return SyncOpResult(
            op_id=op.op_id,
            status="error",
            entity_type=op.entity_type,
            local_entity_id=op.entity_id,
            message="Missing 'after' snapshot for create",
        )
    raw_entity = op.after.get(op.entity_type)
    if not isinstance(raw_entity, dict):
        return SyncOpResult(
            op_id=op.op_id,
            status="error",
            entity_type=op.entity_type,
            local_entity_id=op.entity_id,
            message=f"Snapshot missing '{op.entity_type}' object",
        )

    table = ENTITY_TABLES[op.entity_type]
    data = {k: v for k, v in raw_entity.items() if k != "id"}
    if op.entity_type == "definition" and "word_id" in data:
        data["word_id"] = _remap_id(id_map, "word", data["word_id"])
    if op.entity_type == "word":
        if "type" in data:
            data["type"] = _remap_id(id_map, "type", data["type"])
        if "event_start" in data:
            data["event_start"] = _remap_id(id_map, "event", data["event_start"])
        if "event_end" in data:
            data["event_end"] = _remap_id(id_map, "event", data["event_end"])

    # Deterministic definition deduplication by (word_id, position)
    if (
        op.entity_type == "definition"
        and data.get("word_id") is not None
        and data.get("position") is not None
    ):
        existing_def = (
            await db.execute(
                select(Definition.__table__).where(
                    Definition.__table__.c.word_id == data["word_id"],
                    Definition.__table__.c.position == data["position"],
                )
            )
        ).first()
        if existing_def is not None:
            existing_map = serialize_row(existing_def)
            existing_id = int(existing_map["id"])
            if existing_map.get("body") == data.get("body"):
                id_map.setdefault("definition", {})[str(op.entity_id)] = existing_id
                return SyncOpResult(
                    op_id=op.op_id,
                    status="duplicate",
                    entity_type="definition",
                    local_entity_id=op.entity_id,
                    server_entity_id=existing_id,
                )
            remote = await snapshot_entity(db, "definition", existing_id)
            return SyncOpResult(
                op_id=op.op_id,
                status="conflict",
                entity_type="definition",
                local_entity_id=op.entity_id,
                server_entity_id=existing_id,
                reason="unique_constraint",
                conflict_fields=_compute_conflict_fields(
                    "definition", op.after, remote
                ),
                local=op.after,
                remote=remote,
            )

    # Proactive natural unique-key conflict check (type, author, event)
    if op.entity_type in ("type", "author", "event"):
        conflict_id = await _find_unique_conflict(db, op.entity_type, data)
        if conflict_id is not None:
            remote_snap = await snapshot_entity(db, op.entity_type, conflict_id)
            return SyncOpResult(
                op_id=op.op_id,
                status="conflict",
                entity_type=op.entity_type,
                local_entity_id=op.entity_id,
                server_entity_id=conflict_id,
                reason="unique_constraint",
                conflict_fields=_compute_conflict_fields(
                    op.entity_type, op.after, remote_snap
                ),
                local=op.after,
                remote=remote_snap,
            )

    clean_values = deserialize_row(table, data)
    new_id = int(
        await db.scalar(insert(table).values(**clean_values).returning(table.c.id)) or 0
    )
    id_map.setdefault(op.entity_type, {})[str(op.entity_id)] = new_id

    if op.entity_type == "word":
        for def_row in op.after.get("definitions", []):
            if not isinstance(def_row, dict):
                continue
            def_data = {k: v for k, v in def_row.items() if k != "id"}
            def_data["word_id"] = new_id
            pos = def_data.get("position")
            if pos is not None:
                exists_def = await db.scalar(
                    select(Definition.__table__.c.id).where(
                        Definition.__table__.c.word_id == new_id,
                        Definition.__table__.c.position == pos,
                    )
                )
                if exists_def is not None:
                    continue
            def_clean = deserialize_row(ENTITY_TABLES["definition"], def_data)
            new_def_id = int(
                await db.scalar(
                    insert(ENTITY_TABLES["definition"])
                    .values(**def_clean)
                    .returning(ENTITY_TABLES["definition"].c.id)
                )
                or 0
            )
            if "id" in def_row:
                id_map.setdefault("definition", {})[str(def_row["id"])] = new_def_id
        await insert_ignore_m2m(
            db,
            t_connect_words,
            _remap_m2m_rows(id_map, "connect_words", op.after.get("connect_words", [])),
        )
        await insert_ignore_m2m(
            db,
            t_connect_authors,
            _remap_m2m_rows(
                id_map, "connect_authors", op.after.get("connect_authors", [])
            ),
        )
        await insert_ignore_m2m(
            db,
            t_connect_keys,
            _remap_m2m_rows(id_map, "connect_keys", op.after.get("connect_keys", [])),
        )
    elif op.entity_type == "definition":
        await insert_ignore_m2m(
            db,
            t_connect_keys,
            _remap_m2m_rows(id_map, "connect_keys", op.after.get("connect_keys", [])),
        )
    elif op.entity_type == "author":
        await insert_ignore_m2m(
            db,
            t_connect_authors,
            _remap_m2m_rows(
                id_map, "connect_authors", op.after.get("connect_authors", [])
            ),
        )

    after_snap = await snapshot_entity(db, op.entity_type, new_id)
    change_id = await record_change(
        db=db,
        entity_type=op.entity_type,
        entity_id=new_id,
        action="create",
        actor=auth.actor,
        source="sync",
        before=None,
        after=after_snap,
        op_id=op.op_id,
        client_created_at=op.created_at,
        actor_user_id=auth.user_id,
    )
    return SyncOpResult(
        op_id=op.op_id,
        status="applied",
        entity_type=op.entity_type,
        local_entity_id=op.entity_id,
        server_entity_id=new_id,
        server_change_id=change_id,
    )


async def _apply_update_delete_restore(  # pylint: disable=too-many-locals,too-many-arguments,too-many-positional-arguments
    db: AsyncSession,
    op: SyncOperation,
    base_change_id: int,
    id_map: dict[str, dict[str, int]],
    auth: AuthContext,
) -> SyncOpResult:
    target_id = int(_remap_id(id_map, op.entity_type, op.entity_id))
    effective_base = (
        op.base_change_id if op.base_change_id is not None else base_change_id
    )

    if not op.force:
        conflict_row = (
            await db.execute(
                select(
                    change_log_table.c.id,
                    change_log_table.c.actor,
                )
                .where(
                    change_log_table.c.entity_type == op.entity_type,
                    change_log_table.c.entity_id == target_id,
                    change_log_table.c.id > effective_base,
                    change_log_table.c.op_id != op.op_id,
                )
                .order_by(change_log_table.c.id.desc())
                .limit(1)
            )
        ).first()
        if conflict_row is not None:
            remote_snap = await snapshot_entity(db, op.entity_type, target_id)
            local_snap = None if op.action == "delete" else op.after
            return SyncOpResult(
                op_id=op.op_id,
                status="conflict",
                entity_type=op.entity_type,
                local_entity_id=op.entity_id,
                server_entity_id=target_id,
                remote_change_id=int(conflict_row[0]),
                remote_actor=str(conflict_row[1]),
                conflict_fields=_compute_conflict_fields(
                    op.entity_type, local_snap, remote_snap
                ),
                local=local_snap,
                remote=remote_snap,
            )

    table = ENTITY_TABLES[op.entity_type]
    current_before = await snapshot_entity(db, op.entity_type, target_id)

    if op.action == "delete":
        if current_before is None:
            return SyncOpResult(
                op_id=op.op_id,
                status="duplicate",
                entity_type=op.entity_type,
                local_entity_id=op.entity_id,
                server_entity_id=target_id,
                message="Entity not found",
            )
        await db.execute(delete(table).where(table.c.id == target_id))
        change_id = await record_change(
            db=db,
            entity_type=op.entity_type,
            entity_id=target_id,
            action="delete",
            actor=auth.actor,
            source="sync",
            before=current_before,
            after=None,
            op_id=op.op_id,
            client_created_at=op.created_at,
            actor_user_id=auth.user_id,
        )
        return SyncOpResult(
            op_id=op.op_id,
            status="applied",
            entity_type=op.entity_type,
            local_entity_id=op.entity_id,
            server_entity_id=target_id,
            server_change_id=change_id,
        )

    if not isinstance(op.after, dict) or not isinstance(
        op.after.get(op.entity_type), dict
    ):
        return SyncOpResult(
            op_id=op.op_id,
            status="error",
            entity_type=op.entity_type,
            local_entity_id=op.entity_id,
            message=f"Snapshot missing '{op.entity_type}' object",
        )

    entity_data = dict(op.after[op.entity_type])
    entity_data["id"] = target_id
    await upsert_row(db, table, entity_data)

    if op.entity_type == "definition":
        await db.execute(
            delete(t_connect_keys).where(t_connect_keys.c.DID == target_id)
        )
        await insert_ignore_m2m(
            db,
            t_connect_keys,
            _remap_m2m_rows(id_map, "connect_keys", op.after.get("connect_keys", [])),
        )
    elif op.entity_type == "word":
        for def_row in op.after.get("definitions", []):
            if isinstance(def_row, dict) and "id" in def_row:
                await upsert_row(db, ENTITY_TABLES["definition"], def_row)
        await insert_ignore_m2m(
            db,
            t_connect_words,
            _remap_m2m_rows(id_map, "connect_words", op.after.get("connect_words", [])),
        )
        await insert_ignore_m2m(
            db,
            t_connect_authors,
            _remap_m2m_rows(
                id_map, "connect_authors", op.after.get("connect_authors", [])
            ),
        )
        await insert_ignore_m2m(
            db,
            t_connect_keys,
            _remap_m2m_rows(id_map, "connect_keys", op.after.get("connect_keys", [])),
        )
        await sync_pg_sequence(db, "definitions")
    elif op.entity_type == "author":
        await insert_ignore_m2m(
            db,
            t_connect_authors,
            _remap_m2m_rows(
                id_map, "connect_authors", op.after.get("connect_authors", [])
            ),
        )

    await sync_pg_sequence(db, table.name)
    after_snap = await snapshot_entity(db, op.entity_type, target_id)
    change_id = await record_change(
        db=db,
        entity_type=op.entity_type,
        entity_id=target_id,
        action=op.action,
        actor=auth.actor,
        source="sync",
        before=current_before,
        after=after_snap,
        op_id=op.op_id,
        client_created_at=op.created_at,
        actor_user_id=auth.user_id,
    )
    return SyncOpResult(
        op_id=op.op_id,
        status="applied",
        entity_type=op.entity_type,
        local_entity_id=op.entity_id,
        server_entity_id=target_id,
        server_change_id=change_id,
    )


@sync_router.post("/push", response_model=SyncPushResponse)
async def sync_push(  # pylint: disable=too-many-locals
    payload: SyncPushRequest,
    auth: AuthContext = Depends(require_editor),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> SyncPushResponse:
    # Sort create operations by dependency tier while preserving relative order
    indexed = list(enumerate(payload.operations))
    indexed.sort(
        key=lambda pair: (
            0 if pair[1].action == "create" else 1,
            _ENTITY_ORDER.get(pair[1].entity_type, 99),
            pair[0],
        )
    )

    id_map: dict[str, dict[str, int]] = {}
    results: list[SyncOpResult] = []
    counts = {"applied": 0, "duplicate": 0, "conflict": 0, "error": 0}

    for _, op in indexed:
        if op.entity_type not in ENTITY_TABLES:
            results.append(
                SyncOpResult(
                    op_id=op.op_id,
                    status="error",
                    entity_type=op.entity_type,
                    local_entity_id=op.entity_id,
                    message=f"Unsupported entity_type '{op.entity_type}'",
                )
            )
            counts["error"] += 1
            continue
        if op.action not in ("create", "update", "delete", "restore"):
            results.append(
                SyncOpResult(
                    op_id=op.op_id,
                    status="error",
                    entity_type=op.entity_type,
                    local_entity_id=op.entity_id,
                    message=f"Unsupported action '{op.action}'",
                )
            )
            counts["error"] += 1
            continue

        existing_row = (
            await db.execute(
                select(change_log_table.c.id, change_log_table.c.entity_id).where(
                    change_log_table.c.op_id == op.op_id
                )
            )
        ).first()
        if existing_row is not None:
            existing_change_id, existing_entity_id = int(existing_row[0]), int(
                existing_row[1]
            )
            if op.action == "create":
                id_map.setdefault(op.entity_type, {})[
                    str(op.entity_id)
                ] = existing_entity_id
            results.append(
                SyncOpResult(
                    op_id=op.op_id,
                    status="duplicate",
                    entity_type=op.entity_type,
                    local_entity_id=op.entity_id,
                    server_entity_id=existing_entity_id,
                    server_change_id=existing_change_id,
                )
            )
            counts["duplicate"] += 1
            continue

        try:
            async with db.begin_nested():
                if op.action == "create":
                    res = await _apply_create(db, op, id_map, auth)
                else:
                    res = await _apply_update_delete_restore(
                        db, op, payload.base_change_id, id_map, auth
                    )
        except IntegrityError as exc:
            # Concurrent duplicate op_id check
            dup_id = await db.scalar(
                select(change_log_table.c.id).where(
                    change_log_table.c.op_id == op.op_id
                )
            )
            if dup_id is not None:
                res = SyncOpResult(
                    op_id=op.op_id,
                    status="duplicate",
                    entity_type=op.entity_type,
                    local_entity_id=op.entity_id,
                    server_change_id=int(dup_id),
                )
            elif op.action == "create" and isinstance(op.after, dict):
                conflict_id = await _find_unique_conflict(
                    db, op.entity_type, op.after.get(op.entity_type, {})
                )
                if conflict_id is not None:
                    remote_snap = await snapshot_entity(db, op.entity_type, conflict_id)
                    res = SyncOpResult(
                        op_id=op.op_id,
                        status="conflict",
                        entity_type=op.entity_type,
                        local_entity_id=op.entity_id,
                        server_entity_id=conflict_id,
                        reason="unique_constraint",
                        conflict_fields=_compute_conflict_fields(
                            op.entity_type, op.after, remote_snap
                        ),
                        local=op.after,
                        remote=remote_snap,
                    )
                else:
                    res = SyncOpResult(
                        op_id=op.op_id,
                        status="error",
                        entity_type=op.entity_type,
                        local_entity_id=op.entity_id,
                        message=f"Integrity error: {exc.orig}",
                    )
            else:
                res = SyncOpResult(
                    op_id=op.op_id,
                    status="error",
                    entity_type=op.entity_type,
                    local_entity_id=op.entity_id,
                    message=f"Integrity error: {exc.orig}",
                )

        results.append(res)
        counts[res.status] = counts.get(res.status, 0) + 1

    await db.commit()
    _, latest_id = await get_change_bounds(db)
    return SyncPushResponse(
        latest_change_id=latest_id,
        applied_count=counts["applied"],
        duplicate_count=counts["duplicate"],
        conflict_count=counts["conflict"],
        error_count=counts["error"],
        id_map=id_map,
        results=results,
    )
