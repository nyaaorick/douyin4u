# encoding:utf-8

"""docker/build.sh as a command line, through --dry-run: it prints the buildx command and builds nothing.

Needs bash only, no Docker. The Chrome package's address comes from docker/lock.env like every other value, and
--chrome-from points one build at a mirror of the same file (a slow VM network cut the download from Google once,
2026-11-17); the pinned SHA-256 still decides whether the bytes are taken.
"""

import shlex
import subprocess

import pytest

from container_support import ROOT

BUILD = ROOT / "docker" / "build.sh"


def lock(key):
    for line in (ROOT / "docker" / "lock.env").read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    raise KeyError(key)


def dry_run(*args):
    run = subprocess.run(["bash", str(BUILD), "--dry-run", *args], capture_output=True, text=True, check=False)
    return run.returncode, shlex.split(run.stdout), run.stderr


def build_args(argv):
    return {argv[i + 1].split("=", 1)[0]: argv[i + 1].split("=", 1)[1]
            for i, word in enumerate(argv) if word == "--build-arg"}


def test_the_chrome_package_is_fetched_from_the_address_the_lock_pins():
    code, argv, err = dry_run()
    assert code == 0, err
    assert build_args(argv)["CHROME_BASE_URL"] == lock("CHROME_BASE_URL")
    assert lock("CHROME_BASE_URL").startswith("https://dl.google.com/")


def test_chrome_from_points_one_build_at_a_mirror_and_keeps_the_pinned_hash():
    code, argv, err = dry_run("--chrome-from", "http://host.lima.internal:18765")
    assert code == 0, err
    args = build_args(argv)
    assert args["CHROME_BASE_URL"] == "http://host.lima.internal:18765"
    assert args["CHROME_AMD64_SHA256"] == lock("CHROME_AMD64_SHA256")


@pytest.mark.parametrize("bad", ["ftp://mirror/chrome", "dl.google.com/linux", "http://mirror/chrome/", ""])
def test_chrome_from_refuses_anything_but_an_http_base_without_a_trailing_slash(bad):
    code, _, err = dry_run("--chrome-from", bad)
    assert code != 0 and "chrome-from" in err
