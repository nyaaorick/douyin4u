# encoding:utf-8

"""How docker/session.sh stops its parts (review 7, G-10): the service first, and the display it needs only after it.

Host-only: the script's own ``stop_all`` (and the helper it calls) is cut out of the file and run by bash over stand-in
processes, so no image, no Docker and no browser is needed. The service asks Chrome to close first (10 s, then a kill)
and Chrome flushes its profile through the X display: an Xvfb that stops in the same instant takes the display away
under that shutdown, and the profile is left as after a crash (the last cookie writes lost, Chrome's restore bubble on
the next start).
"""

import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SESSION = Path(__file__).resolve().parents[2] / "docker" / "session.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash is not installed")


def _function(name):
    """The text of ``name() { ... }`` in session.sh, or an empty string when it has no such function."""
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SESSION.read_text(encoding="utf-8"), re.S | re.M)
    return match.group(0) if match else ""


# Each stand-in gives up by itself after 15 s, so a test that fails never leaves one behind.
SPIN = "end=$((SECONDS + 15)); while [ $SECONDS -lt $end ]; do sleep 0.05; done\n"
STUBS = {
    # An Xvfb: stops at once and says when.
    "xvfb.sh": 'trap \'echo "xvfb-term" >> "$LOG"; exit 0\' TERM\n' + SPIN,
    # A service that closes Chrome first: it takes a second to be gone after its SIGTERM.
    "slow.sh": ('trap \'echo "service-term" >> "$LOG"; sleep 1; echo "service-exit" >> "$LOG"; exit 0\' TERM\n'
                + SPIN),
    # A service that never lets go of SIGTERM.
    "stuck.sh": 'trap \'echo "service-term" >> "$LOG"\' TERM\n' + SPIN,
}


def _stop(tmp_path, service_stub, service_stop_s=3):
    """Start an Xvfb stand-in and a service stand-in the way session.sh does, run its stop_all, and answer the
    lines the two wrote, in order, with how long the stop took."""
    for name, body in STUBS.items():
        (tmp_path / name).write_text(body)
    log = tmp_path / "log"
    log.write_text("")
    script = f'''
set -u
export LOG={log}
log() {{ :; }}
pids=(); names=()
start() {{ local name=$1; shift; "$@" & pids+=("$!"); names+=("$name"); }}
service_stop_s={service_stop_s}
part_stop_s=1
{_function("await_exit")}
{_function("stop_all")}
start Xvfb sh {tmp_path / "xvfb.sh"}
start service sh {tmp_path / service_stub}
sleep 0.5
stop_all
'''
    started = time.monotonic()
    run = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=20, env={"PATH": "/usr/bin:/bin"})
    took = time.monotonic() - started
    assert run.returncode == 0, run.stderr
    return log.read_text().split(), took


@pytest.mark.xfail(strict=True, reason="G-10: stop_all sends SIGTERM to the service and to Xvfb in the same instant")
def test_the_display_is_stopped_only_after_the_service_is_gone(tmp_path):
    lines, took = _stop(tmp_path, "slow.sh")

    assert lines == ["service-term", "service-exit", "xvfb-term"]
    assert took < 5


@pytest.mark.xfail(strict=True, reason="G-10: stop_all sends SIGTERM to the service and to Xvfb in the same instant")
def test_a_service_that_will_not_stop_is_killed_after_its_time_and_the_display_goes_next(tmp_path):
    lines, took = _stop(tmp_path, "stuck.sh", service_stop_s=1)

    assert lines == ["service-term", "xvfb-term"]       # the kill is not catchable: it never wrote "service-exit"
    assert 1 <= took < 6
