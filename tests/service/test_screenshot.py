# encoding:utf-8

"""douyin_get_screenshot (S22) with a fake display grabber.

Clauses proven here (douyin-mcp.md, douyin_get_screenshot):
- input {account_id?, inline?, retain?}; data is wechat-heron's desktop
  capture: {capture, image, clipped: false, occlusion: "not_checked"}, PNG,
  capture.kind "screenshot", window and region null, display and screen set;
- the grab is the X display on a thread of its own, never the page thread:
  it answers while a send is typing and in every page state, Chrome gone
  included;
- display down: RUNTIME_UNAVAILABLE, component "display";
- the capture download route serves the stored PNG until it expires.
"""

import asyncio
import base64
import hashlib
import io
import threading
import time

import pytest

pytest.importorskip("mcp")
from PIL import Image  # noqa: E402

from conftest import envelope_of, http_client, mcp_client, running  # noqa: E402
from douyin4u.service.app import Service, ToolCtx, create_app  # noqa: E402
from douyin4u.service.clock import now_ms  # noqa: E402
from douyin4u.service.config import Settings  # noqa: E402
from douyin4u.service.errors import ServiceError  # noqa: E402
from douyin4u.service.port import RosterRow  # noqa: E402
from douyin4u.service.tools import ScreenshotInput, SendTextInput, screenshot, send_text  # noqa: E402
from fake_channel import lines_outcome  # noqa: E402

FAN = "MS4wLjABAAAA-fan-one"


class Grabber:
    """Stands in for ImageGrab.grab(xdisplay=...): a solid 64x48 screen."""

    def __init__(self):
        self.displays = []
        self.threads = []
        self.error = None
        self.delay = 0.0

    def __call__(self, display):
        self.displays.append(display)
        self.threads.append(threading.current_thread().name)
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return Image.new("RGB", (64, 48), (10, 20, 30))


class Clock:
    def __init__(self):
        self.offset = 0

    def __call__(self):
        return now_ms() + self.offset


@pytest.fixture
def grabber():
    return Grabber()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(settings, channel, grabber, clock):
    svc = Service(settings, channel, grab=grabber, clock=clock)
    yield svc
    svc.store.close()


def shoot(service, **args):
    return asyncio.run(screenshot(ScreenshotInput(**args), ToolCtx(service, "default")))


def test_the_screenshot_is_the_whole_display_as_png(service, grabber):
    out = shoot(service)
    data = out.data
    assert data["clipped"] is False and data["occlusion"] == "not_checked"
    capture, image = data["capture"], data["image"]
    assert capture["kind"] == "screenshot" and capture["reason"] == "on_demand"
    assert capture["window"] is None and capture["region"] is None and capture["atomic"] is False
    assert capture["display"] == ":99" and capture["screen"] == {"width": 64, "height": 48}
    assert capture["retention"] == "ephemeral" and capture["account_state"] == "ready"
    assert capture["adapter"] == "browser" and capture["capture_id"].startswith("cap_")
    assert image["mime_type"] == "image/png" and (image["width"], image["height"]) == (64, 48)
    assert image["download"]["path"] == (f"/v1/accounts/default/captures/{capture['capture_id']}"
                                         "/artifacts/screenshot.png")
    assert image["download"]["required_scope"] is None
    (block,) = out.images
    assert block.mime_type == "image/png"
    assert hashlib.sha256(base64.b64decode(block.data)).hexdigest() == image["sha256"]
    assert grabber.displays == [":99"]


def test_the_grab_runs_on_a_worker_thread_not_the_caller(service, grabber):
    shoot(service)
    assert grabber.threads[0] != threading.current_thread().name


def test_it_answers_while_a_send_is_typing(settings, channel, grabber):
    svc = Service(settings, channel, grab=grabber)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    gate = threading.Event()  # the fake page thread is stuck mid-send until this opens
    channel.on_submit = lambda handle: channel.play(handle, lines_outcome(1, ("sent",)), before_finish=gate.wait)
    try:
        job = asyncio.run(send_text(SendTextInput(conversation_id=FAN, request_id="req-typing-1", text="hi",
                                                  wait_ms=0), ToolCtx(svc, "default")))["job"]
        deadline = time.monotonic() + 5
        while svc.store.job(job["job_id"])["state"] != "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert svc.store.job(job["job_id"])["state"] == "running"
        started = time.monotonic()
        out = shoot(svc)
        assert time.monotonic() - started < 2.0
        assert out.data["image"]["width"] == 64
        assert svc.store.job(job["job_id"])["state"] == "running"  # still typing
    finally:
        gate.set()
        svc.stop()
        svc.store.close()


@pytest.mark.parametrize("status", [{"state": "logged_out"}, {"state": "challenge"},
                                    {"thread_running": False}, {"lost": True}],
                         ids=["logged_out", "challenge", "page_thread_stopped", "chrome_gone"])
def test_it_answers_in_every_page_state(service, channel, status):
    channel.set(**status)
    channel.heartbeat = "thread_running" not in status
    out = shoot(service)
    assert out.data["image"]["mime_type"] == "image/png"


def test_display_down_is_runtime_unavailable(service, grabber):
    grabber.error = OSError("X connection failed")
    with pytest.raises(ServiceError) as err:
        shoot(service)
    assert err.value.code == "RUNTIME_UNAVAILABLE" and err.value.details["component"] == "display"


def test_no_display_configured_is_runtime_unavailable(tmp_path, channel, grabber):
    svc = Service(Settings(token="t", data_dir=str(tmp_path / "d")), channel, grab=grabber)
    with pytest.raises(ServiceError) as err:
        shoot(svc)
    assert err.value.code == "RUNTIME_UNAVAILABLE" and err.value.details["component"] == "display"
    assert grabber.displays == []
    svc.store.close()


def test_inline_never_and_retain(service, clock):
    out = shoot(service, inline="never", retain=True)
    assert out.images == [] and out.data["image"]["inline_omitted_reason"] == "not_requested"
    capture = out.data["capture"]
    assert capture["retention"] == "retained" and capture["expires_at"] > shoot(service).data["capture"]["expires_at"]


def test_the_capture_route_serves_the_png_until_it_expires(service, clock):
    out = shoot(service)
    capture_id = out.data["capture"]["capture_id"]
    app = create_app(service)
    path = f"/v1/accounts/default/captures/{capture_id}/artifacts"

    async def scenario():
        async with running(app), http_client(app) as hc:
            got = await hc.get(f"{path}/screenshot.png")
            other = await hc.get(f"{path}/ui_tree.json")
            bad = await hc.get(f"{path}/secrets.txt")
            unknown = await hc.get("/v1/accounts/default/captures/cap_01ARZ3NDEKTSV4RRFFQ69G5FAV/artifacts/"
                                   "screenshot.png")
            clock.offset += 16 * 60 * 1000
            expired = await hc.get(f"{path}/screenshot.png")
            return got, other, bad, unknown, expired

    got, other, bad, unknown, expired = asyncio.run(scenario())
    assert got.status_code == 200 and got.headers["content-type"] == "image/png"
    assert hashlib.sha256(got.content).hexdigest() == out.data["image"]["sha256"]
    assert got.headers["x-heron-capture-id"] == capture_id
    assert other.status_code == 404 and other.json()["error"]["details"]["reason"] == "no_such_artifact"
    assert bad.status_code == 400
    assert unknown.status_code == 404 and unknown.json()["error"]["details"]["reason"] == "unknown"
    assert expired.status_code == 404 and expired.json()["error"]["details"]["reason"] == "expired"


def test_screenshot_over_mcp(service):
    app = create_app(service)

    async def scenario():
        async with running(app), mcp_client(app) as client:
            return await client.call_tool("douyin_get_screenshot", {})

    result = asyncio.run(scenario())
    env = envelope_of(result)
    assert env["ok"] is True and result.content[1].type == "image"


def test_screenshot_over_mcp_without_display_returns_runtime_unavailable(tmp_path, channel, grabber):
    """Native runs without an X display (DOUYIN4U_DISPLAY unset): screenshot
    returns RUNTIME_UNAVAILABLE cleanly while the account stays ready."""
    from conftest import TOKEN

    svc = Service(Settings(token=TOKEN, data_dir=str(tmp_path / "d")), channel, grab=grabber)
    app = create_app(svc)

    async def scenario():
        async with running(app), mcp_client(app) as client:
            shot = await client.call_tool("douyin_get_screenshot", {})
            status = await client.call_tool("douyin_account_status", {})
            return shot, status

    try:
        shot, status = asyncio.run(scenario())
    finally:
        svc.store.close()
    shot_env = envelope_of(shot)
    assert shot_env["ok"] is False
    assert shot_env["error"]["code"] == "RUNTIME_UNAVAILABLE"
    assert shot_env["error"]["details"]["component"] == "display"
    assert grabber.displays == []
    status_env = envelope_of(status)
    assert status_env["ok"] is True
    assert status_env["data"]["state"] == "ready"
    assert status_env["data"]["runtime"]["display"] == "down"
    assert status_env["data"]["readiness"]["inspect"] == {"ready": False, "reason_code": "RUNTIME_UNAVAILABLE"}


def test_hung_grabs_never_starve_a_media_fetch(tmp_path, channel, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from douyin4u.service import capture as capture_module
    from douyin4u.service.port import PageImage, PageMessage
    from douyin4u.service.tools import FetchMediaInput, fetch_media

    monkeypatch.setattr(capture_module, "GRAB_TIMEOUT_S", 0.2)
    release = threading.Event()

    def hung(display):
        release.wait(10)
        return Image.new("RGB", (4, 4))

    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="PNG")
    key, nonce = bytes(32), bytes(12)
    blob = nonce + AESGCM(key).encrypt(nonce, buf.getvalue(), None)
    settings = Settings(token="t", data_dir=str(tmp_path / "d"), display=":99", media_timeout_s=1.0)
    svc = Service(settings, channel, grab=hung, fetch=lambda url, timeout_s, max_bytes=None: blob)
    image = PageImage(skey=key.hex(), urls={"large": "https://p3-sign.douyinpic.com/l"})
    (row,) = svc.store.on_messages(FAN, [PageMessage(server_id="i", seq=1, is_self=False, type="image",
                                                     image=image)], 1)

    async def scenario():
        # A server's loop: one executor of a few threads for everything that uses the default.
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(2))
        try:
            for _ in range(2):
                with pytest.raises(ServiceError):
                    await screenshot(ScreenshotInput(inline="never"), ToolCtx(svc, "default"))
            return await fetch_media(FetchMediaInput(media_id=row["media_id"], inline="never"),
                                     ToolCtx(svc, "default"))
        finally:
            release.set()

    try:
        assert asyncio.run(scenario()).data["image"]["mime_type"] == "image/png"
    finally:
        svc.store.close()


def test_captures_that_expired_while_the_service_was_down_are_pruned_at_start(settings, channel, grabber, clock):
    """A retained capture lives 7 days and is pruned by the next capture: with no further screenshot, a service
    restarted every few days kept its files for good (review 7, G-20)."""
    import json
    import os

    directory = os.path.join(settings.data_dir, "captures")
    os.makedirs(directory)

    def keep(capture_id, expires_ms):
        with open(os.path.join(directory, f"{capture_id}.png"), "wb") as f:
            f.write(b"png")
        with open(os.path.join(directory, f"{capture_id}.json"), "w", encoding="utf-8") as f:
            json.dump({"expires_ms": expires_ms, "sha256": "0" * 64, "width": 1, "height": 1}, f)

    keep("cap_old", clock() - 1)
    keep("cap_live", clock() + 3_600_000)

    svc = Service(settings, channel, grab=grabber, clock=clock)
    try:
        svc.start()
        assert sorted(os.listdir(directory)) == ["cap_live.json", "cap_live.png"]
    finally:
        svc.stop()
        svc.store.close()


def test_a_service_with_no_captures_directory_starts(settings, channel, grabber, clock):
    svc = Service(settings, channel, grab=grabber, clock=clock)
    try:
        svc.start()
    finally:
        svc.stop()
        svc.store.close()
