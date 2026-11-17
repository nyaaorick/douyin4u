# encoding:utf-8

"""The fake chat page's server (``tests/fake_douyin/server.py``) as a command: where it binds, and what it serves.

Run alone it serves ROADMAP row 10's fake-page mode. Loopback is its default and stays the only bind unless
``--host`` says otherwise: the Compose sidecar passes ``--host 0.0.0.0`` so the service container can reach it by
name over the Compose network, and nothing in the repo publishes that port.

Besides the pages, it serves the encrypted test image of an image message on the page, at the three paths the page's
image URLs name: ``/origin/<id>``, ``/large/<id>`` and ``/thumb/<id>``, ``<id>`` being a message's numeric server id.
The bytes are the committed ciphertext (fake_image.py), served as they are: the server runs on bare standard-library
Python in the sidecar and cannot encrypt.
"""

import subprocess
import sys
import textwrap
import urllib.error
import urllib.request

import pytest

from fake_douyin import fake_image, server


def test_it_binds_to_loopback_unless_told_otherwise():
    args = server.parse_args([])
    assert (args.host, args.port) == ("127.0.0.1", 8765)


def test_host_and_port_are_the_command_line_s():
    args = server.parse_args(["--host", "0.0.0.0", "--port", "9100"])
    assert (args.host, args.port) == ("0.0.0.0", 9100)


def test_the_page_is_served_on_the_address_it_was_started_on():
    httpd, base_url = server.start(0, host="0.0.0.0")
    try:
        assert httpd.server_address[0] == "0.0.0.0"
        with urllib.request.urlopen(f"{base_url}/chat", timeout=5) as response:
            assert response.status == 200
            assert b"window.__fake" in response.read()
    finally:
        httpd.shutdown()
        httpd.server_close()


# ------------------------------------------------------------------- the page's encrypted test image
@pytest.fixture(scope="module")
def site():
    httpd, base_url = server.start()
    yield base_url
    httpd.shutdown()
    httpd.server_close()


def _get(base_url, path):
    with urllib.request.urlopen(base_url + path, timeout=5) as response:
        return response.status, response.headers, response.read()


@pytest.mark.parametrize("variant", ["origin", "large", "thumb"])
def test_each_variant_path_serves_the_committed_ciphertext_as_binary(site, variant):
    status, headers, body = _get(site, f"/{variant}/7000001")

    assert status == 200
    assert body == fake_image.ENCRYPTED_PATH.read_bytes()
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["Content-Length"] == str(len(body))


def test_any_message_id_of_the_page_gets_the_image_and_a_query_string_changes_nothing(site):
    # The server does not know the page's messages; every id of the page's numbering is an image.
    assert _get(site, "/large/7000042?token=signed")[2] == _get(site, "/large/7000001")[2]
    assert _get(site, "/large/7000001/")[0] == 200


@pytest.mark.parametrize("path", [
    "/large/", "/large", "/large/abc", "/large/7000001/extra", "/huge/7000001", "/Large/7000001",
    "/large/%2e%2e%2fserver.py", "/large/../server.py", "/../server.py", "/image.enc", "/fake_image.py", "/",
    "/chat/7000001"])
def test_an_unknown_id_or_path_is_a_404(site, path):
    with pytest.raises(urllib.error.HTTPError) as error:
        _get(site, path)
    assert error.value.code == 404


def test_the_pages_still_come_from_the_same_server(site):
    assert b"window.__fake" in _get(site, "/chat")[2]
    assert b"not the chat page" in _get(site, "/user/self")[2]


def test_serving_an_image_needs_nothing_outside_the_standard_library():
    # The sidecar's interpreter has no `cryptography`: the serving path must not reach for it, even by importing
    # the generator. Run the server file the way the sidecar does, with that package made unimportable.
    script = textwrap.dedent(f"""
        import runpy, sys, urllib.request
        sys.modules["cryptography"] = None
        server = runpy.run_path({server.__file__!r}, run_name="sidecar")
        httpd, base_url = server["start"]()
        with urllib.request.urlopen(base_url + "/large/7000001", timeout=5) as response:
            sys.stdout.write(str(len(response.read())))
        httpd.shutdown()
        httpd.server_close()
    """)
    done = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=30)

    assert done.returncode == 0, done.stderr
    assert done.stdout == str(fake_image.ENCRYPTED_PATH.stat().st_size)
