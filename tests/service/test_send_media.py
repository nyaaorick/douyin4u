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

from conftest import TOKEN, http_client, running  # noqa: E402
from douyin4u.service.app import Service, ToolCtx, create_app  # noqa: E402
from douyin4u.service.clock import now_ms  # noqa: E402
from douyin4u.service.errors import ServiceError  # noqa: E402
from douyin4u.service.port import PageImage, PageMessage, RosterRow, SentLine  # noqa: E402
from douyin4u.service.tools import SendMediaInput, send_media  # noqa: E402
from fake_channel import lines_outcome  # noqa: E402

FAN = "MS4wLjABAAAA-fan-one"
_ids = iter(range(10_000))


def png(color=(1, 2, 3)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color).save(buf, format="PNG")
    return buf.getvalue()


def picture(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (1, 2, 3)).save(buf, format=fmt)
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

    svc = Service(Settings(token=TOKEN, data_dir=str(tmp_path / "d"), max_upload_bytes=10),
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


# ----------------------- the name the page sees (douyin-mcp.md, ruled 2026-11-17)
@pytest.mark.parametrize("fmt, name", [("JPEG", "image.jpg"), ("PNG", "image.png"), ("GIF", "image.gif")])
def test_an_upload_is_stored_under_a_constant_name_by_its_content_in_a_directory_named_by_its_hash(
        service, settings, fmt, name):
    body = picture(fmt)
    response = upload(service, body, **{"X-Heron-Filename": "agent-out-0001.bin"})  # nothing of this name is kept
    assert response.status_code == 201, response.text

    path = service.store.media(response.json()["data"]["media_id"])["path"]

    assert path == os.path.join(settings.data_dir, "uploads", hashlib.sha256(body).hexdigest(), name)
    with open(path, "rb") as f:
        assert f.read() == body


def test_two_uploads_of_one_picture_share_one_file(service, settings):
    body = png()
    first = upload(service, body, **{"X-Heron-Filename": "one.png"}).json()["data"]["media_id"]
    second = upload(service, body, **{"X-Heron-Filename": "two.png"}).json()["data"]["media_id"]

    assert service.store.media(first)["path"] == service.store.media(second)["path"]
    directory = os.path.join(settings.data_dir, "uploads")
    (only,) = os.listdir(directory)
    assert os.listdir(os.path.join(directory, only)) == ["image.png"]


def test_an_upload_stored_under_the_old_name_is_media_expired_and_makes_no_job(service, settings):
    """Before 2026-11-17 a file was kept as ``<sha256>.<ext>``, a name Douyin could see: it is not sent."""
    body, directory = png(), os.path.join(settings.data_dir, "uploads")
    os.makedirs(directory)
    sha256 = hashlib.sha256(body).hexdigest()
    old = os.path.join(directory, f"{sha256}.png")
    with open(old, "wb") as f:
        f.write(body)
    service.store.add_upload(media_id="med_old_layout", path=old, filename="a.png", mime_type="image/png",
                             size_bytes=len(body), sha256=sha256, expires_at_ms=service.clock() + 60_000)

    with pytest.raises(ServiceError) as err:
        send(service, "med_old_layout")

    assert err.value.code == "MEDIA_EXPIRED"
    assert service.store.job_counts() == {}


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

    svc = Service(Settings(token=TOKEN, data_dir=str(tmp_path / "d"), max_sends_per_hour=1,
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


# --------------------------------------- the image's own message (review 7, G-06)
class Clock:
    """The service's clock, movable by a test."""

    def __init__(self):
        self.offset = 0

    def __call__(self):
        return now_ms() + self.offset


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def timed(settings, channel, clock):
    """A started service on a clock the test moves; the clock is already 10 s on, so a message stamped a few seconds
    before a click still counts as made while this process recorded every line it sent (origin ``other_device``,
    not ``unknown``)."""
    svc = Service(settings, channel, clock=clock)
    svc.store.on_roster([RosterRow(FAN, "Fan One")])
    svc.start()
    clock.offset = 10_000
    yield svc
    svc.stop()
    svc.store.close()


def own_image(server_id, seq, at):
    return PageMessage(server_id=server_id, seq=seq, is_self=True, type="image", raw_type=27,
                       image=PageImage(skey="00" * 32, urls={}), created_at_ms=at)


def origins(service):
    return [m["origin"] for m in service.store.messages_after(0, limit=10)]


@pytest.mark.parametrize("after_ms", [30_000, 119_000], ids=["30s", "119s"])
def test_an_image_stamped_long_after_its_click_is_still_the_apis(timed, clock, after_ms):
    """Douyin may stamp an upload when it completes. The confirmation gives up at 2.7 s and is not lengthened (only
    the page thread reads the page): the message is matched when it comes, up to 120 s after the click."""
    clicked = clock()
    timed.sink.on_line_sent(SentLine(FAN, 0, "", image=True))
    timed.sink.on_messages(FAN, [own_image("img-1", 1, clicked + after_ms)], position=1)
    assert origins(timed) == ["api"]


@pytest.mark.parametrize("offset_ms, origin", [(-4_000, "api"), (0, "api"), (-6_000, "other_device"),
                                               (121_000, "other_device")],
                         ids=["4s_before", "at_the_click", "6s_before", "121s_after"])
def test_an_image_message_outside_5_s_before_to_120_s_after_the_click_is_not_the_apis(timed, clock, offset_ms, origin):
    """The creator's own image typed on the phone to the same fan, long after, is theirs: the accepted cost is the
    creator's own image within the 120 s while the service's upload fails (it then reads ``api``)."""
    clicked = clock()
    timed.sink.on_line_sent(SentLine(FAN, 0, "", image=True))
    timed.sink.on_messages(FAN, [own_image("img-1", 1, clicked + offset_ms)], position=1)
    assert origins(timed) == [origin]


@pytest.mark.parametrize("text_at, origin", [(4_000, "api"), (30_000, "other_device")], ids=["4s", "30s"])
def test_a_text_line_keeps_its_5_s_either_side(timed, clock, text_at, origin):
    clicked = clock()
    timed.sink.on_line_sent(SentLine(FAN, 0, "收到"))
    message = PageMessage(server_id="txt-1", seq=1, is_self=True, type="text", text="收到",
                          created_at_ms=clicked + text_at)
    timed.sink.on_messages(FAN, [message], position=1)
    assert origins(timed) == [origin]


def test_two_images_sent_ten_seconds_apart_claim_their_messages_in_order(timed, clock):
    first = clock()
    timed.sink.on_line_sent(SentLine(FAN, 0, "", image=True))
    clock.offset += 10_000
    timed.sink.on_line_sent(SentLine(FAN, 0, "", image=True))
    timed.sink.on_messages(FAN, [own_image("img-1", 1, first + 30_000), own_image("img-2", 2, first + 40_000)],
                           position=2)
    rows = {r["server_id"]: r for r in timed.store._rows("SELECT * FROM messages")}
    lines = timed.store._rows("SELECT * FROM sent_lines ORDER BY id")
    assert [line["matched_message_id"] for line in lines] == [rows["img-1"]["message_id"], rows["img-2"]["message_id"]]


def test_an_image_job_left_unknown_is_confirmed_when_its_message_arrives_late(timed, channel, clock):
    """No bubble inside the 2.7 s: the job is ``unknown``, and its reconciliation runs out ``inconclusive``. The
    message that comes later still settles it, as any own message of an ``unknown`` job does."""
    channel.on_submit = lambda h: channel.play(h, lines_outcome(1, ("unconfirmed",)))
    job = send(timed, uploaded(timed))["job"]
    wait_for(timed, job["job_id"], "unknown")
    for _ in range(timed.settings.reconcile_max_attempts):
        timed.jobs._reconcile(job["job_id"], count=True)
    assert timed.store.job(job["job_id"])["reconciliation"]["status"] == "inconclusive"
    clicked = timed.store.sent_lines_of(job["job_id"])[0]["at_ms"]

    timed.sink.on_messages(FAN, [own_image("img-late", 1, clicked + 30_000)], position=1)

    done = timed.store.job(job["job_id"])
    (row,) = timed.store.messages_after(0, limit=5)
    assert (row["origin"], row["job_id"]) == ("api", job["job_id"])
    assert done["state"] == "locally_confirmed" and done["reconciliation"]["status"] == "confirmed"
    assert done["result"]["confirmation"]["message_id"] == row["message_id"]


# ------------------------------------------------- uploads are kept only while they are wanted (review 7, G-20)
def keep_upload(service, clock, color, ttl_s=60):
    """An upload through the service's own method, at the test clock's now: its path on disk."""
    directory = os.path.join(service.settings.data_dir, "uploads")
    stored = service.media.upload(png(color), "a.png", directory=directory, now_ms=clock(), ttl_s=ttl_s)
    return stored["media_id"], service.store.media(stored["media_id"])["path"]


def test_the_next_upload_deletes_an_expired_upload_and_keeps_its_row(timed, clock):
    old_id, old_path = keep_upload(timed, clock, (1, 1, 1))
    clock.offset += 61_000

    _, new_path = keep_upload(timed, clock, (2, 2, 2))

    assert not os.path.exists(old_path) and os.path.exists(new_path)
    with pytest.raises(ServiceError) as err:   # still MEDIA_EXPIRED, not an unknown id
        send(timed, old_id)
    assert err.value.code == "MEDIA_EXPIRED"


def test_the_reclaim_takes_the_hash_directory_with_the_file(timed, clock):
    _, old_path = keep_upload(timed, clock, (1, 2, 3))
    clock.offset += 61_000

    keep_upload(timed, clock, (3, 2, 1))

    assert not os.path.exists(os.path.dirname(old_path))


def test_an_expired_file_of_the_old_layout_goes_and_the_uploads_directory_stays(timed, clock):
    """The old file sat in the uploads directory itself, which is not its own to remove."""
    directory = os.path.join(timed.settings.data_dir, "uploads")
    os.makedirs(directory)
    old = os.path.join(directory, "0" * 64 + ".png")
    with open(old, "wb") as f:
        f.write(png())
    timed.store.add_upload(media_id="med_old_layout", path=old, filename="a.png", mime_type="image/png",
                           size_bytes=1, sha256="0" * 64, expires_at_ms=clock() + 60_000)
    clock.offset += 61_000

    _, new_path = keep_upload(timed, clock, (4, 5, 6))

    assert not os.path.exists(old) and os.path.exists(new_path)


def test_an_upload_still_in_its_time_is_kept(timed, clock):
    _, live_path = keep_upload(timed, clock, (3, 3, 3), ttl_s=600)
    clock.offset += 61_000

    keep_upload(timed, clock, (4, 4, 4))

    assert os.path.exists(live_path)


def test_a_file_that_a_live_upload_of_the_same_picture_shares_is_kept(timed, clock):
    """Uploads are stored once per picture (sha256): the file belongs to every upload of it."""
    _, shared = keep_upload(timed, clock, (5, 5, 5), ttl_s=60)
    keep_upload(timed, clock, (5, 5, 5), ttl_s=600)
    clock.offset += 61_000

    keep_upload(timed, clock, (6, 6, 6))

    assert os.path.exists(shared)


def test_an_expired_upload_a_queued_job_names_is_kept_until_the_job_is_done(timed, channel, clock):
    channel.set(state="loading")                      # the job stays queued: the page is not ready
    media_id, path = keep_upload(timed, clock, (7, 7, 7), ttl_s=60)
    job = send(timed, media_id)["job"]
    clock.offset += 61_000

    keep_upload(timed, clock, (8, 8, 8))

    assert os.path.exists(path) and timed.store.job(job["job_id"])["state"] == "queued"
