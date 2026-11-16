# encoding:utf-8

"""IM images: fetched from Douyin's CDN and decrypted, per request, never stored.

Douyin stores an IM image encrypted. Each variant's signed URL returns
``nonce(12) || ciphertext || tag(16)``, AES-256-GCM, keyed by the message's
``resource_url.skey`` read as hex (douyin-mcp.md, douyin_fetch_media). The
service fetches the URL itself -- outside the browser, with no cookies -- so a
fetch never touches the page or the page thread, and it returns bytes only
after the GCM tag verified: undecrypted or tampered bytes never leave.

Errors: a URL that answers 4xx no longer answers (signed URLs expire):
``MEDIA_EXPIRED``. A tag that does not verify, or plaintext that is not an
image, or an original of another size than the message declared:
``MEDIA_VERIFICATION_FAILED``. The whole fetch has 15 s, then
``OPERATION_TIMEOUT`` (retryable). A CDN that is unreachable or answers 5xx
is ``RUNTIME_UNAVAILABLE`` (retryable): neither expired nor tampered.
"""

import asyncio
import hashlib
import io
import os
import urllib.error
import urllib.request
from typing import Callable, NamedTuple, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from douyin4u.service.clock import new_id
from douyin4u.service.errors import ServiceError

VARIANTS = ("original", "large", "thumbnail")
NONCE_BYTES = 12
TAG_BYTES = 16
_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"GIF8", "image/gif"))


class FetchError(Exception):
    """The URL did not answer with content. ``status`` is the HTTP status, or None."""

    def __init__(self, status: Optional[int], reason: str = ""):
        super().__init__(reason or f"HTTP {status}")
        self.status = status


def http_fetch(url: str, timeout_s: float) -> bytes:
    """A plain GET with no cookies, as measured to work against the CDN."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout_s) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        raise FetchError(e.code) from None
    except (urllib.error.URLError, OSError) as e:
        raise FetchError(None, type(e).__name__) from None


def sniff(data: bytes) -> Optional[str]:
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _unverified(check: str) -> ServiceError:
    return ServiceError("MEDIA_VERIFICATION_FAILED", "The image failed verification; nothing is returned.",
                        details={"check": check})


def decrypt(blob: bytes, skey_hex: str) -> bytes:
    """AES-256-GCM: ``nonce || ciphertext || tag`` under the hex key; verifies the tag."""
    if len(blob) < NONCE_BYTES + TAG_BYTES:
        raise _unverified("incomplete")
    try:
        key = bytes.fromhex(skey_hex or "")
        return AESGCM(key).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], None)
    except (InvalidTag, ValueError):
        # A tag that does not verify, or a key that is not 32 hex-encoded bytes.
        raise _unverified("hash") from None


class Image(NamedTuple):
    data: bytes
    mime_type: str
    width: int
    height: int
    sha256: str


def describe(data: bytes) -> Image:
    """The decrypted bytes as an image, or MEDIA_VERIFICATION_FAILED when they are not one."""
    mime = sniff(data)
    if mime is None:
        raise _unverified("content_type")
    from PIL import Image as PILImage

    try:
        with PILImage.open(io.BytesIO(data)) as picture:
            width, height = picture.size
    except Exception:
        raise _unverified("content_type") from None
    return Image(data, mime, width, height, hashlib.sha256(data).hexdigest())


# What the composer's file input accepts for an image (seen 2026-11-16:
# .jpg,.jpeg,.png,.gif); the stored file carries the extension of its content.
SENDABLE = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif"}


class Media:
    """``douyin_fetch_media`` and the media download, over one fetch function."""

    def __init__(self, store, *, timeout_s: float, fetch: Callable[[str, float], bytes] = http_fetch):
        self._store = store
        self._timeout_s = timeout_s
        self._fetch = fetch

    def upload(self, data: bytes, filename: str, *, directory: str, now_ms: int, ttl_s: int) -> dict:
        """Keep an uploaded image for douyin_send_media. Images the composer takes only."""
        mime = sniff(data)
        if mime not in SENDABLE:
            raise ServiceError("UNSUPPORTED_MEDIA", "Only JPEG, PNG and GIF images can be sent.",
                               details={"kind": "file", "reason": "not_a_sendable_image"})
        sha256 = hashlib.sha256(data).hexdigest()
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{sha256}.{SENDABLE[mime]}")
        deduplicated = os.path.exists(path)
        if not deduplicated:
            temp = f"{path}.{os.getpid()}.part"
            with open(temp, "wb") as f:
                f.write(data)
            os.replace(temp, path)
        media_id = new_id("med", now_ms)
        expires = now_ms + ttl_s * 1000
        self._store.add_upload(media_id=media_id, path=path, filename=filename, mime_type=mime,
                               size_bytes=len(data), sha256=sha256, expires_at_ms=expires)
        return {"media_id": media_id, "mime_type": mime, "size_bytes": len(data), "sha256": sha256,
                "deduplicated_blob": deduplicated, "expires_ms": expires}

    async def get(self, media_id: str, variant: str) -> Image:
        row = self._store.media(media_id)
        if row is None:
            raise ServiceError("MEDIA_NOT_FOUND", "Unknown media.", details={"media_id": media_id})
        if row["origin"] == "upload":
            if variant != "original":
                raise ServiceError("VARIANT_NOT_AVAILABLE", "An upload has only its original.",
                                   details={"variant": variant, "kind": "image"})
            with open(row["path"], "rb") as f:
                return describe(f.read())
        ref = row["ref"] or {}
        url = (ref.get("urls") or {}).get(variant)
        if not url:
            raise ServiceError("VARIANT_NOT_AVAILABLE", "The message carries no URL for this variant.",
                               details={"variant": variant, "kind": "image"})
        try:
            blob = await asyncio.wait_for(asyncio.to_thread(self._fetch, url, self._timeout_s), self._timeout_s)
        except asyncio.TimeoutError:
            raise ServiceError("OPERATION_TIMEOUT", "The image fetch did not finish in time.",
                               details={"stage": "fetch", "timeout_ms": int(self._timeout_s * 1000)}) from None
        except FetchError as e:
            if e.status is not None and 400 <= e.status < 500:
                raise ServiceError("MEDIA_EXPIRED", "The image's URL no longer answers.",
                                   details={"variant": variant}) from None
            raise ServiceError("RUNTIME_UNAVAILABLE", "The image CDN did not answer.",
                               details={"component": "media_cdn",
                                        "reason_code": f"http_{e.status}" if e.status else "network_error"}) from None
        image = describe(decrypt(blob, ref.get("skey")))
        if variant == "original" and ref.get("data_size") is not None and len(image.data) != ref["data_size"]:
            raise _unverified("size")
        return image
