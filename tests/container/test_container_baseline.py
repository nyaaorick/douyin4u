# encoding:utf-8

"""The douyin4u image as compose.yaml runs it: what must hold before the account ever logs in.

Opt-in and slow. Set DOUYIN4U_TEST_IMAGE to an image built by docker/build.sh
(``douyin4u:dev``); without it every test here is skipped, so the default
``pytest`` run never needs Docker. Each test names the one property it proves.
One compose project (its own name, volumes and loopback ports) serves the
module and is removed with its volumes afterwards; no Douyin page is opened.

    docker/build.sh && DOUYIN4U_TEST_IMAGE=douyin4u:dev python -m pytest tests/container -v

The project is compose.yaml with compose.idle.yaml: the display stack and no MCP
service, so that the browser measured is the one tools/fingerprint.py launches
(the service, with its own Chrome, is test_row10.py's). The secrets are files
of a temporary directory (container_support.py explains DOUYIN4U_TEST_TMPDIR).

The fingerprint itself is read by tools/fingerprint.py inside the container:
Chrome launched with the image's flags, read on a secure blank page.
"""

import importlib.util
import json
import subprocess
import urllib.request
import uuid
from pathlib import Path

import pytest

from container_support import IMAGE, ROOT, lock, requires_image, running_stack

pytestmark = requires_image


def _load_fingerprint_module():
    spec = importlib.util.spec_from_file_location("douyin4u_fingerprint_tool", ROOT / "tools" / "fingerprint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def stack():
    with running_stack(ROOT / "compose.yaml", Path(__file__).with_name("compose.idle.yaml")) as s:
        yield s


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
    assert full["Google Chrome"] == lock("CHROME_VERSION").rsplit("-", 1)[0]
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
                               check=True).stdout.splitlines()
    # The service and noVNC, each on the host's loopback only; nothing else.
    assert sorted(published) == [f"6080/tcp -> 127.0.0.1:{stack.novnc_port}",
                                 f"8080/tcp -> 127.0.0.1:{stack.publish_port}"]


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


def _run_in_image(*argv, user=None, timeout=120):
    """``docker run`` of the image with no entrypoint, for what needs no stack."""
    user_args = ["--user", user] if user else []
    return subprocess.run(["docker", "run", "--rm", *user_args, "--entrypoint", argv[0], IMAGE, *argv[1:]],
                          capture_output=True, text=True, timeout=timeout)


def test_service_environment_is_a_root_owned_hashed_install_with_no_installer(stack):
    imports = "import douyin4u.service, mcp, cryptography, PIL, playwright"
    assert _run_in_image("/opt/venv/bin/python", "-c", imports).returncode == 0
    assert _run_in_image("stat", "-c", "%U", "/opt/venv").stdout.strip() == "root"
    assert _run_in_image("touch", "/opt/venv/x", user="1000").returncode != 0  # read-only to the service's own user
    assert _run_in_image("/opt/venv/bin/python", "-m", "pip", "--version").returncode != 0
    assert _run_in_image("/opt/venv/bin/python", "-c", "import setuptools").returncode != 0
    assert _run_in_image("python", "-c", "import sys; print(sys.prefix)").stdout.strip() == "/opt/venv"  # on PATH


def test_the_image_carries_neither_the_fake_page_nor_a_profile_nor_the_tests():
    found = _run_in_image("find", "/", "-xdev", "(", "-iname", "fake_douyin*", "-o", "-name", "browser-profile",
                          "-o", "-path", "*/site-packages/tests", "-o", "-path", "/src", ")", "-print")
    assert found.returncode == 0 and found.stdout.strip() == ""


def test_the_images_command_is_the_mcp_service_in_its_own_environment():
    cmd = json.loads(subprocess.run(["docker", "image", "inspect", "-f", "{{json .Config.Cmd}}", IMAGE],
                                    capture_output=True, text=True, check=True).stdout)
    assert cmd == ["/opt/venv/bin/python", "-m", "douyin4u.service"]


def test_the_image_holds_no_token_only_the_path_of_the_secret_file():
    env = json.loads(subprocess.run(["docker", "image", "inspect", "-f", "{{json .Config.Env}}", IMAGE],
                                    capture_output=True, text=True, check=True).stdout)
    assert "DOUYIN4U_MCP_TOKEN_FILE=/run/secrets/mcp_token" in env
    assert not [e for e in env if e.startswith("DOUYIN4U_MCP_TOKEN=")]
    assert "DOUYIN4U_HOST=0.0.0.0" in env and "DOUYIN4U_PORT=8080" in env and "DOUYIN4U_DISPLAY=:99" in env


def test_only_the_services_own_process_holds_the_token(stack):
    # The idle stack's `sleep` stands in for the service: the session hands the token to that process alone.
    script = ('for p in /proc/[0-9]*; do tr "\\0" "\\n" < $p/environ 2>/dev/null | '
              'grep -q "^DOUYIN4U_MCP_TOKEN=" && cat $p/comm; done; true')
    assert stack.exec("sh", "-c", script).stdout.split() == ["sleep"]
    assert stack.exec("test", "-e", "/run/douyin4u/mcp-token", check=False).returncode != 0  # no private copy left
    inspected = subprocess.run(["docker", "inspect", stack.container_id()], capture_output=True, text=True,
                               check=True).stdout
    assert stack.token not in inspected  # not in the container's environment, command or mounts' paths


def test_health_check_asks_the_service_unless_told_there_is_none(stack):
    asked = stack.exec("env", "-u", "DOUYIN4U_HEALTH_SERVICE", "/usr/local/bin/douyin4u-health", check=False)
    assert asked.returncode == 1 and "/healthz" in asked.stdout  # no service in this stack to answer
    assert stack.exec("/usr/local/bin/douyin4u-health", check=False).returncode == 0


def test_playwright_driver_and_screen_grab_run_in_the_read_only_container(stack):
    # What the service needs of its venv, as uid 1000 on the read-only root with the tmpfs home.
    script = ("from playwright.sync_api import sync_playwright; from PIL import ImageGrab, features; "
              "assert features.check('xcb'); "
              "p = sync_playwright().start(); p.stop(); "
              "img = ImageGrab.grab(xdisplay=':99'); print(img.size)")
    run = stack.exec("python", "-c", script)
    assert run.stdout.strip() == "(1920, 1080)"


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


def test_container_refuses_to_start_without_the_mcp_token():
    run = subprocess.run(["docker", "run", "--rm", "-e", "DOUYIN4U_VNC=off", IMAGE], capture_output=True, text=True,
                         timeout=120)
    assert run.returncode != 0
    assert "MCP bearer token file /run/secrets/mcp_token is missing" in run.stderr
