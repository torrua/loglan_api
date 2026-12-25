"""Append-only change_log audit trail (JSONB), snapshot serialization, and transactional restore."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, cast

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from loglan_core import (
    Author,
    Definition,
    Event,
    Type,
    Word,
    t_connect_authors,
    t_connect_keys,
    t_connect_words,
)
from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    JSON,
    MetaData,
    Table,
    Text,
    delete,
    func,
    insert,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.v2.errors import problem_response

audit_metadata = MetaData()

_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")

change_log_table = Table(
    "change_log",
    audit_metadata,
    Column(
        "id",
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    ),
    Column("op_id", Text, nullable=False, unique=True),
    Column("entity_type", Text, nullable=False),
    Column("entity_id", Integer, nullable=False),
    Column("action", Text, nullable=False),
    Column("actor", Text, nullable=False),
    Column(
        "actor_user_id",
        BigInteger().with_variant(Integer, "sqlite"),
        nullable=True,
    ),
    Column("source", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Column("client_created_at", Text, nullable=True),
    Column("before", _JSON_TYPE, nullable=True),
    Column("after", _JSON_TYPE, nullable=True),
    Column(
        "reverted_by",
        BigInteger().with_variant(Integer, "sqlite"),
        nullable=True,
    ),
    Index("idx_change_log_entity", "entity_type", "entity_id"),
    Index("idx_change_log_created", "created_at"),
)

ENTITY_TABLES: dict[str, Table] = {
    "word": cast(Table, Word.__table__),
    "definition": cast(Table, Definition.__table__),
    "event": cast(Table, Event.__table__),
    "type": cast(Table, Type.__table__),
    "author": cast(Table, Author.__table__),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_json_safe(value: Any) -> Any:
    """Convert dates/datetimes recursively into ISO-8601 strings for JSON/JSONB storage."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: make_json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [make_json_safe(v) for v in value]
    return value


def serialize_row(row: Any) -> dict[str, Any]:
    res: dict[str, Any] = make_json_safe(
        dict(row._mapping)  # pylint: disable=protected-access
    )
    return res


def deserialize_row(table: Table, data: dict[str, Any]) -> dict[str, Any]:
    """Filter strictly to known table columns and parse ISO date/datetime strings."""
    parsed: dict[str, Any] = {}
    for col in table.columns:
        if col.name not in data:
            continue
        val = data[col.name]
        if val is not None and isinstance(val, str):
            if isinstance(col.type, DateTime):
                val = datetime.fromisoformat(val)
                if not col.type.timezone and val.tzinfo is not None:
                    val = val.replace(tzinfo=None)
            elif isinstance(col.type, Date):
                val = date.fromisoformat(val)
        parsed[col.name] = val
    return parsed


def get_dialect_name(db: AsyncSession) -> str:
    bind = db.get_bind()
    return bind.dialect.name if bind is not None else "postgresql"


async def upsert_row(db: AsyncSession, table: Table, data: dict[str, Any]) -> None:
    values = deserialize_row(table, data)
    dialect = get_dialect_name(db)
    update_cols = {k: v for k, v in values.items() if k != "id"}
    if dialect == "sqlite":
        stmt: Any = sqlite_insert(table).values(**values)
        stmt = stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols)
    else:
        stmt = pg_insert(table).values(**values)
        stmt = stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols)
    await db.execute(stmt)


async def insert_ignore_m2m(
    db: AsyncSession, table: Table, rows: list[dict[str, Any]]
) -> None:
    if not rows:
        return
    valid_cols = {c.name for c in table.columns}
    dialect = get_dialect_name(db)
    for raw_row in rows:
        row = {k: v for k, v in raw_row.items() if k in valid_cols}
        if not row:
            continue
        if dialect == "sqlite":
            stmt: Any = sqlite_insert(table).values(**row).on_conflict_do_nothing()
        else:
            stmt = pg_insert(table).values(**row).on_conflict_do_nothing()
        await db.execute(stmt)


async def sync_pg_sequence(db: AsyncSession, table_name: str) -> None:
    if get_dialect_name(db) != "postgresql":
        return
    allowed_tables = {t.name: t for t in ENTITY_TABLES.values()}
    table = allowed_tables.get(table_name)
    if table is None:
        return
    seq_name = await db.scalar(
        text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
        {"table_name": table_name},
    )
    if not seq_name:
        return
    max_id = (
        await db.scalar(select(func.max(table.c.id)))  # pylint: disable=not-callable
    ) or 1
    await db.execute(
        text("SELECT setval(:seq_name, :max_id, true)"),
        {"seq_name": seq_name, "max_id": int(max_id)},
    )


async def get_change_bounds(db: AsyncSession) -> tuple[int, int]:
    """Return (min_available_change_id, latest_change_id), or (0, 0) if empty."""
    row = (
        await db.execute(
            select(
                func.min(change_log_table.c.id),  # pylint: disable=not-callable
                func.max(change_log_table.c.id),  # pylint: disable=not-callable
            )
        )
    ).first()
    if row is None or row[0] is None or row[1] is None:
        return 0, 0
    return int(row[0]), int(row[1])


async def snapshot_entity(
    db: AsyncSession, entity_type: str, entity_id: int
) -> dict[str, Any] | None:
    """Capture a lossless raw-column JSON snapshot of an entity and its M2M links."""
    table = ENTITY_TABLES[entity_type]
    row = (await db.execute(select(table).where(table.c.id == entity_id))).first()
    if row is None:
        return None
    base = serialize_row(row)

    if entity_type == "word":
        defs = (
            await db.execute(
                select(Definition.__table__)
                .where(Definition.__table__.c.word_id == entity_id)
                .order_by(Definition.__table__.c.position, Definition.__table__.c.id)
            )
        ).all()
        def_rows = [serialize_row(r) for r in defs]
        def_ids = [int(d["id"]) for d in def_rows]

        cw_rows = [
            serialize_row(r)
            for r in (
                await db.execute(
                    select(t_connect_words).where(
                        or_(
                            t_connect_words.c.parent_id == entity_id,
                            t_connect_words.c.child_id == entity_id,
                        )
                    )
                )
            ).all()
        ]
        ca_rows = [
            serialize_row(r)
            for r in (
                await db.execute(
                    select(t_connect_authors).where(
                        t_connect_authors.c.WID == entity_id
                    )
                )
            ).all()
        ]
        ck_rows: list[dict[str, Any]] = []
        if def_ids:
            ck_rows = [
                serialize_row(r)
                for r in (
                    await db.execute(
                        select(t_connect_keys).where(t_connect_keys.c.DID.in_(def_ids))
                    )
                ).all()
            ]
        return {
            "word": base,
            "definitions": def_rows,
            "connect_words": cw_rows,
            "connect_authors": ca_rows,
            "connect_keys": ck_rows,
        }

    if entity_type == "definition":
        ck_rows = [
            serialize_row(r)
            for r in (
                await db.execute(
                    select(t_connect_keys).where(t_connect_keys.c.DID == entity_id)
                )
            ).all()
        ]
        return {"definition": base, "connect_keys": ck_rows}

    if entity_type == "author":
        ca_rows = [
            serialize_row(r)
            for r in (
                await db.execute(
                    select(t_connect_authors).where(
                        t_connect_authors.c.AID == entity_id
                    )
                )
            ).all()
        ]
        return {"author": base, "connect_authors": ca_rows}

    return {entity_type: base}


async def record_change(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: AsyncSession,
    entity_type: str,
    entity_id: int,
    action: str,
    actor: str,
    source: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    op_id: str | None = None,
    client_created_at: str | None = None,
    actor_user_id: int | None = None,
) -> int:
    """Insert an append-only row into change_log inside the active transaction."""
    stmt = (
        insert(change_log_table)
        .values(
            op_id=op_id or uuid.uuid4().hex,
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            actor=actor,
            actor_user_id=actor_user_id,
            source=source,
            created_at=now_iso(),
            client_created_at=client_created_at,
            before=make_json_safe(before) if before is not None else None,
            after=make_json_safe(after) if after is not None else None,
            reverted_by=None,
        )
        .returning(change_log_table.c.id)
    )
    return int(await db.scalar(stmt) or 0)


async def list_changes_page(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: AsyncSession,
    limit: int = 50,
    since_id: int | None = None,
    entity_type: str | None = None,
    action: str | None = None,
    only_unreverted: bool = False,
) -> dict[str, Any] | JSONResponse:
    """Return a unified paginated change_log envelope, or 410 Gone if since_id is pruned."""
    min_id, latest_id = await get_change_bounds(db)
    if since_id is not None and since_id > 0:
        if min_id == 0 or min_id > since_id + 1:
            return problem_response(
                status.HTTP_410_GONE,
                "Sync cursor is older than available change_log history",
                problem_type="sync-reset-required",
                headers={"X-Sync-Reset-Required": "true"},
                extra={
                    "reset_required": True,
                    "min_available_change_id": min_id,
                    "latest_change_id": latest_id,
                },
            )

    clamped_limit = max(1, min(limit, 500))
    stmt = select(change_log_table)
    if since_id is not None:
        stmt = stmt.where(change_log_table.c.id > since_id).order_by(
            change_log_table.c.id.asc()
        )
    else:
        stmt = stmt.order_by(change_log_table.c.id.desc())
    if entity_type:
        stmt = stmt.where(change_log_table.c.entity_type == entity_type)
    if action:
        stmt = stmt.where(change_log_table.c.action == action)
    if only_unreverted:
        stmt = stmt.where(change_log_table.c.reverted_by.is_(None))
    stmt = stmt.limit(clamped_limit + 1)

    rows = (await db.execute(stmt)).all()
    has_more = len(rows) > clamped_limit
    items = [serialize_row(r) for r in rows[:clamped_limit]]
    return {
        "items": items,
        "latest_change_id": latest_id,
        "min_available_change_id": min_id,
        "has_more": has_more,
    }


async def restore_change(  # pylint: disable=too-many-locals
    db: AsyncSession,
    change_id: int,
    actor: str,
    source: str,
    actor_user_id: int | None = None,
) -> dict[str, Any]:
    """Revert a delete/update change_log entry atomically and append a restore record."""
    select_stmt = select(change_log_table).where(change_log_table.c.id == change_id)
    if get_dialect_name(db) != "sqlite":
        select_stmt = select_stmt.with_for_update()
    row = (await db.execute(select_stmt)).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Change log entry not found",
        )
    entry = serialize_row(row)
    if entry["reverted_by"] is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Change log entry was already reverted",
        )
    if entry["action"] not in ("delete", "update"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot restore entry with action '{entry['action']}'",
        )
    snapshot = entry["before"]
    if not isinstance(snapshot, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot restore entry: before snapshot is missing",
        )

    entity_type: str = entry["entity_type"]
    entity_id: int = int(entry["entity_id"])
    if entity_type not in ENTITY_TABLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported entity_type '{entity_type}'",
        )

    current_before = await snapshot_entity(db, entity_type, entity_id)
    word_id: int | None = None

    try:
        if entity_type == "word":
            await upsert_row(db, ENTITY_TABLES["word"], snapshot["word"])
            for def_row in snapshot.get("definitions", []):
                await upsert_row(db, ENTITY_TABLES["definition"], def_row)
            await insert_ignore_m2m(
                db, t_connect_words, snapshot.get("connect_words", [])
            )
            await insert_ignore_m2m(
                db, t_connect_authors, snapshot.get("connect_authors", [])
            )
            await insert_ignore_m2m(
                db, t_connect_keys, snapshot.get("connect_keys", [])
            )
            await sync_pg_sequence(db, "words")
            await sync_pg_sequence(db, "definitions")
            word_id = entity_id
        elif entity_type == "definition":
            def_data = snapshot["definition"]
            await upsert_row(db, ENTITY_TABLES["definition"], def_data)
            if entry["action"] == "update":
                await db.execute(
                    delete(t_connect_keys).where(t_connect_keys.c.DID == entity_id)
                )
            await insert_ignore_m2m(
                db, t_connect_keys, snapshot.get("connect_keys", [])
            )
            await sync_pg_sequence(db, "definitions")
            word_id = int(def_data["word_id"])
        elif entity_type == "author":
            await upsert_row(db, ENTITY_TABLES["author"], snapshot["author"])
            await insert_ignore_m2m(
                db, t_connect_authors, snapshot.get("connect_authors", [])
            )
            await sync_pg_sequence(db, "authors")
        else:
            tbl = ENTITY_TABLES[entity_type]
            await upsert_row(db, tbl, snapshot[entity_type])
            await sync_pg_sequence(db, tbl.name)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Integrity constraint conflict during restore",
        ) from exc

    after = await snapshot_entity(db, entity_type, entity_id)
    restore_change_id = await record_change(
        db=db,
        entity_type=entity_type,
        entity_id=entity_id,
        action="restore",
        actor=actor,
        source=source,
        before=current_before,
        after=after,
        actor_user_id=actor_user_id,
    )
    upd_result = await db.execute(
        update(change_log_table)
        .where(
            change_log_table.c.id == change_id,
            change_log_table.c.reverted_by.is_(None),
        )
        .values(reverted_by=restore_change_id)
    )
    if upd_result.rowcount != 1:  # type: ignore[attr-defined]
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Change log entry was already reverted",
        )
    await db.commit()

    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "word_id": word_id,
        "restore_change_id": restore_change_id,
    }
