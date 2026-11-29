# encoding:utf-8

"""The MCP tools' bodies: validated input in, the contract's ``data`` out.

Each tool is an input model (the published input schema and its validator)
and an async handler that answers from the index. A handler raises
``ServiceError`` for a contract error; the envelope is built around it by
the server. Nothing here touches the page: every answer comes from the store
and from state the page thread already reported.

Shapes are wechat-heron's (03-contracts-mcp.md) with the differences of
douyin-mcp.md; where a field is Douyin's own it says so.
"""

import asyncio
import base64
import binascii
import hashlib
import json
import os
from typing import List, Literal, Optional

import mcp_types
from pydantic import BaseModel, ConfigDict, Field

from douyin4u.service.capture import capture_meta
from douyin4u.service.clock import ms_to_timestamp, timestamp_to_ms
from douyin4u.service.errors import ServiceError
from douyin4u.service.jobs import job_out
from douyin4u.service.media import STORED_NAMES

SOURCE_KIND = "browser_page"
BACKFILL_NOTE = ("After downtime the service delivers what the page still shows beyond each fan's "
                 "persisted position, and nothing older.")
WAIT_SLICE_S = 30.0


class ToolInput(BaseModel):
    """Strict: a wrong type or an unknown argument is INVALID_ARGUMENT."""

    model_config = ConfigDict(extra="forbid", strict=True)

    account_id: Optional[str] = Field(default=None, description="Defaults to the one account, \"default\".")


def invalid(field: str, reason: str, message: str = "Tool arguments failed validation.") -> ServiceError:
    return ServiceError("INVALID_ARGUMENT", message, details={"field": field, "reason": reason})


def parse_time(value: Optional[str], field: str) -> Optional[int]:
    if value is None:
        return None
    try:
        return timestamp_to_ms(value)
    except ValueError:
        raise invalid(field, "timestamp") from None


def stamp(ms: Optional[int]) -> Optional[str]:
    return None if ms is None else ms_to_timestamp(ms)


def index_status(ctx) -> dict:
    return {
        "source_kind": SOURCE_KIND,
        "collecting": bool(ctx.collecting()),
        "last_ingested_at": stamp(ctx.store.last_ingested_ms()),
        "backfill": "unknown",
        "note": BACKFILL_NOTE,
    }


# ============================================================== the cursor
# Opaque to callers: "c1." + base64url("<account>:<seq>"). Bound to one
# account and valid across restarts, because seq is the index's own key.
_CURSOR_PREFIX = "c1."


def encode_cursor(account_id: str, seq: int) -> str:
    raw = f"{account_id}:{seq}".encode("utf-8")
    return _CURSOR_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(text: str, account_id: str, store) -> int:
    if text == "earliest":
        return 0
    if text == "latest":
        return store.max_seq()
    bad = ServiceError("INVALID_CURSOR", "The cursor is malformed or belongs to another account.",
                       details={"kind": "cursor"})
    if not text.startswith(_CURSOR_PREFIX):
        raise bad
    body = text[len(_CURSOR_PREFIX):]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8")
        owner, _, seq = raw.rpartition(":")
        position = int(seq)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise bad from None
    if owner != account_id or position < 0:
        raise bad
    return position


# ===================================================== douyin_list_messages
class ListMessagesInput(ToolInput):
    conversation_id: Optional[str] = Field(default=None, description="Only this conversation (the fan's secUid).")
    cursor: Optional[str] = Field(default=None, description="Opaque cursor, or \"earliest\" / \"latest\".")
    direction: Literal["forward", "backward"] = "forward"
    limit: int = Field(default=50, ge=1, le=200)
    types: Optional[List[str]] = Field(default=None, min_length=1, max_length=20)
    since: Optional[str] = Field(default=None, description="On observed_at, inclusive (RFC 3339).")
    until: Optional[str] = Field(default=None, description="On observed_at, exclusive (RFC 3339).")
    wait_ms: int = Field(default=0, ge=0, le=30000,
                         description="Forward only: return as soon as a matching message is indexed.")


def message_out(row: dict, account_id: str) -> dict:
    is_self = row["direction"] == "outbound"
    attachments = []
    if row["media_id"]:
        attachments.append({"media_id": row["media_id"], "kind": "image", "filename": None,
                            "original_availability": "referenced"})
    out = {
        "message_id": row["message_id"],
        "seq": row["seq"],
        "account_id": account_id,
        "conversation_id": row["conversation_id"],
        "direction": row["direction"],
        "sender": {
            "source_id": None if is_self else row["conversation_id"],
            "display_name": None if is_self else (row.get("chat_name") or None),
            "is_self": is_self,
        },
        "sent_at": stamp(row["sent_at_ms"]),
        "observed_at": stamp(row["observed_at_ms"]),
        "type": row["type"],
        "text": row["text"],
        "source": {"kind": SOURCE_KIND, "source_message_id": row["server_id"], "identity": "source_id"},
        "attachments": attachments,
        # Douyin's own fields. origin is reported for the account's own
        # messages only; an inbound message has none to report.
        "origin": row["origin"] if is_self else None,
        "self_only": bool(row["self_only"]),
        "timings": {"seen_at": row.get("seen_at_ms"), "indexed_at": row.get("indexed_at_ms")},
    }
    if row.get("gap_before") is not None:
        # Only on the first message delivered past a gap: absent, not null,
        # everywhere else (douyin-mcp.md, a gap).
        out["gap_before"] = row["gap_before"]
    return out


def _messages_page(inp: ListMessagesInput, ctx, position: int, filters: dict) -> dict:
    forward = inp.direction == "forward"
    rows, top = ctx.store.scan_messages(forward=forward, position=position, limit=inp.limit, **filters)
    has_more = len(rows) > inp.limit
    rows = rows[:inp.limit]
    if forward:
        # Past everything scanned: with filters, the rows skipped too.
        next_position = rows[-1]["seq"] if has_more else max(position, top)
    else:
        next_position = rows[-1]["seq"] - 1 if has_more else 0
    return {
        "messages": [message_out(r, ctx.account_id) for r in rows],
        "next_cursor": encode_cursor(ctx.account_id, next_position),
        "has_more": has_more,
        "index": index_status(ctx),
    }


async def list_messages(inp: ListMessagesInput, ctx) -> dict:
    since_ms = parse_time(inp.since, "since")
    until_ms = parse_time(inp.until, "until")
    if since_ms is not None and until_ms is not None and since_ms >= until_ms:
        raise invalid("since", "since_not_before_until")
    if inp.conversation_id is not None and ctx.store.chat(inp.conversation_id) is None:
        raise ServiceError("CONVERSATION_NOT_FOUND", "Unknown conversation.",
                           details={"conversation_id": inp.conversation_id})
    default = "earliest" if inp.direction == "forward" else "latest"
    position = decode_cursor(inp.cursor if inp.cursor is not None else default, ctx.account_id, ctx.store)
    filters = {"conversation_id": inp.conversation_id, "types": inp.types or (),
               "since_ms": since_ms, "until_ms": until_ms}

    signal = ctx.store.messages_changed
    loop_deadline = None
    while True:
        seen = signal.version
        page = _messages_page(inp, ctx, position, filters)
        if page["messages"] or inp.direction != "forward" or inp.wait_ms == 0:
            return page
        now = asyncio.get_running_loop().time()
        if loop_deadline is None:
            loop_deadline = now + inp.wait_ms / 1000.0
        if now >= loop_deadline:
            return page
        # Nothing matched: the scan moved the cursor past what it skipped.
        position = decode_cursor(page["next_cursor"], ctx.account_id, ctx.store)
        if not await signal.wait(seen, min(WAIT_SLICE_S, loop_deadline - now)):
            return page


# ======================================================== douyin_list_chats
class ListChatsInput(ToolInput):
    query: Optional[str] = Field(default=None, max_length=100,
                                 description="Case-insensitive substring of display_name; a search aid only.")
    kind: Optional[Literal["direct", "group", "official", "system", "unknown"]] = None
    identity_status: Optional[Literal["verified", "unverified", "ambiguous", "stale"]] = None
    limit: int = Field(default=50, ge=1, le=200)
    page_token: Optional[str] = None


def chat_out(row: dict, *, send_available: bool, duplicate: bool) -> dict:
    # A fan can be opened only through its visible row, so a known fan whose
    # row was not on screen at the last roster read cannot be sent to.
    on_screen = bool(row["on_screen"])
    if not on_screen:
        reason = "TARGET_UNVERIFIABLE"
    elif not send_available:
        reason = "UNSUPPORTED"
    else:
        reason = None
    return {
        "conversation_id": row["conversation_id"],
        "kind": "direct",
        "display_name": row["display_name"],
        "remark": None,
        "identity_status": "verified" if on_screen else "stale",
        "sendable": reason is None,
        "not_sendable_reason": reason,
        "source": {"kind": SOURCE_KIND, "source_conversation_id": row["conversation_id"]},
        "duplicate_display_name": duplicate,
        "member_count": None,
        "last_message_at": stamp(row["last_message_at_ms"]),
        "created_at": stamp(row["first_seen_ms"]),
        "updated_at": stamp(row["updated_ms"]),
        "stranger": bool(row["stranger"]),
    }


def _chat_key(chat: dict, row: dict) -> list:
    """Order: last_message_at descending with nulls last, then conversation_id."""
    at = row["last_message_at_ms"]
    return [at is None, -(at or 0), chat["conversation_id"]]


def _filters_fingerprint(inp: ListChatsInput) -> str:
    bound = json.dumps([inp.query, inp.kind, inp.identity_status], ensure_ascii=False)
    return hashlib.sha256(bound.encode("utf-8")).hexdigest()[:16]


def _decode_page_token(token: str, fingerprint: str) -> list:
    try:
        body = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        key = body["k"]
        if body["f"] == fingerprint and isinstance(key, list) and len(key) == 3 and isinstance(key[0], bool) \
                and isinstance(key[1], int) and not isinstance(key[1], bool) and isinstance(key[2], str):
            return key  # the shape _chat_key makes, or comparing it raises
    except (binascii.Error, ValueError, KeyError, TypeError):
        pass
    raise ServiceError("INVALID_CURSOR", "The page token is malformed or was made for other filters.",
                       details={"kind": "page_token"})


async def list_chats(inp: ListChatsInput, ctx) -> dict:
    fingerprint = _filters_fingerprint(inp)
    after = _decode_page_token(inp.page_token, fingerprint) if inp.page_token else None
    rows = ctx.store.chats()
    names = [r["display_name"] for r in rows]
    entries = []
    for row in rows:
        chat = chat_out(row, send_available=ctx.send_available,
                        duplicate=bool(row["display_name"]) and names.count(row["display_name"]) > 1)
        if inp.query is not None and inp.query.lower() not in chat["display_name"].lower():
            continue
        if inp.kind is not None and chat["kind"] != inp.kind:
            continue
        if inp.identity_status is not None and chat["identity_status"] != inp.identity_status:
            continue
        entries.append((_chat_key(chat, row), chat))
    entries.sort(key=lambda e: e[0])
    if after is not None:
        entries = [e for e in entries if e[0] > after]
    page = entries[:inp.limit]
    token = None
    if len(entries) > inp.limit:
        raw = json.dumps({"f": fingerprint, "k": page[-1][0]}, ensure_ascii=False).encode("utf-8")
        token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return {"chats": [chat for _, chat in page], "next_page_token": token, "index": index_status(ctx)}


# =================================================== douyin_account_status
class AccountStatusInput(ToolInput):
    pass


async def account_status(inp: AccountStatusInput, ctx) -> dict:
    return ctx.service.account_status(ctx.account_id)


# ================================================== douyin_get_diagnostics
DIAGNOSTIC_SECTIONS = ("account", "runtime", "events", "jobs", "collection", "storage", "environment",
                       "capabilities")


class DiagnosticsInput(ToolInput):
    sections: Optional[List[Literal["account", "runtime", "events", "jobs", "collection", "storage",
                                    "environment", "capabilities"]]] = None
    min_severity: Literal["info", "warning", "error"] = "warning"
    since: Optional[str] = None
    event_limit: int = Field(default=20, ge=1, le=200)
    job_limit: int = Field(default=20, ge=1, le=200)


async def diagnostics(inp: DiagnosticsInput, ctx) -> dict:
    service = ctx.service
    since_ms = parse_time(inp.since, "since")
    wanted = set(inp.sections or DIAGNOSTIC_SECTIONS)
    page = service.page()
    now = service.clock()
    history = [{"at": ms_to_timestamp(e["at_ms"]), "state": e["state"], "detail": e["detail"]}
               for e in service.store.page_history(inp.event_limit)
               if since_ms is None or e["at_ms"] >= since_ms]
    health = page.selector_health
    browser = page.browser
    return {
        "generated_at": ms_to_timestamp(now),
        "account": service.account_status(ctx.account_id) if "account" in wanted else None,
        "runtime": ({"managed": True, "uptime_ms": now - service.started_ms, "processes": []}
                    if "runtime" in wanted else None),
        "events": [] if "events" in wanted else None,
        "jobs": service.jobs_diagnostics(inp.job_limit) if "jobs" in wanted else None,
        "collection": index_status(ctx) if "collection" in wanted else None,
        "storage": service.storage() if "storage" in wanted else None,
        "environment": None,
        "capabilities": None,
        # Douyin's own blocks, always present.
        "page_history": history,
        "browser": {
            "name": browser.name, "version": browser.version, "process": browser.process,
            "pid": browser.pid, "started_at": stamp(browser.started_at_ms),
            "restart_count": browser.restart_count, "reload_count": browser.reload_count,
            "debug_port_answers": browser.debug_port_answers,
        },
        "selector_health": {"checked_at": stamp(health.checked_at_ms), "status": health.status,
                            "failing": list(health.failing)},
    }


# ======================================== douyin_send_text, _get_job, _cancel_job
REQUEST_ID = r"^[A-Za-z0-9._:-]{8,128}$"


class SendInput(ToolInput):
    conversation_id: str = Field(min_length=1, description="The fan's secUid, from douyin_list_chats.")
    request_id: str = Field(pattern=REQUEST_ID, description="Caller-chosen idempotency key, unique per account.")
    ttl_seconds: Optional[int] = Field(default=None, ge=10, le=86400,
                                       description="Withdrawn, never sent, if not started by then.")
    retry_of: Optional[str] = None
    accept_duplicate_risk: bool = False
    wait_ms: int = Field(default=10000, ge=0, le=60000)


class SendTextInput(SendInput):
    text: str = Field(min_length=1, description="Each non-empty line goes out as its own message, in order.")


async def send_text(inp: SendTextInput, ctx) -> dict:
    jobs = ctx.service.jobs
    job, deduplicated = jobs.submit_text(inp)
    job = await jobs.wait(job["job_id"], inp.wait_ms)
    return {"job": job_out(job, ctx.account_id), "deduplicated": deduplicated}


class SendMediaInput(SendInput):
    media_id: str = Field(description="An image uploaded through POST /v1/accounts/{account_id}/uploads.")


async def send_media(inp: SendMediaInput, ctx) -> dict:
    store = ctx.store

    def resolve():
        media = store.media(inp.media_id)
        if media is None:
            raise ServiceError("MEDIA_NOT_FOUND", "Unknown media.", details={"media_id": inp.media_id})
        if media["origin"] != "upload":
            # A message's image is never kept, so there is no file to send.
            raise ServiceError("UNSUPPORTED_MEDIA", "Only an uploaded image can be sent.",
                               details={"kind": "image", "reason": "not_an_upload"})
        # A row of the old layout names a file Douyin would see by its hash: it is not sent.
        if not media["path"] or os.path.basename(media["path"]) not in STORED_NAMES \
                or not os.path.exists(media["path"]) \
                or (media["expires_at_ms"] is not None and media["expires_at_ms"] <= ctx.service.clock()):
            raise ServiceError("MEDIA_EXPIRED", "The upload is no longer kept.", details={"variant": "original"})
        return media

    jobs = ctx.service.jobs
    job, deduplicated = jobs.submit_media(inp, resolve)
    job = await jobs.wait(job["job_id"], inp.wait_ms)
    return {"job": job_out(job, ctx.account_id), "deduplicated": deduplicated}


class GetJobInput(ToolInput):
    job_id: Optional[str] = None
    request_id: Optional[str] = None
    include_events: bool = True
    wait_ms: int = Field(default=0, ge=0, le=60000)


async def get_job(inp: GetJobInput, ctx) -> dict:
    if (inp.job_id is None) == (inp.request_id is None):
        raise invalid("job_id", "exactly_one_of_job_id_request_id")
    jobs = ctx.service.jobs
    job = await jobs.wait(jobs.get(job_id=inp.job_id, request_id=inp.request_id)["job_id"], inp.wait_ms)
    events = ctx.store.job_events(job["job_id"]) if inp.include_events else None
    return {"job": job_out(job, ctx.account_id, events)}


class CancelJobInput(ToolInput):
    job_id: str
    reason: Optional[str] = Field(default=None, max_length=200)


async def cancel_job(inp: CancelJobInput, ctx) -> dict:
    return {"job": job_out(ctx.service.jobs.cancel(inp.job_id, inp.reason), ctx.account_id)}


# ====================================================== douyin_fetch_media
def image_ref(image, *, path: str, inline: str, settings, expires_at: Optional[str] = None) -> tuple:
    """``(ImageRef, image blocks)``: attached inline when asked and small enough."""
    too_large = len(image.data) > settings.inline_image_max_bytes
    attach = inline == "auto" and not too_large
    reason = None if attach else ("not_requested" if inline == "never" else "too_large")
    ref = {
        "mime_type": image.mime_type, "width": image.width, "height": image.height,
        "size_bytes": len(image.data), "sha256": image.sha256,
        "inline": attach, "inline_omitted_reason": reason,
        "download": {"method": "GET", "path": path,
                     "url": f"{settings.public_base_url}{path}" if settings.public_base_url else None,
                     "auth": "bearer", "required_scope": None, "expires_at": expires_at},
    }
    blocks = [mcp_types.ImageContent(type="image", data=base64.b64encode(image.data).decode("ascii"),
                                     mime_type=image.mime_type)] if attach else []
    return ref, blocks


class FetchMediaInput(ToolInput):
    media_id: str = Field(description="An image message's attachment media_id.")
    variant: Literal["original", "large", "thumbnail"] = "large"
    inline: Literal["auto", "never"] = "auto"


async def fetch_media(inp: FetchMediaInput, ctx):
    image = await ctx.service.media.get(inp.media_id, inp.variant)
    path = f"/v1/accounts/{ctx.account_id}/media/{inp.media_id}/content?variant={inp.variant}"
    ref, blocks = image_ref(image, path=path, inline=inp.inline, settings=ctx.service.settings)
    return ToolOutput({"media_id": inp.media_id, "variant": inp.variant, "image": ref}, blocks)


# =================================================== douyin_get_screenshot
class ScreenshotInput(ToolInput):
    inline: Literal["auto", "never"] = "auto"
    retain: bool = False


async def screenshot(inp: ScreenshotInput, ctx):
    service = ctx.service
    # The state known when the capture started; reading it never touches the page.
    account_state = service.evaluate()[1].state
    image, meta = await service.captures.take(retain=inp.retain)
    path = f"/v1/accounts/{ctx.account_id}/captures/{meta['capture_id']}/artifacts/screenshot.png"
    ref, blocks = image_ref(image, path=path, inline=inp.inline, settings=service.settings,
                            expires_at=ms_to_timestamp(meta["expires_ms"]))
    capture = capture_meta(meta, account_id=ctx.account_id, account_state=account_state,
                           adapter=service.settings.adapter)
    return ToolOutput({"capture": capture, "image": ref, "clipped": False, "occlusion": "not_checked"}, blocks)


# ================================================================ registry
class ToolOutput:
    """A handler result with image blocks to attach after the envelope."""

    def __init__(self, data: dict, images=()):
        self.data = data
        self.images = list(images)


class ToolSpec:
    def __init__(self, name: str, description: str, input_model, handler, *, job: bool = False):
        self.name = name
        self.description = description
        self.input_model = input_model
        self.handler = handler
        self.job = job


TOOLS = [
    ToolSpec("douyin_account_status", "Account, page and runtime state of the one Douyin account.",
             AccountStatusInput, account_status),
    ToolSpec("douyin_list_chats", "Conversations (fans) the page has shown since the service began.",
             ListChatsInput, list_chats),
    ToolSpec("douyin_list_messages", "Indexed messages by cursor; wait_ms long-polls for the next one.",
             ListMessagesInput, list_messages),
    ToolSpec("douyin_send_text", "Queue a reply to a fan: one message per line, typed by the page thread.",
             SendTextInput, send_text, job=True),
    ToolSpec("douyin_send_media", "Queue an uploaded image to a fan, through the composer's own file input.",
             SendMediaInput, send_media, job=True),
    ToolSpec("douyin_fetch_media", "An image message's picture, fetched and decrypted now; nothing is stored.",
             FetchMediaInput, fetch_media),
    ToolSpec("douyin_get_job", "A job by job_id or request_id; wait_ms long-polls until it rests.",
             GetJobInput, get_job),
    ToolSpec("douyin_cancel_job", "Withdraw a job that has not started.", CancelJobInput, cancel_job),
    ToolSpec("douyin_get_screenshot", "The container's whole screen as PNG; answers in every page state.",
             ScreenshotInput, screenshot),
    ToolSpec("douyin_get_diagnostics", "Runtime health, page history, browser and selector health.",
             DiagnosticsInput, diagnostics),
]
