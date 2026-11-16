# encoding:utf-8

"""The layering rule of the plan's target layout (§2.1).

The library never imports the service, and the service never imports
Playwright: the page thread stays the only code that touches the browser, and
the library installs without the ``[mcp]`` extra.
"""

import ast
import pathlib
import subprocess
import sys

import pytest

PACKAGE = pathlib.Path(__file__).resolve().parents[2] / "douyin4u"


def imported_modules(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield "." * node.level + (node.module or "")
            else:
                yield node.module or ""


def test_the_library_never_imports_the_service():
    library = [p for p in PACKAGE.rglob("*.py") if "service" not in p.relative_to(PACKAGE).parts]
    assert library
    for path in library:
        for name in imported_modules(path):
            assert "service" not in name.split("."), f"{path.name} imports {name}"


def test_the_service_never_imports_playwright():
    service = list((PACKAGE / "service").rglob("*.py"))
    assert service
    for path in service:
        for name in imported_modules(path):
            assert not name.startswith("playwright"), f"{path.name} imports {name}"


def test_running_the_whole_service_loads_no_playwright():
    pytest.importorskip("mcp")
    probe = ("import sys; import douyin4u.service.app, douyin4u.service.tools; "
             "print(any(m.split('.')[0] == 'playwright' for m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", probe], cwd=str(PACKAGE.parent), capture_output=True, text=True,
                         check=True)
    assert out.stdout.strip() == "False"
