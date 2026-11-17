# encoding:utf-8

"""IM images: fetched from Douyin's CDN and decrypted, per request, never stored.

Douyin stores an IM image encrypted. Each variant's signed URL returns
``nonce(12) || ciphertext || tag(16)``, AES-256-GCM, keyed by the message's
``resource_url.skey`` read as hex (douyin-mcp.md, douyin_fetch_media). The
service fetches the URL itself -- outside the browser, with no cookies -- so a
fetch never touches the page or the page thread, and it returns bytes only
after the GCM tag verified: undecrypted or tampered bytes never leave.

The URL and the key come from the message, which its sender composes, so
the service fetches only ``https`` from a host under ``.douyinpic.com``
(Douyin's image CDN), follows no redirect, and reads at most what the image
can be: ``data_size`` plus nonce and tag for the original, 8 MiB for any
other variant (``large`` is about 60 KB). Anything else is refused before a
byte is decrypted. In fake-page mode the fake page serves its own test
images, so its own host and port are a source too, over http or https: the
only place plain http is ever fetched from. Redirects and caps hold there as
well.

Errors: a URL that answers 4xx no longer answers (signed URLs expire):
``MEDIA_EXPIRED``. A tag that does not verify, or plaintext that is not an
image, or an original of another size than the message declared, or a URL
off the CDN or a redirect (``check: "source"``), or a body over the cap
(``check: "size"``): ``MEDIA_VERIFICATION_FAILED``. The whole fetch has 15 s,
then ``OPERATION_TIMEOUT`` (retryable); the fetch thread itself stops reading
at that budget too. A CDN that is unreachable or answers 5xx is
``RUNTIME_UNAVAILABLE`` (retryable): neither expired nor tampered. Fetches
run on threads of their own (``workers``), never the loop's shared executor.
"""

import asyncio
import hashlib
import http.client
import io
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, NamedTuple, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from douyin4u.service.clock import new_id
from douyin4u.service.errors import ServiceError
from douyin4u.service.workers import Workers

VARIANTS = ("original", "large", "thumbnail")
NONCE_BYTES = 12
TAG_BYTES = 16
# Where an image may be fetched from: Douyin's image CDN (p*-sign.douyinpic.com).
CDN_HOST_SUFFIX = ".douyinpic.com"
# The most any variant but an original of known size may be.
MAX_FETCH_BYTES = 8 << 20
# Fetches at once; a hung one holds its thread until its own budget ends.
FETCH_WORKERS = 4
_CHUNK_BYTES = 64 << 10
_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"GIF8", "image/gif"))


class FetchError(Exception):
    """The URL did not answer with content. ``status`` is the HTTP status, or None."""

    def __init__(self, status: Optional[int], reason: str = ""):
        super().__init__(reason or f"HTTP {status}")
        self.status = status


def _origin(parts):
    """``(host, port)`` a parsed URL dials, the scheme's default port when none is written."""
    return parts.hostname or "", parts.port or {"http": 80, "https": 443}.get(parts.scheme)


def allowed_source(url: str, fake_page: Optional[str] = None) -> bool:
    """``https`` on Douyin's image CDN, and nothing else (no file://, no loopback);
    in fake-page mode also ``fake_page``'s own host and port, over http(s)."""
    try:
        parts = urllib.parse.urlsplit(url)
        if fake_page is not None and parts.scheme in ("http", "https") \
                and _origin(parts) == _origin(urllib.parse.urlsplit(fake_page)):
            return True
        host = parts.hostname or ""
    except ValueError:
        return False
    return parts.scheme == "https" and host.endswith(CDN_HOST_SUFFIX)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError with the 3xx: a redirect is never followed


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_fetch(url: str, timeout_s: float, max_bytes: int = MAX_FETCH_BYTES) -> bytes:
    """A plain GET with no cookies, as measured to work against the CDN; at most
    ``max_bytes``, and ``TimeoutError`` once ``timeout_s`` has passed in all
    (the socket's own timeout is per read, which a slow sender never trips).

    Which host is the caller's rule (``Media.get``, ``allowed_source``); this
    refuses any scheme but http(s) itself, so a file:// URL is never opened."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise _unverified("source")
    deadline = time.monotonic() + timeout_s
    chunks, size = [], 0
    try:
        with _OPENER.open(urllib.request.Request(url), timeout=timeout_s) as response:
            declared = response.headers.get("content-length") or ""
            if declared.isdigit() and int(declared) > max_bytes:
                raise _unverified("size")
            while True:
                if time.monotonic() > deadline:
                    raise _Deadline()
                chunk = response.read1(_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise _unverified("size")
                chunks.append(chunk)
            if declared.isdigit() and size < int(declared):
                raise FetchError(None, "IncompleteRead")  # the connection closed early
    except _Deadline:
        raise TimeoutError("the fetch did not end within its budget") from None
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise _unverified("source") from None
        raise FetchError(e.code) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise FetchError(None, type(e).__name__) from None
    return b"".join(chunks)


class _Deadline(Exception):
    """The fetch's budget ran out (kept apart from socket errors, which are OSError)."""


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
# Chrome hands the page the stored file's own name, so that name is all Douyin sees of an upload: a constant one by
# content, and never the caller's or the file's hash, which only whoever holds the bytes can check
# (douyin-mcp.md, the name the page sees). The directory above it is named by the hash, so one picture is one file.
STORED_NAMES = tuple(f"image.{ext}" for ext in SENDABLE.values())


class Media:
    """``douyin_fetch_media`` and the media download, over one fetch function."""

    def __init__(self, store, *, timeout_s: float, fetch: Callable[[str, float, int], bytes] = http_fetch,
                 fake_page: Optional[str] = None):
        """``fake_page``: the chat URL in fake-page mode, whose origin is a source too; None otherwise."""
        self._store = store
        self._fake_page = fake_page
        self._timeout_s = timeout_s
        self._fetch = fetch
        self._workers = Workers("douyin4u-media", FETCH_WORKERS, component="media_cdn")

    def upload(self, data: bytes, filename: str, *, directory: str, now_ms: int, ttl_s: int) -> dict:
        """Keep an uploaded image for douyin_send_media. Images the composer takes only."""
        try:
            image = describe(data)  # opened as an image, not judged by its first bytes
        except ServiceError:
            image = None
        if image is None or image.mime_type not in SENDABLE:
            raise ServiceError("UNSUPPORTED_MEDIA", "Only JPEG, PNG and GIF images can be sent.",
                               details={"kind": "file", "reason": "not_a_sendable_image"})
        mime, sha256 = image.mime_type, image.sha256
        folder = os.path.join(directory, sha256)
        path = os.path.join(folder, f"image.{SENDABLE[mime]}")
        deduplicated = os.path.exists(path)
        if not deduplicated:
            os.makedirs(folder, exist_ok=True)
            temp = f"{path}.{os.getpid()}.part"
            try:
                with open(temp, "wb") as f:
                    f.write(data)
                os.replace(temp, path)
            finally:
                if not os.path.exists(path):
                    shutil.rmtree(folder, ignore_errors=True)  # a write that failed leaves nothing behind
        media_id = new_id("med", now_ms)
        expires = now_ms + ttl_s * 1000
        self._store.add_upload(media_id=media_id, path=path, filename=filename, mime_type=mime,
                               size_bytes=len(data), sha256=sha256, expires_at_ms=expires)
        self._delete_expired_uploads(now_ms)
        return {"media_id": media_id, "mime_type": mime, "size_bytes": len(data), "sha256": sha256,
                "deduplicated_blob": deduplicated, "expires_ms": expires}

    def _delete_expired_uploads(self, now_ms: int) -> None:
        """Nothing else ever deletes an upload, so the data volume would fill over months of image sends: when
        another arrives, the files of the expired ones that nothing wants any more go (the store says which), with
        the hash directory of each. A file of the old layout (``<sha256>.<ext>``, in the uploads directory itself)
        goes alone: that directory is not its own."""
        for path in self._store.reclaimable_upload_paths(now_ms):
            try:
                os.remove(path)
                if os.path.basename(path) in STORED_NAMES:
                    os.rmdir(os.path.dirname(path))
            except OSError:
                pass  # gone already, or not ours to remove: the upload is expired either way

    async def get(self, media_id: str, variant: str) -> Image:
        row = self._store.media(media_id)
        if row is None:
            raise ServiceError("MEDIA_NOT_FOUND", "Unknown media.", details={"media_id": media_id})
        if row["origin"] == "upload":
            if variant != "original":
                raise ServiceError("VARIANT_NOT_AVAILABLE", "An upload has only its original.",
                                   details={"variant": variant, "kind": "image"})
            try:
                with open(row["path"], "rb") as f:
                    return describe(f.read())
            except OSError:
                raise ServiceError("MEDIA_EXPIRED", "The upload is no longer kept.",
                                   details={"variant": variant}) from None
        ref = row["ref"] or {}
        url = (ref.get("urls") or {}).get(variant)
        if not url:
            raise ServiceError("VARIANT_NOT_AVAILABLE", "The message carries no URL for this variant.",
                               details={"variant": variant, "kind": "image"})
        if not allowed_source(url, self._fake_page):
            raise _unverified("source")
        size = ref.get("data_size")
        cap = size + NONCE_BYTES + TAG_BYTES if variant == "original" and size is not None else MAX_FETCH_BYTES
        try:
            blob = await self._workers.run(self._timeout_s, self._fetch, url, self._timeout_s, cap)
        except (asyncio.TimeoutError, TimeoutError):
            raise ServiceError("OPERATION_TIMEOUT", "The image fetch did not finish in time.",
                               details={"stage": "fetch", "timeout_ms": int(self._timeout_s * 1000)}) from None
        except FetchError as e:
            if e.status is not None and 400 <= e.status < 500:
                raise ServiceError("MEDIA_EXPIRED", "The image's URL no longer answers.",
                                   details={"variant": variant}) from None
            raise ServiceError("RUNTIME_UNAVAILABLE", "The image CDN did not answer.",
                               details={"component": "media_cdn",
                                        "reason_code": f"http_{e.status}" if e.status else "network_error"}) from None
        if len(blob) > cap:
            raise _unverified("size")
        image = describe(decrypt(blob, ref.get("skey")))
        if variant == "original" and ref.get("data_size") is not None and len(image.data) != ref["data_size"]:
            raise _unverified("size")
        return image
