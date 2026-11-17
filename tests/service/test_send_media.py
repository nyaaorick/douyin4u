# encoding:utf-8

"""The upload route and douyin_send_media (S23), as far as the job and the
route go. The dialog walk is the library's and is not here.

Clauses proven here (douyin-mcp.md, douyin_send_media; wechat-heron
CON-HTTP-UPLOAD):
- the upload route takes the raw body, images only (jpg, png, gif), and
  answers 201 with {upload_id, media_id, ...}; limits and hash checks;
- douyin_send_media is a job like a text send: an image is one message for
  the cap; the file goes to the page side by path; the page's outcomes map
  as the contract's media flow says (「发送失败」: SEND_REJECTED_BY_CLIENT;
  neither in time: OUTCOME_UNKNOWN; a secUid or title mismatch:
  TARGET_VERIFICATION_FAILED); the image that comes back is origin "api".
"""

import asyncio
import hashlib
import io
import os
import time

import pytest

pytest.importorskip("mcp")
from PIL import Image  # noqa: E402

from conftest import http_client, running  # noqa: E402
from douyin4u.service.app import Service, ToolCtx, create_app  # noqa: E402
from douyin4u.service.clock import now_ms  # noqa: E402
from douyin4u.service.errors import ServiceError  # noqa: E402
from douyin4u.service.port import PageImage, PageMessage, RosterRow  # noqa: E402
from douyin4u.service.tools import SendMediaInput, send_media  # noqa: E402
from fake_channel import lines_outcome  # noqa: E402

FAN = "MS4wLjABAAAA-fan-one"
_ids = iter(range(10_000))


def png(color=(1, 2, 3)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def service(settings, channel):
    svc = Service(settings, channel)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    yield svc
    svc.stop()
    svc.store.close()


def upload(service, body, **headers):
    app = create_app(service, manage_lifecycle=False)  # the fixture owns the service
    sent = {"Content-Type": "image/png", "X-Heron-Filename": "%E5%9B%BE.png", **headers}

    async def scenario():
        async with running(app), http_client(app) as hc:
            return await hc.post("/v1/accounts/default/uploads", content=body, headers=sent)

    return asyncio.run(scenario())


def uploaded(service, color=(1, 2, 3)) -> str:
    response = upload(service, png(color))
    assert response.status_code == 201, response.text
    return response.json()["data"]["media_id"]


def send(service, media_id, **kw):
    args = dict(conversation_id=FAN, request_id=f"req-media-{next(_ids):04d}", media_id=media_id, wait_ms=0)
    args.update(kw)
    return asyncio.run(send_media(SendMediaInput(**args), ToolCtx(service, "default")))


def wait_for(service, job_id, *states):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = service.store.job(job_id)
        if job["state"] in states:
            return job
        time.sleep(0.02)
    raise AssertionError(service.store.job(job_id)["state"])


@pytest.mark.xfail(strict=True, reason="G-03: an image to a conversation the index has not read up to date is taken")
def test_an_image_to_a_conversation_with_messages_past_its_position_is_refused(service):
    media_id = uploaded(service)
    service.sink.on_messages(FAN, [], position=61)
    service.sink.on_roster([RosterRow(FAN, "Fan One", last_seq=62)])

    with pytest.raises(ServiceError) as err:
        send(service, media_id)

    assert err.value.code == "TARGET_UNVERIFIABLE" and err.value.retryable is True
    assert err.value.details == {"conversation_id": FAN, "reason": "unread_messages"}


# ------------------------------------------------------------------ upload
def test_an_image_upload_is_201_with_its_media_id(service):
    body = png()
    response = upload(service, body)
    assert response.status_code == 201
    data = response.json()["data"]
    assert data["media_id"].startswith("med_") and data["upload_id"].startswith("upl_")
    assert data["kind"] == "image" and data["mime_type"] == "image/png" and data["filename"] == "图.png"
    assert data["size_bytes"] == len(body) and data["sha256"] == hashlib.sha256(body).hexdigest()
    assert data["deduplicated_blob"] is False
    assert upload(service, body).json()["data"]["deduplicated_blob"] is True


@pytest.mark.parametrize("body, headers, status, code", [
    (b"%PDF-1.4 not an image", {}, 415, "UNSUPPORTED_MEDIA"),
    (None, {"X-Heron-Kind": "file"}, 415, "UNSUPPORTED_MEDIA"),
    (None, {"X-Heron-SHA256": "0" * 64}, 422, "UPLOAD_HASH_MISMATCH"),
    (None, {"X-Heron-Filename": "a%2Fb.png"}, 400, "INVALID_ARGUMENT"),
    (None, {"X-Heron-Filename": ""}, 400, "INVALID_ARGUMENT"),
], ids=["not_an_image", "kind_file", "hash_mismatch", "slash_in_name", "no_name"])
def test_upload_refusals(service, body, headers, status, code):
    response = upload(service, png() if body is None else body, **headers)
    assert response.status_code == status and response.json()["error"]["code"] == code


def test_an_upload_over_the_limit_is_413(tmp_path, channel):
    from douyin4u.service.config import Settings

    svc = Service(Settings(token="test-token-not-a-secret", data_dir=str(tmp_path / "d"), max_upload_bytes=10),
                  channel)
    response = upload(svc, png())
    assert response.status_code == 413 and response.json()["error"]["details"] == {"max_bytes": 10}
    svc.store.close()


def test_an_upload_needs_the_token(service):
    app = create_app(service)

    async def scenario():
        async with running(app), http_client(app, token=None) as hc:
            return await hc.post("/v1/accounts/default/uploads", content=png(),
                                 headers={"X-Heron-Filename": "a.png"})

    assert asyncio.run(scenario()).status_code == 401


# --------------------------------------------------------------- the job
def test_an_image_send_is_a_job_handed_over_by_path(service, channel):
    channel.on_submit = lambda h: channel.play(h, lines_outcome(1, ("sent",)))
    media_id = uploaded(service)
    job = send(service, media_id)["job"]
    assert job["type"] == "send_media" and job["media_id"] == media_id
    done = wait_for(service, job["job_id"], "locally_confirmed")
    (handle,) = channel.submitted
    assert handle.image_path.endswith(".png") and handle.conversation_id == FAN
    assert done["result"]["method_used"] == "file_input" and done["result"]["lines_total"] == 1
    # The image comes back as the account's own type-27 message: the API's.
    image = PageMessage(server_id="img-own", seq=1, is_self=True, type="image", raw_type=27,
                        image=PageImage(skey="00" * 32, urls={}), created_at_ms=None)
    service.sink.on_messages(FAN, [image], position=1)
    assert service.store.messages_after(0, limit=5)[0]["origin"] == "api"


@pytest.mark.parametrize("line, state, code", [
    (("rejected",), "failed", "SEND_REJECTED_BY_CLIENT"),
    (("unconfirmed",), "unknown", "OUTCOME_UNKNOWN"),
    (("not_sent", "target_mismatch"), "failed", "TARGET_VERIFICATION_FAILED"),
], ids=["send_failed_marker", "no_server_id_in_time", "secuid_or_title_mismatch"])
def test_the_media_flow_outcomes(service, channel, line, state, code):
    channel.on_submit = lambda h: channel.play(h, lines_outcome(1, line))
    job = send(service, uploaded(service))["job"]
    assert wait_for(service, job["job_id"], state)["error"]["code"] == code


def test_only_an_uploaded_image_can_be_sent(service):
    with pytest.raises(ServiceError) as err:
        send(service, "med_01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert err.value.code == "MEDIA_NOT_FOUND"
    (row,) = service.store.on_messages(FAN, [PageMessage(server_id="in", seq=1, is_self=False, type="image",
                                                         image=PageImage(skey="00" * 32, urls={}))], 1)
    with pytest.raises(ServiceError) as err:
        send(service, row["media_id"])
    assert err.value.code == "UNSUPPORTED_MEDIA" and err.value.details["reason"] == "not_an_upload"


def test_an_image_counts_one_against_the_cap(tmp_path, channel):
    from douyin4u.service.config import Settings

    svc = Service(Settings(token="test-token-not-a-secret", data_dir=str(tmp_path / "d"), max_sends_per_hour=1,
                           max_sends_per_day=10), channel)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    channel.set(state="loading")
    svc.start()
    try:
        send(svc, uploaded(svc, (9, 9, 9)))
        with pytest.raises(ServiceError) as err:
            send(svc, uploaded(svc, (8, 8, 8)))
        assert err.value.details == {"reason": "send_cap", "window": "hour", "limit": 1}
    finally:
        svc.stop()
        svc.store.close()


def test_the_same_request_id_is_the_same_image_job(service, channel):
    channel.set(state="loading")
    media_id = uploaded(service)
    first = send(service, media_id, request_id="req-media-same")
    again = send(service, media_id, request_id="req-media-same")
    assert again["deduplicated"] is True and again["job"]["job_id"] == first["job"]["job_id"]


# ------------------------------------------------- what an upload must be
def test_an_upload_that_only_starts_like_a_jpeg_is_refused_and_not_kept(service, settings):
    fake = b"\xff\xd8\xff" + b"<html><script>not a jpeg</script>" * 10
    response = upload(service, fake, **{"Content-Type": "image/jpeg", "X-Heron-Filename": "x.jpg"})
    assert response.status_code == 415 and response.json()["error"]["code"] == "UNSUPPORTED_MEDIA"
    assert not os.path.exists(os.path.join(settings.data_dir, "uploads")) or \
        os.listdir(os.path.join(settings.data_dir, "uploads")) == []


def test_a_failed_write_leaves_no_part_file(service, settings, monkeypatch):
    from douyin4u.service import media as media_module

    def full_disk(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(media_module.os, "replace", full_disk)
    directory = os.path.join(settings.data_dir, "uploads")
    with pytest.raises(OSError):
        service.media.upload(png(), "a.png", directory=directory, now_ms=service.clock(), ttl_s=60)
    assert os.listdir(directory) == []


def test_an_upload_past_its_expiry_cannot_be_sent(service, settings):
    media_id = uploaded(service)
    service.clock = lambda: now_ms() + (settings.upload_ttl_s + 1) * 1000
    with pytest.raises(ServiceError) as err:
        send(service, media_id)
    assert err.value.code == "MEDIA_EXPIRED"


def test_an_upload_whose_file_is_gone_is_media_expired(service):
    media_id = uploaded(service)
    os.remove(service.store.media(media_id)["path"])
    with pytest.raises(ServiceError) as err:
        asyncio.run(service.media.get(media_id, "original"))
    assert err.value.code == "MEDIA_EXPIRED"
