# encoding:utf-8

"""What compose.yaml and its two overrides render to: the ports, secrets and pins that must hold before anything runs.

Host-only: ``docker compose config`` renders the files without an image and without a daemon, so these run wherever
the Compose CLI is installed (they skip where it is not) and never need ``DOUYIN4U_TEST_IMAGE``. Each test names the
one property it proves; the ones for ``compose.tunnel.yaml`` are ROADMAP milestone 10l's Done-when.

Nothing here reads the operator's ``DOUYIN4U_*`` variables: the render's environment is built from a clean slate, so a
port or a host name exported in the shell cannot change what a test sees.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "compose.yaml"
FAKE = ROOT / "compose.fake.yaml"
TUNNEL = ROOT / "compose.tunnel.yaml"
SERVICE = "douyin4u"
REAL_CHAT_URL = "https://www.douyin.com/chat?isPopup=1"
TUNNEL_TOKEN = "eyJhIjoiQ0YtdGVzdC1hY2NvdW50IiwidCI6InRlc3QtdHVubmVsLXRva2VuLXZhbHVlIn0="
HOSTNAME = "douyin.example.com"


def _compose_available():
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _compose_available(), reason="the docker Compose CLI is not installed")


def _lock():
    out = {}
    for line in (ROOT / "docker" / "lock.env").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value
    return out


@pytest.fixture(scope="module")
def secret_files(tmp_path_factory):
    d = tmp_path_factory.mktemp("secrets")
    vnc, token = d / "vnc_password", d / "mcp_token"
    vnc.write_text("12345678\n", encoding="utf-8")
    token.write_text("render-test-bearer-token\n", encoding="utf-8")
    return {"DOUYIN4U_VNC_PASSWORD_FILE": str(vnc), "DOUYIN4U_MCP_TOKEN_FILE": str(token)}


@pytest.fixture
def render(secret_files):
    """``render(*compose_files, **env)`` -> the merged config as a dict; ``render.raw(...)`` -> the process."""

    def raw(*files, drop=(), **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOUYIN4U_")}
        env.update(secret_files)
        for key in drop:
            env.pop(key, None)
        env.update(extra)
        argv = ["docker", "compose", "--project-name", "douyin4u-render"]
        for f in files:
            argv += ["-f", str(f)]
        return subprocess.run(argv + ["config", "--format", "json"], env=env, capture_output=True, text=True,
                              timeout=60)

    def rendered(*files, **kwargs):
        run = raw(*files, **kwargs)
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)

    rendered.raw = raw
    return rendered


def published(service):
    return {(p.get("host_ip"), str(p["published"]), p["target"]) for p in service.get("ports", [])}


def environment(service):
    return service.get("environment", {})


def named_volumes(service):
    """``{mount point: volume name}`` of the service's named volumes."""
    return {v["target"]: v["source"] for v in service.get("volumes", []) if v["type"] == "volume"}


# ------------------------------------------------------------------------------------------------- compose.yaml
def test_base_publishes_the_mcp_port_and_novnc_on_host_loopback_only(render):
    service = render(BASE)["services"][SERVICE]
    assert published(service) == {("127.0.0.1", "8081", 8080), ("127.0.0.1", "6080", 6080)}


def test_base_publish_ports_follow_the_host_settings_and_stay_on_loopback(render):
    service = render(BASE, DOUYIN4U_PUBLISH_PORT="18081", DOUYIN4U_NOVNC_PORT="16080")["services"][SERVICE]
    assert published(service) == {("127.0.0.1", "18081", 8080), ("127.0.0.1", "16080", 6080)}


def test_base_refuses_to_render_without_the_token_file(render):
    run = render.raw(BASE, drop=("DOUYIN4U_MCP_TOKEN_FILE",))
    assert run.returncode != 0
    assert "DOUYIN4U_MCP_TOKEN_FILE" in run.stderr


def test_the_token_is_a_secret_file_and_never_an_environment_value(render, secret_files):
    config = render(BASE)
    assert "mcp_token" in [s["source"] for s in config["services"][SERVICE]["secrets"]]
    assert config["secrets"]["mcp_token"]["file"] == secret_files["DOUYIN4U_MCP_TOKEN_FILE"]
    assert "DOUYIN4U_MCP_TOKEN" not in environment(config["services"][SERVICE])
    assert "render-test-bearer-token" not in json.dumps(config)


def test_base_leaves_the_chat_url_unset_so_the_service_drives_the_real_page(render):
    assert "DOUYIN4U_CHAT_URL" not in environment(render(BASE)["services"][SERVICE])


def test_base_passes_the_operators_settings_through_and_unset_ones_stay_empty(render):
    env = environment(render(BASE)["services"][SERVICE])
    for name in ("DOUYIN4U_MAX_SENDS_PER_HOUR", "DOUYIN4U_MAX_SENDS_PER_DAY", "DOUYIN4U_ACTIVE_HOURS",
                 "DOUYIN4U_ALLOWED_HOSTS", "DOUYIN4U_ALLOWED_ORIGINS", "DOUYIN4U_PUBLIC_BASE_URL"):
        assert env[name] == ""  # empty reads as unset: no send, no conversation opened, loopback names only
    env = environment(render(BASE, DOUYIN4U_MAX_SENDS_PER_HOUR="5", DOUYIN4U_ACTIVE_HOURS="09:00-23:30")
                      ["services"][SERVICE])
    assert (env["DOUYIN4U_MAX_SENDS_PER_HOUR"], env["DOUYIN4U_ACTIVE_HOURS"]) == ("5", "09:00-23:30")


# -------------------------------------------------------------------------------------------- compose.fake.yaml
def test_fake_override_points_the_chat_url_at_the_sidecar_and_publishes_nothing_more(render):
    config = render(BASE, FAKE)
    chat_url = environment(config["services"][SERVICE])["DOUYIN4U_CHAT_URL"]
    match = re.fullmatch(r"http://([a-z0-9-]+):(\d+)/chat(\?.*)?", chat_url)
    assert match, chat_url
    sidecar_name, port = match.group(1), match.group(2)
    sidecar = config["services"][sidecar_name]
    assert sidecar_name != SERVICE
    assert sidecar["command"][-2:] == ["--port", port]
    assert "ports" not in sidecar  # on the Compose network only
    assert published(config["services"][SERVICE]) == {("127.0.0.1", "8081", 8080), ("127.0.0.1", "6080", 6080)}


def test_fake_sidecar_runs_the_stdlib_server_from_a_read_only_mount_of_the_fake_page(render):
    config = render(BASE, FAKE)
    chat_url = environment(config["services"][SERVICE])["DOUYIN4U_CHAT_URL"]
    sidecar = config["services"][re.match(r"http://([a-z0-9-]+):", chat_url).group(1)]
    mounts = [(v["source"], v["target"], v.get("read_only", False)) for v in sidecar["volumes"]]
    assert mounts == [(str(ROOT / "tests" / "fake_douyin"), "/fake", True)]
    assert sidecar["command"][:2] == ["python", "/fake/server.py"]
    assert "0.0.0.0" in sidecar["command"]  # inside its own network namespace: the service reaches it by name
    assert sidecar["read_only"] is True
    assert sidecar["cap_drop"] == ["ALL"]


def test_fake_sidecar_image_is_the_locked_one_pinned_by_digest(render):
    lock = _lock()
    config = render(BASE, FAKE)
    chat_url = environment(config["services"][SERVICE])["DOUYIN4U_CHAT_URL"]
    sidecar = config["services"][re.match(r"http://([a-z0-9-]+):", chat_url).group(1)]
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", lock["FAKE_PAGE_IMAGE_DIGEST"])
    assert sidecar["image"] == f"{lock['FAKE_PAGE_IMAGE']}:{lock['FAKE_PAGE_IMAGE_TAG']}@{lock['FAKE_PAGE_IMAGE_DIGEST']}"


def test_fake_override_opens_a_full_day_window_and_small_send_caps(render):
    env = environment(render(BASE, FAKE)["services"][SERVICE])
    start, end = env["DOUYIN4U_ACTIVE_HOURS"].split("-")
    assert (start, end) == ("00:00", "23:59")  # equal ends would be an empty window; this leaves one minute out
    assert 0 < int(env["DOUYIN4U_MAX_SENDS_PER_HOUR"]) <= int(env["DOUYIN4U_MAX_SENDS_PER_DAY"]) <= 100


def test_fake_override_runs_the_service_on_volumes_of_its_own(render):
    """A fake-page run on the real service's volumes leaves its first start, its fake fans and its ledger in the index
    the real service later opens (G-01), and a Chrome profile that has seen the fake page."""
    real = named_volumes(render(BASE)["services"][SERVICE])
    fake_config = render(BASE, FAKE)
    fake = named_volumes(fake_config["services"][SERVICE])
    assert set(real) == set(fake) == {"/profile", "/data"}
    assert not set(real.values()) & set(fake.values())
    assert all(name in fake_config["volumes"] for name in fake.values())


def test_fake_service_waits_for_its_sidecar(render):
    config = render(BASE, FAKE)
    depends = config["services"][SERVICE]["depends_on"]
    ((name, condition),) = depends.items()
    assert condition["condition"] == "service_healthy"
    assert environment(config["services"][SERVICE])["DOUYIN4U_CHAT_URL"].startswith(f"http://{name}:")


# ------------------------------------------------------------------------------------------------ every file
@pytest.mark.xfail(strict=True, reason="G-20: the containers' logs have no size limit")
@pytest.mark.parametrize("files", [(BASE,), (BASE, FAKE), (BASE, TUNNEL), (BASE, FAKE, TUNNEL)],
                         ids=["base", "fake", "tunnel", "fake_and_tunnel"])
def test_every_service_rotates_its_logs(render, files):
    """Docker's default json-file driver keeps a container's whole output: the service logs for months."""
    config = tunnel(render, *files)
    for name, service in config["services"].items():
        options = (service.get("logging") or {}).get("options") or {}
        assert (service.get("logging") or {}).get("driver", "json-file") == "json-file", name
        assert re.fullmatch(r"\d+[kmg]", options.get("max-size", "")), name
        assert int(options.get("max-file", 0)) >= 2, name


# ------------------------------------------------------------------------------------------ compose.tunnel.yaml
def tunnel(render, *files, **env):
    return render(*files, DOUYIN4U_TUNNEL_HOSTNAME=HOSTNAME, DOUYIN4U_TUNNEL_TOKEN=TUNNEL_TOKEN, **env)


def test_tunnel_publishes_no_mcp_port_and_keeps_novnc_on_host_loopback(render):
    config = tunnel(render, BASE, TUNNEL)
    assert published(config["services"][SERVICE]) == {("127.0.0.1", "6080", 6080)}
    assert "ports" not in config["services"]["cloudflared"]
    assert published(tunnel(render, BASE, TUNNEL, DOUYIN4U_NOVNC_PORT="16080")["services"][SERVICE]) == {
        ("127.0.0.1", "16080", 6080)}


def test_tunnel_pins_the_real_chat_page_even_after_the_fake_override(render):
    assert environment(tunnel(render, BASE, TUNNEL)["services"][SERVICE])["DOUYIN4U_CHAT_URL"] == REAL_CHAT_URL
    stacked = tunnel(render, BASE, FAKE, TUNNEL)["services"][SERVICE]
    assert environment(stacked)["DOUYIN4U_CHAT_URL"] == REAL_CHAT_URL


def test_tunnel_token_is_only_a_secret_built_from_the_operators_environment(render):
    config = tunnel(render, BASE, TUNNEL)
    cloudflared = config["services"]["cloudflared"]
    assert environment(cloudflared) == {"TUNNEL_TOKEN_FILE": "/run/secrets/douyin4u_tunnel_token"}
    assert [s["source"] for s in cloudflared["secrets"]] == ["douyin4u_tunnel_token"]
    assert config["secrets"]["douyin4u_tunnel_token"] == {"name": "douyin4u-render_douyin4u_tunnel_token",
                                                          "environment": "DOUYIN4U_TUNNEL_TOKEN"}
    assert "douyin4u_tunnel_token" not in json.dumps(config["services"][SERVICE])  # the service never gets it
    assert TUNNEL_TOKEN not in json.dumps(config)
    assert "DOUYIN4U_TUNNEL_TOKEN" not in BASE.read_text(encoding="utf-8")
    assert not re.search(r"ey[A-Za-z0-9_-]{30,}", TUNNEL.read_text(encoding="utf-8"))


def test_tunnel_refuses_to_render_without_the_host_name(render):
    run = render.raw(BASE, TUNNEL, DOUYIN4U_TUNNEL_TOKEN=TUNNEL_TOKEN)
    assert run.returncode != 0
    assert "DOUYIN4U_TUNNEL_HOSTNAME" in run.stderr


def test_tunnel_mirrors_the_host_name_into_the_public_url_and_both_allow_lists(render):
    env = environment(tunnel(render, BASE, TUNNEL)["services"][SERVICE])
    assert env["DOUYIN4U_PUBLIC_BASE_URL"] == f"https://{HOSTNAME}"
    hosts = env["DOUYIN4U_ALLOWED_HOSTS"].split(",")
    assert hosts == ["127.0.0.1:*", "localhost:*", "[::1]:*", HOSTNAME]  # bare: a client sends no port on 443
    origins = env["DOUYIN4U_ALLOWED_ORIGINS"].split(",")
    assert origins == ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", f"https://{HOSTNAME}"]


def test_cloudflared_is_the_locked_image_pinned_by_digest(render):
    lock = _lock()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", lock["CLOUDFLARED_IMAGE_DIGEST"])
    image = tunnel(render, BASE, TUNNEL)["services"]["cloudflared"]["image"]
    assert image == f"{lock['CLOUDFLARED_IMAGE']}:{lock['CLOUDFLARED_VERSION']}@{lock['CLOUDFLARED_IMAGE_DIGEST']}"


def test_cloudflared_runs_unprivileged_after_a_healthy_service_and_checks_its_own_loopback(render):
    cloudflared = tunnel(render, BASE, TUNNEL)["services"]["cloudflared"]
    assert cloudflared["user"] == "65532:65532"
    assert cloudflared["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in cloudflared["security_opt"]
    assert cloudflared["depends_on"][SERVICE]["condition"] == "service_healthy"
    assert "--no-autoupdate" in cloudflared["command"]
    metrics = cloudflared["command"][cloudflared["command"].index("--metrics") + 1]
    assert metrics.startswith("127.0.0.1:")  # the metrics listener is never reachable from outside the container
    assert cloudflared["healthcheck"]["test"][-3:] == ["--metrics", metrics, "ready"]
