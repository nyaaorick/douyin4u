# encoding:utf-8

"""Error codes (wechat-heron's CON-ERR, plus douyin-mcp.md's ``SEND_PARTIAL``).

The set is open: a code here is stable upper snake case, with the HTTP status
the ``/v1`` routes answer it with (MCP always answers 200 with an envelope)
and whether repeating the identical call later may succeed. Only the codes
this service can produce are listed. ``ServiceError`` is what tool bodies and
the job machinery raise; the MCP and HTTP layers turn it into an envelope.
"""

from typing import Any, Dict, NamedTuple, Optional


class ErrorSpec(NamedTuple):
    http_status: Optional[int]  # None: a job-only or MCP-only code
    retryable: bool


ERROR_SPECS: Dict[str, ErrorSpec] = {
    "INVALID_ARGUMENT": ErrorSpec(400, False),
    "UNKNOWN_TOOL": ErrorSpec(None, False),
    "UNAUTHENTICATED": ErrorSpec(401, False),
    "NOT_FOUND": ErrorSpec(404, False),
    "ACCOUNT_NOT_FOUND": ErrorSpec(404, False),
    "CONVERSATION_NOT_FOUND": ErrorSpec(404, False),
    "MEDIA_NOT_FOUND": ErrorSpec(404, False),
    "JOB_NOT_FOUND": ErrorSpec(404, False),
    "CAPTURE_NOT_FOUND": ErrorSpec(404, False),
    "INVALID_CURSOR": ErrorSpec(400, False),
    "UNSUPPORTED": ErrorSpec(501, False),
    "RUNTIME_UNAVAILABLE": ErrorSpec(503, True),
    "CAPTURE_FAILED": ErrorSpec(503, True),
    "OPERATION_TIMEOUT": ErrorSpec(504, True),
    "ACCOUNT_NOT_READY": ErrorSpec(409, True),
    "ACCOUNT_RESTRICTED": ErrorSpec(409, False),
    "TARGET_UNVERIFIABLE": ErrorSpec(409, False),
    "TARGET_VERIFICATION_FAILED": ErrorSpec(None, False),
    "CONTENT_READBACK_MISMATCH": ErrorSpec(None, False),
    "UI_STEP_FAILED": ErrorSpec(None, True),
    "SEND_REJECTED_BY_CLIENT": ErrorSpec(None, False),
    "SEND_PARTIAL": ErrorSpec(None, False),
    "OUTCOME_UNKNOWN": ErrorSpec(None, False),
    "SEND_NOT_OBSERVED": ErrorSpec(None, False),
    "IDEMPOTENCY_CONFLICT": ErrorSpec(409, False),
    "PRIOR_OUTCOME_UNKNOWN": ErrorSpec(409, False),
    "RETRY_NOT_ALLOWED": ErrorSpec(409, False),
    "QUEUE_FULL": ErrorSpec(429, True),
    "JOB_NOT_CANCELLABLE": ErrorSpec(409, False),
    "JOB_EXPIRED": ErrorSpec(None, False),
    "MEDIA_EXPIRED": ErrorSpec(410, False),
    "VARIANT_NOT_AVAILABLE": ErrorSpec(404, False),
    "UNSUPPORTED_MEDIA": ErrorSpec(415, False),
    # A job-only code in wechat-heron; here douyin_fetch_media and the media
    # route answer it at once, and an upstream that served bad bytes is a 502.
    "MEDIA_VERIFICATION_FAILED": ErrorSpec(502, False),
    "UPLOAD_TOO_LARGE": ErrorSpec(413, False),
    "UPLOAD_HASH_MISMATCH": ErrorSpec(422, False),
    "UPLOAD_INCOMPLETE": ErrorSpec(400, True),
    "SERVICE_SHUTTING_DOWN": ErrorSpec(503, True),
    "INTERNAL_ERROR": ErrorSpec(500, False),
}


def error_spec(code: str) -> ErrorSpec:
    """An unknown code (the set is open) is a 500 and not retryable."""
    return ERROR_SPECS.get(code, ErrorSpec(500, False))


def http_status_for(code: str) -> int:
    """The ``/v1`` status of ``code``; a job-only code surfaced there is a 500."""
    return error_spec(code).http_status or 500


class ServiceError(Exception):
    """A failure with a contract error code.

    ``message`` is English and never carries message text, tokens or paths.
    ``retryable`` defaults to the code's own value.
    """

    def __init__(self, code: str, message: str, *, details: Optional[Dict[str, Any]] = None,
                 retryable: Optional[bool] = None, retry_after_ms: Optional[int] = None,
                 next_action: Optional[Dict[str, str]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})
        self.retryable = error_spec(code).retryable if retryable is None else retryable
        self.retry_after_ms = retry_after_ms
        self.next_action = next_action

    def to_object(self) -> Dict[str, Any]:
        """The contract's ``ErrorObject``."""
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "retry_after_ms": self.retry_after_ms,
            "details": self.details,
            "next_action": self.next_action,
        }
