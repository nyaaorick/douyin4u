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
import hmac
import re
from typing import Callable, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from douyin4u.service import envelope
from douyin4u.service.errors import ServiceError, http_status_for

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
                   headers: Optional[dict] = None) -> JSONResponse:
    meta = envelope.meta(operation=operation, account_id=account_id, adapter=adapter, now_ms=now_ms)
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
        if scope["type"] != "http" or scope.get("path") in PUBLIC_PATHS:
            await self.app(scope, receive, send)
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
