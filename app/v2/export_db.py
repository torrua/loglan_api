"""Consistent SQLite export.db snapshot generator with ETag and bounded disk cache."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, cast

from loglan_core import (
    Author,
    Base as CoreBase,
    Definition,
    Event,
    Key,
    Setting,
    Syllable,
    Type,
    Word,
    t_connect_authors,
    t_connect_keys,
    t_connect_words,
)
from sqlalchemy import Table, create_engine, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.v2.audit import change_log_table, get_dialect_name
from app.v2.common import normalize_language, normalized_def_language_expr

_CACHE_DIR = Path(
    os.getenv(
        "LOD_EXPORT_CACHE_DIR",
        str(Path(tempfile.gettempdir()) / "loglan_export_cache"),
    )
)
_MAX_CACHE_FILES = 4
_LOCKS: dict[str, asyncio.Lock] = {}

_TABLE_INSERT_ORDER: tuple[tuple[str, Table], ...] = (
    ("types", cast(Table, Type.__table__)),
    ("authors", cast(Table, Author.__table__)),
    ("events", cast(Table, Event.__table__)),
    ("settings", cast(Table, Setting.__table__)),
    ("words", cast(Table, Word.__table__)),
    ("definitions", cast(Table, Definition.__table__)),
    ("keys", cast(Table, Key.__table__)),
    ("connect_words", cast(Table, t_connect_words)),
    ("connect_authors", cast(Table, t_connect_authors)),
    ("connect_keys", cast(Table, t_connect_keys)),
    ("syllables", cast(Table, Syllable.__table__)),
)


@dataclass(frozen=True)
class ExportMeta:
    latest_change_id: int
    db_version: int
    db_release: str
    generated_at: str
    etag: str
    filename: str
    path: Path


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_release_slug(db_release: str) -> str:
    return "".join(
        ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in db_release
    )


def _build_etag(
    db_release: str, db_version: int, latest_change_id: int, langs_hash: str
) -> str:
    safe_release = _safe_release_slug(db_release)
    return f'"export-{safe_release}-v{db_version}-{latest_change_id}-{langs_hash}"'


def _compute_langs_hash(norm_langs: list[str]) -> str:
    if not norm_langs:
        return "all"
    digest = hashlib.sha256(",".join(norm_langs).encode("utf-8")).hexdigest()
    return digest[:12]


def _get_lock(cache_key: str) -> asyncio.Lock:
    lock = _LOCKS.get(cache_key)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[cache_key] = lock
    return lock


def _sqlite_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _write_sqlite_snapshot(
    final_path: Path,
    table_payloads: list[tuple[str, list[str], list[tuple[Any, ...]]]],
) -> None:
    """Create a canonical loglan_core SQLite file atomically and prune old cache files."""
    final_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix="lod_export_", suffix=".db.tmp", dir=str(final_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        # 1) Create canonical schema directly from loglan_core metadata
        sync_engine = create_engine(f"sqlite:///{tmp_path}", future=True)
        try:
            with sync_engine.begin() as conn:
                CoreBase.metadata.create_all(conn)
        finally:
            sync_engine.dispose()

        # 2) Fast bulk insert in strict FK order using stdlib sqlite3
        sconn = sqlite3.connect(str(tmp_path))
        try:
            sconn.execute("PRAGMA journal_mode = OFF;")
            sconn.execute("PRAGMA synchronous = OFF;")
            sconn.execute("PRAGMA foreign_keys = ON;")
            for table_name, cols, rows in table_payloads:
                if not rows:
                    continue
                quoted_cols = ", ".join(f'"{c}"' for c in cols)
                placeholders = ", ".join("?" for _ in cols)
                sql = (
                    f'INSERT INTO "{table_name}" ({quoted_cols}) '  # nosec B608
                    f"VALUES ({placeholders})"
                )
                sconn.executemany(sql, rows)
            sconn.commit()
            sconn.execute("VACUUM;")
        finally:
            sconn.close()

        os.replace(tmp_path, final_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    # 3) Bounded LRU cleanup
    cached = sorted(
        final_path.parent.glob("lod_export_*.db"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in cached[_MAX_CACHE_FILES:]:
        stale.unlink(missing_ok=True)


async def _read_snapshot_rows(
    db: AsyncSession, norm_langs: list[str]
) -> tuple[int, int, str, list[tuple[str, list[str], list[tuple[Any, ...]]]]]:
    """Read all loglan_core tables consistently inside the current transaction."""
    if get_dialect_name(db) == "postgresql":
        await db.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        )

    latest_change_id = int(
        (
            await db.scalar(
                select(func.max(change_log_table.c.id))  # pylint: disable=not-callable
            )
        )
        or 0
    )

    latest_setting: Any = (
        await db.scalars(select(Setting).order_by(Setting.id.desc()).limit(1))
    ).first()
    db_version = int(latest_setting.db_version) if latest_setting is not None else 0
    db_release = (
        str(latest_setting.db_release) if latest_setting is not None else "unknown"
    )

    norm_lang_expr = normalized_def_language_expr()
    def_ids: set[int] | None = None
    key_ids: set[int] | None = None
    payloads: list[tuple[str, list[str], list[tuple[Any, ...]]]] = []

    # Pre-fetch filtered definitions/connect_keys/keys when language filter is active
    def_rows_filtered: list[Any] | None = None
    ck_rows_filtered: list[Any] | None = None
    key_rows_filtered: list[Any] | None = None

    if norm_langs:
        def_tbl = cast(Table, Definition.__table__)
        def_rows_filtered = list(
            (
                await db.execute(select(def_tbl).where(norm_lang_expr.in_(norm_langs)))
            ).all()
        )
        def_ids = {
            int(r._mapping["id"])  # pylint: disable=protected-access
            for r in def_rows_filtered
        }
        if def_ids:
            ck_tbl = cast(Table, t_connect_keys)
            ck_rows_filtered = list(
                (
                    await db.execute(select(ck_tbl).where(ck_tbl.c.DID.in_(def_ids)))
                ).all()
            )
            key_ids = {
                int(r._mapping["KID"])  # pylint: disable=protected-access
                for r in ck_rows_filtered
            }
        else:
            ck_rows_filtered = []
            key_ids = set()

        if key_ids:
            k_tbl = cast(Table, Key.__table__)
            key_rows_filtered = list(
                (await db.execute(select(k_tbl).where(k_tbl.c.id.in_(key_ids)))).all()
            )
        else:
            key_rows_filtered = []

    for table_name, table in _TABLE_INSERT_ORDER:
        cols = [c.name for c in table.columns]
        if norm_langs and table_name == "definitions" and def_rows_filtered is not None:
            raw_rows = def_rows_filtered
        elif (
            norm_langs and table_name == "connect_keys" and ck_rows_filtered is not None
        ):
            raw_rows = ck_rows_filtered
        elif norm_langs and table_name == "keys" and key_rows_filtered is not None:
            raw_rows = key_rows_filtered
        else:
            raw_rows = list((await db.execute(select(table))).all())

        converted = [
            tuple(
                _sqlite_value(r._mapping[col])  # pylint: disable=protected-access
                for col in cols
            )
            for r in raw_rows
        ]
        payloads.append((table_name, cols, converted))

    return latest_change_id, db_version, db_release, payloads


async def get_export_metadata_only(
    db: AsyncSession, raw_languages: list[str] | None
) -> tuple[int, int, str, list[str], str]:
    """Quickly read latest_change_id, settings, normalized languages, and ETag."""
    norm_langs = sorted(
        {
            normalize_language(item)
            for item in (raw_languages or [])
            if item and item.strip()
        }
    )
    latest_change_id = int(
        (
            await db.scalar(
                select(func.max(change_log_table.c.id))  # pylint: disable=not-callable
            )
        )
        or 0
    )
    latest_setting: Any = (
        await db.scalars(select(Setting).order_by(Setting.id.desc()).limit(1))
    ).first()
    db_version = int(latest_setting.db_version) if latest_setting is not None else 0
    db_release = (
        str(latest_setting.db_release) if latest_setting is not None else "unknown"
    )
    langs_hash = _compute_langs_hash(norm_langs)
    etag = _build_etag(db_release, db_version, latest_change_id, langs_hash)
    return latest_change_id, db_version, db_release, norm_langs, etag


async def prepare_export_db(
    db: AsyncSession,
    raw_languages: list[str] | None,
) -> ExportMeta:
    """Return cached or freshly built SQLite export.db metadata (thundering-herd safe)."""
    latest_change_id, db_version, db_release, norm_langs, etag = (
        await get_export_metadata_only(db, raw_languages)
    )
    langs_hash = _compute_langs_hash(norm_langs)
    safe_release = _safe_release_slug(db_release)
    cache_key = f"{safe_release}_v{db_version}_{latest_change_id}_{langs_hash}"
    filename = f"lod_export_{safe_release}_{latest_change_id}.db"
    cache_path = _CACHE_DIR / f"lod_export_{cache_key}.db"

    lock = _get_lock(cache_key)
    async with lock:
        if cache_path.exists() and cache_path.stat().st_size > 0:
            generated_at = datetime.fromtimestamp(
                cache_path.stat().st_mtime, tz=timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            return ExportMeta(
                latest_change_id=latest_change_id,
                db_version=db_version,
                db_release=db_release,
                generated_at=generated_at,
                etag=etag,
                filename=filename,
                path=cache_path,
            )

        # Roll back the quick read so PostgreSQL can start a fresh REPEATABLE READ snapshot
        if get_dialect_name(db) == "postgresql":
            await db.rollback()

        snap_change_id, snap_ver, snap_rel, payloads = await _read_snapshot_rows(
            db, norm_langs
        )
        snap_safe_rel = _safe_release_slug(snap_rel)
        snap_cache_key = f"{snap_safe_rel}_v{snap_ver}_{snap_change_id}_{langs_hash}"
        snap_path = _CACHE_DIR / f"lod_export_{snap_cache_key}.db"
        snap_etag = _build_etag(snap_rel, snap_ver, snap_change_id, langs_hash)
        snap_filename = f"lod_export_{snap_safe_rel}_{snap_change_id}.db"

        await asyncio.to_thread(_write_sqlite_snapshot, snap_path, payloads)
        return ExportMeta(
            latest_change_id=snap_change_id,
            db_version=snap_ver,
            db_release=snap_rel,
            generated_at=_now_iso(),
            etag=snap_etag,
            filename=snap_filename,
            path=snap_path,
        )
