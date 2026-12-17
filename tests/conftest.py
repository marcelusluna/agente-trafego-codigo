import os

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://localhost:5432/agente_trafego_test"
)
os.environ["APP_ENV"] = "test"

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from agente_trafego.db import models  # noqa: F401
from agente_trafego.db.base import Base


@pytest.fixture(scope="session")
async def engine():
    eng = create_async_engine(os.environ["DATABASE_URL"])
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest.fixture
async def session(engine):
    """Cada teste roda numa transação desfeita ao final."""
    async with engine.connect() as conn:
        trans = await conn.begin()
        s = AsyncSession(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        yield s
        await s.close()
        await trans.rollback()
