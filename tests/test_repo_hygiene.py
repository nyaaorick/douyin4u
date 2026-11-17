# encoding:utf-8

"""What the repository's own files must never hold or point at: a key, a pointer to a file that is gone, the words of
an API the service no longer has (review 7, G-21).

Nothing here runs the code: it reads the files of the checkout.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

import douyin4u.client

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.xfail(strict=True, reason="G-21: keys, stale pointers and the wcferry wording (review 7)")


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
@pytest.mark.parametrize("name", [".env", "mcp_token", "mcp_token.txt", "vnc_password", "tunnel.token"])
def test_git_ignores_a_file_a_key_could_be_kept_in(name):
    """``compose.yaml`` suggests a ``.env`` beside it, and its secrets are files: none of them may be committed by a
    stray ``git add -A`` (CLAUDE.md, DONT 2)."""
    run = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", "--", name])
    assert run.returncode == 0, f"{name} is not ignored by git"


def _dockerignore_lines():
    return [line.strip() for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


@pytest.mark.parametrize("pattern", ["**/mcp_token*", "**/.env*"])
def test_the_build_context_denies_the_secret_files_after_its_allow_list(pattern):
    """In .dockerignore the last matching line wins, so the deny block must come after the allow-list."""
    lines = _dockerignore_lines()
    assert pattern in lines
    assert lines.index(pattern) > lines.index("!README.md")


def test_no_file_points_at_the_notes_that_are_gone():
    """docs/RPA_NOTES.md was removed (what it taught that still holds is in the spec repo's ROADMAP)."""
    found = []
    for path in [ROOT / "README.md", ROOT / "pyproject.toml", *(ROOT / "douyin4u").rglob("*.py"),
                 *(ROOT / "tools").glob("*.py")]:
        if "RPA_NOTES" in path.read_text(encoding="utf-8"):
            found.append(str(path.relative_to(ROOT)))
    assert found == []


def test_the_package_does_not_describe_itself_as_a_wcferry_client():
    """The MCP service is the only surface; the wcferry-shaped API went with the owner's "NO NEED TO KEEP WCF API"."""
    description = re.search(r'^description\s*=\s*"(.*)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    assert not re.search(r"wcf", description.group(1), re.I)
    assert not re.search(r"wcf", douyin4u.client.__doc__, re.I)
