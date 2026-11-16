# encoding:utf-8

"""douyin_fetch_media and the media download (S21). No network: every CDN
answer is a generated vector handed to the service's fetch function.

Clauses proven here (douyin-mcp.md, douyin_fetch_media):
- each variant's URL returns nonce(12) || ciphertext || tag(16), AES-256-GCM
  keyed by resource_url.skey read as hex; the original is the JPEG of exactly
  data_size bytes, large and thumbnail are WebP;
- the GCM tag is verified and undecrypted bytes are never returned: a
  flipped tag is MEDIA_VERIFICATION_FAILED;
- a URL that no longer answers is MEDIA_EXPIRED; 15 s, then OPERATION_TIMEOUT;
- only https on .douyinpic.com is fetched -- in fake-page mode the fake
  page's own host:port too, over http -- no redirect is followed (check
  "source"), no more is read than the image can be (check "size"), and a
  body shorter than nonce and tag is check "incomplete";
- data is {media_id, variant, image: ImageRef}, the image attached inline
  under the usual rule; ImageRef.download is the media route, which fetches
  and decrypts per request; DownloadRef.required_scope is null.
"""

import asyncio
import base64
import hashlib
import http.server
import io
import os
import threading
import time

import pytest

pytest.importorskip("mcp")
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402
from PIL import Image  # noqa: E402

from conftest import envelope_of, http_client, mcp_client, running  # noqa: E402
from douyin4u.service import media as media_module  # noqa: E402
from douyin4u.service.app import Service, ToolCtx, create_app  # noqa: E402
from douyin4u.service.config import Settings  # noqa: E402
from douyin4u.service.errors import ServiceError  # noqa: E402
from douyin4u.service.port import PageImage, PageMessage  # noqa: E402
from douyin4u.service.tools import FetchMediaInput, fetch_media  # noqa: E402

FAN = "MS4wLjABAAAA-fan-one"


def picture(fmt: str, size=(8, 6)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, format=fmt)
    return buf.getvalue()


def seal(plain: bytes, key: bytes) -> bytes:
    """What the CDN serves: nonce || ciphertext || tag."""
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, plain, None)


class CDN:
    """The fetch function: URL -> bytes, or a FetchError, or a slow answer."""

    def __init__(self):
        self.answers = {}
        self.delay = 0.0
        self.calls = []
        self.caps = []

    def __call__(self, url, timeout_s, max_bytes=None):
        self.calls.append(url)
        self.caps.append(max_bytes)
        if self.delay:
            time.sleep(self.delay)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def cdn():
    return CDN()


@pytest.fixture
def service(settings, channel, cdn):
    svc = Service(settings, channel, fetch=cdn)
    yield svc
    svc.store.close()


@pytest.fixture
def image_message(service, cdn):
    """An image message whose three variants the CDN serves, encrypted."""
    key = os.urandom(32)
    original, large, thumb = picture("JPEG", (40, 30)), picture("WEBP", (20, 15)), picture("WEBP", (8, 6))
    urls = {v: f"https://p3-sign.douyinpic.com/{v}" for v in ("original", "large", "thumbnail")}
    cdn.answers.update({urls["original"]: seal(original, key), urls["large"]: seal(large, key),
                        urls["thumbnail"]: seal(thumb, key)})
    msg = PageMessage(server_id="img1", seq=1, is_self=False, type="image", raw_type=27,
                      image=PageImage(skey=key.hex(), urls=urls, data_size=len(original)))
    (row,) = service.store.on_messages(FAN, [msg], position=1)
    return {"media_id": row["media_id"], "urls": urls, "key": key, "original": original, "large": large}


def fetch(service, **args):
    return asyncio.run(fetch_media(FetchMediaInput(**args), ToolCtx(service, "default")))


def fetch_error(service, **args) -> ServiceError:
    with pytest.raises(ServiceError) as err:
        fetch(service, **args)
    return err.value


# ------------------------------------------------------------- the vectors
def test_a_known_vector_decrypts_with_the_hex_key():
    key = bytes(range(32))
    nonce = bytes(range(12))
    plain = b"\xff\xd8\xff" + b"douyin4u" * 4
    blob = nonce + AESGCM(key).encrypt(nonce, plain, None)
    assert len(blob) == 12 + len(plain) + 16
    assert media_module.decrypt(blob, key.hex()) == plain


def test_the_original_is_the_jpeg_of_exactly_data_size_bytes(service, image_message):
    out = fetch(service, media_id=image_message["media_id"], variant="original", inline="never")
    image = out.data["image"]
    assert image["mime_type"] == "image/jpeg" and (image["width"], image["height"]) == (40, 30)
    assert image["size_bytes"] == len(image_message["original"])
    assert image["sha256"] == hashlib.sha256(image_message["original"]).hexdigest()


def test_large_is_the_default_and_is_webp(service, image_message):
    out = fetch(service, media_id=image_message["media_id"])
    assert out.data["variant"] == "large" and out.data["image"]["mime_type"] == "image/webp"
    (block,) = out.images
    assert base64.b64decode(block.data) == image_message["large"] and block.mime_type == "image/webp"
    assert out.data["image"]["inline"] is True and out.data["image"]["inline_omitted_reason"] is None


def test_a_flipped_tag_is_media_verification_failed(service, cdn, image_message):
    url = image_message["urls"]["large"]
    blob = bytearray(cdn.answers[url])
    blob[-1] ^= 0x01
    cdn.answers[url] = bytes(blob)
    error = fetch_error(service, media_id=image_message["media_id"])
    assert error.code == "MEDIA_VERIFICATION_FAILED" and error.details == {"check": "hash"}


def test_an_original_of_another_size_is_media_verification_failed(service, cdn, image_message):
    url = image_message["urls"]["original"]
    cdn.answers[url] = seal(image_message["original"] + b"\x00", image_message["key"])
    error = fetch_error(service, media_id=image_message["media_id"], variant="original")
    assert error.details == {"check": "size"}


def test_plaintext_that_is_not_an_image_is_never_returned(service, cdn, image_message):
    cdn.answers[image_message["urls"]["large"]] = seal(b"not an image at all", image_message["key"])
    assert fetch_error(service, media_id=image_message["media_id"]).details == {"check": "content_type"}


def test_a_404_is_media_expired(service, cdn, image_message):
    cdn.answers[image_message["urls"]["large"]] = media_module.FetchError(404)
    error = fetch_error(service, media_id=image_message["media_id"])
    assert error.code == "MEDIA_EXPIRED" and error.details == {"variant": "large"}


class _Origin(http.server.BaseHTTPRequestHandler):
    """A loopback stand-in for the CDN, or for the fake page serving its own
    test images: an image, 404, a redirect, an oversized or dripping body."""

    hits = []
    image = b""

    def do_GET(self):
        _Origin.hits.append(self.path)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.end_headers()
        elif self.path == "/image":
            self.send_response(200)
            self.send_header("Content-Length", str(len(_Origin.image)))
            self.end_headers()
            self.wfile.write(_Origin.image)
        elif self.path == "/big":
            self.send_response(200)
            self.end_headers()  # no Content-Length: only the read can stop it
            try:
                for _ in range(9):
                    self.wfile.write(b"\0" * (1 << 20))
            except OSError:
                pass  # the client stopped reading at its cap
        elif self.path == "/drip":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(30):  # a byte every 0.1 s: no single read ever times out
                    self.wfile.write(b"\0")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass  # the client hung up
        elif self.path == "/short":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"\0" * 10)  # and the connection closes
        elif self.path == "/elsewhere":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"reached")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def loopback():
    """A loopback server; its base URL."""
    _Origin.hits = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Origin)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()




def test_the_real_fetch_reports_an_http_404(loopback):
    with pytest.raises(media_module.FetchError) as err:
        media_module.http_fetch(f"{loopback}/gone", 2.0)
    assert err.value.status == 404


# ----------------------------------------- where a fetch may go, and how much
REFUSED_SOURCES = ["file:///etc/passwd", "http://p3-sign.douyinpic.com/x", "https://127.0.0.1:9222/json",
                   "https://169.254.169.254/latest/meta-data", "https://p3-sign.douyinpic.com.evil.example/x",
                   "https://douyinpic.com.evil.example/x", "https://evil.example/x?h=.douyinpic.com",
                   "ftp://p3-sign.douyinpic.com/x", "https://[::1/x"]


@pytest.mark.parametrize("url", REFUSED_SOURCES)
def test_only_https_on_douyins_image_cdn_is_ever_fetched(service, cdn, image_message, url):
    cdn.answers[url] = cdn.answers[image_message["urls"]["large"]]  # it would decrypt, were it fetched
    image = PageImage(skey=image_message["key"].hex(), urls={"large": url})
    (row,) = service.store.on_messages(FAN, [PageMessage(server_id="evil", seq=2, is_self=False, type="image",
                                                         image=image)], 2)
    error = fetch_error(service, media_id=row["media_id"])
    assert error.code == "MEDIA_VERIFICATION_FAILED" and error.details == {"check": "source"}
    assert cdn.calls == []  # never opened


def test_the_real_fetch_never_opens_a_file_url(tmp_path):
    secret = tmp_path / "secret"
    secret.write_bytes(b"x" * 64)
    with pytest.raises(ServiceError) as err:
        media_module.http_fetch(f"file://{secret}", 1.0)
    assert err.value.code == "MEDIA_VERIFICATION_FAILED" and err.value.details == {"check": "source"}


def test_the_real_fetch_refuses_a_redirect(loopback):
    with pytest.raises(ServiceError) as err:
        media_module.http_fetch(f"{loopback}/redirect", 2.0)
    assert err.value.code == "MEDIA_VERIFICATION_FAILED" and err.value.details == {"check": "source"}
    assert _Origin.hits == ["/redirect"]


def test_the_real_fetch_reads_no_more_than_its_cap(loopback):
    with pytest.raises(ServiceError) as err:
        media_module.http_fetch(f"{loopback}/big", 5.0)  # 9 MiB against the 8 MiB default cap
    assert err.value.code == "MEDIA_VERIFICATION_FAILED" and err.value.details == {"check": "size"}


@pytest.mark.parametrize("variant", ["original", "large"])
def test_a_body_over_the_cap_is_media_verification_failed(service, cdn, image_message, variant):
    # The original may be its declared size plus the nonce and tag; any other variant 8 MiB.
    cap = len(image_message["original"]) + 28 if variant == "original" else 8 << 20
    cdn.answers[image_message["urls"][variant]] = b"\0" * (cap + 1)
    error = fetch_error(service, media_id=image_message["media_id"], variant=variant)
    assert error.code == "MEDIA_VERIFICATION_FAILED" and error.details == {"check": "size"}
    assert cdn.caps == [cap]


def test_an_unreachable_cdn_is_retryable_runtime_unavailable(service, cdn, image_message):
    cdn.answers[image_message["urls"]["large"]] = media_module.FetchError(None, "ConnectionRefusedError")
    error = fetch_error(service, media_id=image_message["media_id"])
    assert error.code == "RUNTIME_UNAVAILABLE" and error.retryable is True


def test_the_fetch_has_a_budget_then_operation_timeout(tmp_path, channel, cdn):
    settings = Settings(token="t", data_dir=str(tmp_path / "d"), media_timeout_s=0.2)
    svc = Service(settings, channel, fetch=cdn)
    key = os.urandom(32)
    url = "https://p3-sign.douyinpic.com/slow"
    cdn.answers[url] = seal(picture("WEBP"), key)
    cdn.delay = 1.0
    (row,) = svc.store.on_messages(FAN, [PageMessage(server_id="i", seq=1, is_self=False, type="image",
                                                     image=PageImage(skey=key.hex(), urls={"large": url}))], 1)

    async def scenario():
        started = time.monotonic()
        with pytest.raises(ServiceError) as err:
            await fetch_media(FetchMediaInput(media_id=row["media_id"]), ToolCtx(svc, "default"))
        return err.value, time.monotonic() - started

    error, took = asyncio.run(scenario())
    assert error.code == "OPERATION_TIMEOUT" and error.retryable is True
    assert error.details == {"stage": "fetch", "timeout_ms": 200}
    assert took < 0.9
    svc.store.close()


def test_unknown_media_and_a_missing_variant(service, image_message, cdn):
    assert fetch_error(service, media_id="med_nothing").code == "MEDIA_NOT_FOUND"
    key = os.urandom(32)
    (row,) = service.store.on_messages(FAN, [PageMessage(server_id="i2", seq=2, is_self=False, type="image",
                                                         image=PageImage(skey=key.hex(), urls={}))], 2)
    error = fetch_error(service, media_id=row["media_id"], variant="thumbnail")
    assert error.code == "VARIANT_NOT_AVAILABLE" and error.details == {"variant": "thumbnail", "kind": "image"}


def test_nothing_is_fetched_until_asked_and_nothing_is_stored(service, cdn, image_message, settings):
    assert cdn.calls == []
    fetch(service, media_id=image_message["media_id"])
    fetch(service, media_id=image_message["media_id"])
    assert len(cdn.calls) == 2  # per request, never cached
    stored = [f for _, _, files in os.walk(settings.data_dir) for f in files if not f.startswith("index.sqlite3")]
    assert stored == []


def test_inline_never_and_too_large(service, image_message, tmp_path, channel, cdn):
    out = fetch(service, media_id=image_message["media_id"], inline="never")
    assert out.images == [] and out.data["image"]["inline_omitted_reason"] == "not_requested"
    small = Service(Settings(token="t", data_dir=str(tmp_path / "s"), inline_image_max_bytes=10), channel, fetch=cdn)
    image = PageImage(skey=image_message["key"].hex(), urls=image_message["urls"])
    (row,) = small.store.on_messages(FAN, [PageMessage(server_id="img1", seq=1, is_self=False, type="image",
                                                       image=image)], 1)
    out = fetch(small, media_id=row["media_id"])
    assert out.images == [] and out.data["image"]["inline_omitted_reason"] == "too_large"
    small.store.close()


def test_the_download_ref_names_the_media_route(service, image_message):
    download = fetch(service, media_id=image_message["media_id"]).data["image"]["download"]
    assert download == {"method": "GET", "auth": "bearer", "required_scope": None, "expires_at": None, "url": None,
                        "path": f"/v1/accounts/default/media/{image_message['media_id']}/content?variant=large"}


# ------------------------------------------------------ over MCP and HTTP
def test_fetch_media_over_mcp_attaches_the_image_after_the_envelope(service, image_message):
    app = create_app(service)

    async def scenario():
        async with running(app), mcp_client(app) as client:
            return await client.call_tool("douyin_fetch_media", {"media_id": image_message["media_id"]})

    result = asyncio.run(scenario())
    env = envelope_of(result)
    assert env["ok"] is True and env["data"]["image"]["inline"] is True
    assert result.content[1].type == "image"
    assert base64.b64decode(result.content[1].data) == image_message["large"]


def test_the_media_route_fetches_and_decrypts_per_request(service, image_message):
    app = create_app(service)
    path = f"/v1/accounts/default/media/{image_message['media_id']}/content"

    async def scenario():
        async with running(app), http_client(app) as hc:
            return (await hc.get(path, params={"variant": "original"}), await hc.head(path),
                    await hc.get(path, params={"variant": "huge"}),
                    await hc.get("/v1/accounts/default/media/not-an-id/content"),
                    await hc.get(f"/v1/accounts/other/media/{image_message['media_id']}/content"))

    got, head, bad_variant, bad_id, other = asyncio.run(scenario())
    assert got.status_code == 200 and got.content == image_message["original"]
    assert got.headers["content-type"] == "image/jpeg"
    assert got.headers["x-heron-sha256"] == hashlib.sha256(image_message["original"]).hexdigest()
    assert got.headers["cache-control"] == "private, no-store"
    assert head.status_code == 200 and head.content == b""
    assert head.headers["content-length"] == str(len(image_message["original"]))
    assert bad_variant.status_code == 400 and bad_variant.json()["error"]["code"] == "INVALID_ARGUMENT"
    assert bad_id.status_code == 400
    assert other.status_code == 404 and other.json()["error"]["code"] == "ACCOUNT_NOT_FOUND"


def test_the_media_route_answers_an_expired_url_with_410(service, cdn, image_message):
    cdn.answers[image_message["urls"]["original"]] = media_module.FetchError(403)
    app = create_app(service)

    async def scenario():
        async with running(app), http_client(app) as hc:
            return await hc.get(f"/v1/accounts/default/media/{image_message['media_id']}/content")

    response = asyncio.run(scenario())
    assert response.status_code == 410 and response.json()["error"]["code"] == "MEDIA_EXPIRED"
    assert response.json()["meta"]["operation"] == "GET /v1/accounts/{account_id}/media/{media_id}/content"


# --------------------------------------------- the fetch's threads and budget
def test_the_real_fetch_has_one_budget_for_the_whole_body(loopback):
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        media_module.http_fetch(f"{loopback}/drip", 0.5)  # 30 bytes over 3 s
    assert time.monotonic() - started < 1.5


def test_a_timed_out_fetch_holds_its_worker_and_a_call_past_the_pool_is_refused(tmp_path, channel, monkeypatch):
    monkeypatch.setattr(media_module, "FETCH_WORKERS", 2, raising=False)
    release, calls = threading.Event(), []

    def hung(url, timeout_s, max_bytes=None):
        calls.append(url)
        release.wait(10)
        raise media_module.FetchError(None, "ConnectionResetError")

    svc = Service(Settings(token="t", data_dir=str(tmp_path / "d"), media_timeout_s=0.2), channel, fetch=hung)
    image = PageImage(skey="00" * 32, urls={"large": "https://p3-sign.douyinpic.com/hung"})
    (row,) = svc.store.on_messages(FAN, [PageMessage(server_id="i", seq=1, is_self=False, type="image",
                                                     image=image)], 1)

    async def calls_of(n):
        out = []
        for _ in range(n):
            with pytest.raises(ServiceError) as err:
                await svc.media.get(row["media_id"], "large")
            out.append((err.value.code, err.value.details.get("reason_code")))
        return out

    try:
        # Two calls time out and keep their threads; the third is refused at once, no thread started.
        assert asyncio.run(calls_of(3)) == [("OPERATION_TIMEOUT", None)] * 2 + [
            ("RUNTIME_UNAVAILABLE", "workers_busy")]
        assert len(calls) == 2
        release.set()  # the hung fetches end and give their threads back
        time.sleep(0.2)
        assert asyncio.run(calls_of(1)) == [("RUNTIME_UNAVAILABLE", "network_error")]
    finally:
        release.set()
        svc.store.close()


# ------------------------------------------- fake-page mode: the page's own images
def fake_page_service(tmp_path, channel, chat_url):
    """A service in fake-page mode (the chat URL is not Douyin's), with the real fetch."""
    settings = Settings(token="t", data_dir=str(tmp_path / "fake"), chat_url=chat_url, media_timeout_s=3.0)
    assert settings.fake_page_mode
    return Service(settings, channel)


def image_at(svc, url, key):
    image = PageImage(skey=key.hex(), urls={"large": url})
    (row,) = svc.store.on_messages(FAN, [PageMessage(server_id=url, seq=1, is_self=False, type="image",
                                                     image=image)], 1)
    return row["media_id"]


def test_in_fake_page_mode_the_pages_own_origin_serves_images_over_http(tmp_path, channel, loopback):
    key = os.urandom(32)
    _Origin.image = seal(picture("WEBP"), key)
    svc = fake_page_service(tmp_path, channel, f"{loopback}/chat?isPopup=1")
    try:
        out = fetch(svc, media_id=image_at(svc, f"{loopback}/image", key), inline="never")
        assert out.data["image"]["mime_type"] == "image/webp"
    finally:
        svc.store.close()


def test_in_fake_page_mode_the_cap_still_holds(tmp_path, channel, loopback):
    svc = fake_page_service(tmp_path, channel, f"{loopback}/chat")
    try:
        error = fetch_error(svc, media_id=image_at(svc, f"{loopback}/big", os.urandom(32)))
        assert error.code == "MEDIA_VERIFICATION_FAILED" and error.details == {"check": "size"}
    finally:
        svc.store.close()


FAKE_PAGE = "http://127.0.0.1:8765/chat?isPopup=1"


@pytest.mark.parametrize("url, fake_page, allowed", [
    ("https://p3-sign.douyinpic.com/x", None, True),
    ("https://p3-sign.douyinpic.com/x", FAKE_PAGE, True),
    ("http://127.0.0.1:8765/image", FAKE_PAGE, True),
    ("https://127.0.0.1:8765/image", FAKE_PAGE, True),
    ("http://127.0.0.1/image", "http://127.0.0.1:80/chat", True),
    ("http://127.0.0.1:8765/image", None, False),
    ("http://127.0.0.1:9222/json", FAKE_PAGE, False),
    ("http://localhost:8765/image", FAKE_PAGE, False),
    ("http://p3-sign.douyinpic.com/x", FAKE_PAGE, False),
    ("file:///etc/passwd", FAKE_PAGE, False),
], ids=["cdn", "cdn_in_fake_mode", "fake_page_http", "fake_page_https", "default_port", "fake_origin_in_real_mode",
        "other_port", "other_host_name", "cdn_over_http", "file"])
def test_the_source_rule_in_both_modes(url, fake_page, allowed):
    assert media_module.allowed_source(url, fake_page) is allowed


def test_in_fake_page_mode_a_redirect_is_still_refused(tmp_path, channel, loopback):
    svc = fake_page_service(tmp_path, channel, f"{loopback}/chat")
    try:
        error = fetch_error(svc, media_id=image_at(svc, f"{loopback}/redirect", os.urandom(32)))
        assert error.details == {"check": "source"} and _Origin.hits == ["/redirect"]
    finally:
        svc.store.close()


def test_with_the_real_chat_url_a_loopback_image_is_never_opened(tmp_path, channel, loopback):
    svc = Service(Settings(token="t", data_dir=str(tmp_path / "real")), channel)  # the real fetch
    try:
        assert not svc.settings.fake_page_mode
        error = fetch_error(svc, media_id=image_at(svc, f"{loopback}/image", os.urandom(32)))
        assert error.details == {"check": "source"} and _Origin.hits == []
    finally:
        svc.store.close()


def test_a_body_shorter_than_nonce_and_tag_is_incomplete(service, cdn, image_message):
    cdn.answers[image_message["urls"]["large"]] = b"\0" * 27
    error = fetch_error(service, media_id=image_message["media_id"])
    assert error.code == "MEDIA_VERIFICATION_FAILED" and error.details == {"check": "incomplete"}


@pytest.mark.xfail(strict=True, reason="F-20(c): a body cut short escapes the fetch")
def test_a_body_cut_short_is_a_network_failure(loopback):
    with pytest.raises(media_module.FetchError) as err:
        media_module.http_fetch(f"{loopback}/short", 2.0)
    assert err.value.status is None
