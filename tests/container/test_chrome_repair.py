# encoding:utf-8

"""ROADMAP row 10g's real-Chrome repair clauses against ``compose.yaml`` + ``compose.fake.yaml``.

    A killed Chrome is restarted and re-attached, and a closed chat tab is reopened, each bringing
    ``douyin_account_status`` back to ``ready`` (spec/contracts/douyin-mcp.md, douyin_account_status, Repair).

The project is compose.yaml with compose.fake.yaml: the real image and service, Google Chrome driving the fake chat
page served by the sidecar, and the MCP Streamable HTTP endpoint ``/mcp`` on the published loopback port.

Opt-in and slow, like test_row10.py: set DOUYIN4U_TEST_IMAGE to an image built by docker/build.sh;
without it every test here is skipped.

    DOUYIN4U_TEST_IMAGE=douyin4u:dev python -m pytest tests/container/test_chrome_repair.py -v
"""

import pytest

from container_support import Agent, FakePage, ROOT, requires_image, running_stack, until

pytestmark = requires_image
pytest.importorskip("mcp")

FAN_INIT = "MS4wfan1"
FAN_TAB = "MS4wfan_tab"
FAN_KILL = "MS4wfan_kill"

# Runs inside the service container: open a non-chat tab in the default context first so real Chrome does not exit
# when its only tab closes, then close every /chat tab.
CDP_CLOSE_CHAT = """
import os, sys
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:%s" % os.environ["DOUYIN4U_CDP_PORT"])
    if not browser.contexts:
        sys.exit("Chrome has no default context")
    context = browser.contexts[0]
    chat_pages = [pg for pg in context.pages if "/chat" in pg.url]
    if not chat_pages:
        sys.exit("no fake chat page is open in Chrome")
    context.new_page()
    for pg in chat_pages:
        pg.close()
"""

SERVICE_PIDS = """
import os
for pid in sorted(int(p) for p in os.listdir("/proc") if p.isdigit()):
    if pid == os.getpid():
        continue
    try:
        argv = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\\0")
    except OSError:
        continue
    if argv and os.path.basename(argv[0]).startswith(b"python") and b"-m" in argv and b"douyin4u.service" in argv:
        print(pid)
"""


def _service_pids(stack):
    return [int(p) for p in stack.exec("python3", "-c", SERVICE_PIDS).stdout.split()]


@pytest.fixture(scope="module")
def stack():
    with running_stack(ROOT / "compose.yaml", ROOT / "compose.fake.yaml") as s:
        yield s


@pytest.fixture(scope="module")
def fake(stack):
    page = FakePage(stack)
    until(lambda: page.evaluate("() => typeof window.__fake") == "object", 150,
          "Chrome, started by the service, on the fake page", on_timeout=stack.logs)
    page.load({"conversations": [{"secUid": FAN_INIT, "nickname": "初始粉丝", "shortId": "7001", "messages": []}],
               "active": None})
    return page


@pytest.fixture(scope="module")
def agent(stack, fake):
    agent = Agent(stack)

    def ready_and_listed():
        status = agent.data("douyin_account_status")
        chats = agent.data("douyin_list_chats")["chats"]
        return status["state"] == "ready" and any(c["conversation_id"] == FAN_INIT for c in chats)

    until(ready_and_listed, 90, "the service ready, with the initial fake fan listed", on_timeout=stack.logs)
    return agent


def test_closing_the_chat_tab_reopens_it_without_restarting_chrome(stack, agent, fake):
    diag_before = agent.data("douyin_get_diagnostics", event_limit=200)
    old_pid = diag_before["browser"]["pid"]
    old_restarts = diag_before["browser"]["restart_count"]
    history_before = len(diag_before["page_history"])
    assert isinstance(old_pid, int) and old_pid > 0
    container_before = stack.inspect_state()
    service_before = _service_pids(stack)
    assert len(service_before) == 1

    stack.exec("python", "-c", CDP_CLOSE_CHAT)

    def tab_reopened():
        history = agent.data("douyin_get_diagnostics", event_limit=200)["page_history"][history_before:]
        lost = any(e["state"] == "starting" and "lost:" in (e["detail"] or "") for e in history)
        return lost and fake.evaluate("() => typeof window.__fake") == "object"

    until(tab_reopened, 120, "the service to detect the closed chat tab and reopen it", on_timeout=stack.logs)
    assert fake.state()["conversations"] == []

    fake.load({"conversations": [{"secUid": FAN_TAB, "nickname": "重开测试", "shortId": "7002", "messages": []}],
               "active": None})
    until(lambda: agent.data("douyin_account_status")["state"] == "ready", 90,
          "douyin_account_status to return to ready after reopening the chat tab", on_timeout=stack.logs)

    diag_after = agent.data("douyin_get_diagnostics", event_limit=200)
    browser = diag_after["browser"]
    assert browser["pid"] == old_pid
    assert browser["restart_count"] == old_restarts
    assert browser["process"] == "running" and browser["debug_port_answers"] is True

    status = agent.data("douyin_account_status")
    assert status["state"] == "ready"
    assert status["readiness"]["receive"]["ready"] is True
    assert status["runtime"]["client_pid"] == old_pid
    assert status["runtime"]["client_restart_count"] == old_restarts
    assert (stack.inspect_state(), _service_pids(stack)) == (container_before, service_before)

    history = diag_after["page_history"][history_before:]
    assert any(e["state"] == "starting" and "lost:" in (e["detail"] or "") and "repairing" in (e["detail"] or "")
               for e in history), history
    assert not any("restarting it" in (e["detail"] or "") for e in history), history
    assert history[-1]["state"] == "ready", history

    before = agent.settled_cursor()
    fake.receive(FAN_TAB, {"text": "重开标签页后的消息"})
    got = agent.data("douyin_list_messages", cursor=before, wait_ms=25000)
    assert [m["text"] for m in got["messages"]] == ["重开标签页后的消息"]
    assert got["messages"][0]["conversation_id"] == FAN_TAB


def test_killing_chrome_restarts_and_reattaches_it(stack, agent, fake):
    until(lambda: agent.data("douyin_account_status")["state"] == "ready", 60,
          "the service ready before killing Chrome", on_timeout=stack.logs)
    diag_before = agent.data("douyin_get_diagnostics", event_limit=200)
    old_pid = diag_before["browser"]["pid"]
    old_restarts = diag_before["browser"]["restart_count"]
    history_before = len(diag_before["page_history"])
    assert isinstance(old_pid, int) and old_pid > 0
    container_before = stack.inspect_state()
    service_before = _service_pids(stack)
    assert len(service_before) == 1

    stack.exec("kill", "-9", str(old_pid))

    def chrome_restarted():
        browser = agent.data("douyin_get_diagnostics")["browser"]
        return (isinstance(browser["pid"], int)
                and browser["pid"] != old_pid
                and browser["restart_count"] == old_restarts + 1
                and browser["process"] == "running"
                and browser["debug_port_answers"])

    until(chrome_restarted, 150, "the service to restart Chrome and re-attach over CDP", on_timeout=stack.logs)
    until(lambda: fake.evaluate("() => typeof window.__fake") == "object", 120,
          "restarted Chrome on the fake chat page", on_timeout=stack.logs)
    assert fake.state()["conversations"] == []

    fake.load({"conversations": [{"secUid": FAN_KILL, "nickname": "重启测试", "shortId": "7003", "messages": []}],
               "active": None})
    until(lambda: agent.data("douyin_account_status")["state"] == "ready", 90,
          "douyin_account_status to return to ready after restarting Chrome", on_timeout=stack.logs)

    diag_after = agent.data("douyin_get_diagnostics", event_limit=200)
    browser = diag_after["browser"]
    new_pid = browser["pid"]
    assert isinstance(new_pid, int) and new_pid != old_pid
    assert browser["restart_count"] == old_restarts + 1
    assert browser["process"] == "running" and browser["debug_port_answers"] is True

    status = agent.data("douyin_account_status")
    assert status["state"] == "ready"
    assert status["readiness"]["receive"]["ready"] is True
    assert status["runtime"]["client_pid"] == new_pid
    assert status["runtime"]["client_restart_count"] == old_restarts + 1
    assert status["runtime"]["client_process"] == "running"
    assert (stack.inspect_state(), _service_pids(stack)) == (container_before, service_before)

    history = diag_after["page_history"][history_before:]
    assert any(e["state"] == "starting"
               and f"Chrome (pid {old_pid}) exited" in (e["detail"] or "")
               and "restarting it" in (e["detail"] or "")
               for e in history), history
    assert any(e["state"] == "starting"
               and f"Chrome restarted (pid {new_pid}); re-attaching" in (e["detail"] or "")
               for e in history), history
    assert history[-1]["state"] == "ready", history

    before = agent.settled_cursor()
    fake.receive(FAN_KILL, {"text": "重启浏览器后的消息"})
    got = agent.data("douyin_list_messages", cursor=before, wait_ms=25000)
    assert [m["text"] for m in got["messages"]] == ["重启浏览器后的消息"]
    assert got["messages"][0]["conversation_id"] == FAN_KILL
