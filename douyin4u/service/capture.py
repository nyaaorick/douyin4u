# encoding:utf-8

"""douyin_get_screenshot: the container's X display, grabbed whole, as PNG.

douyin-mcp.md (implementer's choice, 2026-11-16): the image is the X
display's root window, grabbed with Pillow's ``ImageGrab.grab(xdisplay=...)``
the way wechat-heron's ``adapters/x11/screen.py`` does, on a worker thread of
its own (``workers``), never the page thread, with no CDP connection at all. So it needs nothing of
the browser: it answers while a send is typing, in every page state, and
with Chrome gone (the image is the screen without it). A display that cannot
be reached is ``RUNTIME_UNAVAILABLE`` (``component: "display"``).

A capture is kept as a file for the capture download route: ``ephemeral``
for 15 minutes, ``retained`` for 7 days (wechat-heron's defaults); expired
ones are pruned when the service starts and on the next capture.
"""

import asyncio
import hashlib
import io
import json
import os
from typing import Callable, Optional

from douyin4u.service.clock import ms_to_timestamp, new_id
from douyin4u.service.errors import ServiceError
from douyin4u.service.media import Image
from douyin4u.service.workers import Workers

RETAINED_TTL_MS = 7 * 86_400_000
GRAB_TIMEOUT_S = 10.0  # wechat-heron's deadline for any observation call
# Grabs at once, on threads of their own: a hung X server never starves a fetch.
GRAB_WORKERS = 2
ARTIFACT = "screenshot.png"


def grab_display(display: str):
    """The whole root window of ``display`` (Pillow's XCB grab)."""
    from PIL import ImageGrab

    return ImageGrab.grab(xdisplay=display)


def grab_png(grab: Callable, display: str) -> Image:
    """Grab and encode, on the worker thread; a failure becomes the contract's error."""
    try:
        picture = grab(display)
    except OSError as e:  # Pillow's "X connection failed" / "cannot open display"
        raise ServiceError("RUNTIME_UNAVAILABLE", "The X display is not reachable for a screen grab.",
                           details={"component": "display", "process_state": "unknown"}) from e
    except Exception as e:
        raise ServiceError("CAPTURE_FAILED", "Screen grab failed.",
                           details={"part": "screenshot", "reason": type(e).__name__}) from e
    return encode_png(picture.convert("RGB") if picture.mode != "RGB" else picture)


def encode_png(picture) -> Image:
    buf = io.BytesIO()
    picture.save(buf, format="PNG", compress_level=6)
    data = buf.getvalue()
    return Image(data, "image/png", picture.width, picture.height, hashlib.sha256(data).hexdigest())


class Captures:
    def __init__(self, directory: str, display: Optional[str], *, clock: Callable[[], int], ephemeral_ttl_s: int,
                 grab: Callable = grab_display):
        self._dir = directory
        self._display = display
        self._clock = clock
        self._ephemeral_ms = ephemeral_ttl_s * 1000
        self._grab = grab
        self._workers = Workers("douyin4u-capture", GRAB_WORKERS, component="display")

    async def take(self, *, retain: bool) -> tuple:
        """``(Image, meta)`` of one whole-screen capture, stored for download."""
        if not self._display:
            raise ServiceError("RUNTIME_UNAVAILABLE", "No X display is configured (DOUYIN4U_DISPLAY).",
                               details={"component": "display", "process_state": "not_configured"})
        started = self._clock()
        try:
            image = await self._workers.run(GRAB_TIMEOUT_S, grab_png, self._grab, self._display)
        except asyncio.TimeoutError:
            raise ServiceError("OPERATION_TIMEOUT", "The screen grab did not finish in time.",
                               details={"stage": "capture", "timeout_ms": int(GRAB_TIMEOUT_S * 1000)}) from None
        completed = self._clock()
        capture_id = new_id("cap", completed)
        expires = completed + (RETAINED_TTL_MS if retain else self._ephemeral_ms)
        self._store(capture_id, image, expires)
        meta = {"capture_id": capture_id, "started_ms": started, "completed_ms": completed, "expires_ms": expires,
                "retention": "retained" if retain else "ephemeral", "display": self._display,
                "screen": {"width": image.width, "height": image.height}}
        return image, meta

    # ------------------------------------------------------------ the files
    def _store(self, capture_id: str, image: Image, expires_ms: int) -> None:
        os.makedirs(self._dir, exist_ok=True)
        self.prune()
        with open(os.path.join(self._dir, f"{capture_id}.png"), "wb") as f:
            f.write(image.data)
        with open(os.path.join(self._dir, f"{capture_id}.json"), "w", encoding="utf-8") as f:
            json.dump({"expires_ms": expires_ms, "sha256": image.sha256, "width": image.width,
                       "height": image.height}, f)

    def prune(self) -> None:
        """Delete the captures that have expired; a directory not made yet holds none."""
        now = self._clock()
        try:
            names = os.listdir(self._dir)
        except OSError:
            return
        for name in names:
            if not name.endswith(".json"):
                continue
            path = os.path.join(self._dir, name)
            try:
                with open(path, encoding="utf-8") as f:
                    expired = json.load(f)["expires_ms"] <= now
            except (OSError, ValueError, KeyError):
                continue
            if expired:
                for doomed in (path, path[:-len(".json")] + ".png"):
                    try:
                        os.remove(doomed)
                    except OSError:
                        pass

    def artifact(self, capture_id: str) -> Image:
        """The stored PNG, or CAPTURE_NOT_FOUND (unknown or expired)."""
        base = os.path.join(self._dir, capture_id)
        try:
            with open(base + ".json", encoding="utf-8") as f:
                record = json.load(f)
            with open(base + ".png", "rb") as f:
                data = f.read()
        except (OSError, ValueError):
            raise ServiceError("CAPTURE_NOT_FOUND", "Unknown capture.",
                               details={"capture_id": capture_id, "reason": "unknown"}) from None
        if record["expires_ms"] <= self._clock():
            raise ServiceError("CAPTURE_NOT_FOUND", "The capture has expired.",
                               details={"capture_id": capture_id, "reason": "expired"})
        return Image(data, "image/png", record["width"], record["height"], record["sha256"])


def capture_meta(meta: dict, *, account_id: str, account_state: str, adapter: str) -> dict:
    """wechat-heron's ``CaptureMeta`` for a whole-screen capture: no window, no region."""
    return {
        "capture_id": meta["capture_id"], "batch_id": None, "kind": "screenshot", "reason": "on_demand",
        "retention": meta["retention"], "account_id": account_id, "account_state": account_state,
        "adapter": adapter, "started_at": ms_to_timestamp(meta["started_ms"]),
        "completed_at": ms_to_timestamp(meta["completed_ms"]), "display": meta["display"],
        "screen": meta["screen"], "window": None, "region": None, "atomic": False,
        "expires_at": ms_to_timestamp(meta["expires_ms"]),
    }
