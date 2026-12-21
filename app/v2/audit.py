"""Append-only change_log audit trail, snapshot serialization, and transactional restore."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from typing import Any

from fastapi import HTTPException, status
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
    MetaData,
    Table,
    Text,
    delete,
    insert,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

audit_metadata = MetaData()

change_log_table = Table(
    "change_log",
    audit_metadata,
    Column(
        "id",
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    ),
    Column("op_id", Text, nullable=True),
    Column("entity_type", Text, nullable=False),
    Column("entity_id", Integer, nullable=False),
    Column("action", Text, nullable=False),
    Column("actor", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Column("before_json", Text, nullable=True),
    Column("after_json", Text, nullable=True),
    Column(
        "reverted_by",
        BigInteger().with_variant(Integer, "sqlite"),
        nullable=True,
    ),
    Index("idx_change_log_entity", "entity_type", "entity_id"),
    Index("idx_change_log_created", "created_at"),
)

_ENTITY_TABLES: dict[str, Table] = {
    "word": Word.__table__,
    "definition": Definition.__table__,
    "event": Event.__table__,
    "type": Type.__table__,
    "author": Author.__table__,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _serialize_row(row: Any) -> dict[str, Any]:
    return dict(row._mapping)  # pylint: disable=protected-access


def _deserialize_row(table: Table, data: dict[str, Any]) -> dict[str, Any]:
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


def _get_dialect_name(db: AsyncSession) -> str:
    bind = db.get_bind()
    return bind.dialect.name if bind is not None else "postgresql"


async def _upsert_row(db: AsyncSession, table: Table, data: dict[str, Any]) -> None:
    values = _deserialize_row(table, data)
    dialect = _get_dialect_name(db)
    update_cols = {k: v for k, v in values.items() if k != "id"}
    if dialect == "sqlite":
        stmt: Any = sqlite_insert(table).values(**values)
        stmt = stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols)
    else:
        stmt = pg_insert(table).values(**values)
        stmt = stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols)
    await db.execute(stmt)


async def _insert_ignore_m2m(
    db: AsyncSession, table: Table, rows: list[dict[str, Any]]
) -> None:
    if not rows:
        return
    dialect = _get_dialect_name(db)
    for row in rows:
        if dialect == "sqlite":
            stmt: Any = sqlite_insert(table).values(**row).on_conflict_do_nothing()
        else:
            stmt = pg_insert(table).values(**row).on_conflict_do_nothing()
        await db.execute(stmt)


async def _sync_pg_sequence(db: AsyncSession, table_name: str) -> None:
    if _get_dialect_name(db) != "postgresql":
        return
    seq_name = await db.scalar(
        text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
        {"table_name": table_name},
    )
    if not seq_name:
        return
    await db.execute(
        text(
            "SELECT setval("
            ":seq_name, "
            f"COALESCE((SELECT MAX(id) FROM {table_name}), 1), "
            "true)"
        ),
        {"seq_name": seq_name},
    )


async def snapshot_entity(
    db: AsyncSession, entity_type: str, entity_id: int
) -> dict[str, Any] | None:
    """Capture a lossless raw-column JSON-compatible snapshot of an entity and its M2M links."""
    table = _ENTITY_TABLES[entity_type]
    row = (await db.execute(select(table).where(table.c.id == entity_id))).first()
    if row is None:
        return None
    base = _serialize_row(row)

    if entity_type == "word":
        defs = (
            await db.execute(
                select(Definition.__table__)
                .where(Definition.__table__.c.word_id == entity_id)
                .order_by(Definition.__table__.c.position, Definition.__table__.c.id)
            )
        ).all()
        def_rows = [_serialize_row(r) for r in defs]
        def_ids = [int(d["id"]) for d in def_rows]

        cw_rows = [
            _serialize_row(r)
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
            _serialize_row(r)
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
                _serialize_row(r)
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
            _serialize_row(r)
            for r in (
                await db.execute(
                    select(t_connect_keys).where(t_connect_keys.c.DID == entity_id)
                )
            ).all()
        ]
        return {"definition": base, "connect_keys": ck_rows}

    if entity_type == "author":
        ca_rows = [
            _serialize_row(r)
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
) -> int:
    """Insert an append-only row into change_log inside the active transaction."""
    before_json = (
        json.dumps(before, default=_json_default, ensure_ascii=False)
        if before is not None
        else None
    )
    after_json = (
        json.dumps(after, default=_json_default, ensure_ascii=False)
        if after is not None
        else None
    )
    stmt = (
        insert(change_log_table)
        .values(
            op_id=uuid.uuid4().hex,
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            actor=actor,
            source=source,
            created_at=_now_iso(),
            before_json=before_json,
            after_json=after_json,
            reverted_by=None,
        )
        .returning(change_log_table.c.id)
    )
    change_id: int = int(await db.scalar(stmt) or 0)
    return change_id


async def list_changes(
    db: AsyncSession,
    limit: int = 50,
    entity_type: str | None = None,
    action: str | None = None,
    only_unreverted: bool = False,
) -> list[dict[str, Any]]:
    stmt = select(change_log_table).order_by(change_log_table.c.id.desc())
    if entity_type:
        stmt = stmt.where(change_log_table.c.entity_type == entity_type)
    if action:
        stmt = stmt.where(change_log_table.c.action == action)
    if only_unreverted:
        stmt = stmt.where(change_log_table.c.reverted_by.is_(None))
    stmt = stmt.limit(max(1, min(limit, 500)))
    rows = (await db.execute(stmt)).all()
    return [_serialize_row(r) for r in rows]


async def restore_change(  # pylint: disable=too-many-locals
    db: AsyncSession, change_id: int, actor: str, source: str
) -> dict[str, Any]:
    """Revert a delete/update change_log entry atomically and append a restore record."""
    select_stmt = select(change_log_table).where(change_log_table.c.id == change_id)
    if _get_dialect_name(db) != "sqlite":
        select_stmt = select_stmt.with_for_update()
    row = (await db.execute(select_stmt)).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Change log entry not found",
        )
    entry = _serialize_row(row)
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
    if not entry["before_json"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot restore entry: before_json is missing",
        )
    try:
        snapshot = json.loads(entry["before_json"])
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot restore entry: invalid before_json",
        ) from exc

    entity_type: str = entry["entity_type"]
    entity_id: int = int(entry["entity_id"])
    if entity_type not in _ENTITY_TABLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported entity_type '{entity_type}'",
        )

    current_before = await snapshot_entity(db, entity_type, entity_id)
    word_id: int | None = None

    try:
        if entity_type == "word":
            await _upsert_row(db, Word.__table__, snapshot["word"])
            for def_row in snapshot.get("definitions", []):
                await _upsert_row(db, Definition.__table__, def_row)
            await _insert_ignore_m2m(
                db, t_connect_words, snapshot.get("connect_words", [])
            )
            await _insert_ignore_m2m(
                db, t_connect_authors, snapshot.get("connect_authors", [])
            )
            await _insert_ignore_m2m(
                db, t_connect_keys, snapshot.get("connect_keys", [])
            )
            await _sync_pg_sequence(db, "words")
            await _sync_pg_sequence(db, "definitions")
            word_id = entity_id
        elif entity_type == "definition":
            def_data = snapshot["definition"]
            await _upsert_row(db, Definition.__table__, def_data)
            if entry["action"] == "update":
                await db.execute(
                    delete(t_connect_keys).where(t_connect_keys.c.DID == entity_id)
                )
            await _insert_ignore_m2m(
                db, t_connect_keys, snapshot.get("connect_keys", [])
            )
            await _sync_pg_sequence(db, "definitions")
            word_id = int(def_data["word_id"])
        elif entity_type == "author":
            await _upsert_row(db, Author.__table__, snapshot["author"])
            await _insert_ignore_m2m(
                db, t_connect_authors, snapshot.get("connect_authors", [])
            )
            await _sync_pg_sequence(db, "authors")
        else:
            tbl = _ENTITY_TABLES[entity_type]
            await _upsert_row(db, tbl, snapshot[entity_type])
            await _sync_pg_sequence(db, tbl.name)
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
