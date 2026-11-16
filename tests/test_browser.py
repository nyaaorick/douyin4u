# encoding:utf-8

"""Starting the debug browser the client attaches to.

Nothing here launches a real browser: ``subprocess.Popen`` and the port probe
are both replaced, so what is under test is the decision-making -- that the
executable, flags and profile are only ever the ones the caller named, and
which failures are reported with a fix the operator can act on rather than as
a bare "no browser is listening".
"""

import json
import os

import pytest

from douyin4u import browser


@pytest.fixture
def chrome(tmp_path):
    exe = tmp_path / "chrome"
    exe.write_text("")
    exe.chmod(0o755)
    return str(exe)


# ------------------------------------------------------------------- profile
@pytest.mark.parametrize("configured", ["", "   ", None])
def test_there_is_no_default_profile(configured):
    """A folder relative to the package would land inside site-packages once
    installed and take the login with it on an upgrade -- so none is made up."""
    assert browser.browser_profile_dir(configured) == ""


def test_a_configured_profile_expands_a_home_shortcut():
    # Normalized before comparing: expanduser keeps whichever separators the
    # operator typed, and both work on Windows.
    resolved = os.path.normpath(browser.browser_profile_dir("~/elsewhere/profile"))
    assert "~" not in resolved
    assert resolved.endswith(os.path.join("elsewhere", "profile"))


# ---------------------------------------------------------------- executable
def test_a_configured_browser_path_is_used_as_given(chrome):
    assert browser.resolve_browser_path(chrome) == chrome


@pytest.mark.parametrize("configured", ["", "   ", None])
def test_no_configured_browser_path_means_no_browser(configured, monkeypatch, tmp_path):
    """Nothing is discovered. Browsers under every name they go by sit on
    ``PATH`` here, and none of them is picked."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("chrome", "google-chrome", "google-chrome-stable", "chromium", "msedge"):
        exe = bin_dir / name
        exe.write_text("")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))

    assert browser.resolve_browser_path(configured) == ""


def test_a_configured_browser_path_that_does_not_exist_is_not_silently_replaced(tmp_path):
    """An operator who names a specific build means that build; quietly
    falling back to another one would send the automation somewhere they did
    not ask for."""
    assert browser.resolve_browser_path(str(tmp_path / "nope" / "chrome")) == ""


def test_a_configured_browser_path_that_is_not_executable_is_refused(tmp_path):
    exe = tmp_path / "chrome"
    exe.write_text("")
    exe.chmod(0o644)
    assert browser.resolve_browser_path(str(exe)) == ""


def test_a_configured_browser_path_that_is_a_folder_is_refused(tmp_path):
    """The ``.app`` bundle instead of the binary inside it: it exists and has
    the execute bit, and still cannot be started as a program."""
    bundle = tmp_path / "Google Chrome.app"
    bundle.mkdir()
    assert browser.resolve_browser_path(str(bundle)) == ""


# ------------------------------------------------------------ focus_chat_tab
class _Answer:
    def __init__(self, body=b""):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def devtools(monkeypatch):
    """A DevTools HTTP endpoint serving ``tabs``; records every URL asked for."""
    state = {"tabs": [], "asked": []}

    def urlopen(url, timeout=None):
        state["asked"].append(url)
        if url.endswith("/json/list"):
            return _Answer(json.dumps(state["tabs"]).encode("utf-8"))
        return _Answer()

    monkeypatch.setattr(browser, "cdp_port_open", lambda url: True)
    monkeypatch.setattr(browser.urllib.request, "urlopen", urlopen)
    return state


def test_focus_raises_the_chat_tab_over_any_other_douyin_tab(devtools):
    devtools["tabs"] = [
        {"id": "a", "type": "page", "url": "https://www.douyin.com/user/self"},
        {"id": "b", "type": "page", "url": "https://www.douyin.com/chat?isPopup=1"},
    ]
    assert browser.focus_chat_tab("http://127.0.0.1:9222") == (True, "")
    assert devtools["asked"][-1] == "http://127.0.0.1:9222/json/activate/b"


def test_focus_falls_back_to_a_douyin_tab_and_never_to_another_site(devtools):
    devtools["tabs"] = [
        {"id": "x", "type": "page", "url": "https://example.com/"},
        {"id": "w", "type": "service_worker", "url": "https://www.douyin.com/chat"},
        {"id": "a", "type": "page", "url": "https://www.douyin.com/user/self"},
    ]
    assert browser.focus_chat_tab("http://127.0.0.1:9222")[0] is True
    assert devtools["asked"][-1].endswith("/json/activate/a")


def test_focus_with_no_douyin_tab_activates_nothing_and_says_what_to_open(devtools):
    devtools["tabs"] = [{"id": "x", "type": "page", "url": "https://example.com/"}]
    ok, detail = browser.focus_chat_tab("http://127.0.0.1:9222")
    assert not ok and browser.CHAT_URL in detail
    assert not any("/json/activate/" in url for url in devtools["asked"])


def test_focus_without_a_browser_never_dials_devtools(monkeypatch):
    monkeypatch.setattr(browser, "cdp_port_open", lambda url: False)
    monkeypatch.setattr(browser.urllib.request, "urlopen", lambda *a, **k: pytest.fail("dialled"))
    ok, detail = browser.focus_chat_tab("http://127.0.0.1:9222")
    assert not ok and "no browser is listening" in detail


def test_focus_refuses_a_cdp_url_with_no_http_port():
    ok, detail = browser.focus_chat_tab("ws://127.0.0.1/devtools")
    assert not ok and "http://host:port" in detail


# ------------------------------------------------------------- the chat URL
FAKE_CHAT = "http://127.0.0.1:8765/chat"


@pytest.mark.parametrize("url, expected", [
    ("http://127.0.0.1:8765/chat", True),
    ("http://127.0.0.1:8765/chat/?isPopup=1", True),
    ("http://127.0.0.1:8766/chat", False),  # another server on the same host
    ("http://127.0.0.1:8765/user/self", False),
    ("https://www.douyin.com/chat?isPopup=1", False),
])
def test_a_configured_chat_url_is_the_only_chat_page(url, expected):
    assert browser.on_chat_page(url, FAKE_CHAT) is expected


def test_the_site_of_a_configured_chat_url_is_its_own_host():
    """A tab elsewhere on the fake site is attached and brought back, like a
    Douyin tab off the chat page; a tab on douyin.com is not that site."""
    assert browser.on_douyin_site("http://127.0.0.1:8765/user/self", FAKE_CHAT) is True
    assert browser.on_douyin_site("https://www.douyin.com/user/self", FAKE_CHAT) is False
    assert browser.on_douyin_site("https://creator.douyin.com/x") is True


@pytest.mark.parametrize("chat_url", ["", "not a url", "file:///tmp/page.html", "ftp://h/chat",
                                      "http:///chat", "http://h:99999/chat"])
def test_a_chat_url_that_cannot_name_a_page_is_not_valid(chat_url):
    assert browser.valid_chat_url(chat_url) is False


# ------------------------------------------- a CDP URL whose port is not one
@pytest.mark.parametrize("cdp_url", ["http://127.0.0.1:99999", "http://127.0.0.1:notaport"])
def test_focusing_on_a_cdp_url_whose_port_is_not_one_is_refused_not_raised(monkeypatch, cdp_url):
    monkeypatch.setattr(browser.urllib.request, "urlopen", lambda *a, **k: pytest.fail("dialled"))

    ok, detail = browser.focus_chat_tab(cdp_url)

    assert not ok and "http://host:port" in detail


# ------------------------------------------- Chrome as a supervised child (S20)
# What the MCP service passes: the image's flags file, one flag per line
# (docker/chrome-flags), its profile volume and its debug port.
IMAGE_FLAGS = ["--no-first-run", "--no-default-browser-check", "--password-store=basic", "--lang=zh-CN",
               "--start-maximized", "--ignore-gpu-blocklist"]


@pytest.fixture
def chromes(monkeypatch):
    from fake_chrome import ChromeLaunches

    launches = ChromeLaunches()
    monkeypatch.setattr(browser.subprocess, "Popen", launches)
    return launches


def _chrome_process(chrome, profile, flags=IMAGE_FLAGS, **kw):
    return browser.ChromeProcess(chrome, flags, str(profile), 38917, FAKE_CHAT, **kw)


def test_chrome_gets_the_callers_flags_and_only_the_profile_port_and_first_url_besides(chromes, chrome, tmp_path):
    """The container's contract (docker/chrome-flags): whoever launches Chrome
    adds only these three, so the browser that runs is the one the image's
    fingerprint read-out measured."""
    profile = tmp_path / "profile"

    assert _chrome_process(chrome, profile).start() == ""

    assert chromes.last.args == [chrome, *IMAGE_FLAGS, f"--user-data-dir={profile}",
                                 "--remote-debugging-port=38917", FAKE_CHAT]
    assert profile.is_dir()


@pytest.mark.parametrize("flag", ["--no-sandbox", "--enable-automation", "--headless", "--headless=new"])
def test_a_flag_a_page_can_tell_or_that_drops_the_sandbox_is_refused_before_anything_starts(
        chromes, chrome, tmp_path, flag):
    reason = _chrome_process(chrome, tmp_path / "p", flags=[*IMAGE_FLAGS, flag]).start()

    assert flag.split("=")[0] in reason
    assert chromes.procs == []


@pytest.mark.parametrize("flag", ["--user-data-dir=/elsewhere", "--remote-debugging-port=9222", "lang=zh-CN"])
def test_a_flag_list_that_names_what_the_launcher_adds_or_is_not_flags_is_refused(chromes, chrome, tmp_path, flag):
    reason = _chrome_process(chrome, tmp_path / "p", flags=[flag]).start()

    assert reason and chromes.procs == []


def test_the_pid_and_start_time_of_the_launch_are_kept(chromes, chrome, tmp_path):
    from fake_chrome import Clock

    clock = Clock()
    process = _chrome_process(chrome, tmp_path / "p", clock=clock)

    process.start()

    assert (process.pid, process.started_at_ms, process.running) == (chromes.last.pid, clock.ms, True)


def test_a_chrome_that_exits_is_reported_with_its_exit_code_and_last_stderr_lines(chromes, chrome, tmp_path, monkeypatch):
    """Every failure used to read "a window already holds the profile":
    stderr went to /dev/null and the process handle was dropped."""
    monkeypatch.setattr(browser, "debug_port_answers", lambda url, **kw: False)
    noise = b"".join(b"[0101/000000.%03d:INFO] noise %d\n" % (i, i) for i in range(300))
    chromes.then(exit_code=21, stderr=noise + b"[0101/000001:FATAL] Missing X server or $DISPLAY\n")
    process = _chrome_process(chrome, tmp_path / "p")

    process.start()
    reason = process.wait_for_port(5)

    assert "exited with code 21" in reason
    assert "Missing X server or $DISPLAY" in reason
    assert "noise 0\n" not in reason  # the ring keeps the end, not the whole log
    assert process.exit_code() == 21 and not process.running


def test_the_wait_for_the_port_ends_when_it_answers(chromes, chrome, tmp_path, monkeypatch):
    answers = iter([False, False, True])
    monkeypatch.setattr(browser, "_PORT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(browser, "debug_port_answers", lambda url, **kw: next(answers))
    process = _chrome_process(chrome, tmp_path / "p")
    process.start()

    assert process.wait_for_port(5) == ""


def test_a_port_that_never_answers_is_reported_with_what_chrome_said(chromes, chrome, tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "_PORT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(browser, "debug_port_answers", lambda url, **kw: False)
    chromes.then(stderr=b"Opening in existing browser session.\n")
    process = _chrome_process(chrome, tmp_path / "p")
    process.start()

    reason = process.wait_for_port(0.05)

    assert "did not answer" in reason and "38917" in reason
    assert "Opening in existing browser session." in reason


def test_a_stop_asks_chrome_to_exit_before_it_kills_it(chromes, chrome, tmp_path):
    """SIGTERM lets Chrome flush the profile's databases; SIGKILL is for one
    that does not go."""
    process = _chrome_process(chrome, tmp_path / "p")
    process.start()
    process.stop()
    assert chromes.last.signals == ["TERM"]

    chromes.then(ignores_term=True)
    process.start()
    process.stop(grace_seconds=0)
    assert chromes.last.signals == ["TERM", "KILL"]
    assert not process.running


def test_a_chrome_that_already_exited_is_not_signalled(chromes, chrome, tmp_path):
    process = _chrome_process(chrome, tmp_path / "p")
    process.start()
    chromes.last.die(0)

    process.stop()

    assert chromes.last.signals == []


def test_a_running_chrome_is_not_started_twice(chromes, chrome, tmp_path):
    process = _chrome_process(chrome, tmp_path / "p")
    process.start()

    assert "already running" in process.start()
    assert len(chromes.procs) == 1


def _lock(profile, holder):
    profile.mkdir(exist_ok=True)
    os.symlink(holder, profile / "SingletonLock")


def test_a_profile_a_live_chrome_holds_is_refused_and_its_lock_kept(chromes, chrome, tmp_path):
    """Two browsers on one profile corrupt it; the lock of a live process is
    never deleted."""
    import socket

    profile = tmp_path / "p"
    holder = f"{socket.gethostname()}-{os.getpid()}"  # this test process: alive
    _lock(profile, holder)

    reason = _chrome_process(chrome, profile).start()

    assert str(os.getpid()) in reason and "close it first" in reason
    assert chromes.procs == []
    assert os.readlink(profile / "SingletonLock") == holder


def test_a_profile_locked_by_another_host_is_refused(chromes, chrome, tmp_path):
    profile = tmp_path / "p"
    _lock(profile, "another-container-4242")

    reason = _chrome_process(chrome, profile).start()

    assert "another host" in reason and "another-container" in reason
    assert chromes.procs == []
    assert os.path.islink(profile / "SingletonLock")


def test_a_stale_lock_of_this_host_is_left_for_chrome_to_take_over(chromes, chrome, tmp_path, monkeypatch):
    """Its process is gone: Chrome takes the lock over itself, so nothing here
    deletes it."""
    import socket

    profile = tmp_path / "p"
    _lock(profile, f"{socket.gethostname()}-4242")
    monkeypatch.setattr(browser, "_pid_alive", lambda pid: False)

    assert _chrome_process(chrome, profile).start() == ""
    assert os.path.islink(profile / "SingletonLock")


def test_a_live_pid_is_alive():
    assert browser._pid_alive(os.getpid()) is True


def test_the_debug_port_counts_as_answering_only_when_devtools_answers(monkeypatch):
    """A socket that accepts and says nothing is a wedged browser, not a live one."""
    import socket
    import threading

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        assert browser.debug_port_answers(f"http://127.0.0.1:{port}", timeout=0.2) is False

    from http.server import BaseHTTPRequestHandler, HTTPServer

    class DevTools(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b'{"Browser": "Chrome/157.0.8103.78"}' if self.path == "/json/version" else b""
            self.send_response(200 if body else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    devtools = HTTPServer(("127.0.0.1", 0), DevTools)
    threading.Thread(target=devtools.serve_forever, daemon=True).start()
    try:
        assert browser.debug_port_answers(f"http://127.0.0.1:{devtools.server_address[1]}") is True
    finally:
        devtools.shutdown()
        devtools.server_close()


def test_no_browser_path_fails_closed_and_says_how_to_fix_it(chromes, tmp_path):
    """The default is nothing, not a search: with no path configured, no
    browser is started and the reason names Chrome and the setting."""
    profile = tmp_path / "profile"

    reason = browser.ChromeProcess("", IMAGE_FLAGS, str(profile), 38917, FAKE_CHAT).start()

    assert "Chrome" in reason and "no browser path is set" in reason and "browser path" in reason
    assert chromes.procs == []
    assert not profile.exists()


def test_a_browser_path_that_is_not_an_executable_is_named_in_the_reason(chromes, tmp_path):
    missing = str(tmp_path / "nope" / "chrome")

    reason = _chrome_process(missing, tmp_path / "p").start()

    assert missing in reason and "Chrome" in reason
    assert chromes.procs == []


@pytest.mark.parametrize("profile_dir", ["", "   "])
def test_no_profile_dir_fails_closed_instead_of_inventing_a_folder(chromes, chrome, tmp_path, monkeypatch, profile_dir):
    """The login is the thing at stake: a profile folder made up here would
    sit inside site-packages once installed and lose the session on upgrade."""
    monkeypatch.chdir(tmp_path)

    reason = browser.ChromeProcess(chrome, IMAGE_FLAGS, profile_dir, 38917, FAKE_CHAT).start()

    assert "Chrome" in reason and "profile_dir" in reason
    assert chromes.procs == []
    assert list(tmp_path.iterdir()) == [tmp_path / "chrome"]  # nothing was created


def test_a_browser_that_will_not_start_is_reported_not_raised(monkeypatch, tmp_path, chrome):
    """A client that cannot start its browser still has to leave the host running."""
    monkeypatch.setattr(
        browser.subprocess, "Popen",
        lambda args, **kw: (_ for _ in ()).throw(OSError("Access is denied")),
    )

    assert "Access is denied" in _chrome_process(chrome, tmp_path / "p").start()


def test_chrome_never_inherits_a_token_or_a_secret_from_its_host(chromes, chrome, tmp_path, monkeypatch):
    """The service holds the MCP bearer token in its environment; a child
    that inherited it would hand it to every process Chrome starts and to
    anything that can read /proc/<pid>/environ. Chrome is given an explicit
    environment: the host's, minus every variable that names a token, a
    secret or a password. What Chrome needs (the display, the locale, home)
    stays."""
    for name, value in {"DOUYIN4U_MCP_TOKEN": "bearer-value", "DOUYIN4U_TUNNEL_TOKEN": "tunnel-value",
                        "GH_TOKEN": "gh", "my_token_file": "/x", "AWS_SECRET_ACCESS_KEY": "s",
                        "DOUYIN4U_VNC_PASSWORD_FILE": "/run/secrets/vnc", "DISPLAY": ":99",
                        "LANG": "zh_CN.UTF-8", "HOME": "/home/douyin4u"}.items():
        monkeypatch.setenv(name, value)

    _chrome_process(chrome, tmp_path / "p").start()

    env = chromes.last.kwargs.get("env")
    assert env is not None, "Chrome inherits the host's whole environment"
    assert not [name for name in env if any(w in name.upper() for w in ("TOKEN", "SECRET", "PASSWORD"))]
    assert "bearer-value" not in env.values()
    assert (env["DISPLAY"], env["LANG"], env["HOME"]) == (":99", "zh_CN.UTF-8", "/home/douyin4u")


def test_chrome_runs_in_a_session_of_its_own(chromes, chrome, tmp_path):
    """A Ctrl+C or a signal aimed at the host's process group does not reach
    it; the client stops it itself, asked first (ChromeProcess.stop)."""
    _chrome_process(chrome, tmp_path / "p").start()

    kwargs = chromes.last.kwargs
    assert kwargs.get("creationflags") or kwargs.get("start_new_session")
