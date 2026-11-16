# encoding:utf-8

"""Serves the fake Douyin chat page over HTTP, standard library only.

The page has to come from an http(s) URL with a host, port and path, because
that is what the client decides "the chat page" by (``Douyin(chat_url=...)``);
a ``file://`` URL has no host to compare. ``/chat`` is the chat page and
``/user/self`` stands in for another page on the same site, where an operator
may click the tab away to. Everything else is a 404.

Bound to 127.0.0.1 only. Run alone for a manual look or for ROADMAP row 10's
fake-page mode::

    python tests/fake_douyin/server.py --port 8765
"""

import argparse
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html")
_OTHER_PAGE = b"<!doctype html><title>fake douyin profile</title><p>not the chat page</p>"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the name http.server dispatches on
        path = self.path.split("?", 1)[0].rstrip("/")
        if path == "/chat":
            with open(_PAGE, "rb") as f:
                body = f.read()
        elif path == "/user/self":
            body = _OTHER_PAGE
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002 - http.server's signature
        # A test run prints nothing per request.
        pass


def start(port: int = 0):
    """Serve on 127.0.0.1 from a daemon thread. ``(server, base_url)``;
    ``server.shutdown()`` stops it. Port 0 picks a free one."""
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=server.serve_forever, name="FakeDouyin", daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the fake Douyin chat page.")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), _Handler)
    print(f"fake Douyin chat page at http://127.0.0.1:{args.port}/chat")
    server.serve_forever()


if __name__ == "__main__":
    main()
