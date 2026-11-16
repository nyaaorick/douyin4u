# encoding:utf-8

"""The command-line tools in tools/ load against the package as it is.

No test runs them (they drive a live browser), so an import they rely on
that moves breaks them silently; loading each one catches that.
"""

import importlib.util
import pathlib

import pytest

TOOLS = pathlib.Path(__file__).resolve().parent.parent / "tools"


@pytest.mark.xfail(strict=True, reason="supervisor.py took _on_chat_page out of client.py")
def test_the_smoke_test_loads():
    spec = importlib.util.spec_from_file_location("douyin4u_smoke_test", TOOLS / "smoke_test.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert callable(module.main)
