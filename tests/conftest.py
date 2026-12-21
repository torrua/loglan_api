"""Shared async SQLite fixtures for loglan_api integration tests."""

from __future__ import annotations

import datetime
from collections.abc import AsyncGenerator

import pytest_asyncio
from app.engine import get_db
from app.v2.audit import audit_metadata
from httpx import ASGITransport, AsyncClient
from loglan_core import (
    Author,
    Base,
    Definition,
    Event,
    Key,
    Setting,
    Syllable,
    Type,
    Word,
)
from main import app
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(audit_metadata.create_all)

    maker = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with maker() as session:
        t_prim = Type(
            type_="C-Prim", type_x="Predicate", group="Prim", parentable=False
        )
        t_afx = Type(type_="Afx", type_x="Affix", group="Affix", parentable=True)
        t_cpx = Type(type_="2-Cpx", type_x="Predicate", group="Cpx", parentable=True)
        ev1 = Event(
            event_id=1,
            name="Start",
            date=datetime.date(1975, 1, 1),
            definition="Initial",
            annotation="Initial",
            suffix="INIT",
        )
        ev2 = Event(
            event_id=2,
            name="Update",
            date=datetime.date(1994, 1, 1),
            definition="Update",
            annotation="Update",
            suffix="UPD",
        )
        jcb = Author(abbreviation="JCB", full_name="James Cooke Brown", notes=None)
        syll = Syllable(name="ba", type_="CV", allowed=True)
        syll_bad = Syllable(name="zz", type_="UnintelligibleCCC", allowed=False)
        setting = Setting(
            date=datetime.datetime(2026, 1, 1),
            db_version=1,
            last_word_id=100,
            db_release="1.0",
        )
        session.add_all([t_prim, t_afx, t_cpx, ev1, ev2, jcb, syll, syll_bad, setting])
        await session.flush()

        k_act = Key(word="act", language="en")
        k_deistvie = Key(word="действие", language="ru")
        w_kak = Word(
            id_old=3869,
            name="kak",
            type_id=t_afx.id,
            event_start_id=1,
            origin="kak(to)",
            year=1988,
        )
        w_prukao = Word(
            id_old=7191,
            name="prukao",
            type_id=t_cpx.id,
            event_start_id=2,
            origin="pru(ci)+ka(kt)o",
            origin_x="test act",
            year=1975,
        )
        w_kakto = Word(
            id_old=3880,
            name="kakto",
            type_id=t_prim.id,
            event_start_id=1,
            origin="3/3R akt | 2/3E act",
            origin_x="",
            match="56%",
            rank="1.0",
            year=1975,
            authors=[jcb],
            derivatives=[w_kak, w_prukao],
        )
        session.add_all([w_kakto, w_kak, w_prukao, k_act, k_deistvie])
        await session.flush()

        d_en = Definition(
            word_id=w_kakto.id,
            position=1,
            body="X is an «act» by Y.",
            grammar_code="n",
            slots=2,
            language="en",
            keys=[k_act],
        )
        d_ru = Definition(
            word_id=w_kakto.id,
            position=2,
            body="X — «действие» Y.",
            grammar_code="n",
            slots=2,
            language="ru",
            keys=[k_deistvie],
        )
        session.add_all([d_en, d_ru])

        await session.commit()
        yield session

    await engine.dispose()


@pytest_asyncio.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
