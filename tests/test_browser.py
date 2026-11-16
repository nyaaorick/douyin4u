# encoding:utf-8

"""Starting the debug browser the client attaches to.

Nothing here launches a real browser: ``subprocess.Popen`` and the port probe
are both replaced, so what is under test is the decision-making -- that the
executable and profile are only ever the ones the caller named, and which
failures are reported with a fix the operator can act on rather than as a bare
"no browser is listening".
"""

import json
import os

import pytest

from douyin4u import browser


@pytest.fixture
def launched(monkeypatch):
    """Capture the command line instead of starting anything."""
    calls = []
    monkeypatch.setattr(
        browser.subprocess, "Popen",
        lambda args, **kw: calls.append((args, kw)) or object(),
    )
    return calls


def _port_opens(monkeypatch, *answers):
    """Make the port probe answer each of *answers* in turn, last one sticking."""
    remaining = list(answers)
    monkeypatch.setattr(
        browser, "cdp_port_open",
        lambda url: remaining.pop(0) if len(remaining) > 1 else remaining[0],
    )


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


# -------------------------------------------------------------------- launch
def test_the_browser_is_started_on_the_given_port_and_profile(launched, monkeypatch, tmp_path, chrome):
    profile = tmp_path / "profile"
    _port_opens(monkeypatch, True)

    ok, detail = browser.launch_debug_browser("http://127.0.0.1:9333", chrome, str(profile))

    assert (ok, detail) == (True, "")
    args = launched[0][0]
    assert args[0] == chrome
    assert "--remote-debugging-port=9333" in args
    assert f"--user-data-dir={profile}" in args
    # The chat page is the first tab, so the client finds it already open
    # rather than a blank window it would have to navigate.
    assert args[-1] == browser.CHAT_URL
    assert profile.exists()


def test_the_launch_waits_for_the_port_rather_than_assuming_it(launched, monkeypatch, tmp_path, chrome):
    """The port answers a moment after the process starts, not with it."""
    monkeypatch.setattr(browser, "_PORT_POLL_SECONDS", 0.01)
    _port_opens(monkeypatch, False, False, True)

    ok, _ = browser.launch_debug_browser("http://127.0.0.1:9333", chrome, str(tmp_path / "p"))

    assert ok is True


def test_a_port_that_never_opens_names_the_profile_to_close(launched, monkeypatch, tmp_path, chrome):
    """The silent failure this cannot detect any other way: launching Chrome on
    a profile some window already holds hands the command to that window and
    drops the debug port, with no error to catch."""
    monkeypatch.setattr(browser, "_PORT_POLL_SECONDS", 0.01)
    _port_opens(monkeypatch, False)

    ok, detail = browser.launch_debug_browser(
        "http://127.0.0.1:9333", chrome, str(tmp_path / "p"), wait_seconds=0.05
    )

    assert ok is False
    assert "close that window" in detail
    assert str(tmp_path / "p") in detail


def test_no_browser_path_fails_closed_and_says_how_to_fix_it(launched, tmp_path):
    """The default is nothing, not a search: with no path configured, no
    browser is started and the message names Chrome and the setting."""
    profile = tmp_path / "profile"

    ok, detail = browser.launch_debug_browser("http://127.0.0.1:9333", "", str(profile))

    assert ok is False
    assert "Chrome" in detail and "no browser path is set" in detail
    assert "browser path" in detail and "--remote-debugging-port=9333" in detail
    assert launched == []
    assert not profile.exists()


def test_a_browser_path_that_is_not_an_executable_is_named_in_the_message(launched, tmp_path):
    missing = str(tmp_path / "nope" / "chrome")

    ok, detail = browser.launch_debug_browser("http://127.0.0.1:9333", missing, str(tmp_path / "p"))

    assert ok is False
    assert missing in detail and "Chrome" in detail
    assert launched == []


def test_no_profile_dir_fails_closed_instead_of_inventing_a_folder(launched, tmp_path, chrome, monkeypatch):
    """The login is the thing at stake: a profile folder made up here would
    sit inside site-packages once installed and lose the session on upgrade."""
    monkeypatch.chdir(tmp_path)

    ok, detail = browser.launch_debug_browser("http://127.0.0.1:9333", chrome)

    assert ok is False
    assert "Chrome" in detail and "profile_dir" in detail
    assert launched == []
    assert list(tmp_path.iterdir()) == [tmp_path / "chrome"]  # nothing was created


def test_a_blank_profile_dir_fails_closed_like_none(launched, chrome):
    ok, detail = browser.launch_debug_browser("http://127.0.0.1:9333", chrome, "   ")

    assert ok is False
    assert "profile_dir" in detail
    assert launched == []


def test_a_cdp_url_with_no_port_is_refused_before_anything_starts(launched):
    ok, detail = browser.launch_debug_browser("not-a-url")

    assert ok is False
    assert "no port" in detail
    assert launched == []


def test_a_browser_that_will_not_start_is_reported_not_raised(monkeypatch, tmp_path, chrome):
    """A client that cannot start its browser still has to leave the host running."""
    monkeypatch.setattr(
        browser.subprocess, "Popen",
        lambda args, **kw: (_ for _ in ()).throw(OSError("Access is denied")),
    )

    ok, detail = browser.launch_debug_browser("http://127.0.0.1:9333", chrome, str(tmp_path / "p"))

    assert ok is False
    assert "Access is denied" in detail


def test_the_browser_outlives_this_process(launched, monkeypatch, tmp_path, chrome):
    """The logged-in session has to survive a host restart, which is the whole
    reason the profile is long-lived."""
    _port_opens(monkeypatch, True)

    browser.launch_debug_browser("http://127.0.0.1:9333", chrome, str(tmp_path / "p"))

    kwargs = launched[0][1]
    assert kwargs.get("creationflags") or kwargs.get("start_new_session")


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


def test_the_browser_is_started_on_the_configured_chat_url(launched, monkeypatch, tmp_path, chrome):
    _port_opens(monkeypatch, True)

    browser.launch_debug_browser("http://127.0.0.1:9333", chrome, str(tmp_path / "p"), chat_url=FAKE_CHAT)

    assert launched[0][0][-1] == FAKE_CHAT


# ------------------------------------------- a CDP URL whose port is not one
@pytest.mark.xfail(strict=True, reason="red: urlparse(...).port raises ValueError")
@pytest.mark.parametrize("cdp_url", ["http://127.0.0.1:99999", "http://127.0.0.1:notaport"])
def test_launching_on_a_cdp_url_whose_port_is_not_one_is_refused_not_raised(launched, cdp_url):
    """It "never raises": a host keeps running, and last_error names the fix
    instead of a bare "Port out of range 0-65535"."""
    ok, detail = browser.launch_debug_browser(cdp_url)

    assert ok is False
    assert "port" in detail and cdp_url in detail
    assert launched == []


@pytest.mark.xfail(strict=True, reason="red: urlparse(...).port raises ValueError")
@pytest.mark.parametrize("cdp_url", ["http://127.0.0.1:99999", "http://127.0.0.1:notaport"])
def test_focusing_on_a_cdp_url_whose_port_is_not_one_is_refused_not_raised(monkeypatch, cdp_url):
    monkeypatch.setattr(browser.urllib.request, "urlopen", lambda *a, **k: pytest.fail("dialled"))

    ok, detail = browser.focus_chat_tab(cdp_url)

    assert not ok and "http://host:port" in detail
