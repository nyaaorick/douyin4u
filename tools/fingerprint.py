# encoding:utf-8

"""What a web page can read about this browser, before any login.

Run inside the douyin4u container before the account ever logs in, and again
after any change to the image or to Chrome's flags::

    docker compose exec --user 1000 douyin4u python3 /usr/local/lib/douyin4u/fingerprint.py

By default it launches Chrome the way the service will (the image's flags
file, ``$DOUYIN4U_CHROME_FLAGS_FILE``, on the container's display, starting
on about:blank) with a throwaway profile and a free loopback port, so it never
touches the logged-in profile or the service's debug port. ``--cdp-url``
attaches to a running Chrome instead and opens (then closes) tabs of its own.

It prints one JSON object: the user agent and client hints,
``navigator.webdriver``, languages, time zone, screen, work area and window
sizes, WebGL vendor and renderer, which font families render, the audio
context, the request headers Chrome sends (Accept-Language, sec-ch-ua), and
Chrome's own sandbox and GPU reports. The page read is a blank page served by
this tool on 127.0.0.1, a secure context like douyin.com; it opens nothing else
but chrome://sandbox and chrome://gpu -- never a Douyin page.

Standard library only: CDP is spoken over the small WebSocket client below
(RFC 6455, client side), which ``tests/container`` also uses to reach noVNC.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import http.server
import json
import os
import platform
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

# A cold Chrome start under QEMU emulation (an amd64 image on an arm64 host)
# takes tens of seconds; on the real amd64 server it is about one.
_START_TIMEOUT_SECONDS = 120.0
_CALL_TIMEOUT_SECONDS = 60.0

# The families a Chinese Linux desktop may or may not have. Present ones show
# what the image installed; absent ones show what a page cannot find here
# (Windows' and macOS' Chinese faces among them).
FONT_FAMILIES = (
    "Noto Sans CJK SC",
    "Noto Serif CJK SC",
    "Noto Sans Mono CJK SC",
    "Noto Color Emoji",
    "Source Han Sans SC",
    "WenQuanYi Micro Hei",
    "Microsoft YaHei",
    "SimSun",
    "PingFang SC",
    "DejaVu Sans",
    "Liberation Sans",
    "Arial",
)

# Evaluated on the page. Each block is caught on its own so one failing read
# (an API missing on this build) reports an error instead of losing the rest.
_PAGE_READOUT_JS = r"""
async (fontFamilies) => {
  const out = {};
  const read = async (name, fn) => {
    try { out[name] = await fn(); } catch (e) { out[name] = { error: String(e) }; }
  };
  await read("navigator", () => ({
    userAgent: navigator.userAgent,
    appVersion: navigator.appVersion,
    platform: navigator.platform,
    vendor: navigator.vendor,
    language: navigator.language,
    languages: Array.from(navigator.languages),
    webdriver: navigator.webdriver,
    hardwareConcurrency: navigator.hardwareConcurrency,
    deviceMemory: navigator.deviceMemory === undefined ? null : navigator.deviceMemory,
    maxTouchPoints: navigator.maxTouchPoints,
    pdfViewerEnabled: navigator.pdfViewerEnabled,
    cookieEnabled: navigator.cookieEnabled,
    doNotTrack: navigator.doNotTrack,
    plugins: navigator.plugins.length,
    mimeTypes: navigator.mimeTypes.length,
    isSecureContext: window.isSecureContext,
    connection: navigator.connection ? {
      effectiveType: navigator.connection.effectiveType,
      rtt: navigator.connection.rtt,
      downlink: navigator.connection.downlink,
      saveData: navigator.connection.saveData,
    } : null,
  }));
  await read("userAgentData", async () => {
    const d = navigator.userAgentData;
    if (!d) return null;
    const high = await d.getHighEntropyValues([
      "architecture", "bitness", "formFactors", "fullVersionList", "model",
      "platformVersion", "uaFullVersion", "wow64",
    ]);
    return { brands: d.brands, mobile: d.mobile, platform: d.platform, highEntropy: high };
  });
  await read("time", () => {
    const o = Intl.DateTimeFormat().resolvedOptions();
    const sample = new Date(Date.UTC(2026, 0, 1, 4, 0, 0));
    return {
      timeZone: o.timeZone,
      intlLocale: o.locale,
      calendar: o.calendar,
      numberingSystem: o.numberingSystem,
      offsetMinutes: new Date().getTimezoneOffset(),
      dateString: sample.toString(),
      localeString: sample.toLocaleString(),
    };
  });
  await read("screen", () => ({
    width: screen.width,
    height: screen.height,
    availWidth: screen.availWidth,
    availHeight: screen.availHeight,
    availLeft: screen.availLeft,
    availTop: screen.availTop,
    colorDepth: screen.colorDepth,
    pixelDepth: screen.pixelDepth,
    orientation: screen.orientation ? screen.orientation.type : null,
    devicePixelRatio: window.devicePixelRatio,
    outerWidth: window.outerWidth,
    outerHeight: window.outerHeight,
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    screenX: window.screenX,
    screenY: window.screenY,
    colorGamutP3: matchMedia("(color-gamut: p3)").matches,
    prefersDark: matchMedia("(prefers-color-scheme: dark)").matches,
  }));
  const webgl = (kind) => {
    const gl = document.createElement("canvas").getContext(kind);
    if (!gl) return null;
    const dbg = gl.getExtension("WEBGL_debug_renderer_info");
    return {
      vendor: gl.getParameter(gl.VENDOR),
      renderer: gl.getParameter(gl.RENDERER),
      unmaskedVendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null,
      unmaskedRenderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null,
      version: gl.getParameter(gl.VERSION),
      shadingLanguageVersion: gl.getParameter(gl.SHADING_LANGUAGE_VERSION),
      maxTextureSize: gl.getParameter(gl.MAX_TEXTURE_SIZE),
      extensions: (gl.getSupportedExtensions() || []).length,
    };
  };
  await read("webgl", () => webgl("webgl"));
  await read("webgl2", () => webgl("webgl2"));
  await read("fonts", () => {
    // A family renders if text set in it, with a generic fallback behind it,
    // measures differently from the fallback alone, for any of three fallbacks.
    const ctx = document.createElement("canvas").getContext("2d");
    const text = "mmmmmmmmmmlli WwQq 中文字体测试 抖音私信 😀👍";
    const width = (family) => { ctx.font = "72px " + family; return ctx.measureText(text).width; };
    const generics = ["monospace", "serif", "sans-serif"];
    const base = Object.fromEntries(generics.map((g) => [g, width(g)]));
    return Object.fromEntries(fontFamilies.map((f) => [
      f, generics.some((g) => width('"' + f + '", ' + g) !== base[g]),
    ]));
  });
  await read("audio", async () => {
    const ctx = new AudioContext();
    const r = {
      state: ctx.state,
      sampleRate: ctx.sampleRate,
      baseLatency: ctx.baseLatency,
      outputLatency: ctx.outputLatency,
      maxChannelCount: ctx.destination.maxChannelCount,
    };
    await ctx.close();
    r.deviceKinds = navigator.mediaDevices && navigator.mediaDevices.enumerateDevices
      ? (await navigator.mediaDevices.enumerateDevices()).map((d) => d.kind)
      : null;
    return r;
  });
  await read("permissions", async () => ({
    notification: typeof Notification === "undefined" ? null : Notification.permission,
    notificationsQuery: (await navigator.permissions.query({ name: "notifications" })).state,
  }));
  await read("chrome", () => ({
    windowChrome: typeof window.chrome === "object",
    keys: Object.keys(window.chrome || {}).sort(),
  }));
  return out;
}
"""


class WebSocket:
    """A blocking RFC 6455 client: enough for CDP (text) and websockify (binary).

    Client frames are masked, server frames are not; ping is answered, a
    fragmented message is reassembled, a close frame ends the connection.
    """

    _GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, sock: socket.socket, buffered: bytes = b""):
        self._sock = sock
        self._buf = bytearray(buffered)

    @classmethod
    def connect(cls, url: str, timeout: float = 10.0, protocols: tuple = ()) -> "WebSocket":
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "ws" or not parts.hostname:
            raise ValueError(f"not a ws:// URL: {url!r}")
        port = parts.port or 80
        sock = socket.create_connection((parts.hostname, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16))
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        request = [
            f"GET {path} HTTP/1.1",
            f"Host: {parts.hostname}:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key.decode()}",
            "Sec-WebSocket-Version: 13",
        ]
        if protocols:
            request.append("Sec-WebSocket-Protocol: " + ", ".join(protocols))
        sock.sendall(("\r\n".join(request) + "\r\n\r\n").encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise ConnectionError(f"{url}: connection closed during the WebSocket handshake")
            response += chunk
        head, _, rest = response.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        if len(lines[0].split()) < 2 or lines[0].split()[1] != "101":
            sock.close()
            raise ConnectionError(f"{url}: handshake refused: {lines[0]!r}")
        headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
        expected = base64.b64encode(hashlib.sha1(key + cls._GUID).digest()).decode()
        if headers.get("sec-websocket-accept") != expected:
            sock.close()
            raise ConnectionError(f"{url}: bad Sec-WebSocket-Accept")
        return cls(sock, rest)

    def settimeout(self, seconds: float) -> None:
        self._sock.settimeout(seconds)

    def send(self, data) -> None:
        if isinstance(data, str):
            self._send_frame(0x1, data.encode("utf-8"))
        else:
            self._send_frame(0x2, bytes(data))

    def recv(self):
        """The next whole message: ``str`` for text, ``bytes`` for binary."""
        kind, message = None, bytearray()
        while True:
            b0, b1 = self._read(2)
            opcode = b0 & 0x0F
            length = b1 & 0x7F
            if length == 126:
                (length,) = struct.unpack(">H", self._read(2))
            elif length == 127:
                (length,) = struct.unpack(">Q", self._read(8))
            mask = self._read(4) if b1 & 0x80 else None
            payload = self._read(length)
            if mask:
                payload = _xor(payload, mask)
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                raise ConnectionError("WebSocket closed by the server")
            if opcode in (0x1, 0x2):
                kind, message = opcode, bytearray(payload)
            else:
                message += payload
            if b0 & 0x80:
                return message.decode("utf-8") if kind == 0x1 else bytes(message)

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        self._sock.close()

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 1 << 16:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self._sock.sendall(bytes(header) + mask + _xor(payload, mask))

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("WebSocket connection closed")
            self._buf += chunk
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data


def _xor(payload: bytes, mask: bytes) -> bytes:
    if not payload:
        return b""
    repeated = (mask * (len(payload) // 4 + 1))[: len(payload)]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(repeated, "big")).to_bytes(len(payload), "big")


class CdpError(RuntimeError):
    pass


class Cdp:
    """One browser-level CDP connection; page calls go through flat sessions."""

    def __init__(self, ws_url: str):
        self._ws = WebSocket.connect(ws_url, timeout=_CALL_TIMEOUT_SECONDS)
        self._next_id = 0

    def call(self, method: str, params: dict | None = None, session: str | None = None) -> dict:
        self._next_id += 1
        call_id = self._next_id
        message = {"id": call_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self._ws.send(json.dumps(message))
        deadline = time.monotonic() + _CALL_TIMEOUT_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CdpError(f"{method}: no answer within {_CALL_TIMEOUT_SECONDS:.0f} s")
            self._ws.settimeout(remaining)
            reply = json.loads(self._ws.recv())
            if reply.get("id") != call_id:
                continue  # an event, or an answer nobody waits for any more
            if "error" in reply:
                raise CdpError(f"{method}: {reply['error']}")
            return reply.get("result", {})

    def evaluate(self, session: str, expression: str):
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True, "userGesture": False},
            session=session,
        )
        if "exceptionDetails" in result:
            raise CdpError(f"page script failed: {result['exceptionDetails']}")
        return result.get("result", {}).get("value")

    def close(self) -> None:
        self._ws.close()


def read_flags(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        flags = [line.strip() for line in f]
    flags = [flag for flag in flags if flag and not flag.startswith("#")]
    for flag in flags:
        if not flag.startswith("--"):
            raise ValueError(f"{path}: not a flag: {flag!r}")
        if flag.split("=", 1)[0] in ("--user-data-dir", "--remote-debugging-port"):
            raise ValueError(f"{path}: {flag} is added by the launcher, not the flags file")
    return flags


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _devtools_version(base: str, timeout: float) -> dict:
    with urllib.request.urlopen(f"{base}/json/version", timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _wait_for_devtools(base: str, proc: subprocess.Popen, log_path: str) -> dict:
    deadline = time.monotonic() + _START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Chrome exited with status {proc.returncode}:\n{_tail(log_path)}")
        try:
            return _devtools_version(base, timeout=2.0)
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"Chrome's DevTools did not answer at {base} within {_START_TIMEOUT_SECONDS:.0f} s:\n"
                       f"{_tail(log_path)}")


def _tail(path: str, lines: int = 30) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except OSError:
        return "(no Chrome log)"


def listening_addresses(port: int) -> list:
    """Where something listens on ``port`` here, from /proc/net (Linux only)."""
    found = []
    for name, family in (("/proc/net/tcp", socket.AF_INET), ("/proc/net/tcp6", socket.AF_INET6)):
        try:
            with open(name, encoding="ascii") as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            local, state = fields[1], fields[3]
            address, _, hex_port = local.partition(":")
            if state != "0A" or int(hex_port, 16) != port:  # 0A: LISTEN
                continue
            raw = bytes.fromhex(address)
            # /proc prints each 32-bit word in host (little-endian) order.
            raw = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
            found.append(f"{socket.inet_ntop(family, raw)}:{port}")
    return sorted(set(found))


class _HeaderRecorder(http.server.BaseHTTPRequestHandler):
    recorded: list = []

    def do_GET(self):  # noqa: N802 - the stdlib's name
        self.recorded.append({"path": self.path, "headers": dict(self.headers.items())})
        body = b"<!doctype html><title>douyin4u fingerprint</title>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _open_tab(cdp: Cdp, url: str):
    """A new tab on ``url`` and a flat CDP session attached to it."""
    target = cdp.call("Target.createTarget", {"url": url})["targetId"]
    try:
        session = cdp.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
    except Exception:
        cdp.call("Target.closeTarget", {"targetId": target})
        raise
    return target, session


def _wait_for(cdp: Cdp, session: str, expression: str, done) -> object:
    deadline = time.monotonic() + _CALL_TIMEOUT_SECONDS
    while True:
        value = cdp.evaluate(session, expression)
        if done(value) or time.monotonic() > deadline:
            return value
        time.sleep(0.5)


def _page_readout(cdp: Cdp) -> tuple:
    """The read-out and the request headers, on a page served from 127.0.0.1.

    That page, like douyin.com over HTTPS, is a secure context: client hints,
    ``navigator.userAgentData``, ``deviceMemory`` and media devices exist only
    there. (An about:blank tab opened over CDP is not one, and hides them.)
    """
    _HeaderRecorder.recorded = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _HeaderRecorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    target = None
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        target, session = _open_tab(cdp, url)
        _wait_for(cdp, session, "document.readyState", lambda state: state == "complete")
        page = cdp.evaluate(session, f"({_PAGE_READOUT_JS})({json.dumps(list(FONT_FAMILIES))})")
        headers = next((r["headers"] for r in _HeaderRecorder.recorded if r["path"] == "/"), None)
        if headers is None:
            raise RuntimeError(f"Chrome did not request {url}")
        keep = ("User-Agent", "Accept-Language", "Accept-Encoding", "Sec-CH-UA", "Sec-CH-UA-Mobile",
                "Sec-CH-UA-Platform", "Upgrade-Insecure-Requests", "Accept")
        lowered = {k.lower(): v for k, v in headers.items()}
        return page, {k: lowered.get(k.lower()) for k in keep}
    finally:
        if target:
            cdp.call("Target.closeTarget", {"targetId": target})
        server.shutdown()
        server.server_close()


# Text of a page including its shadow roots (chrome://gpu renders inside one),
# one line per block element.
_DEEP_TEXT_JS = r"""
(() => {
  const blocks = new Set(["DIV", "LI", "TR", "P", "H1", "H2", "H3", "H4", "SPAN"]);
  const walk = (node) => {
    let text = node.shadowRoot ? walk(node.shadowRoot) : "";
    for (const child of node.childNodes) {
      text += child.nodeType === Node.TEXT_NODE ? child.textContent : walk(child);
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return text;
    if (node.tagName === "TD") return text + "\t";
    return blocks.has(node.tagName) ? text + "\n" : text;
  };
  return document.body ? walk(document.body) : "";
})()
"""


def _internal_page_lines(cdp: Cdp, url: str, ready_marker: str) -> list:
    """The text of one of Chrome's own pages (chrome://...), once it shows ``ready_marker``."""
    target, session = _open_tab(cdp, url)
    try:
        text = _wait_for(cdp, session, _DEEP_TEXT_JS, lambda value: ready_marker in (value or "")) or ""
        return [line.strip() for line in text.splitlines() if line.strip()]
    finally:
        cdp.call("Target.closeTarget", {"targetId": target})


def _sandbox_status(cdp: Cdp) -> dict:
    """Chrome's report of its own sandbox (chrome://sandbox). Not page-visible;
    it says whether a renderer compromised by a page is still confined."""
    lines = _internal_page_lines(cdp, "chrome://sandbox", "adequately sandboxed")
    verdict = next((line for line in lines if "adequately sandboxed" in line), None)
    return {"lines": lines, "adequate": verdict is not None and "not adequately" not in verdict.lower()}


def _gpu_status(cdp: Cdp) -> list:
    """chrome://gpu's feature list: why WebGL is hardware, software or absent."""
    lines = _internal_page_lines(cdp, "chrome://gpu", "Graphics Feature Status")
    try:
        start = lines.index("Graphics Feature Status")
    except ValueError:
        return lines[:40]
    # Each entry renders as "Name:" and its status on lines of their own, between bullet and rule lines.
    section, name = [], None
    for line in lines[start + 1:]:
        if line in ("Version Information", "Driver Bug Workarounds", "Driver Information", "Problems Detected"):
            break
        if set(line) <= set("*= "):
            continue
        if line.endswith(":"):
            name = line
        else:
            section.append(f"{name} {line}" if name else line)
            name = None
    return section[:40]


def _os_release() -> str | None:
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return None


def measure(cdp_base: str, launch: dict) -> dict:
    version = _devtools_version(cdp_base, timeout=5.0)
    port = urllib.parse.urlsplit(cdp_base).port
    cdp = Cdp(version["webSocketDebuggerUrl"])
    try:
        page, headers = _page_readout(cdp)
        sandbox = _sandbox_status(cdp)
        gpu = _gpu_status(cdp)
    finally:
        cdp.close()
    return {
        "tool": "douyin4u tools/fingerprint.py",
        "measured_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "environment": {
            "machine": platform.machine(),
            "os_release": _os_release(),
            "TZ": os.environ.get("TZ"),
            "LANG": os.environ.get("LANG"),
            "LANGUAGE": os.environ.get("LANGUAGE"),
            "DISPLAY": os.environ.get("DISPLAY"),
        },
        "launch": dict(launch, cdp_port=port, cdp_listening_on=listening_addresses(port) if port else []),
        "browser": {"product": version.get("Browser"), "protocol": version.get("Protocol-Version")},
        "page": page,
        "request_headers": headers,
        "sandbox": sandbox,
        "gpu_feature_status": gpu,
    }


def launch_and_measure(chrome: str, flags_file: str) -> dict:
    if not os.environ.get("DISPLAY"):
        raise RuntimeError("DISPLAY is not set: run inside the container, where the session's Xvfb is :99")
    flags = read_flags(flags_file)
    port = _free_port()
    profile = tempfile.mkdtemp(prefix="douyin4u-fingerprint-")
    log_path = os.path.join(profile, "chrome.log")
    argv = [chrome, *flags, f"--user-data-dir={profile}", f"--remote-debugging-port={port}", "about:blank"]
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    try:
        base = f"http://127.0.0.1:{port}"
        _wait_for_devtools(base, proc, log_path)
        return measure(base, {"mode": "launched", "chrome": chrome, "flags": flags, "profile": "temporary"})
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        shutil.rmtree(profile, ignore_errors=True)


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cdp-url", help="attach to a running Chrome (http://127.0.0.1:<port>) instead of launching")
    parser.add_argument("--chrome", default=os.environ.get("DOUYIN4U_CHROME"))
    parser.add_argument("--flags-file", default=os.environ.get("DOUYIN4U_CHROME_FLAGS_FILE"))
    args = parser.parse_args(argv)

    try:
        if args.cdp_url:
            parts = urllib.parse.urlsplit(args.cdp_url)
            if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
                raise ValueError(f"--cdp-url must be http://127.0.0.1:<port>, not {args.cdp_url!r}")
            report = measure(f"http://{parts.hostname}:{parts.port}", {"mode": "attached"})
        else:
            # No browser search and no default flags: the image names both, else nothing is launched.
            if not args.chrome or not args.flags_file:
                raise ValueError("no Chrome to launch: set DOUYIN4U_CHROME and DOUYIN4U_CHROME_FLAGS_FILE "
                                 "(the image does) or pass --chrome and --flags-file")
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                raise ValueError("refusing to launch Chrome as root (it would need --no-sandbox, which the "
                                 "service never uses): run with `docker exec --user 1000`")
            report = launch_and_measure(args.chrome, args.flags_file)
    except Exception as e:  # one line for the operator, not a traceback
        print(f"fingerprint: {e}", file=sys.stderr)
        return 1
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
