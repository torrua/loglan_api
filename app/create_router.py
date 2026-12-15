from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException
from loglan_core import Base as BaseORMModel
from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.inspection import inspect
from starlette.requests import Request

from app.engine import API_PATH, API_VERSION, get_db
from app.models import Base, ResponseModel

T = TypeVar("T", bound=BaseORMModel)


def create_router(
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
    async def get_item(
        request: Request,
        db: AsyncSession = Depends(get_db),  # noqa: B008
    ) -> ResponseModel:
        params = dict(request.query_params)
        detailed = params.pop("detailed", "false").lower() == "true"
        case_sensitive = params.pop("case_sensitive", "false").lower() == "true"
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

        if detailed:
            rel_options = orm_model.eager_options()
            if rel_options:
                stmt = stmt.options(*rel_options)

        if orm_fields:
            stmt = stmt.where(
                orm_model.like(
                    case_sensitive=case_sensitive,
                    **orm_fields,
                )
            )

        stmt = stmt.limit(limit).offset(offset)

        scalar_result: ScalarResult[Any] = await db.scalars(stmt)
        items = list((scalar_result.unique() if detailed else scalar_result).all())

        if not items:
            raise HTTPException(
                status_code=404, detail=f"{orm_model.__name__} not found"
            )

        data = get_validated_data(items, detailed)

        return ResponseModel(
            result=True,
            count=len(data),
            detailed=detailed,
            data=data,
            skipped_arguments=skipped_fields,
            case_sensitive=case_sensitive,
        )

    def get_validated_data(items: list[Any], detailed: bool) -> list[Base]:
        """Get validated data from items."""
        response_model = detailed_response_model if detailed else base_response_model
        validated_data: list[Base] = []
        for item in items:
            response = response_model.model_validate(item)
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
