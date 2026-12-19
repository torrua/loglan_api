from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException
from loglan_core import Author, Base as BaseORMModel, Type, Word, t_connect_authors
from sqlalchemy import ScalarResult, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.inspection import inspect
from starlette.requests import Request

from app.engine import API_PATH, API_VERSION, get_db
from app.models import Base, ResponseModel

T = TypeVar("T", bound=BaseORMModel)


def create_router(  # pylint: disable=too-many-statements
    orm_model: type[T],
    base_response_model: type[Base] | Any,
    detailed_response_model: type[Base] | Any,
    validate_func: Callable[[Any, Any], None] | Any = None,
) -> APIRouter:
    router = APIRouter(
        prefix=f"/{API_PATH}/{API_VERSION}/{orm_model.__tablename__.lower()}",
        tags=[orm_model.__tablename__.capitalize()],
    )

    @router.get(
        "/",
        response_model=ResponseModel,
        summary=f"Get items from {orm_model.__tablename__}",
    )
    async def get_item(  # pylint: disable=too-many-locals
        request: Request,
        db: AsyncSession = Depends(get_db),  # noqa: B008
    ) -> ResponseModel:
        params = dict(request.query_params)
        detailed = params.pop("detailed", "false").lower() == "true"
        case_sensitive = params.pop("case_sensitive", "false").lower() == "true"
        sort_by = params.pop("sort_by", None)
        order = params.pop("order", "asc").lower()
        raw_limit = params.pop("limit", "200")
        raw_offset = params.pop("offset", "0")
        try:
            limit = max(1, min(int(raw_limit), 1000))
            offset = max(0, int(raw_offset))
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="limit and offset must be integers"
            ) from exc
        orm_fields, skipped_fields = separate_params(params)

        stmt = select(orm_model)
        count_stmt = select(func.count()).select_from(
            orm_model
        )  # pylint: disable=not-callable

        if detailed:
            rel_options = orm_model.eager_options()
            if rel_options:
                stmt = stmt.options(*rel_options)

        if orm_fields:
            filter_expr = orm_model.like(
                case_sensitive=case_sensitive,
                **orm_fields,
            )
            stmt = stmt.where(filter_expr)
            count_stmt = count_stmt.where(filter_expr)

        if sort_by and hasattr(orm_model, sort_by):
            col = getattr(orm_model, sort_by)
            stmt = stmt.order_by(col.desc() if order == "desc" else col.asc())

        stmt = stmt.limit(limit).offset(offset)

        total: int = (await db.scalar(count_stmt)) or 0
        scalar_result: ScalarResult[Any] = await db.scalars(stmt)
        items = list((scalar_result.unique() if detailed else scalar_result).all())

        if not items:
            raise HTTPException(
                status_code=404, detail=f"{orm_model.__name__} not found"
            )

        word_counts = await get_word_counts(db, items)
        data = get_validated_data(items, detailed, word_counts)

        return ResponseModel(
            result=True,
            count=len(data),
            total=total,
            limit=limit,
            offset=offset,
            detailed=detailed,
            data=data,
            skipped_arguments=skipped_fields,
            case_sensitive=case_sensitive,
        )

    @router.get(
        "/{item_id}",
        response_model=ResponseModel,
        summary=f"Get single {orm_model.__name__} by id",
    )
    async def get_item_by_id(
        item_id: int,
        detailed: bool = True,
        db: AsyncSession = Depends(get_db),  # noqa: B008
    ) -> ResponseModel:
        stmt = select(orm_model).where(orm_model.id == item_id)
        if detailed:
            rel_options = orm_model.eager_options()
            if rel_options:
                stmt = stmt.options(*rel_options)

        scalar_result: ScalarResult[Any] = await db.scalars(stmt)
        item = (scalar_result.unique() if detailed else scalar_result).first()
        if item is None:
            raise HTTPException(
                status_code=404, detail=f"{orm_model.__name__} not found"
            )

        word_counts = await get_word_counts(db, [item])
        data = get_validated_data([item], detailed, word_counts)

        return ResponseModel(
            result=True,
            count=len(data),
            total=1,
            limit=1,
            offset=0,
            detailed=detailed,
            data=data,
            skipped_arguments=None,
            case_sensitive=False,
        )

    async def get_word_counts(db: AsyncSession, items: list[Any]) -> dict[int, int]:
        """Return word_count mapping for Type or Author items."""
        if not items:
            return {}
        ids = [item.id for item in items]
        if orm_model is Type:
            rows = (
                await db.execute(
                    select(
                        Word.type_id, func.count(Word.id)
                    )  # pylint: disable=not-callable
                    .where(Word.type_id.in_(ids))
                    .group_by(Word.type_id)
                )
            ).all()
            return {row[0]: int(row[1]) for row in rows}
        if orm_model is Author:
            rows = (
                await db.execute(
                    select(
                        t_connect_authors.c.AID,
                        func.count(
                            t_connect_authors.c.WID
                        ),  # pylint: disable=not-callable
                    )
                    .where(t_connect_authors.c.AID.in_(ids))
                    .group_by(t_connect_authors.c.AID)
                )
            ).all()
            return {row[0]: int(row[1]) for row in rows}
        return {}

    def get_validated_data(
        items: list[Any],
        detailed: bool,
        word_counts: dict[int, int] | None = None,
    ) -> list[Base]:
        """Get validated data from items."""
        response_model = detailed_response_model if detailed else base_response_model
        validated_data: list[Base] = []
        for item in items:
            response = response_model.model_validate(item)
            if word_counts is not None and hasattr(response, "word_count"):
                response.word_count = word_counts.get(item.id, 0)
            if detailed and validate_func:
                validate_func(response, item)
            validated_data.append(response)
        return validated_data

    def separate_params(params: dict[str, str]) -> tuple[dict[str, str], list[str]]:
        """Separate ORM fields and skipped fields from query parameters."""
        mapper = inspect(orm_model)
        column_names = [column.key for column in mapper.attrs]
        orm_fields: dict[str, str] = {}
        skipped_fields: list[str] = []

        for key, value in params.items():
            if key in column_names:
                orm_fields[key] = value
            else:
                skipped_fields.append(key)

        return orm_fields, skipped_fields

    return router
