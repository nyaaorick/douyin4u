# encoding:utf-8

"""The service's settings, read from the environment once, failing closed.

Every variable carries the ``DOUYIN4U_`` prefix. Two refuse a start rather
than default: the bearer token (the contract's Authentication: the service
never runs without one) and the data directory (it holds every fan's
position, and a relative or guessed path would lose them on the next start
from another directory). A send cap that is unset is not an error: it means
no send is allowed, which the send path reports.
"""

import os
from dataclasses import dataclass
from typing import Mapping, Optional, Tuple
from urllib.parse import urlparse

from douyin4u.browser import CHAT_URL, valid_chat_url

DEFAULT_ALLOWED_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
DEFAULT_ALLOWED_ORIGINS = ("http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*")
# Douyin's real chat page lives on this host; a chat URL on any other is fake-page mode.
DOUYIN_HOST = "www.douyin.com"


class ConfigError(ValueError):
    """The environment does not allow the service to start; the message says why."""


@dataclass(frozen=True)
class Settings:
    token: str
    data_dir: str
    chat_url: str = CHAT_URL
    host: str = "127.0.0.1"
    port: int = 8080
    allowed_hosts: Tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    allowed_origins: Tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
    public_base_url: Optional[str] = None
    display: Optional[str] = None
    max_sends_per_hour: Optional[int] = None
    max_sends_per_day: Optional[int] = None
    # wechat-heron's defaults (06-contracts-runtime.md, CON-CFG).
    job_default_ttl_s: int = 900
    job_max_queue: int = 200
    max_text_chars: int = 4000
    inline_image_max_bytes: int = 1_048_576
    max_upload_bytes: int = 104_857_600
    upload_ttl_s: int = 86_400
    capture_ttl_s: int = 900
    reconcile_interval_s: int = 30
    reconcile_max_attempts: int = 10
    media_timeout_s: float = 15.0

    def __post_init__(self):
        if not (self.token or "").strip():
            raise ConfigError("DOUYIN4U_MCP_TOKEN is unset or empty: the service never runs without authentication")

    @property
    def fake_page_mode(self) -> bool:
        """A chat URL on any host but ``www.douyin.com`` (douyin-mcp.md,
        Configuration): the host decides, never the port or the path, so no
        URL on Douyin's own host can open the fake page's media source."""
        return urlparse(self.chat_url).hostname != DOUYIN_HOST

    @property
    def adapter(self) -> str:
        """``meta.adapter``: "simulator" in fake-page mode, else "browser"."""
        return "simulator" if self.fake_page_mode else "browser"

    @property
    def send_cap_set(self) -> bool:
        return self.max_sends_per_hour is not None and self.max_sends_per_day is not None


def _int(env: Mapping[str, str], name: str, default=None, minimum: int = 0):
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    return value


def _list(env: Mapping[str, str], name: str, default: Tuple[str, ...]) -> Tuple[str, ...]:
    raw = (env.get(name) or "").strip()
    return tuple(p.strip() for p in raw.split(",") if p.strip()) if raw else default


def load_settings(env: Mapping[str, str] = None) -> Settings:
    env = os.environ if env is None else env
    token = (env.get("DOUYIN4U_MCP_TOKEN") or "").strip()
    if not token:
        raise ConfigError("DOUYIN4U_MCP_TOKEN is unset or empty: the service never runs without authentication")
    if not token.isascii():
        # An HTTP header carries it as latin-1 bytes: a non-ASCII token could never match.
        raise ConfigError("DOUYIN4U_MCP_TOKEN must be ASCII: no request could ever carry it")
    data_dir = (env.get("DOUYIN4U_DATA_DIR") or "").strip()
    if not data_dir or not os.path.isabs(data_dir):
        raise ConfigError("DOUYIN4U_DATA_DIR must be set to an absolute path: it holds every fan's position")
    chat_url = (env.get("DOUYIN4U_CHAT_URL") or "").strip() or CHAT_URL
    if not valid_chat_url(chat_url):
        raise ConfigError(f"DOUYIN4U_CHAT_URL must be an http(s) URL with a host, got {chat_url!r}")
    return Settings(
        token=token,
        data_dir=data_dir,
        chat_url=chat_url,
        host=(env.get("DOUYIN4U_HOST") or "").strip() or "127.0.0.1",
        port=_int(env, "DOUYIN4U_PORT", 8080, minimum=1),
        allowed_hosts=_list(env, "DOUYIN4U_ALLOWED_HOSTS", DEFAULT_ALLOWED_HOSTS),
        allowed_origins=_list(env, "DOUYIN4U_ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS),
        public_base_url=(env.get("DOUYIN4U_PUBLIC_BASE_URL") or "").strip().rstrip("/") or None,
        display=(env.get("DOUYIN4U_DISPLAY") or "").strip() or None,
        max_sends_per_hour=_int(env, "DOUYIN4U_MAX_SENDS_PER_HOUR"),
        max_sends_per_day=_int(env, "DOUYIN4U_MAX_SENDS_PER_DAY"),
    )
