# encoding:utf-8

"""The HTTP side: the bearer gate, the health routes and envelope errors.

Authentication (douyin-mcp.md, Authentication): one token from the
environment, compared in constant time, on every request but ``/healthz``
and ``/readyz``, for ``/mcp`` and ``/v1`` alike. A missing or wrong token is a
401 with ``WWW-Authenticate`` and an ``UNAUTHENTICATED`` envelope. The gate
is plain ASGI and runs before routing, so neither the MCP SDK nor a route
ever sees an unauthenticated request; it also marks the request as
authenticated for the tool layer, which refuses a call that bypassed it.
"""

import contextvars
import hashlib
import hmac
import os
import re
import urllib.parse
from typing import Callable, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from douyin4u.service import envelope
from douyin4u.service.clock import ms_to_timestamp, new_id
from douyin4u.service.errors import ServiceError, http_status_for
from douyin4u.service.media import VARIANTS

WWW_AUTHENTICATE = 'Bearer realm="douyin4u", error="invalid_token"'
PUBLIC_PATHS = frozenset({"/healthz", "/readyz"})
READY_CHECKS = ("service", "runtime", "inspect", "login", "receive", "send", "media_fetch")
OPERATIONS = ("inspect", "login", "receive", "send", "media_fetch")
NO_STORE = {"cache-control": "no-store"}

_authenticated: contextvars.ContextVar = contextvars.ContextVar("douyin4u_authenticated", default=False)

# Route templates for meta.operation of a request refused before routing.
_TEMPLATES = (
    (re.compile(r"^/mcp(/.*)?$"), "/mcp"),
    (re.compile(r"^/v1/accounts/[^/]+/media/[^/]+/content$"), "/v1/accounts/{account_id}/media/{media_id}/content"),
    (re.compile(r"^/v1/accounts/[^/]+/uploads$"), "/v1/accounts/{account_id}/uploads"),
    (re.compile(r"^/v1/accounts/[^/]+/captures/[^/]+/artifacts/[^/]+$"),
     "/v1/accounts/{account_id}/captures/{capture_id}/artifacts/{name}"),
)


def is_authenticated() -> bool:
    return _authenticated.get()


def route_template(path: str) -> str:
    for pattern, template in _TEMPLATES:
        if pattern.match(path):
            return template
    return path


def extract_bearer(headers) -> Optional[str]:
    """The credential of ``Authorization: Bearer <credential>`` (scheme case-insensitive)."""
    for key, value in headers:
        if key.lower() == b"authorization":
            scheme, _, credential = value.decode("latin-1").strip().partition(" ")
            if scheme.lower() != "bearer":
                return None
            return credential.strip() or None
    return None


def token_matches(credential: Optional[str], token: str) -> bool:
    if credential is None:
        return False
    return hmac.compare_digest(credential.encode("utf-8"), token.encode("utf-8"))


def error_response(error: ServiceError, *, operation: str, adapter: str, now_ms: int,
                   account_id: Optional[str] = None, status: Optional[int] = None,
                   headers: Optional[dict] = None, trace_id: Optional[str] = None) -> JSONResponse:
    meta = envelope.meta(operation=operation, account_id=account_id, adapter=adapter, now_ms=now_ms,
                         trace_id=trace_id)
    return JSONResponse(envelope.failure(error, meta), status_code=status or http_status_for(error.code),
                        headers={**NO_STORE, **(headers or {})})


class BearerAuth:
    """Pure-ASGI gate in front of the whole app."""

    def __init__(self, app, *, token: str, adapter: str, clock: Callable[[], int]):
        if not (token or "").strip():
            raise ValueError("refusing to serve without a bearer token")
        self.app = app
        self._token = token
        self._adapter = adapter
        self._clock = clock

    async def __call__(self, scope, receive, send):
        # Only lifespan passes untouched. Nothing here serves a WebSocket; one
        # added later must not be reachable without the token.
        if scope["type"] == "lifespan" or (scope["type"] == "http" and scope.get("path") in PUBLIC_PATHS):
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        if not token_matches(extract_bearer(scope.get("headers") or []), self._token):
            response = error_response(
                ServiceError("UNAUTHENTICATED", "A valid bearer token is required."),
                operation=f"{scope.get('method', 'GET')} {route_template(scope.get('path', ''))}",
                adapter=self._adapter, now_ms=self._clock(), headers={"www-authenticate": WWW_AUTHENTICATE},
            )
            await response(scope, receive, send)
            return
        mark = _authenticated.set(True)
        try:
            await self.app(scope, receive, send)
        finally:
            _authenticated.reset(mark)


ACCOUNT_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ID_PATTERN = re.compile(r"^[a-z]+_[0-9A-HJKMNP-TV-Z]{26}$")
_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}


def check_path(request: Request, *names: str) -> str:
    """wechat-heron's path rules: a malformed id is 400 before any lookup; another account is 404."""
    account_id = request.path_params["account_id"]
    if not ACCOUNT_PATTERN.match(account_id):
        raise ServiceError("INVALID_ARGUMENT", "Malformed account_id.",
                           details={"field": "account_id", "reason": "pattern"})
    for name in names:
        if not ID_PATTERN.match(request.path_params[name]):
            raise ServiceError("INVALID_ARGUMENT", f"Malformed {name}.", details={"field": name, "reason": "pattern"})
    if account_id != "default":
        raise ServiceError("ACCOUNT_NOT_FOUND", "Unknown account.", details={"account_id": account_id})
    return account_id


def binary(request: Request, data: bytes, mime_type: str, sha256: str, headers: dict) -> Response:
    """The body for GET, the same headers alone for HEAD."""
    body = b"" if request.method == "HEAD" else data
    all_headers = {"content-length": str(len(data)), "etag": f'"sha256-{sha256}"', "x-heron-sha256": sha256,
                   "cache-control": "private, no-store", **headers}
    return Response(body, media_type=mime_type, headers=all_headers)


def media_routes(service) -> list:
    async def media_content(request: Request) -> Response:
        check_path(request, "media_id")
        media_id = request.path_params["media_id"]
        variant = request.query_params.get("variant") or "original"
        if variant not in VARIANTS:
            raise ServiceError("INVALID_ARGUMENT", "Unknown variant.", details={"field": "variant", "reason": "enum"})
        image = await service.media.get(media_id, variant)
        name = f"{media_id}-{variant}.{_EXTENSIONS.get(image.mime_type, 'bin')}"
        return binary(request, image.data, image.mime_type, image.sha256, {
            "content-disposition": f"attachment; filename*=UTF-8''{name}",
            "x-heron-media-id": media_id, "x-heron-variant": variant})

    return [Route("/v1/accounts/{account_id}/media/{media_id}/content", media_content, methods=["GET", "HEAD"])]


def _upload_filename(request: Request) -> str:
    raw = request.headers.get("x-heron-filename")
    try:
        name = urllib.parse.unquote(raw or "", errors="strict")
    except UnicodeDecodeError:
        name = ""
    bad = (not name or len(name.encode("utf-8")) > 255 or name in (".", "..") or "/" in name or "\\" in name
           or any(ord(ch) < 32 or ord(ch) == 127 for ch in name))
    if bad:
        raise ServiceError("INVALID_ARGUMENT", "X-Heron-Filename is missing or not a file name.",
                           details={"field": "X-Heron-Filename", "reason": "filename"})
    return name


def upload_routes(service) -> list:
    """wechat-heron's CON-HTTP-UPLOAD, images only: the raw body is the file."""
    async def upload(request: Request) -> Response:
        check_path(request)
        settings = service.settings
        filename = _upload_filename(request)
        kind = request.headers.get("x-heron-kind", "image")
        if kind != "image":
            raise ServiceError("UNSUPPORTED_MEDIA", "Only images can be uploaded.",
                               details={"kind": kind, "reason": "images_only"})
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes:
            raise ServiceError("UPLOAD_TOO_LARGE", "The body is too large.",
                               details={"max_bytes": settings.max_upload_bytes})
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > settings.max_upload_bytes:
                raise ServiceError("UPLOAD_TOO_LARGE", "The body is too large.",
                                   details={"max_bytes": settings.max_upload_bytes})
            chunks.append(chunk)
        data = b"".join(chunks)
        if declared and declared.isdigit() and int(declared) != len(data):
            raise ServiceError("UPLOAD_INCOMPLETE", "The body ended early.", details={"received_bytes": len(data)})
        computed = hashlib.sha256(data).hexdigest()
        wanted = request.headers.get("x-heron-sha256")
        if wanted and wanted.lower() != computed:
            raise ServiceError("UPLOAD_HASH_MISMATCH", "The body does not hash to X-Heron-SHA256.",
                               details={"declared_sha256": wanted.lower(), "computed_sha256": computed})
        now = service.clock()
        stored = service.media.upload(data, filename, directory=os.path.join(settings.data_dir, "uploads"),
                                      now_ms=now, ttl_s=settings.upload_ttl_s)
        body = {"upload_id": new_id("upl", now), "media_id": stored["media_id"], "filename": filename,
                "kind": "image", "size_bytes": stored["size_bytes"], "sha256": stored["sha256"],
                "mime_type": stored["mime_type"], "deduplicated_blob": stored["deduplicated_blob"],
                "expires_at": ms_to_timestamp(stored["expires_ms"])}
        meta = envelope.meta(operation="POST /v1/accounts/{account_id}/uploads", account_id="default",
                             adapter=settings.adapter, now_ms=now)
        return JSONResponse(envelope.success(body, meta), status_code=201, headers=NO_STORE)

    return [Route("/v1/accounts/{account_id}/uploads", upload, methods=["POST"])]


# wechat-heron's artifact names; a douyin4u capture records only the screenshot.
ARTIFACT_NAMES = ("screenshot.png", "screenshot.jpg", "qr.png", "ui_tree.json", "windows.json", "capture.json")


def capture_routes(service) -> list:
    async def artifact(request: Request) -> Response:
        check_path(request, "capture_id")
        capture_id, name = request.path_params["capture_id"], request.path_params["name"]
        if name not in ARTIFACT_NAMES:
            raise ServiceError("INVALID_ARGUMENT", "Unknown artifact name.", details={"field": "name", "reason": "enum"})
        if name != "screenshot.png":
            raise ServiceError("CAPTURE_NOT_FOUND", "The capture has no such artifact.",
                               details={"capture_id": capture_id, "reason": "no_such_artifact"})
        image = service.captures.artifact(capture_id)
        return binary(request, image.data, image.mime_type, image.sha256, {"x-heron-capture-id": capture_id})

    return [Route("/v1/accounts/{account_id}/captures/{capture_id}/artifacts/{name}", artifact,
                  methods=["GET", "HEAD"])]


def health_routes(service) -> list:
    async def healthz(request: Request) -> Response:
        return JSONResponse({"status": "ok", "service": "douyin4u", "version": service.version,
                             "api_version": envelope.API_VERSION, "adapter": service.settings.adapter},
                            headers=NO_STORE)

    async def readyz(request: Request) -> Response:
        raw = request.query_params.get("require")
        required = ["service"] if not (raw or "").strip() else [p.strip() for p in raw.split(",") if p.strip()]
        if any(name not in READY_CHECKS for name in required):
            return error_response(
                ServiceError("INVALID_ARGUMENT", "Unknown readiness check requested.",
                             details={"field": "require", "reason": "unknown_check"}),
                operation="GET /readyz", adapter=service.settings.adapter, now_ms=service.clock())
        checks = service.ready_checks()
        results = {"service": checks["service"]["ok"], "runtime": checks["runtime"]["ok"], **checks["operations"]}
        ready = all(results[name] for name in required)
        return JSONResponse({"status": "ready" if ready else "not_ready", "required": required, "checks": checks},
                            status_code=200 if ready else 503, headers=NO_STORE)

    return [Route("/healthz", healthz, methods=["GET"]), Route("/readyz", readyz, methods=["GET"])]
