"""Pytest tests for wildcard keyword search, ranking, deduplication, and grammar formatting."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import date

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from loglan_core import Base as CoreBase, Definition, Event, Key, Type, Word
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.engine import get_db
from app.v2.common import build_keyword_like_pattern, normalize_grammar
from main import app


def test_build_keyword_like_pattern_unit() -> None:
    assert build_keyword_like_pattern("текст") == ("текст", "текст%", "текст%")
    assert build_keyword_like_pattern("*текст*") == ("*текст*", "%текст%", "*текст*%")
    assert build_keyword_like_pattern("te?t") == ("te?t", "te_t", "te?t%")
    assert build_keyword_like_pattern("%") == ("%", "\\%%", "\\%%")
    assert build_keyword_like_pattern("a_b") == ("a_b", "a\\_b%", "a\\_b%")


def test_normalize_grammar_unit() -> None:
    assert normalize_grammar("(2n)") == "2n"
    assert normalize_grammar(" (3n) ") == "3n"
    assert normalize_grammar("(2n) (archaic)") == "(2n) (archaic)"
    assert normalize_grammar("2n") == "2n"
    assert normalize_grammar("()") is None
    assert normalize_grammar("") is None
    assert normalize_grammar(None) is None


@pytest_asyncio.fixture
async def search_client() -> AsyncGenerator[AsyncClient, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)

    @event.listens_for(engine.sync_engine, "connect")
    def _register_unicode_lower(dbapi_conn: object, _conn_record: object) -> None:
        # Match PostgreSQL Unicode LOWER() behavior for Cyrillic in SQLite tests
        dbapi_conn.create_function("lower", 1, lambda s: s.lower() if s is not None else None)  # type: ignore[attr-defined]

    session_maker = async_sessionmaker(bind=engine, future=True, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)

    async with session_maker() as s:
        ev = Event(
            id=1,
            event_id=1,
            name="Init",
            date=date(2020, 1, 1),
            definition="Init",
            annotation="Init",
            suffix="",
        )
        tp = Type(
            id=1,
            type_="C-Prim",
            type_x="Prim",
            group="Prim",
            parentable=True,
        )
        w_exact = Word(
            id=1, name="zexact", type_id=1, event_start_id=1, id_old=1, tid_old=1
        )
        w_prefix = Word(
            id=2, name="aprefix", type_id=1, event_start_id=1, id_old=2, tid_old=1
        )
        w_inside = Word(
            id=3, name="binside", type_id=1, event_start_id=1, id_old=3, tid_old=1
        )
        w_en_1 = Word(
            id=4, name="textw", type_id=1, event_start_id=1, id_old=4, tid_old=1
        )
        w_en_2 = Word(
            id=5, name="testw", type_id=1, event_start_id=1, id_old=5, tid_old=1
        )
        w_en_3 = Word(
            id=6, name="tetw", type_id=1, event_start_id=1, id_old=6, tid_old=1
        )

        k_a_early = Key(word="абвтекст", language="ru")
        k_exact = Key(word="текст", language="ru")
        k_prefix = Key(word="текстура", language="ru")
        k_inside = Key(word="фрагмент текста", language="ru")
        k_text = Key(word="text", language="en")
        k_test = Key(word="test", language="en")
        k_tet = Key(word="tet", language="en")

        defs = [
            # Exact match word has 2 matching defs; first def has 2 keys (early + exact)
            Definition(
                word_id=1,
                position=1,
                body="точное определение",
                grammar_code="n",
                slots=2,
                language="ru",
                keys=[k_a_early, k_exact],
            ),
            Definition(
                word_id=1,
                position=2,
                body="второе определение",
                grammar_code="n",
                slots=2,
                language="ru",
                keys=[k_prefix],
            ),
            # Prefix match word (alphabetically before exact!)
            Definition(
                word_id=2,
                position=1,
                body="поверхность",
                grammar_code="n",
                slots=1,
                language="ru",
                keys=[k_prefix],
            ),
            # Substring-only match word
            Definition(
                word_id=3,
                position=1,
                body="часть документа",
                grammar_code="n",
                slots=2,
                language="ru",
                keys=[k_inside],
            ),
            # English wildcard tests
            Definition(
                word_id=4,
                position=1,
                body="written text",
                grammar_code="n",
                slots=2,
                language=None,  # normalized to 'en'
                keys=[k_text],
            ),
            Definition(
                word_id=5,
                position=1,
                body="trial test",
                grammar_code="v",
                slots=2,
                language="",  # normalized to 'en'
                keys=[k_test],
            ),
            Definition(
                word_id=6,
                position=1,
                body="short tet",
                grammar_code="n",
                slots=1,
                language="en",
                keys=[k_tet],
            ),
        ]
        s.add_all(
            [
                ev,
                tp,
                w_exact,
                w_prefix,
                w_inside,
                w_en_1,
                w_en_2,
                w_en_3,
                k_a_early,
                k_exact,
                k_prefix,
                k_inside,
                k_text,
                k_test,
                k_tet,
                *defs,
            ]
        )
        await s.commit()

    async def _override_get_db() -> AsyncGenerator[object, None]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_cyrillic_prefix_rank_match_count_and_grammar(
    search_client: AsyncClient,
) -> None:
    res = await search_client.get(
        "/api/v2/search",
        params={"query": "текст", "use_keywords": "true", "language": "ru"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    names = [item["word_name"] for item in body["data"]]
    # Exact match 'zexact' ranks before prefix 'aprefix'; 'binside' excluded
    assert names == ["zexact", "aprefix"]
    # match_count counts matching DEFINITIONS (2), not keys (3)
    assert body["data"][0]["match_count"] == 2
    # Exact key preferred over alphabetically earlier key in snippet
    assert body["data"][0]["snippet"].startswith("«текст»:")
    # Grammar has no outer parentheses
    assert body["data"][0]["grammar"] == "2n"
    assert body["data"][0]["language"] == "ru"


@pytest.mark.asyncio
async def test_cyrillic_wildcard_contains_and_case_insensitive(
    search_client: AsyncClient,
) -> None:
    res = await search_client.get(
        "/api/v2/search",
        params={"query": "*Текст*", "use_keywords": "true", "language": "ru"},
    )
    assert res.status_code == 200
    names = [item["word_name"] for item in res.json()["data"]]
    assert set(names) == {"zexact", "aprefix", "binside"}

    res_case = await search_client.get(
        "/api/v2/search",
        params={"query": "Текст", "use_keywords": "true", "language": "ru"},
    )
    assert res_case.status_code == 200
    assert [item["word_name"] for item in res_case.json()["data"]] == [
        "zexact",
        "aprefix",
    ]


@pytest.mark.asyncio
async def test_single_char_wildcard_and_escaped_percent(
    search_client: AsyncClient,
) -> None:
    res = await search_client.get(
        "/api/v2/search",
        params={"query": "te?t", "use_keywords": "true", "language": "en"},
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert {item["word_name"] for item in data} == {"textw", "testw"}
    assert all(item["language"] == "en" for item in data)
    assert all(not (item["grammar"] or "").startswith("(") for item in data)

    res_pct = await search_client.get(
        "/api/v2/search",
        params={"query": "%", "use_keywords": "true"},
    )
    assert res_pct.status_code == 200
    assert res_pct.json()["data"] == []
    assert res_pct.json()["total"] == 0

    for wildcard_only in ("*", "***", "??"):
        res_wc = await search_client.get(
            "/api/v2/search",
            params={"query": wildcard_only, "use_keywords": "true"},
        )
        assert res_wc.status_code == 200
        assert res_wc.json()["data"] == []
        assert res_wc.json()["total"] == 0

    res_long = await search_client.get(
        "/api/v2/search",
        params={"query": "a" * 129, "use_keywords": "true"},
    )
    assert res_long.status_code == 422
