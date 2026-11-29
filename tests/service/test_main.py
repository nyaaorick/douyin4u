# encoding:utf-8

"""``python -m douyin4u.service``: the service as the container runs it.

Clauses proven here:
- it reads only its environment: the contract's Configuration variables and
  the image's (DOUYIN4U_CHROME, DOUYIN4U_CHROME_FLAGS_FILE, DOUYIN4U_PROFILE_DIR,
  DOUYIN4U_CDP_PORT, DOUYIN4U_ACTIVE_HOURS);
- bad configuration: one clear line on stderr and a non-zero exit, before
  anything starts;
- the flags file: one flag per line, blanks and "#" comments dropped;
- the bearer token leaves the process environment once it is read, and the
  Chrome the service starts never sees it;
- first_start_ms is the index's: the first ready read of the chat page,
  None before it, set once and never moved;
- an index made for another chat page's host, or from before the host was
  recorded, is refused, one line on stderr;
- SIGTERM: the process stops Chrome and exits within compose's 30 s.
"""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import textwrap
import time
import urllib.request

import pytest

pytest.importorskip("mcp")

from conftest import TOKEN  # noqa: E402
from douyin4u.service import __main__ as entry  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def chrome(tmp_path):
    path = tmp_path / "google-chrome-stable"
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def env(tmp_path, chrome):
    flags = tmp_path / "chrome-flags"
    flags.write_text("# the image's flags\n--no-first-run\n\n   \n  # indented comment\n--lang=zh-CN\n")
    return {
        "DOUYIN4U_MCP_TOKEN": TOKEN,
        "DOUYIN4U_DATA_DIR": str(tmp_path / "data"),
        "DOUYIN4U_CHROME": chrome,
        "DOUYIN4U_CHROME_FLAGS_FILE": str(flags),
        "DOUYIN4U_PROFILE_DIR": str(tmp_path / "profile"),
        "DOUYIN4U_CDP_PORT": "38917",
        "DOUYIN4U_ACTIVE_HOURS": "09:00-23:30",
    }


class Served:
    """Stands in for uvicorn: keeps the service it was handed, and runs
    *during* with it while "serving" (main() closes the index once serving
    ends, so a test that drives the service does it here)."""

    def __init__(self, during=None):
        self.service = None
        self._during = during

    def __call__(self, service):
        self.service = service
        if self._during is not None:
            self._during(service)


def _run(env, monkeypatch, during=None):
    monkeypatch.setattr(entry.os, "environ", dict(env))
    served = Served(during)
    code = entry.main(serve=served)
    return code, served


# ------------------------------------------------------------- refusals
REFUSALS = [
    ({"DOUYIN4U_MCP_TOKEN": None}, "DOUYIN4U_MCP_TOKEN"),
    ({"DOUYIN4U_MCP_TOKEN": "short"}, "DOUYIN4U_MCP_TOKEN"),
    ({"DOUYIN4U_DATA_DIR": "data"}, "DOUYIN4U_DATA_DIR"),
    ({"DOUYIN4U_CHROME": None}, "DOUYIN4U_CHROME"),
    ({"DOUYIN4U_CHROME": "/nonexistent/chrome"}, "DOUYIN4U_CHROME"),
    ({"DOUYIN4U_CHROME_FLAGS_FILE": "/nonexistent/flags"}, "DOUYIN4U_CHROME_FLAGS_FILE"),
    ({"DOUYIN4U_PROFILE_DIR": None}, "DOUYIN4U_PROFILE_DIR"),
    ({"DOUYIN4U_PROFILE_DIR": "profile"}, "DOUYIN4U_PROFILE_DIR"),
    ({"DOUYIN4U_CDP_PORT": None}, "DOUYIN4U_CDP_PORT"),
    ({"DOUYIN4U_CDP_PORT": "http"}, "DOUYIN4U_CDP_PORT"),
    ({"DOUYIN4U_CDP_PORT": "70000"}, "DOUYIN4U_CDP_PORT"),
    ({"DOUYIN4U_CDP_PORT": "9222"}, "DOUYIN4U_CDP_PORT"),
    ({"DOUYIN4U_ACTIVE_HOURS": "9am-5pm"}, "DOUYIN4U_ACTIVE_HOURS"),
    ({"DOUYIN4U_CHAT_URL": "ftp://fake/chat"}, "DOUYIN4U_CHAT_URL"),
    ({"DOUYIN4U_MAX_SENDS_PER_HOUR": "lots"}, "DOUYIN4U_MAX_SENDS_PER_HOUR"),
]


@pytest.mark.parametrize("change, named", REFUSALS, ids=[
    "no_token", "short_token", "relative_data_dir", "no_chrome", "chrome_missing", "flags_file_missing", "no_profile",
    "relative_profile", "no_cdp_port", "cdp_port_not_a_number", "cdp_port_out_of_range", "cdp_port_9222",
    "active_hours_unreadable", "chat_url_not_http", "cap_not_a_number"])
def test_bad_configuration_is_one_line_on_stderr_and_a_non_zero_exit(env, monkeypatch, capsys, change, named):
    for name, value in change.items():
        if value is None:
            env.pop(name)
        else:
            env[name] = value

    code, served = _run(env, monkeypatch)

    err = capsys.readouterr().err
    assert code != 0 and served.service is None
    assert len(err.strip().splitlines()) == 1 and named in err, err


def test_a_flag_the_launcher_forbids_is_refused_before_anything_starts(env, monkeypatch, capsys, tmp_path):
    (tmp_path / "chrome-flags").write_text("--no-first-run\n--no-sandbox\n")
    code, served = _run(env, monkeypatch)
    err = capsys.readouterr().err
    assert code != 0 and served.service is None and "--no-sandbox" in err and len(err.strip().splitlines()) == 1


def test_a_profile_another_live_chrome_holds_is_refused(env, monkeypatch, capsys, tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    os.symlink(f"{socket.gethostname()}-{os.getpid()}", profile / "SingletonLock")  # this very process: alive
    code, served = _run(env, monkeypatch)
    err = capsys.readouterr().err
    assert code != 0 and served.service is None and "DOUYIN4U_PROFILE_DIR" in err


# ------------------------------------------------------------ the wiring
def test_the_page_side_is_configured_from_the_images_variables(env, monkeypatch):
    code, served = _run(env, monkeypatch)

    assert code == 0
    channel = served.service.channel
    assert channel._cdp_url == "http://127.0.0.1:38917"
    assert channel._options == {
        "chat_url": "https://www.douyin.com/chat?isPopup=1", "launch_browser": True,
        "browser_path": env["DOUYIN4U_CHROME"], "browser_flags": ("--no-first-run", "--lang=zh-CN"),
        "profile_dir": env["DOUYIN4U_PROFILE_DIR"], "active_hours": "09:00-23:30"}
    served.service.store.close()


def test_the_reload_of_an_uncovered_chat_not_rendered_page_stays_at_its_off_default(env, monkeypatch):
    """Ruled 2026-11-17: no variable of the service turns it on, so the client is built without the argument."""
    code, served = _run(env, monkeypatch)
    assert code == 0 and "reload_uncovered_not_rendered" not in served.service.channel._options
    served.service.store.close()


def test_without_active_hours_no_conversation_is_ever_opened(env, monkeypatch):
    env.pop("DOUYIN4U_ACTIVE_HOURS")
    code, served = _run(env, monkeypatch)
    assert code == 0 and served.service.channel._options["active_hours"] is None
    served.service.store.close()


def test_the_token_leaves_the_environment_once_it_is_read(env, monkeypatch):
    code, served = _run(env, monkeypatch)
    assert code == 0 and served.service.settings.token == TOKEN
    assert "DOUYIN4U_MCP_TOKEN" not in entry.os.environ
    served.service.store.close()


def test_first_start_is_the_first_ready_read_stored_once_and_never_moved(env, monkeypatch):
    """G-01, owner 2026-11-16: the first-sight clock starts at the first time
    the page reads ready; until then nothing is new. A logout, a later login
    and a restart leave it where it is."""
    seen = []

    def first_run(service):
        sink = service.sink
        seen.append(sink.first_start_ms())
        sink.on_page_state("logged_out", None, 1_000)
        seen.append(sink.first_start_ms())
        sink.on_page_state("ready", None, 2_000)
        sink.on_page_state("logged_out", None, 3_000)
        sink.on_page_state("ready", None, 4_000)
        seen.append(sink.first_start_ms())

    def second_run(service):
        service.sink.on_page_state("ready", None, 5_000)
        seen.append(service.sink.first_start_ms())

    _run(env, monkeypatch, during=first_run)
    _run(env, monkeypatch, during=second_run)
    assert seen == [None, None, 2_000, 2_000]


def test_an_index_from_before_the_page_was_recorded_is_refused(env, monkeypatch, capsys):
    """Such an index cannot say which page it was made for (a fake run's, on
    the volumes compose.fake.yaml shared), and its first start is a process
    start: refused like one made for another host (main session, 2026-11-16)."""
    os.makedirs(env["DOUYIN4U_DATA_DIR"])
    db = sqlite3.connect(os.path.join(env["DOUYIN4U_DATA_DIR"], "index.sqlite3"))
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("INSERT INTO meta (key, value) VALUES ('first_start_ms', '1000')")
    db.commit()
    db.close()

    code, served = _run(env, monkeypatch)

    err = capsys.readouterr().err
    assert code != 0 and served.service is None
    assert len(err.strip().splitlines()) == 1 and env["DOUYIN4U_DATA_DIR"] in err, err


def test_an_index_made_for_another_chat_page_is_refused(env, monkeypatch, capsys):
    """G-01: the fake-page run's index (its fans, its ledger, its first-sight
    clock) never serves the real page."""
    code, fake = _run(dict(env, DOUYIN4U_CHAT_URL="http://fakepage:8765/chat"), monkeypatch)
    assert code == 0
    fake.service.store.close()

    code, served = _run(env, monkeypatch)

    err = capsys.readouterr().err
    assert code != 0 and served.service is None
    assert len(err.strip().splitlines()) == 1, err
    assert "DOUYIN4U_DATA_DIR" in err and "fakepage" in err and "www.douyin.com" in err


def test_the_index_of_the_same_chat_page_is_taken_again(env, monkeypatch):
    for _ in range(2):
        code, served = _run(env, monkeypatch)
        assert code == 0
        served.service.store.close()


# ------------------------------------------------------------- the process
FAKE_CHROME = textwrap.dedent('''\
    import json, os, signal, sys, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    # A stand-in for Chrome: it answers DevTools' /json/version on its debug
    # port (so the service finds a browser there), records the environment it
    # was given and the signal that stops it, and starts nothing.
    args = dict(a.split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
    port, profile = int(args["--remote-debugging-port"]), args["--user-data-dir"]
    with open(os.path.join(profile, "env.json"), "w") as f:
        json.dump(sorted(os.environ), f)

    class DevTools(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"Browser": "FakeChrome/1"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", port), DevTools)

    def stop(signum, frame):
        with open(os.path.join(profile, "signals"), "a") as f:
            f.write(signal.Signals(signum).name + "\\n")
        os._exit(0)

    signal.signal(signal.SIGTERM, stop)
    server.serve_forever()
''')


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _until(predicate, seconds, what):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    pytest.fail(f"timed out after {seconds}s waiting for {what}")


def _healthz(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1) as resp:
            return resp.status == 200
    except OSError:
        return False


def test_sigterm_stops_chrome_and_exits_within_composes_grace(env, tmp_path):
    """compose.yaml: stop_grace_period 30s. The service stops what it
    started (Chrome, asked first), and the Chrome it started never held the
    bearer token in its environment."""
    script = tmp_path / "fake_chrome.py"
    script.write_text(FAKE_CHROME)
    chrome = tmp_path / "chrome"
    chrome.write_text(f"#!/bin/sh\nexec {sys.executable} -I {script} \"$@\"\n")
    chrome.chmod(0o755)
    (tmp_path / "chrome-flags").write_text("--no-first-run\n")
    service_port, cdp_port = _free_port(), _free_port()
    assert 9222 not in (service_port, cdp_port)
    process_env = {k: v for k, v in os.environ.items() if not k.startswith("DOUYIN4U_")}
    process_env.update(env, DOUYIN4U_CHROME=str(chrome), DOUYIN4U_CDP_PORT=str(cdp_port),
                       DOUYIN4U_PORT=str(service_port), DOUYIN4U_CHAT_URL="http://127.0.0.1:9/chat",
                       PYTHONPATH=ROOT)
    proc = subprocess.Popen([sys.executable, "-m", "douyin4u.service"], cwd=str(tmp_path), env=process_env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        _until(lambda: _healthz(service_port) or proc.poll() is not None, 60, "the service to answer /healthz")
        assert proc.poll() is None, proc.stdout.read().decode(errors="replace")
        profile = tmp_path / "profile"
        names = json.loads(_until(lambda: (profile / "env.json").exists() and (profile / "env.json").read_text(),
                                  10, "the stand-in Chrome"))

        began = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(30)

        # uvicorn ends a stop it was asked by SIGTERM by raising the signal
        # again once the lifespan is done: a clean exit, or death by that
        # signal, both after the service stopped.
        assert code in (0, -signal.SIGTERM) and time.monotonic() - began < 30, code
        assert (profile / "signals").read_text().split() == ["SIGTERM"]
        assert not [name for name in names if "TOKEN" in name.upper()]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)


def test_main_closes_the_index_once_serving_ends(env, monkeypatch):
    """When serving ends (uvicorn returns after SIGTERM and the lifespan's stop), the process closes the
    one connection the index holds, so SQLite checkpoints its WAL rather than leaving it to the next start's
    replay. A Service is not closed by its own stop(), which tests run more than once on one Service."""
    import sqlite3

    code, served = _run(env, monkeypatch)
    assert code == 0 and served.service is not None
    with pytest.raises(sqlite3.ProgrammingError):
        served.service.store._conn.execute("SELECT 1")


def _cdp_pages(port: int) -> list:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as resp:
        return [t for t in json.loads(resp.read().decode("utf-8")) if t.get("type") == "page"]


def _cdp_eval_chat(port: int, expression: str):
    """Run *expression* in the open ``/chat`` tab over raw CDP WebSocket, with no Playwright event loop."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("douyin4u_fingerprint_tool",
                                                  os.path.join(ROOT, "tools", "fingerprint.py"))
    fp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fp)

    pages = _cdp_pages(port)
    target = next(p for p in pages if "/chat" in p.get("url", ""))
    cdp = fp.Cdp(target["webSocketDebuggerUrl"])
    try:
        return cdp.evaluate(None, expression)
    finally:
        cdp.close()


def _mcp_call(service_port: int, tool: str, arguments=None) -> dict:
    import asyncio
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    from conftest import envelope_of

    async def go():
        headers = {"Authorization": f"Bearer {TOKEN}"}
        async with httpx2.AsyncClient(headers=headers, timeout=30.0) as hc, \
                Client(streamable_http_client(f"http://127.0.0.1:{service_port}/mcp", http_client=hc)) as client:
            return envelope_of(await client.call_tool(tool, arguments or {}))

    return asyncio.run(go())


@pytest.mark.parametrize("use_docker_flags", [False, True], ids=["without_flags_file", "with_docker_flags"])
def test_native_service_reaches_ready_without_welcome_tab_and_reports_no_display_on_screenshot(
        chrome_path, fake_site, tmp_path, use_docker_flags):
    """ROADMAP 11e: ``python -m douyin4u.service`` with Chrome for Testing on a
    fresh profile reaches ``ready`` on the fake chat page with conversations,
    opens no ``chrome://intro/welcome`` tab (whether or not
    ``DOUYIN4U_CHROME_FLAGS_FILE`` is set), and returns ``RUNTIME_UNAVAILABLE``
    for ``douyin_get_screenshot`` when ``DOUYIN4U_DISPLAY`` is unset."""
    if sys.platform != "darwin" and not os.environ.get("DISPLAY"):
        pytest.skip("headed Chrome requires macOS or an X $DISPLAY")

    service_port, cdp_port = _free_port(), _free_port()
    assert 9222 not in (service_port, cdp_port)
    chat_url = f"{fake_site}/chat?isPopup=1"
    process_env = {k: v for k, v in os.environ.items() if not k.startswith("DOUYIN4U_")}
    process_env.update({
        "DOUYIN4U_MCP_TOKEN": TOKEN,
        "DOUYIN4U_DATA_DIR": str(tmp_path / "data"),
        "DOUYIN4U_PROFILE_DIR": str(tmp_path / "profile"),
        "DOUYIN4U_CHROME": chrome_path,
        "DOUYIN4U_CDP_PORT": str(cdp_port),
        "DOUYIN4U_PORT": str(service_port),
        "DOUYIN4U_CHAT_URL": chat_url,
        "DOUYIN4U_ACTIVE_HOURS": "00:00-23:59",
        "PYTHONPATH": ROOT,
    })
    if use_docker_flags:
        process_env["DOUYIN4U_CHROME_FLAGS_FILE"] = os.path.join(ROOT, "docker", "chrome-flags")

    proc = subprocess.Popen([sys.executable, "-m", "douyin4u.service"], cwd=str(tmp_path), env=process_env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        _until(lambda: _healthz(service_port) or proc.poll() is not None, 60, "the service to answer /healthz")
        assert proc.poll() is None, proc.stdout.read().decode(errors="replace")

        pages = _until(lambda: _cdp_pages(cdp_port), 20, "Chrome to expose its page tab")
        urls = [p.get("url", "") for p in pages]
        assert not any(url.startswith("chrome://intro") for url in urls), urls
        assert urls == [chat_url], urls

        _until(lambda: _cdp_eval_chat(cdp_port, "typeof window.__fake") == "object", 20, "the fake page to load")
        scenario = {"conversations": [{"secUid": "MS4wLjABAAAA-native-fan", "nickname": "原生粉丝",
                                       "shortId": "7201", "messages": [{"text": "你好"}]}], "active": None}
        _cdp_eval_chat(cdp_port, f"(() => {{ window.__fake.load({json.dumps(scenario)}); return true; }})()")

        status = _until(
            lambda: (lambda env: env["data"] if env["ok"] and env["data"]["state"] == "ready" else None)(
                _mcp_call(service_port, "douyin_account_status")),
            30, "douyin_account_status to reach ready",
        )
        assert status["runtime"]["display"] == "down"
        assert status["readiness"]["inspect"] == {"ready": False, "reason_code": "RUNTIME_UNAVAILABLE"}
        assert status["readiness"]["receive"] == {"ready": True, "reason_code": None}

        shot = _mcp_call(service_port, "douyin_get_screenshot")
        assert shot["ok"] is False
        assert shot["error"]["code"] == "RUNTIME_UNAVAILABLE"
        assert shot["error"]["details"]["component"] == "display"

        assert _mcp_call(service_port, "douyin_account_status")["data"]["state"] == "ready"
        urls_after = [p.get("url", "") for p in _cdp_pages(cdp_port)]
        assert not any(url.startswith("chrome://intro") for url in urls_after), urls_after
        assert urls_after == [chat_url], urls_after

        proc.send_signal(signal.SIGTERM)
        code = proc.wait(30)
        assert code in (0, -signal.SIGTERM), code
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)
