# encoding:utf-8

"""The composition root: settings, index, page side, MCP server, HTTP app.

``Service`` owns the pieces and answers the questions every tool asks (the
account's state, whether sending is possible). ``create_app`` builds the
ASGI app: the MCP endpoint at ``/mcp`` (Streamable HTTP of ``mcp==2.3.0``,
stateless, one JSON response per request), the ``/v1`` routes and the health
routes, behind the bearer gate. Its lifespan starts the page side and the
SDK's session manager, and stops both.

The tool-call middleware enforces the contract's order of checks for a tool
call -- token, account, input, tool body -- and puts every SDK-made failure
into an envelope too, so a caller only ever reads ``{ok, data, error, meta}``.
"""

import inspect
import logging
import os
import shutil
import threading
from contextlib import asynccontextmanager
from typing import Annotated, Any, Optional

import mcp_types
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field, ValidationError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException

from douyin4u import __version__
from douyin4u.service import envelope, http, tools
from douyin4u.service.clock import new_id, now_ms
from douyin4u.service.capture import Captures, grab_display
from douyin4u.service.config import Settings
from douyin4u.service.errors import ServiceError
from douyin4u.service.jobs import Jobs
from douyin4u.service.media import Media, http_fetch
from douyin4u.service.port import Channel, PageStatus
from douyin4u.service.status import PageMonitor, account_status, readiness
from douyin4u.service.store import Store

logger = logging.getLogger(__name__)

ACCOUNT_ID = "default"
# How long a stop waits for requests still open (a long poll can hold one for
# 60 s) before the lifespan stops the service: compose gives 30 s in all.
GRACEFUL_SHUTDOWN_S = 3
FAKE_PAGE_BANNER = "FAKE PAGE MODE: no real Douyin account is attached."
READ_ONLY = mcp_types.ToolAnnotations(read_only_hint=True, open_world_hint=False)
JOB_CREATING = mcp_types.ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                                         open_world_hint=True)


def instructions(settings: Settings) -> str:
    body = (f"douyin4u API {envelope.API_VERSION}. Every tool result is an envelope {{ok, data, error, meta}} "
            "in structuredContent (mirrored as JSON text). Rely on error.code, not error.message. account_id is "
            "optional and defaults to \"default\". Sending is never confirmed as delivered.")
    return f"{FAKE_PAGE_BANNER} {body}" if settings.fake_page_mode else body


class Sink:
    """The ``IngestSink`` the page thread is given: the store, plus the record
    that the index could not be written (the state table's "failed").

    The record is kept per sink method: a failed ``on_messages`` is cleared
    only by an ``on_messages`` that succeeds, never by the roster write of the
    next scan tick, which would report ``ready`` while a fan's messages are
    not being indexed.
    """

    def __init__(self, service: "Service"):
        self._service = service
        self._lock = threading.Lock()
        self._failing = set()

    @property
    def has_job_executor(self) -> bool:
        return self._service.jobs.running

    def first_start_ms(self) -> Optional[int]:
        return self._service.store.first_start_ms()

    def positions(self):
        return self._service.store.positions()

    def repair_times(self):
        return self._service.store.repair_times()

    def on_repair_times(self, times) -> None:
        # Not through _write: a time that cannot be kept is not the index's "failed" (a roster or message write that
        # cannot be made is), and only a later repair would clear it. The page side logs the raise.
        self._service.store.set_repair_times(times)

    def on_roster(self, rows) -> None:
        self._write("on_roster", self._service.store.on_roster, rows)
        self._service.jobs.wake()

    def on_messages(self, conversation_id, messages, position) -> None:
        rows = self._write("on_messages", self._service.store.on_messages, conversation_id, messages, position)
        self._write("on_messages", self._service.jobs.on_ingested, conversation_id, rows)

    def on_page_state(self, state, detail, at_ms) -> None:
        self._service.monitor.on_page_state(state, detail, at_ms)
        if state == "ready":
            # The page thread starts its own clock at the same read.
            self._service.store.note_ready(at_ms)
        else:
            self._service.jobs.page_left_ready()
        self._service.jobs.wake()

    def on_line_sent(self, line) -> None:
        self._write("on_line_sent", self._service.jobs.on_line_sent, line)

    def _write(self, method: str, fn, *args):
        try:
            result = fn(*args)
        except Exception:
            logger.exception(f"[douyin4u.service] {method}: the index write failed")
            with self._lock:
                self._failing.add(method)
                self._service.monitor.index_writable = False
            raise
        with self._lock:
            self._failing.discard(method)
            self._service.monitor.index_writable = not self._failing
        return result


class Service:
    def __init__(self, settings: Settings, channel: Channel, *, clock=now_ms, store: Optional[Store] = None,
                 fetch=http_fetch, grab=grab_display):
        self.settings = settings
        self.channel = channel
        self.clock = clock
        self.version = __version__
        os.makedirs(settings.data_dir, exist_ok=True)
        self.store = store or Store(os.path.join(settings.data_dir, "index.sqlite3"), clock=clock,
                                    chat_host=settings.chat_host)
        self.monitor = PageMonitor(self.store, clock)
        self.jobs = Jobs(self)
        self.media = Media(self.store, timeout_s=settings.media_timeout_s, fetch=fetch,
                           fake_page=settings.chat_url if settings.fake_page_mode else None)
        self.captures = Captures(os.path.join(settings.data_dir, "captures"), settings.display, clock=clock,
                                 ephemeral_ttl_s=settings.capture_ttl_s, grab=grab)
        self.sink = Sink(self)
        self.started_ms = clock()

    # -------------------------------------------------------------- lifecycle
    def start(self) -> None:
        """Recovery first (a job left running may have sent lines), then the page side, then the executor."""
        self.monitor.shutting_down = False
        self.captures.prune()
        self.jobs.recover()
        self.channel.start(self.sink)
        self.jobs.start()

    def stop(self) -> None:
        self.monitor.shutting_down = True
        self.jobs.stop()
        self.channel.stop()

    # ------------------------------------------------------------- questions
    def page(self) -> PageStatus:
        """The page side's snapshot; a page side that cannot answer is a stopped one."""
        try:
            return self.channel.page_status()
        except Exception as e:
            logger.error(f"[douyin4u.service] page status unreadable: {e}")
            return PageStatus(thread_running=False, detail="the page side did not answer")

    @property
    def executor_running(self) -> bool:
        return self.jobs.running

    @property
    def media_available(self) -> bool:
        return True  # a fetch needs the CDN, not the page

    @property
    def send_available(self) -> bool:
        return self.settings.send_cap_set and self.executor_running

    def evaluate(self):
        page = self.page()
        derived, since, last = self.monitor.evaluate(page)
        block = readiness(derived.state, display_set=self.settings.display is not None,
                          send_cap_set=self.settings.send_cap_set, executor_running=self.executor_running,
                          media_available=self.media_available)
        return page, derived, since, last, block

    def account_status(self, account_id: str = ACCOUNT_ID) -> dict:
        page, derived, since, last, block = self.evaluate()
        return account_status(account_id=account_id, page=page, derived=derived, state_since_ms=since,
                              last_transition=last, page_since_ms=self.monitor.page_since(), now_ms=self.clock(),
                              readiness_block=block, job_counts=self.store.job_counts(),
                              detector=f"douyin4u/{self.version}")

    def collecting(self) -> bool:
        return self.evaluate()[1].state == "ready"

    def jobs_diagnostics(self, limit: int) -> dict:
        return self.jobs.diagnostics(limit, ACCOUNT_ID)

    def storage(self) -> dict:
        usage = shutil.disk_usage(self.settings.data_dir)
        db = os.path.join(self.settings.data_dir, "index.sqlite3")
        return {
            "data_dir": {"total_bytes": usage.total, "free_bytes": usage.free},
            "db_bytes": os.path.getsize(db) if os.path.exists(db) else 0,
            "archive_bytes": 0, "captures_bytes": 0, "logs_bytes": 0,
            "limits": {"archive_limit_bytes": 0, "captures_limit_bytes": 0, "min_free_disk_bytes": 0},
            "low_disk": False,
        }

    def ready_checks(self) -> dict:
        try:
            self.store.job_counts()
            db_ok = True
        except Exception:
            db_ok = False
        page, derived, _, _, block = self.evaluate()
        shutting_down = self.monitor.shutting_down
        display = self.settings.display is not None
        client = page.thread_running and page.browser.process == "running"
        return {
            "service": {"ok": db_ok and not shutting_down, "db": db_ok, "schema_current": db_ok,
                        "shutting_down": shutting_down},
            "runtime": {"ok": display and client, "display": display, "client_process": client},
            "operations": {op: block[op]["ready"] for op in http.OPERATIONS},
        }


class ToolCtx:
    """What one tool call sees: the service and the call's account."""

    def __init__(self, service: Service, account_id: str):
        self.service = service
        self.account_id = account_id
        self.store = service.store
        self.send_available = service.send_available

    def collecting(self) -> bool:
        return self.service.collecting()


# ================================================================= the MCP side
def _validation_details(exc: ValidationError) -> dict:
    """``{field, reason}`` of the first error -- never the rejected value."""
    errors = exc.errors(include_url=False, include_input=False)
    if not errors:
        return {"field": "", "reason": "invalid"}
    first = errors[0]
    return {"field": ".".join(str(p) for p in first.get("loc", ())), "reason": str(first.get("type", "invalid"))}


class ToolCallMiddleware:
    """Order of checks for every ``tools/call``: token, tool, account, input."""

    def __init__(self, service: Service, specs: dict):
        self._service = service
        self._specs = specs

    def _reject(self, tool: str, account_id: Optional[str], error: ServiceError, log: Optional[str] = None):
        meta = envelope.meta(operation=tool, account_id=account_id, adapter=self._service.settings.adapter,
                             now_ms=self._service.clock())
        if log:
            logger.warning(f"[douyin4u.service] {tool}: {log} (trace {meta['trace_id']})")
        return envelope.call_result(envelope.failure(error, meta))

    async def __call__(self, ctx, call_next):
        if ctx.method != "tools/call":
            return await call_next(ctx)
        params = ctx.params or {}
        tool = params.get("name") if isinstance(params.get("name"), str) else ""
        arguments = params.get("arguments")
        arguments = {} if arguments is None else arguments
        if not http.is_authenticated():
            return self._reject(tool, None, ServiceError("UNAUTHENTICATED", "No authenticated request."))
        spec = self._specs.get(tool)
        if spec is None:
            return self._reject(tool, None, ServiceError("UNKNOWN_TOOL", "No tool with this name is registered.",
                                                         details={"tool": tool}))
        if not isinstance(arguments, dict):
            return self._reject(tool, None, ServiceError("INVALID_ARGUMENT", "Tool arguments must be an object.",
                                                         details={"field": "", "reason": "not_an_object"}))
        account = arguments.get("account_id", None)
        account = ACCOUNT_ID if account is None else account
        if not isinstance(account, str):
            return self._reject(tool, None, ServiceError("INVALID_ARGUMENT", "account_id must be a string.",
                                                         details={"field": "account_id", "reason": "string_type"}))
        if account != ACCOUNT_ID:
            return self._reject(tool, None, ServiceError("ACCOUNT_NOT_FOUND", "Unknown account.",
                                                         details={"account_id": account}))
        try:
            spec.input_model.model_validate(arguments)
        except ValidationError as exc:
            return self._reject(tool, account, ServiceError("INVALID_ARGUMENT", "Tool arguments failed validation.",
                                                            details=_validation_details(exc)))
        result = await call_next(ctx)
        wire = result.model_dump(mode="json", by_alias=True, exclude_none=True) if hasattr(result, "model_dump") \
            else result
        if isinstance(wire, dict) and wire.get("isError") and not wire.get("structuredContent"):
            # An SDK-made failure: never passed through as free text.
            return self._reject(tool, account, ServiceError("INTERNAL_ERROR",
                                                            "Unexpected failure; see trace_id in the service log."),
                                log="SDK failure replaced by an envelope")
        return result


def _signature(model) -> inspect.Signature:
    """Keyword-only parameters mirroring ``model``, so the SDK publishes its schema."""
    params = []
    for name, info in model.model_fields.items():
        extra = {"description": info.description} if info.description else {}
        annotation = Annotated[(info.annotation, *info.metadata, Field(**extra))]
        default = inspect.Parameter.empty if info.is_required() else info.get_default(call_default_factory=True)
        params.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=annotation))
    return inspect.Signature(params, return_annotation=Annotated[mcp_types.CallToolResult, envelope.EnvelopeSchema])


def _tool_function(spec: tools.ToolSpec, service: Service):
    async def tool_fn(**kwargs: Any) -> mcp_types.CallToolResult:
        account = kwargs.get("account_id") or ACCOUNT_ID
        meta = envelope.meta(operation=spec.name, account_id=account, adapter=service.settings.adapter,
                             now_ms=service.clock())
        try:
            inp = spec.input_model.model_validate(kwargs)
            out = await spec.handler(inp, ToolCtx(service, account))
        except ServiceError as e:
            return envelope.call_result(envelope.failure(e, meta))
        except Exception:
            logger.exception(f"[douyin4u.service] {spec.name} raised (trace {meta['trace_id']})")
            error = ServiceError("INTERNAL_ERROR", "Unexpected failure; see trace_id in the service log.")
            return envelope.call_result(envelope.failure(error, meta))
        if isinstance(out, tools.ToolOutput):
            return envelope.call_result(envelope.success(out.data, meta), out.images)
        return envelope.call_result(envelope.success(out, meta))

    tool_fn.__name__ = spec.name
    tool_fn.__doc__ = spec.description
    tool_fn.__signature__ = _signature(spec.input_model)
    return tool_fn


def build_mcp(service: Service) -> MCPServer:
    specs = {spec.name: spec for spec in tools.TOOLS}
    server = MCPServer(name="douyin4u", version=__version__, instructions=instructions(service.settings),
                       middleware=[ToolCallMiddleware(service, specs)])
    for spec in specs.values():
        server.add_tool(_tool_function(spec, service), name=spec.name, description=spec.description,
                        annotations=JOB_CREATING if spec.job else READ_ONLY, structured_output=True)
    return server


# ================================================================ the HTTP app
def create_app(service: Service, extra_routes=(), *, manage_lifecycle: bool = True):
    """The ASGI app. ``.starlette`` is the routed app inside the bearer gate.

    With ``manage_lifecycle`` the lifespan also starts and stops the service
    (page side and executor); a caller that owns the service passes False.
    """
    settings = service.settings
    mcp_server = build_mcp(service)
    mcp_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, json_response=True, host=settings.host,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                                     allowed_hosts=list(settings.allowed_hosts),
                                                     allowed_origins=list(settings.allowed_origins)))

    @asynccontextmanager
    async def lifespan(app):
        if manage_lifecycle:
            service.start()
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            if manage_lifecycle:
                service.stop()

    def http_error(request, exc):
        trace_id = None
        if isinstance(exc, ServiceError):
            error, status = exc, None
        elif isinstance(exc, HTTPException) and exc.status_code == 404:
            error, status = ServiceError("NOT_FOUND", "Unknown route."), 404
        elif isinstance(exc, HTTPException) and exc.status_code == 405:
            error, status = ServiceError("INVALID_ARGUMENT", "Method not allowed.",
                                         details={"reason": "method_not_allowed"}), 405
        else:
            trace_id = new_id("trc", service.clock())
            logger.exception(f"[douyin4u.service] unhandled error on {request.url.path} (trace {trace_id})")
            error, status = ServiceError("INTERNAL_ERROR", "Unexpected failure; see trace_id in the service log."), 500
        route = request.scope.get("route")
        template = getattr(route, "path", None) or http.route_template(request.url.path)
        return http.error_response(error, operation=f"{request.method} {template}", adapter=settings.adapter,
                                   now_ms=service.clock(), account_id=request.path_params.get("account_id"),
                                   status=status, trace_id=trace_id)

    starlette = Starlette(
        routes=http.health_routes(service) + http.media_routes(service) + http.capture_routes(service)
        + http.upload_routes(service) + list(extra_routes)
        + list(mcp_app.routes),
        lifespan=lifespan,
        exception_handlers={ServiceError: http_error, HTTPException: http_error, Exception: http_error},
    )
    gate = http.BearerAuth(starlette, token=settings.token, adapter=settings.adapter, clock=service.clock)
    gate.starlette = starlette
    gate.mcp_server = mcp_server
    return gate


def serve(service: Service) -> None:  # pragma: no cover - runs until stopped
    """Until SIGTERM or SIGINT: uvicorn stops taking requests, waits
    ``GRACEFUL_SHUTDOWN_S`` for open ones, then the lifespan stops the
    service (the executor, then the page side and the Chrome it started)."""
    import uvicorn

    uvicorn.run(create_app(service), host=service.settings.host, port=service.settings.port, log_level="info",
                timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S)


__all__ = ["ACCOUNT_ID", "FAKE_PAGE_BANNER", "Service", "create_app", "instructions", "serve"]
