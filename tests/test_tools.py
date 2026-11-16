# encoding:utf-8

"""The command-line tools in tools/ load against the package as it is.

No test runs them (they drive a live browser), so an import they rely on
that moves breaks them silently; loading each one catches that.
"""

import importlib.util
import pathlib

import pytest

TOOLS = pathlib.Path(__file__).resolve().parent.parent / "tools"


def _smoke_test():
    spec = importlib.util.spec_from_file_location("douyin4u_smoke_test", TOOLS / "smoke_test.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_smoke_test_loads():
    assert callable(_smoke_test().main)


def test_the_smoke_test_names_no_browser_of_its_own(capsys):
    """Fail closed: without --cdp-url it attaches to nothing, and never to
    9222, where a developer's own work browser listens."""
    smoke = _smoke_test()
    with pytest.raises(SystemExit) as exit_info:
        smoke.parse_args([])
    assert exit_info.value.code != 0
    assert "--cdp-url" in capsys.readouterr().err
    assert smoke.parse_args(["--cdp-url", "http://127.0.0.1:38917"]).cdp_url == "http://127.0.0.1:38917"
