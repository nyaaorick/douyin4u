# encoding:utf-8

"""The server (S18): transport, envelope, authentication, health routes.

Clauses proven here (douyin-mcp.md, with wechat-heron's CON-MCP-TRANSPORT,
CON-ENV and CON-HTTP-HEALTH/READY where it defers to them):
- Authentication: one token from DOUYIN4U_MCP_TOKEN; the service refuses to
  start without it; every route but /healthz and /readyz needs it; a missing
  or wrong token is 401, WWW-Authenticate: Bearer (realm "douyin4u"), an
  UNAUTHENTICATED envelope; another account_id is ACCOUNT_NOT_FOUND; the
  order is token, account, input, tool body.
- CON-ENV: every result, SDK-made failures included, is the envelope in
  structuredContent, mirrored as the first text block, isError = not ok.
- Fake-page mode: the instructions' banner and meta.adapter "simulator";
  "browser" otherwise.
- douyin_get_diagnostics adds page_history, browser and selector_health.
"""

import asyncio
import socket
import threading
import time

import pytest

pytest.importorskip("mcp")

from conftest import TOKEN, envelope_of, http_client, mcp_client, running  # noqa: E402
from douyin4u.service.app import FAKE_PAGE_BANNER, Service, create_app, instructions  # noqa: E402
from douyin4u.service.config import ConfigError, Settings, load_settings  # noqa: E402
from douyin4u.service.http import BearerAuth  # noqa: E402


def run(coro):
    return asyncio.run(coro)


async def call(app, tool, arguments=None, token=TOKEN):
    async with running(app), mcp_client(app, token) as client:
        return envelope_of(await client.call_tool(tool, arguments or {}))


# ------------------------------------------------------------ authentication
@pytest.mark.parametrize("env", [{}, {"DOUYIN4U_MCP_TOKEN": ""}, {"DOUYIN4U_MCP_TOKEN": "   "}],
                         ids=["unset", "empty", "blank"])
def test_the_service_refuses_to_start_without_a_token(env, tmp_path):
    with pytest.raises(ConfigError, match="DOUYIN4U_MCP_TOKEN"):
        load_settings({**env, "DOUYIN4U_DATA_DIR": str(tmp_path)})
    with pytest.raises(ConfigError):
        Settings(token=env.get("DOUYIN4U_MCP_TOKEN", ""), data_dir=str(tmp_path))


@pytest.mark.xfail(strict=True, reason="G-21: a bearer token of any length is accepted")
def test_a_token_under_32_characters_refuses_to_start(tmp_path):
    """Behind the tunnel without its Access policy the token is the only gate: one that is guessable is none."""
    for short in ("t", "a-token-for-tests", "x" * 31):
        with pytest.raises(ConfigError, match="DOUYIN4U_MCP_TOKEN.*32"):
            load_settings({"DOUYIN4U_MCP_TOKEN": short, "DOUYIN4U_DATA_DIR": str(tmp_path)})
    assert load_settings({"DOUYIN4U_MCP_TOKEN": "x" * 32, "DOUYIN4U_DATA_DIR": str(tmp_path)}).token == "x" * 32


def test_the_gate_refuses_to_serve_without_a_token():
    with pytest.raises(ValueError):
        BearerAuth(lambda *a: None, token="", adapter="browser", clock=lambda: 0)


def test_settings_read_the_douyin4u_variables(tmp_path):
    s = load_settings({"DOUYIN4U_MCP_TOKEN": "t", "DOUYIN4U_DATA_DIR": str(tmp_path),
                       "DOUYIN4U_MAX_SENDS_PER_HOUR": "10", "DOUYIN4U_MAX_SENDS_PER_DAY": "50",
                       "DOUYIN4U_DISPLAY": ":99"})
    assert (s.max_sends_per_hour, s.max_sends_per_day, s.display) == (10, 50, ":99")
    with pytest.raises(ConfigError):
        load_settings({"DOUYIN4U_MCP_TOKEN": "t", "DOUYIN4U_DATA_DIR": "relative/dir"})


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {TOKEN}"}],
                         ids=["missing", "wrong", "not_bearer"])
def test_mcp_without_the_token_is_401_with_an_envelope(service, headers):
    app = create_app(service)

    async def scenario():
        async with running(app), http_client(app, token=None) as hc:
            return await hc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)

    response = run(scenario())
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Bearer realm="douyin4u", error="invalid_token"'
    body = response.json()
    assert body["ok"] is False and body["error"]["code"] == "UNAUTHENTICATED"
    assert body["meta"]["operation"] == "POST /mcp"


def test_v1_routes_need_the_token_too(service):
    app = create_app(service)

    async def scenario():
        async with running(app), http_client(app, token=None) as hc:
            return await hc.get("/v1/accounts/default/media/med_01ARZ3NDEKTSV4RRFFQ69G5FAV/content")

    response = run(scenario())
    assert response.status_code == 401
    assert response.json()["meta"]["operation"] == "GET /v1/accounts/{account_id}/media/{media_id}/content"


def test_health_routes_need_no_token(service):
    app = create_app(service)

    async def scenario():
        async with running(app), http_client(app, token=None) as hc:
            return await hc.get("/healthz"), await hc.get("/readyz"), await hc.get("/readyz?require=nope")

    health, ready, bad = run(scenario())
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "service": "douyin4u", "version": service.version,
                             "api_version": "0.1", "adapter": "browser"}
    assert ready.status_code == 200 and ready.json()["status"] == "ready"
    assert bad.status_code == 400 and bad.json()["error"]["details"] == {"field": "require",
                                                                       "reason": "unknown_check"}


def test_readyz_reports_an_operation_that_is_not_ready(service, channel):
    channel.set(state="logged_out")
    app = create_app(service)

    async def scenario():
        async with running(app), http_client(app, token=None) as hc:
            return await hc.get("/readyz?require=receive")

    response = run(scenario())
    assert response.status_code == 503 and response.json()["checks"]["operations"]["receive"] is False


def test_an_unknown_route_is_a_404_envelope(service):
    app = create_app(service)

    async def scenario():
        async with running(app), http_client(app) as hc:
            return await hc.get("/v1/nothing-here")

    response = run(scenario())
    assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND"


# ------------------------------------------------------------- the envelope
def test_a_tool_result_is_the_envelope(service):
    env = run(call(create_app(service), "douyin_account_status"))
    assert env["ok"] is True and env["error"] is None
    assert env["data"]["state"] == "ready"
    meta = env["meta"]
    assert meta["operation"] == "douyin_account_status" and meta["account_id"] == "default"
    assert meta["adapter"] == "browser" and meta["api_version"] == "0.1"
    assert meta["trace_id"].startswith("trc_") and meta["server_time"].endswith("Z")


def test_an_unknown_tool_is_an_envelope(service):
    env = run(call(create_app(service), "douyin_nothing"))
    assert env["ok"] is False and env["error"]["code"] == "UNKNOWN_TOOL"


def test_invalid_arguments_are_an_envelope_naming_the_field(service):
    env = run(call(create_app(service), "douyin_list_messages", {"limit": 0}))
    assert env["error"]["code"] == "INVALID_ARGUMENT" and env["error"]["details"]["field"] == "limit"
    env = run(call(create_app(service), "douyin_list_messages", {"surprise": 1}))
    assert env["error"]["code"] == "INVALID_ARGUMENT"


def test_another_account_is_account_not_found_before_input_is_checked(service):
    env = run(call(create_app(service), "douyin_list_messages", {"account_id": "other", "limit": 0}))
    assert env["error"]["code"] == "ACCOUNT_NOT_FOUND"
    assert env["error"]["details"] == {"account_id": "other"} and env["meta"]["account_id"] is None


def test_the_tool_list_is_published_with_read_only_hints(service):
    app = create_app(service)

    async def scenario():
        async with running(app), mcp_client(app) as client:
            return (await client.list_tools()).tools

    listed = {t.name: t for t in run(scenario())}
    assert {"douyin_account_status", "douyin_list_chats", "douyin_list_messages",
            "douyin_get_diagnostics"} <= set(listed)
    assert listed["douyin_list_messages"].annotations.read_only_hint is True
    assert listed["douyin_list_messages"].output_schema["properties"]["ok"]["type"] == "boolean"


# ---------------------------------------------------------- fake-page mode
def test_fake_page_mode_banner_and_adapter(tmp_path, channel):
    fake = Settings(token=TOKEN, data_dir=str(tmp_path / "d"), chat_url="http://127.0.0.1:9/chat")
    assert instructions(fake).startswith(FAKE_PAGE_BANNER)
    real = Settings(token=TOKEN, data_dir=str(tmp_path / "d"))
    assert not instructions(real).startswith("FAKE")
    service = Service(fake, channel)
    env = run(call(create_app(service), "douyin_account_status"))
    assert env["meta"]["adapter"] == "simulator"


@pytest.mark.parametrize("chat_url, fake", [
    ("https://www.douyin.com/chat?isPopup=1", False),
    ("https://www.douyin.com/chat", False),
    ("https://www.douyin.com/user/self", False),
    ("https://www.douyin.com:8443/chat", False),
    ("https://WWW.DOUYIN.COM/chat", False),
    ("https://douyin.com/chat", True),
    ("https://creator.douyin.com/creator-micro/data/following/chat", True),
    ("http://127.0.0.1:8765/chat?isPopup=1", True),
    ("http://fakepage:8765/chat?isPopup=1", True),
], ids=["real", "bare_path", "other_path", "other_port", "upper_case", "apex", "creator", "loopback", "sidecar"])
def test_fake_page_mode_is_any_host_but_www_douyin_com(tmp_path, chat_url, fake):
    """douyin-mcp.md, Configuration: "Any other host is fake-page mode" -- the
    host decides, not the port or the path."""
    assert Settings(token=TOKEN, data_dir=str(tmp_path), chat_url=chat_url).fake_page_mode is fake


# ------------------------------------------------------------ diagnostics
def test_diagnostics_add_page_history_browser_and_selector_health(service, channel):
    channel.set(state="logged_out")
    service.sink.on_page_state("logged_out", "login dialog", 1_700_000_000_000)
    env = run(call(create_app(service), "douyin_get_diagnostics", {"sections": ["account"]}))
    data = env["data"]
    assert data["account"]["state"] == "logged_out" and data["jobs"] is None
    assert data["page_history"][-1]["state"] == "logged_out"
    assert data["browser"]["process"] == "running" and data["browser"]["restart_count"] == 0
    assert data["selector_health"] == {"checked_at": None, "status": "unknown", "failing": []}


# ----------------------------------------------------- a real HTTP server
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_uvicorn_serves_the_app_on_loopback(tmp_path, channel):
    import httpx2
    import uvicorn

    port = free_port()
    settings = Settings(token=TOKEN, data_dir=str(tmp_path / "d"), port=port)
    server = uvicorn.Server(uvicorn.Config(create_app(Service(settings, channel)), host="127.0.0.1", port=port,
                                          log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        base = f"http://127.0.0.1:{port}"
        assert httpx2.get(f"{base}/healthz").status_code == 200
        assert httpx2.post(f"{base}/mcp", json={}).status_code == 401
        assert channel.started
    finally:
        server.should_exit = True
        thread.join(10)
    assert channel.stopped


def test_a_token_that_is_not_ascii_refuses_to_start(tmp_path):
    with pytest.raises(ConfigError, match="DOUYIN4U_MCP_TOKEN"):
        load_settings({"DOUYIN4U_MCP_TOKEN": "tökén", "DOUYIN4U_DATA_DIR": str(tmp_path)})


def test_the_gate_passes_only_lifespan_and_closes_a_websocket(service):
    app = create_app(service, manage_lifecycle=False)
    reached, sent = [], []

    async def inner(scope, receive, send):
        reached.append(scope["type"])

    app.app = inner  # what the gate hands a request to

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message["type"])

    async def scenario():
        await app({"type": "websocket", "path": "/mcp", "headers": [], "query_string": b""}, receive, send)
        await app({"type": "lifespan"}, receive, send)

    asyncio.run(scenario())
    assert reached == ["lifespan"]  # no token, never routed
    assert sent == ["websocket.close"]


def test_an_internal_error_is_logged_with_the_trace_id_it_returns(service, caplog):
    from starlette.routing import Route

    async def boom(request):
        raise RuntimeError("unexpected")

    app = create_app(service, extra_routes=[Route("/v1/boom", boom)], manage_lifecycle=False)

    async def scenario():
        import httpx2

        # As a server would: the 500 is answered, and the app's re-raise is not the client's.
        transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
        async with running(app), httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1:8080",
                                                    headers={"Authorization": f"Bearer {TOKEN}"}) as hc:
            return await hc.get("/v1/boom")

    response = asyncio.run(scenario())
    assert response.status_code == 500 and response.json()["error"]["code"] == "INTERNAL_ERROR"
    trace = response.json()["meta"]["trace_id"]
    assert any(trace in r.getMessage() for r in caplog.records)
