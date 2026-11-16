# encoding:utf-8

"""The fake chat page's server (``tests/fake_douyin/server.py``) as a command: where it binds.

Run alone it serves ROADMAP row 10's fake-page mode. Loopback is its default and stays the only bind unless
``--host`` says otherwise: the Compose sidecar passes ``--host 0.0.0.0`` so the service container can reach it by
name over the Compose network, and nothing in the repo publishes that port.
"""

import urllib.request

from fake_douyin import server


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
