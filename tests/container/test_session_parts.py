# encoding:utf-8

"""What docker/session.sh does when a display part that never touches the page exits (final review 7, G-17).

Xvfb, openbox, pulseaudio and the service end the container when they exit: Chrome is on that display and that audio
sink, and the service owns Chrome. x11vnc and websockify only carry the display to a person at noVNC. They used to end
the container too, so a crash of either restarted the whole stack: Chrome was started again and loaded the chat page,
at Docker's restart backoff of up to once a minute, for as long as the crash repeated. They are started again in place
instead, and nothing else is touched.

Clauses proven here:
- host-only (bash over stand-in processes, no image): ``keep_alive`` starts a part again each time it exits, with a
  pause that doubles up to a cap while it keeps dying and starts again at the first once it has run for a while; a
  TERM ends the part and the loop at once, in the middle of a pause too;
- on the image (DOUYIN4U_TEST_IMAGE): x11vnc and websockify killed inside a running container come back, the container
  and the service in it are the same ones as before, and the noVNC password still logs in (x11vnc deletes its
  password file once it has read it, so a start again has to put it back).
"""

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from container_support import ROOT, load_fingerprint_module, requires_image, running_stack

SESSION = Path(__file__).resolve().parents[2] / "docker" / "session.sh"
BASH = shutil.which("bash")

needs_bash = pytest.mark.skipif(BASH is None, reason="bash is not installed")


def _function(name):
    """The text of ``name() { ... }`` in session.sh, or an empty string when it has no such function."""
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SESSION.read_text(encoding="utf-8"), re.S | re.M)
    return match.group(0) if match else ""


# Each stand-in gives up by itself, so a test that fails never leaves one behind.
CRASH = 'echo run >> "$LOG"; exit 3\n'
STEADY = 'trap \'echo part-term >> "$LOG"; exit 0\' TERM\necho run >> "$LOG"\nend=$((SECONDS + 15))\n' \
         'while [ $SECONDS -lt $end ]; do sleep 0.05; done\n'
# Dies at once the first two times, then runs 2.2 s (a part that ran for a while), then dies at once again.
FLAKY = ('echo run >> "$LOG"\nn=$(grep -c "^run" "$LOG")\n'
         '[ "$n" -ne 3 ] || sleep 2.2\nexit 1\n')


def _keep(tmp_path, stub, settings, *, drive):
    """Run ``keep_alive part sh <stub>`` as session.sh does (a background child, tracked by its pid), let *drive*
    (a bash snippet that sees ``$wrapper`` and ``$LOG``) act, and answer the log's lines with how long the whole took."""
    (tmp_path / "part.sh").write_text(stub)
    log = tmp_path / "log"
    log.write_text("")
    script = f'''
set -euo pipefail
export LOG={log}
log() {{ echo "log: $*" >> "$LOG"; }}
{settings}
{_function("keep_alive")}
keep_alive part sh {tmp_path / "part.sh"} &
wrapper=$!
{drive}
'''
    started = time.monotonic()
    run = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin:/bin"})
    took = time.monotonic() - started
    assert run.returncode == 0, run.stderr
    return log.read_text().splitlines(), took


# Wait up to $2 seconds for the log to hold $1 lines starting with "run".
WAIT_RUNS = '''
await_runs() { local i; for i in $(seq $(($2 * 20))); do [ "$(grep -c '^run' "$LOG")" -ge "$1" ] && return 0; sleep 0.05; done; return 1; }
'''


@needs_bash
@pytest.mark.xfail(strict=True, reason="G-17: session.sh has no keep_alive: a crashed x11vnc or websockify ends the container")
def test_a_part_that_exits_is_started_again_with_a_pause_that_doubles_to_a_cap_and_starts_over_once_it_has_run(tmp_path):
    settings = "keep_pause_s=1; keep_pause_max_s=2; keep_stable_s=2"
    drive = WAIT_RUNS + '''await_runs 4 14 || true
kill -TERM "$wrapper"; wait "$wrapper" || true
'''
    # Run 1 and run 2 die at once and run 3 lives 2.2 s: the pauses are 1 s, 2 s (the cap), then 1 s again.
    lines, _ = _keep(tmp_path, FLAKY, settings, drive=drive)

    pauses = [re.search(r"starting it again in (\d+)s", line).group(1) for line in lines if "starting it again" in line]
    assert pauses[:3] == ["1", "2", "1"], lines
    assert [line for line in lines if line.startswith("run")][:4] == ["run"] * 4


@needs_bash
@pytest.mark.xfail(strict=True, reason="G-17: session.sh has no keep_alive: a crashed x11vnc or websockify ends the container")
def test_a_pause_never_grows_past_its_cap(tmp_path):
    settings = "keep_pause_s=1; keep_pause_max_s=1; keep_stable_s=100"
    drive = WAIT_RUNS + 'await_runs 3 8 || true\nkill -TERM "$wrapper"; wait "$wrapper" || true\n'

    lines, _ = _keep(tmp_path, CRASH, settings, drive=drive)

    assert [line for line in lines if line.startswith("run")] == ["run"] * 3
    assert {re.search(r"in (\d+)s", line).group(1) for line in lines if "starting it again" in line} == {"1"}


@needs_bash
@pytest.mark.xfail(strict=True, reason="G-17: session.sh has no keep_alive: a crashed x11vnc or websockify ends the container")
def test_a_term_stops_the_part_and_the_loop_at_once(tmp_path):
    settings = "keep_pause_s=1; keep_pause_max_s=2; keep_stable_s=100"
    drive = WAIT_RUNS + 'await_runs 1 5\nkill -TERM "$wrapper"; wait "$wrapper" || true\nsleep 0.3\n'

    lines, took = _keep(tmp_path, STEADY, settings, drive=drive)

    assert "part-term" in lines and [line for line in lines if line.startswith("run")] == ["run"]
    assert took < 4


@needs_bash
@pytest.mark.xfail(strict=True, reason="G-17: session.sh has no keep_alive: a crashed x11vnc or websockify ends the container")
def test_a_term_in_the_middle_of_a_pause_does_not_wait_the_pause_out(tmp_path):
    settings = "keep_pause_s=10; keep_pause_max_s=10; keep_stable_s=100"
    drive = WAIT_RUNS + 'await_runs 1 5\nsleep 0.5\nkill -TERM "$wrapper"; wait "$wrapper" || true\n'

    lines, took = _keep(tmp_path, CRASH, settings, drive=drive)

    assert [line for line in lines if line.startswith("run")] == ["run"]
    assert took < 5


# ------------------------------------------------------------------ on the image
def _vnc_login(stack, password):
    """Log in to x11vnc through noVNC's websockify as a client would (RFB 3.8, VNC authentication): the
    SecurityResult, 0 for a password it took."""
    try:
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    except ImportError:  # cryptography before 43
        from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes

    key = bytes(int(f"{b:08b}"[::-1], 2) for b in password.encode().ljust(8, b"\0")[:8])  # RFB: each byte's bits reversed
    ws = load_fingerprint_module().WebSocket.connect(
        f"ws://127.0.0.1:{stack.novnc_port}/websockify", timeout=10, protocols=("binary",))
    try:
        assert ws.recv().startswith(b"RFB 003.")
        ws.send(b"RFB 003.008\n")
        offered = ws.recv()
        assert 2 in list(offered[1:1 + offered[0]])
        ws.send(bytes([2]))
        challenge = ws.recv()
        assert len(challenge) == 16
        encryptor = Cipher(TripleDES(key * 3), modes.ECB()).encryptor()
        ws.send(encryptor.update(challenge) + encryptor.finalize())
        return int.from_bytes(ws.recv()[:4], "big")
    finally:
        ws.close()


# The pids of the processes of the container that run *name* (argv[0], or the script a python3 runs) and have *extra*
# among their arguments, oldest first. `sleep infinity` is the service stand-in; `sleep` alone is also what the pause
# of a part kept alive runs. (``-``: no such argument is required; compose exec loses an empty one.)
PIDS = """
import os, sys
name, extra = sys.argv[1].encode(), sys.argv[2].encode()
for pid in sorted(int(p) for p in os.listdir('/proc') if p.isdigit()):
    try:
        argv = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\\0')
    except OSError:
        continue
    base = [os.path.basename(a) for a in argv]
    runs = base[0] == name or (base[0].startswith(b'python') and len(base) > 1 and base[1] == name)
    if runs and (extra == b'-' or extra in argv) and pid != os.getpid():
        print(pid)
"""


def _pids(stack, name, extra="-"):
    return [int(p) for p in stack.exec("python3", "-c", PIDS, name, extra).stdout.split()]


def _inspect(stack):
    state = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .State}}", stack.container_id()],
                                      capture_output=True, text=True, check=True).stdout)
    return state["StartedAt"], state["Running"], json.loads(subprocess.run(
        ["docker", "inspect", "-f", "{{json .RestartCount}}", stack.container_id()],
        capture_output=True, text=True, check=True).stdout)


def _until(predicate, seconds, what):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.5)
    pytest.fail(f"timed out after {seconds} s waiting for {what}")


@pytest.fixture(scope="module")
def idle_stack():
    """The display stack with `sleep` for the service (compose.idle.yaml): what is measured is session.sh's."""
    with running_stack(ROOT / "compose.yaml", Path(__file__).with_name("compose.idle.yaml")) as s:
        yield s


@requires_image
@pytest.mark.xfail(strict=True, reason="G-17: session.sh has no keep_alive: a crashed x11vnc or websockify ends the container")
def test_a_crashed_x11vnc_or_websockify_is_started_again_in_place_and_nothing_else_is_touched(idle_stack):
    stack = idle_stack
    pytest.importorskip("cryptography")
    assert _vnc_login(stack, stack.password) == 0
    started, running, restarts = _inspect(stack)
    service_before = _pids(stack, "sleep", "infinity")
    vnc_before, web_before = _pids(stack, "x11vnc"), _pids(stack, "websockify")
    assert running and len(vnc_before) == 1 and len(web_before) == 1 and len(service_before) == 1

    stack.exec("python3", "-c", "import os, signal, sys; [os.kill(int(p), signal.SIGKILL) for p in sys.argv[1:]]",
               str(vnc_before[0]), str(web_before[0]))

    _until(lambda: _pids(stack, "x11vnc") not in ([], vnc_before) and _pids(stack, "websockify") not in ([], web_before),
           40, "x11vnc and websockify to be started again")
    _until(lambda: _try_login(stack), 40, "noVNC to take the password again")
    assert (_inspect(stack), _pids(stack, "sleep", "infinity")) == ((started, True, restarts), service_before)
    assert stack.exec("test", "-e", "/run/douyin4u/vnc-password", check=False).returncode != 0  # read and deleted again


def _try_login(stack):
    try:
        return _vnc_login(stack, stack.password) == 0
    except (OSError, AssertionError, ConnectionError):
        return False
