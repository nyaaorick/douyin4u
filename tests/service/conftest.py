# encoding:utf-8

"""Fixtures for the service's tests: a Service over a FakeChannel and a temp
directory, and an in-process MCP client that goes through the real HTTP app
(bearer gate, SDK transport, envelope) over httpx2's ASGI transport.

Nothing here opens a socket, reaches a network or touches a real account.
"""

import json
from contextlib import asynccontextmanager

import pytest

# 32 characters or more, as load_settings demands of the real one.
TOKEN = "test-token-not-a-secret-0123456789"
BASE_URL = "http://127.0.0.1:8080"


@pytest.fixture
def settings(tmp_path):
    from douyin4u.service.config import Settings

    return Settings(token=TOKEN, data_dir=str(tmp_path / "data"), display=":99",
                    max_sends_per_hour=30, max_sends_per_day=200)


@pytest.fixture
def channel():
    from fake_channel import FakeChannel

    return FakeChannel()


@pytest.fixture
def service(settings, channel):
    from douyin4u.service.app import Service

    svc = Service(settings, channel)
    yield svc
    svc.store.close()


@asynccontextmanager
async def running(app):
    """Run the app's lifespan (the SDK session manager must run before /mcp serves)."""
    async with app.starlette.router.lifespan_context(app.starlette):
        yield


def http_client(app, token=TOKEN):
    import httpx2

    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL, headers=headers)


@asynccontextmanager
async def mcp_client(app, token=TOKEN):
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async with http_client(app, token) as hc, Client(streamable_http_client(f"{BASE_URL}/mcp", http_client=hc)) as c:
        yield c


def envelope_of(result) -> dict:
    """The structured envelope, after checking the mirror rules of CON-ENV."""
    env = result.structured_content
    assert isinstance(env, dict), result
    assert json.loads(result.content[0].text) == env
    assert result.is_error is (not env["ok"])
    assert set(env) == {"ok", "data", "error", "meta"}
    return env
