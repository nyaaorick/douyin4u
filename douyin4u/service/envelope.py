# encoding:utf-8

"""The result envelope ``{ok, data, error, meta}`` (wechat-heron CON-ENV).

Every tool result carries it in ``structuredContent``, mirrored as the first
text block, with image blocks after it; ``isError`` is true exactly when
``ok`` is false. The ``/v1`` routes answer JSON errors with the same envelope,
``meta.operation`` being ``"<METHOD> <route template>"``.
"""

import json
from typing import Any, Dict, Optional, Sequence

import mcp_types
from pydantic import BaseModel, ConfigDict

from douyin4u.service.clock import ms_to_timestamp, new_id
from douyin4u.service.errors import ServiceError

API_VERSION = "0.1"


class EnvelopeSchema(BaseModel):
    """The published ``outputSchema`` of every tool: the envelope, ``data`` an object."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    data: Optional[Dict[str, Any]] = None
    error: Optional[Dict[str, Any]] = None
    meta: Dict[str, Any]


def meta(*, operation: str, account_id: Optional[str], adapter: str, now_ms: int,
         trace_id: Optional[str] = None) -> dict:
    return {
        "api_version": API_VERSION,
        "operation": operation,
        "account_id": account_id,
        "adapter": adapter,
        "server_time": ms_to_timestamp(now_ms),
        "trace_id": trace_id or new_id("trc", now_ms),
        "experimental": False,
    }


def success(data: Any, meta_: dict) -> dict:
    return {"ok": True, "data": data, "error": None, "meta": meta_}


def failure(error: ServiceError, meta_: dict) -> dict:
    return {"ok": False, "data": None, "error": error.to_object(), "meta": meta_}


def text_of(envelope: dict) -> str:
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))


def call_result(envelope: dict, images: Sequence[mcp_types.ImageContent] = ()) -> mcp_types.CallToolResult:
    content = [mcp_types.TextContent(type="text", text=text_of(envelope))]
    content.extend(images)
    return mcp_types.CallToolResult(content=content, structured_content=envelope, is_error=not envelope["ok"])
