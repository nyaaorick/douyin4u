# encoding:utf-8

"""What the container tests share: one compose project per test module, with throwaway secrets, ports and volumes.

A module's fixture opens a ``Stack`` with ``running_stack(...)`` and the compose files it wants. The project has its
own name, so its named volumes (the profile, the data) and its loopback ports are its own and are removed with it
(``down --volumes``); the secrets are files of a temporary directory; nothing reaches a real Douyin account.

A Docker VM that shares only your home folder (Colima, Docker Desktop) cannot see the system temporary directory:
set DOUYIN4U_TEST_TMPDIR to a directory under your home.
"""

import importlib.util
import os
import secrets
import socket
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("DOUYIN4U_TEST_IMAGE")
SERVICE = "douyin4u"
HEALTHY_TIMEOUT_SECONDS = 180

requires_image = pytest.mark.skipif(not IMAGE, reason="set DOUYIN4U_TEST_IMAGE to an image built by docker/build.sh")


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
