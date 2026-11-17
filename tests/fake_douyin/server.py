# encoding:utf-8

"""Serves the fake Douyin chat page over HTTP, standard library only.

The page has to come from an http(s) URL with a host, port and path, because
that is what the client decides "the chat page" by (``Douyin(chat_url=...)``);
a ``file://`` URL has no host to compare. ``/chat`` is the chat page and
``/user/self`` stands in for another page on the same site, where an operator
may click the tab away to. ``/origin/<id>``, ``/large/<id>`` and ``/thumb/<id>`` are the three renditions of an
image message, the paths the page's image URLs name (page.html, ``config.imageBase``); ``<id>`` is a message's numeric
server id. Each answers with the one encrypted test image of ``image.enc`` (fake_image.py, which writes it: this
server runs on a bare standard-library Python and cannot encrypt). Everything else is a 404.

Bound to 127.0.0.1 unless ``--host`` says otherwise. Run alone for a manual
look or for ROADMAP row 10's fake-page mode (the Compose sidecar passes
``--host 0.0.0.0``: it is reached by name over the Compose network, and
nothing publishes its port)::

    python tests/fake_douyin/server.py --port 8765
"""

import argparse
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
_PAGE = os.path.join(_HERE, "page.html")
_IMAGE = os.path.join(_HERE, "image.enc")
_IMAGE_PATH = re.compile(r"/(?:origin|large|thumb)/[0-9]+")
_OTHER_PAGE = b"<!doctype html><title>fake douyin profile</title><p>not the chat page</p>"


def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the name http.server dispatches on
        path = self.path.split("?", 1)[0].rstrip("/")
        content_type = "text/html; charset=utf-8"
        if path == "/chat":
            body = _read(_PAGE)
        elif path == "/user/self":
            body = _OTHER_PAGE
        elif _IMAGE_PATH.fullmatch(path):
            body, content_type = _read(_IMAGE), "application/octet-stream"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002 - http.server's signature
        # A test run prints nothing per request.
        pass


def start(port: int = 0, host: str = "127.0.0.1"):
    """Serve from a daemon thread, on 127.0.0.1 unless told otherwise.
    ``(server, base_url)``, the URL a local client uses; ``server.shutdown()``
    stops it. Port 0 picks a free one."""
    server = ThreadingHTTPServer((host, port), _Handler)
    threading.Thread(target=server.serve_forever, name="FakeDouyin", daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Serve the fake Douyin chat page.")
    parser.add_argument("--host", default="127.0.0.1", help="the address to bind (default: loopback only)")
    parser.add_argument("--port", type=int, default=8765)
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    print(f"fake Douyin chat page on {args.host}:{args.port}, at /chat", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
