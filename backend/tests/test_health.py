"""Smoke test for the placeholder app using httpx2's ASGI transport."""

import httpx2
import pytest

from app.main import app


@pytest.mark.anyio
async def test_health_returns_ok() -> None:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
