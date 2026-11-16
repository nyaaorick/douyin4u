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
- data is {media_id, variant, image: ImageRef}, the image attached inline
  under the usual rule; ImageRef.download is the media route, which fetches
  and decrypts per request; DownloadRef.required_scope is null.
"""

import asyncio
import base64
import hashlib
import io
import os
import time
import urllib.error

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

    def __call__(self, url, timeout_s):
        self.calls.append(url)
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
    urls = {v: f"https://p3-sign.cdn.invalid/{v}" for v in ("original", "large", "thumbnail")}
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


def test_the_real_fetch_reports_an_http_404(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(media_module.urllib.request, "urlopen", refuse)
    with pytest.raises(media_module.FetchError) as err:
        media_module.http_fetch("https://p3-sign.cdn.invalid/x", 1.0)
    assert err.value.status == 404


def test_an_unreachable_cdn_is_retryable_runtime_unavailable(service, cdn, image_message):
    cdn.answers[image_message["urls"]["large"]] = media_module.FetchError(None, "ConnectionRefusedError")
    error = fetch_error(service, media_id=image_message["media_id"])
    assert error.code == "RUNTIME_UNAVAILABLE" and error.retryable is True


def test_the_fetch_has_a_budget_then_operation_timeout(tmp_path, channel, cdn):
    settings = Settings(token="t", data_dir=str(tmp_path / "d"), media_timeout_s=0.2)
    svc = Service(settings, channel, fetch=cdn)
    key = os.urandom(32)
    url = "https://p3-sign.cdn.invalid/slow"
    cdn.answers[url] = seal(picture("WEBP"), key)
    cdn.delay = 1.0
    (row,) = svc.store.on_messages(FAN, [PageMessage(server_id="i", seq=1, is_self=False, type="image",
                                                     image=PageImage(skey=key.hex(), urls={"large": url}))], 1)

    async def scenario():
        # Timed inside the loop: asyncio.run itself waits for the abandoned
        # fetch thread on its way out, a server's loop does not.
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
