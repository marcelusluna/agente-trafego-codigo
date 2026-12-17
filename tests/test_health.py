from httpx import ASGITransport, AsyncClient

from agente_trafego.db.session import get_session
from agente_trafego.main import app


async def test_health(session):
    async def _override():
        yield session

    app.dependency_overrides[get_session] = _override
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/health")
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok"}
