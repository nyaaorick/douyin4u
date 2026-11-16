# encoding:utf-8

"""The douyin4u image as compose.yaml runs it: what must hold before the account ever logs in.

Opt-in and slow. Set DOUYIN4U_TEST_IMAGE to an image built by docker/build.sh
(``douyin4u:dev``); without it every test here is skipped, so the default
``pytest`` run never needs Docker. Each test names the one property it proves.
One compose project (its own name, volumes and loopback port) serves the
module and is removed with its volumes afterwards; no Douyin page is opened.

    docker/build.sh && DOUYIN4U_TEST_IMAGE=douyin4u:dev python -m pytest tests/container -v

The noVNC password file is bind-mounted from a temporary directory. A Docker
VM that shares only your home folder (Colima, Docker Desktop) cannot see the
system one: set DOUYIN4U_TEST_TMPDIR to a directory under your home.

The fingerprint itself is read by tools/fingerprint.py inside the container:
Chrome launched with the image's flags, read on a secure blank page.
"""

import importlib.util
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("DOUYIN4U_TEST_IMAGE")
SERVICE = "douyin4u"
HEALTHY_TIMEOUT_SECONDS = 180

pytestmark = pytest.mark.skipif(not IMAGE, reason="set DOUYIN4U_TEST_IMAGE to an image built by docker/build.sh")


def _load_fingerprint_module():
    spec = importlib.util.spec_from_file_location("douyin4u_fingerprint_tool", ROOT / "tools" / "fingerprint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _lock(key):
    for line in (ROOT / "docker" / "lock.env").read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    raise KeyError(key)


class Stack:
    def __init__(self, project, env, novnc_port, password):
        self.project = project
        self.env = env
        self.novnc_port = novnc_port
        self.password = password

    def compose(self, *args, check=True, timeout=300):
        return subprocess.run(
            ["docker", "compose", "-p", self.project, "-f", str(ROOT / "compose.yaml"), *args],
            env=self.env, capture_output=True, text=True, check=check, timeout=timeout,
        )

    def container_id(self):
        return self.compose("ps", "-q", SERVICE).stdout.strip()

    def exec(self, *argv, user="1000", timeout=300):
        return self.compose("exec", "-T", "--user", user, SERVICE, *argv, timeout=timeout)


@pytest.fixture(scope="module")
def stack():
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode != 0:
        pytest.fail(f"DOUYIN4U_TEST_IMAGE={IMAGE} does not exist; build it with docker/build.sh")
    with tempfile.TemporaryDirectory(prefix="douyin4u-test-", dir=os.environ.get("DOUYIN4U_TEST_TMPDIR")) as tmp:
        password_file = Path(tmp) / "vnc_password"
        password = secrets.token_hex(4)  # 8 characters: all of them count in VNC authentication
        password_file.write_text(password + "\n", encoding="utf-8")
        password_file.chmod(0o644)  # bind-mounted as a secret; the entrypoint (root) copies it for uid 1000
        port = _free_port()
        env = dict(os.environ, DOUYIN4U_IMAGE=IMAGE, DOUYIN4U_VNC_PASSWORD_FILE=str(password_file),
                   DOUYIN4U_NOVNC_PORT=str(port))
        s = Stack(f"douyin4u-test-{uuid.uuid4().hex[:8]}", env, port, password)
        try:
            s.compose("up", "-d")
            deadline = time.monotonic() + HEALTHY_TIMEOUT_SECONDS
            while True:
                health = subprocess.run(
                    ["docker", "inspect", "-f", "{{.State.Health.Status}}", s.container_id()],
                    capture_output=True, text=True,
                ).stdout.strip()
                if health == "healthy":
                    break
                if time.monotonic() > deadline:
                    logs = s.compose("logs", "--no-color", check=False).stdout
                    pytest.fail(f"not healthy after {HEALTHY_TIMEOUT_SECONDS} s ({health}):\n{logs}")
                time.sleep(2)
            yield s
        finally:
            s.compose("down", "--volumes", "--remove-orphans", check=False)


@pytest.fixture(scope="module")
def readout(stack):
    report = json.loads(stack.exec("python3", "/usr/local/lib/douyin4u/fingerprint.py").stdout)
    print(json.dumps(report, ensure_ascii=False, indent=2))  # the read-out, kept in the test log
    return report


def test_language_is_simplified_chinese(readout):
    page = readout["page"]
    assert page["navigator"]["language"] == "zh-CN"
    assert page["navigator"]["languages"][0] == "zh-CN"
    assert page["time"]["intlLocale"] == "zh-CN"
    assert readout["request_headers"]["Accept-Language"].startswith("zh-CN")


def test_time_is_china(readout):
    assert readout["page"]["time"]["timeZone"] == "Asia/Shanghai"
    assert readout["page"]["time"]["offsetMinutes"] == -480


def test_brands_name_google_chrome_at_the_locked_version(readout):
    uad = readout["page"]["userAgentData"]
    assert "Google Chrome" in [b["brand"] for b in uad["brands"]]
    full = {b["brand"]: b["version"] for b in uad["highEntropy"]["fullVersionList"]}
    assert full["Google Chrome"] == _lock("CHROME_VERSION").rsplit("-", 1)[0]
    assert '"Google Chrome"' in readout["request_headers"]["Sec-CH-UA"]


def test_page_is_not_told_it_is_automated(readout):
    nav = readout["page"]["navigator"]
    assert nav["webdriver"] is False
    assert "Headless" not in nav["userAgent"]
    assert "Headless" not in readout["request_headers"]["User-Agent"]


def test_user_agent_is_honest_linux(readout):
    nav = readout["page"]["navigator"]
    assert "X11; Linux x86_64" in nav["userAgent"]
    assert nav["platform"].startswith("Linux")
    assert readout["page"]["userAgentData"]["platform"] == "Linux"
    assert readout["request_headers"]["Sec-CH-UA-Platform"] == '"Linux"'


def test_screen_is_1920x1080x24_with_a_work_area_under_a_panel(readout):
    screen = readout["page"]["screen"]
    assert (screen["width"], screen["height"], screen["colorDepth"]) == (1920, 1080, 24)
    assert screen["availWidth"] == screen["width"]
    assert screen["availHeight"] < screen["height"]
    assert screen["devicePixelRatio"] == 1


def test_cjk_and_emoji_fonts_render(readout):
    fonts = readout["page"]["fonts"]
    assert fonts["Noto Sans CJK SC"] and fonts["Noto Serif CJK SC"]
    assert fonts["Noto Color Emoji"]


def test_webgl_is_software_mesa_not_absent_or_swiftshader(readout):
    # llvmpipe is what a Linux desktop without a GPU driver shows; no WebGL, or
    # SwiftShader, is what headless and automated Chrome show.
    for kind in ("webgl", "webgl2"):
        renderer = readout["page"][kind]["unmaskedRenderer"]
        assert "llvmpipe" in renderer
        assert "SwiftShader" not in renderer


def test_page_sees_an_audio_output(readout):
    audio = readout["page"]["audio"]
    assert audio["sampleRate"] > 0
    assert "audiooutput" in audio["deviceKinds"]


def test_debug_port_is_not_default_loopback_only_and_unpublished(stack, readout):
    image_port = int(stack.exec("printenv", "DOUYIN4U_CDP_PORT").stdout.strip())
    assert image_port != 9222
    listening = readout["launch"]["cdp_listening_on"]
    assert listening and all(addr.startswith("127.0.0.1:") for addr in listening)
    published = subprocess.run(["docker", "port", stack.container_id()], capture_output=True, text=True,
                               check=True).stdout.split()
    assert published == ["6080/tcp", "->", f"127.0.0.1:{stack.novnc_port}"]


def test_chrome_runs_inside_its_own_namespace_sandbox(readout):
    lines = readout["sandbox"]["lines"]
    assert "Layer 1 Sandbox\tNamespace" in lines  # never --no-sandbox
    assert "PID namespaces\tYes" in lines
    assert "Network namespaces\tYes" in lines


def test_chrome_sandbox_is_adequate_on_a_native_kernel(readout):
    host_arch = subprocess.run(["docker", "info", "--format", "{{.Architecture}}"], capture_output=True, text=True,
                               check=True).stdout.strip()
    native = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(host_arch)
    if native != readout["environment"]["machine"]:
        pytest.skip(f"{readout['environment']['machine']} emulated on {host_arch}: an emulator cannot load "
                    "Chrome's seccomp-BPF filters")
    assert "Seccomp-BPF sandbox\tYes" in readout["sandbox"]["lines"]
    assert readout["sandbox"]["adequate"]


def test_novnc_answers_on_host_loopback_and_requires_the_password(stack):
    with urllib.request.urlopen(f"http://127.0.0.1:{stack.novnc_port}/vnc.html", timeout=10) as resp:
        assert resp.status == 200
        assert b"noVNC" in resp.read()
    # Through websockify to x11vnc: the RFB greeting, then the security types offered.
    ws = _load_fingerprint_module().WebSocket.connect(
        f"ws://127.0.0.1:{stack.novnc_port}/websockify", timeout=10, protocols=("binary",))
    try:
        greeting = ws.recv()
        assert greeting.startswith(b"RFB 003.")
        ws.send(b"RFB 003.008\n")
        offered = ws.recv()
        types = list(offered[1:1 + offered[0]])
        assert 2 in types  # VNC authentication
        assert 1 not in types  # "None": no way in without the password
    finally:
        ws.close()


def test_os_identity_reads_uos(stack):
    os_release = stack.exec("cat", "/etc/os-release").stdout
    assert "ID=uos" in os_release.splitlines()
    assert 'PRETTY_NAME="UnionTech OS Desktop 20 Pro"' in os_release


def test_profile_and_data_are_named_volumes(stack):
    mounts = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .Mounts}}", stack.container_id()],
                                       capture_output=True, text=True, check=True).stdout)
    kinds = {m["Destination"]: m["Type"] for m in mounts}
    assert kinds["/profile"] == "volume"
    assert kinds["/data"] == "volume"


def test_container_refuses_to_start_without_a_vnc_password():
    run = subprocess.run(["docker", "run", "--rm", IMAGE], capture_output=True, text=True, timeout=120)
    assert run.returncode != 0
    assert "password file /run/secrets/vnc_password is missing" in run.stderr


def test_container_refuses_a_profile_locked_by_another_host():
    # Two browsers on one profile corrupt it; the lock of another machine or
    # container is never broken.
    volume = f"douyin4u-test-lock-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "volume", "create", volume], capture_output=True, check=True)
    try:
        subprocess.run(["docker", "run", "--rm", "-v", f"{volume}:/profile", "--entrypoint", "ln", IMAGE,
                        "-s", "elsewhere-4242", "/profile/SingletonLock"], capture_output=True, check=True)
        run = subprocess.run(["docker", "run", "--rm", "--hostname", "douyin4u", "-v", f"{volume}:/profile",
                              "-e", "DOUYIN4U_VNC=off", IMAGE], capture_output=True, text=True, timeout=120)
        assert run.returncode != 0
        assert "locked by host 'elsewhere'" in run.stderr
    finally:
        subprocess.run(["docker", "volume", "rm", "-f", volume], capture_output=True)
