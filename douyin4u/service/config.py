# encoding:utf-8

"""The service's settings, read from the environment once, failing closed.

Every variable carries the ``DOUYIN4U_`` prefix. Two refuse a start rather
than default: the bearer token (the contract's Authentication: the service
never runs without one) and the data directory (it holds every fan's
position, and a relative or guessed path would lose them on the next start
from another directory). A send cap that is unset is not an error: it means
no send is allowed, which the send path reports.

``page_options`` reads the page side's: the image's browser, its flags file,
the profile and the debug port (docker/Dockerfile), and the creator's active
hours. None has a default: the library starts no browser it was not named,
and attaches to no port it was not given.
"""

import os
from dataclasses import dataclass
from typing import Mapping, Optional, Tuple
from urllib.parse import urlparse

from douyin4u.browser import CHAT_URL, flags_problem, profile_lock_problem, resolve_browser_path, valid_chat_url
from douyin4u.humanize import parse_daily_window

# Behind the tunnel without its Access policy the bearer token is the only gate on the internet: a short one is no
# gate. 32 characters is what `openssl rand -hex 16` makes.
MIN_TOKEN_CHARS = 32
DEFAULT_ALLOWED_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
DEFAULT_ALLOWED_ORIGINS = ("http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*")
# Douyin's real chat page lives on this host; a chat URL on any other is fake-page mode.
DOUYIN_HOST = "www.douyin.com"
# Chrome's debug port is bound to loopback, inside the container.
CDP_HOST = "127.0.0.1"
# The default debug port: a page can probe for it, and it is where any Chrome
# started with a debug port listens, a developer's own browser among them.
REFUSED_CDP_PORTS = (9222,)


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
    def chat_host(self) -> str:
        """The chat URL's host: what an index is made for (douyin-mcp.md, The index's page)."""
        return urlparse(self.chat_url).hostname or ""

    @property
    def fake_page_mode(self) -> bool:
        """A chat URL on any host but ``www.douyin.com`` (douyin-mcp.md,
        Configuration): the host decides, never the port or the path, so no
        URL on Douyin's own host can open the fake page's media source."""
        return self.chat_host != DOUYIN_HOST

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


def _flags(env: Mapping[str, str]) -> Tuple[str, ...]:
    """The flags file's flags, one per line; blank lines and ``#`` comments
    dropped. Unset: no flags."""
    path = (env.get("DOUYIN4U_CHROME_FLAGS_FILE") or "").strip()
    if not path:
        return ()
    try:
        with open(path, encoding="utf-8") as f:
            lines = [line.strip() for line in f]
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"DOUYIN4U_CHROME_FLAGS_FILE {path!r} cannot be read: {e}") from None
    flags = tuple(line for line in lines if line and not line.startswith("#"))
    problem = flags_problem(flags)
    if problem:
        raise ConfigError(f"DOUYIN4U_CHROME_FLAGS_FILE {path!r}: {problem}")
    return flags


def page_options(env: Mapping[str, str] = None) -> dict:
    """The page side's settings: ``douyin4u.client.Douyin``'s keyword arguments,
    ``cdp_url`` included. Refuses what the client would only refuse later,
    when its browser is launched: an executable that is not one, a flag the
    launcher forbids, a profile another live Chrome holds."""
    env = os.environ if env is None else env
    chrome = (env.get("DOUYIN4U_CHROME") or "").strip()
    if not resolve_browser_path(chrome):
        raise ConfigError(f"DOUYIN4U_CHROME must name the browser's executable file, got {chrome!r}")
    flags = _flags(env)
    profile = (env.get("DOUYIN4U_PROFILE_DIR") or "").strip()
    if not profile or not os.path.isabs(profile):
        raise ConfigError("DOUYIN4U_PROFILE_DIR must be set to an absolute path: the logged-in session lives there")
    locked = profile_lock_problem(profile)
    if locked:
        raise ConfigError(f"DOUYIN4U_PROFILE_DIR: {locked}")
    port = _int(env, "DOUYIN4U_CDP_PORT", minimum=1)
    if port is None or port > 65535:
        raise ConfigError("DOUYIN4U_CDP_PORT must be Chrome's debug port, 1-65535, "
                          f"got {env.get('DOUYIN4U_CDP_PORT')!r}")
    if port in REFUSED_CDP_PORTS:
        raise ConfigError(f"DOUYIN4U_CDP_PORT must not be {port}: a page can probe the default debug port")
    hours = (env.get("DOUYIN4U_ACTIVE_HOURS") or "").strip() or None
    try:
        parse_daily_window(hours)
    except ValueError as e:
        raise ConfigError(f"DOUYIN4U_ACTIVE_HOURS: {e}") from None
    return {"cdp_url": f"http://{CDP_HOST}:{port}", "launch_browser": True, "browser_path": chrome,
            "browser_flags": flags, "profile_dir": profile, "active_hours": hours}


def load_settings(env: Mapping[str, str] = None) -> Settings:
    env = os.environ if env is None else env
    token = (env.get("DOUYIN4U_MCP_TOKEN") or "").strip()
    if not token:
        raise ConfigError("DOUYIN4U_MCP_TOKEN is unset or empty: the service never runs without authentication")
    if not token.isascii():
        # An HTTP header carries it as latin-1 bytes: a non-ASCII token could never match.
        raise ConfigError("DOUYIN4U_MCP_TOKEN must be ASCII: no request could ever carry it")
    if len(token) < MIN_TOKEN_CHARS:
        raise ConfigError(f"DOUYIN4U_MCP_TOKEN must be at least {MIN_TOKEN_CHARS} characters, got {len(token)}: "
                          "it is the only gate when the service is reached over the internet")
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
