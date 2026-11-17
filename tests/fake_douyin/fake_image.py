# encoding:utf-8

"""The fake page's one test image, as a picture and as Douyin's CDN serves it.

Douyin stores an IM image encrypted: ``nonce(12) || ciphertext || tag(16)``, AES-256-GCM, the key the message's
``resource_url.skey`` read as hex (contract, ``douyin_fetch_media``). The fake page puts ``KEY_HEX`` in its image
messages, so what ``server.py`` serves opens with the key the message carries, as a real one does.

The server cannot encrypt anything itself: its sidecar runs on a bare standard-library Python, which has no AES. So
it serves ``image.enc``, committed and written by this file::

    python tests/fake_douyin/fake_image.py

Only ``encrypted()`` needs the ``cryptography`` package (the service's own dependency, in the dev venv); the picture
is built by hand, so ``png()`` needs the standard library alone.

The key and the nonce are fixed TEST values, published here on purpose: nothing is protected by them, and no
account, token or user data is involved. The nonce is fixed so that the ciphertext is deterministic and a test can
compare the committed file with ``encrypted()``; a real CDN never reuses a nonce under a key.

The page's default ``skey`` and ``data_size`` (page.html, ``DEFAULT_SKEY`` and ``DEFAULT_DATA_SIZE``) repeat
``KEY_HEX`` and ``len(png())``; tests/test_fake_page_images.py keeps them equal.
"""

import struct
import zlib
from pathlib import Path

KEY_HEX = "ab" * 32
NONCE = bytes(range(1, 13))
ENCRYPTED_PATH = Path(__file__).with_name("image.enc")


def png() -> bytes:
    """A 4x4 PNG, red over blue: the picture a fan "sent", exactly what ``original`` decrypts to."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = b"".join(b"\x00" + (b"\xff\x00\x00" if y < 2 else b"\x00\x00\xff") * 4 for y in range(4))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def encrypted() -> bytes:
    """What the CDN answers with: the nonce, then the ciphertext and the 16-byte tag AESGCM appends."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return NONCE + AESGCM(bytes.fromhex(KEY_HEX)).encrypt(NONCE, png(), None)


def write(path: Path = ENCRYPTED_PATH) -> int:
    """Write ``encrypted()`` to *path*; the number of bytes."""
    return Path(path).write_bytes(encrypted())


if __name__ == "__main__":
    print(f"wrote {write()} bytes to {ENCRYPTED_PATH}")
