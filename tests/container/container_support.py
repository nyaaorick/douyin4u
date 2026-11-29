# encoding:utf-8

"""What the container tests share: one compose project per test module, with throwaway secrets, ports and volumes,
plus the fake-page CDP driver (``FakePage``), the MCP client wrapper (``Agent``) and polling helper (``until``).

A module's fixture opens a ``Stack`` with ``running_stack(...)`` and the compose files it wants. The project has its
own name, so its named volumes (the profile, the data) and its loopback ports are its own and are removed with it
(``down --volumes``); the secrets are files of a temporary directory; nothing reaches a real Douyin account.

A Docker VM that shares only your home folder (Colima, Docker Desktop) cannot see the system temporary directory:
set DOUYIN4U_TEST_TMPDIR to a directory under your home.
"""

import asyncio
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("DOUYIN4U_TEST_IMAGE")
SERVICE = "douyin4u"
HEALTHY_TIMEOUT_SECONDS = 180
AGENT_TIMEOUT_S = 120  # one MCP call, a long poll included
RESTING = ("locally_confirmed", "succeeded", "failed", "unknown", "cancelled")

requires_image = pytest.mark.skipif(not IMAGE, reason="set DOUYIN4U_TEST_IMAGE to an image built by docker/build.sh")

# Runs inside the service container, as uid 1000, in the service's own venv: the debug port is on its loopback.
CDP_EVAL = """
import json, os, sys
from playwright.sync_api import sync_playwright

expression, argument = sys.argv[1], json.loads(sys.argv[2])
with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:%s" % os.environ["DOUYIN4U_CDP_PORT"])
    pages = [pg for ctx in browser.contexts for pg in ctx.pages if "/chat" in pg.url]
    if not pages:
        sys.exit("no fake chat page is open in Chrome")
    print(json.dumps(pages[0].evaluate(expression, argument)))
"""


def load_fingerprint_module():
    """tools/fingerprint.py as a module: its WebSocket client is what the container tests talk to noVNC and CDP with."""
    spec = importlib.util.spec_from_file_location("douyin4u_fingerprint_tool", ROOT / "tools" / "fingerprint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def lock(key):
    for line in (ROOT / "docker" / "lock.env").read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    raise KeyError(key)


class Stack:
    def __init__(self, project, files, env, novnc_port, publish_port, password, token):
        self.project = project
        self.files = files
        self.env = env
        self.novnc_port = novnc_port
        self.publish_port = publish_port
        self.password = password
        self.token = token

    @property
    def mcp_url(self):
        return f"http://127.0.0.1:{self.publish_port}"

    def compose(self, *args, check=True, timeout=300):
        files = [arg for f in self.files for arg in ("-f", str(f))]
        return subprocess.run(["docker", "compose", "-p", self.project, *files, *args],
                              env=self.env, capture_output=True, text=True, check=check, timeout=timeout)

    def container_id(self, service=SERVICE):
        return self.compose("ps", "-q", service).stdout.strip()

    def exec(self, *argv, user="1000", timeout=300, check=True):
        return self.compose("exec", "-T", "--user", user, SERVICE, *argv, timeout=timeout, check=check)

    def health(self, service=SERVICE):
        return subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", self.container_id(service)],
                              capture_output=True, text=True).stdout.strip()

    def inspect_state(self, service=SERVICE):
        """``(StartedAt, Running, RestartCount)`` for *service*, to verify the container itself did not restart."""
        cid = self.container_id(service)
        state = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .State}}", cid],
                                          capture_output=True, text=True, check=True).stdout)
        restarts = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .RestartCount}}", cid],
                                             capture_output=True, text=True, check=True).stdout)
        return state["StartedAt"], state["Running"], restarts

    def logs(self, tail=80):
        return self.compose("logs", "--no-color", "--tail", str(tail), check=False).stdout

    def wait_healthy(self, timeout=HEALTHY_TIMEOUT_SECONDS):
        deadline = time.monotonic() + timeout
        while True:
            health = self.health()
            if health == "healthy":
                return
            if time.monotonic() > deadline:
                logs = self.compose("logs", "--no-color", check=False).stdout
                pytest.fail(f"not healthy after {timeout} s ({health}):\n{logs}")
            time.sleep(2)


def until(predicate, seconds, what, on_timeout=None):
    """The predicate's first truthy value. One that raises is not yet true either (Chrome or the service is still
    starting); the last such error is in the failure."""
    deadline = time.monotonic() + seconds
    last = None
    while True:
        try:
            value = predicate()
            if value:
                return value
        except Exception as error:  # noqa: BLE001 - any failure of a probe means "not yet"
            last = f"{type(error).__name__}: {error}"
        if time.monotonic() > deadline:
            detail = on_timeout() if on_timeout else ""
            pytest.fail(f"{what} did not happen within {seconds} s (last error: {last})\n{detail}")
        time.sleep(1)


class FakePage:
    """The fake chat page in the service container's Chrome, driven through ``window.__fake``."""

    def __init__(self, stack):
        self._stack = stack

    def evaluate(self, expression, argument=None):
        run = self._stack.exec("python", "-c", CDP_EVAL, expression, json.dumps(argument))
        return json.loads(run.stdout)

    def load(self, spec):
        self.evaluate("(spec) => { window.__fake.load(spec); return true; }", spec)

    def receive(self, sec_uid, message):
        self.evaluate("(a) => { window.__fake.receive(a.sec_uid, a.message); return true; }",
                      {"sec_uid": sec_uid, "message": message})

    def state(self):
        return json.loads(self.evaluate("() => window.__fake.state()"))

    def conversation(self, sec_uid):
        return next(c for c in self.state()["conversations"] if c["secUid"] == sec_uid)


class Agent:
    """What the agent sees of the service: the MCP tools and the two HTTP routes, with the bearer token."""

    def __init__(self, stack):
        self._stack = stack
        self._headers = {"Authorization": f"Bearer {stack.token}"}

    def call(self, tool, **arguments):
        """The tool's result envelope ``{ok, data, error, meta}``."""
        return asyncio.run(self._call(tool, arguments))

    async def _call(self, tool, arguments):
        # Imported lazily so container tests that do not need MCP (baseline, session parts) work without [mcp].
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        async with httpx2.AsyncClient(headers=self._headers, timeout=AGENT_TIMEOUT_S) as http, \
                Client(streamable_http_client(f"{self._stack.mcp_url}/mcp", http_client=http)) as client:
            result = await client.call_tool(tool, arguments)
        envelope = result.structured_content
        assert isinstance(envelope, dict) and set(envelope) == {"ok", "data", "error", "meta"}, result
        return envelope

    def data(self, tool, **arguments):
        envelope = self.call(tool, **arguments)
        assert envelope["ok"], envelope["error"]
        return envelope["data"]

    def http(self, method, path, body=None, headers=None, authorized=True):
        request = urllib.request.Request(self._stack.mcp_url + path, data=body, method=method,
                                         headers={**(self._headers if authorized else {}), **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=AGENT_TIMEOUT_S) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def upload(self, data, filename):
        status, _, body = self.http("POST", "/v1/accounts/default/uploads", data,
                                    {"X-Heron-Filename": filename, "Content-Type": "application/octet-stream"})
        assert status == 201, body
        return json.loads(body)["data"]

    def settled_cursor(self):
        """The cursor past everything indexed, once the index has been quiet for a read: what a client that has
        'seen everything so far' holds."""
        cursor = "earliest"
        while True:
            page = self.data("douyin_list_messages", cursor=cursor, limit=200)
            cursor = page["next_cursor"]
            if not page["messages"]:
                return cursor
            time.sleep(3)

    def await_job(self, job):
        """The job once it rests: a send is a job, and the first call may return before it ends."""
        until(lambda: job["state"] in RESTING or self._poll(job), AGENT_TIMEOUT_S, f"job {job['job_id']} resting")
        return job

    def _poll(self, job):
        job.update(self.data("douyin_get_job", job_id=job["job_id"], wait_ms=30000)["job"])
        return job["state"] in RESTING

    def reached(self, job, state):
        events = self.data("douyin_get_job", job_id=job["job_id"], include_events=True)["job"]["events"]
        return state in [e["to_state"] for e in events]


@contextmanager
def running_stack(*files):
    """``docker compose up -d`` of ``files`` (compose.yaml first), healthy, then the Stack; removed with its volumes."""
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode != 0:
        pytest.fail(f"DOUYIN4U_TEST_IMAGE={IMAGE} does not exist; build it with docker/build.sh")
    with tempfile.TemporaryDirectory(prefix="douyin4u-test-", dir=os.environ.get("DOUYIN4U_TEST_TMPDIR")) as tmp:
        password = secrets.token_hex(4)  # 8 characters: all of them count in VNC authentication
        token = "row10-" + secrets.token_urlsafe(24)
        password_file, token_file = Path(tmp) / "vnc_password", Path(tmp) / "mcp_token"
        for path, value in ((password_file, password), (token_file, token)):
            path.write_text(value + "\n", encoding="utf-8")
            path.chmod(0o644)  # bind-mounted as a secret; the entrypoint (root) copies it for uid 1000
        novnc_port, publish_port = free_port(), free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOUYIN4U_")}
        env.update(DOUYIN4U_IMAGE=IMAGE, DOUYIN4U_VNC_PASSWORD_FILE=str(password_file),
                   DOUYIN4U_MCP_TOKEN_FILE=str(token_file), DOUYIN4U_NOVNC_PORT=str(novnc_port),
                   DOUYIN4U_PUBLISH_PORT=str(publish_port))
        stack = Stack(f"douyin4u-test-{uuid.uuid4().hex[:8]}", files, env, novnc_port, publish_port, password, token)
        try:
            stack.compose("up", "-d")
            stack.wait_healthy()
            yield stack
        finally:
            stack.compose("down", "--volumes", "--remove-orphans", check=False)
