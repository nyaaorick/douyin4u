# encoding:utf-8

"""The fake chat page's encrypted test image (``tests/fake_douyin/fake_image.py``): what it is, and that the page
and its server agree on it.

ROADMAP row 10: "an encrypted image on it comes out of ``douyin_fetch_media`` decrypted", from a clean
``docker compose up``. So the fake page has to serve its own images, encrypted as Douyin's CDN serves them
(contract, ``douyin_fetch_media``): ``nonce(12) || ciphertext || tag(16)``, AES-256-GCM, the key the message's
``resource_url.skey`` read as hex, the original exactly ``data_size`` bytes. The server cannot encrypt (its sidecar
runs on bare standard-library Python), so it serves a committed ciphertext that a generator writes.

The first half needs no browser. The second runs the page in Chromium (``DOUYIN4U_TEST_CHROME``) and follows an
image message's own URL, key and size to the server and through a decryption done here, by the test and not by the
service, so a drift between page.html, the server and the fixture shows up before the container does.
"""

import io
import json
import urllib.request

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

from fake_douyin import fake_image  # noqa: E402
from douyin4u.ingest import read_panel_messages  # noqa: E402
from douyin4u.page.scripts import JS_READ_PANEL, script_arg  # noqa: E402

FAN = "MS4wfan1"


# ------------------------------------------------------------------------------- the picture and its ciphertext
def test_the_test_image_is_a_small_png_that_opens():
    from PIL import Image

    plain = fake_image.png()
    assert plain.startswith(b"\x89PNG\r\n\x1a\n")
    image = Image.open(io.BytesIO(plain))
    image.load()  # decodes it all: a wrong checksum or a short stream raises here
    assert (image.format, image.size) == ("PNG", (4, 4))


def test_the_ciphertext_is_nonce_then_ciphertext_then_tag_under_the_published_test_key():
    body = fake_image.encrypted()

    assert len(body) == 12 + len(fake_image.png()) + 16
    assert AESGCM(bytes.fromhex(fake_image.KEY_HEX)).decrypt(body[:12], body[12:], None) == fake_image.png()


def test_the_key_is_a_test_key_of_32_bytes():
    assert len(bytes.fromhex(fake_image.KEY_HEX)) == 32


def test_the_committed_ciphertext_is_what_the_generator_writes():
    # Encryption under a fixed nonce is deterministic, so a changed key, nonce or picture shows here until
    # `python tests/fake_douyin/fake_image.py` has been run again.
    assert fake_image.ENCRYPTED_PATH.read_bytes() == fake_image.encrypted()


def test_the_generator_writes_the_ciphertext_where_it_is_told(tmp_path):
    target = tmp_path / "image.enc"

    assert fake_image.write(target) == len(fake_image.encrypted())
    assert target.read_bytes() == fake_image.encrypted()


# ------------------------------------------------------------------------- the page's image messages
def _image_of(page, **message):
    """The image a scenario's one image message carries, read the way the client reads it off the page."""
    page.evaluate("s => window.__fake.load(s)", {
        "conversations": [{"secUid": FAN, "nickname": "小明", "shortId": "7001", "firstSeq": 1,
                           "messages": [{"type": 27, **message}]}],
        "active": FAN})
    panel = json.loads(page.evaluate(JS_READ_PANEL, script_arg()))
    (parsed,) = read_panel_messages(panel["items"], panel["active_short_id"]).messages
    return parsed.image


def test_an_image_message_names_the_pages_own_origin_by_default(fake_page, fake_site):
    image = _image_of(fake_page)

    assert image.urls["original"].startswith(f"{fake_site}/origin/")
    assert image.urls["large"].startswith(f"{fake_site}/large/")
    assert image.urls["thumbnail"].startswith(f"{fake_site}/thumb/")


def test_the_image_base_is_the_pages_to_set(fake_page):
    fake_page.evaluate("() => { window.__fake.config.imageBase = 'http://cdn.test:81'; }")

    assert _image_of(fake_page).urls["large"].startswith("http://cdn.test:81/large/")


def test_an_image_message_carries_the_fixtures_key_and_size_unless_it_brings_its_own(fake_page):
    image = _image_of(fake_page)
    assert (image.skey, image.data_size) == (fake_image.KEY_HEX, len(fake_image.png()))

    own = _image_of(fake_page, skey="cd" * 32, dataSize=99)
    assert (own.skey, own.data_size) == ("cd" * 32, 99)


@pytest.mark.parametrize("variant", ["original", "large", "thumbnail"])
def test_every_variant_url_of_an_image_message_decrypts_with_its_own_key_to_data_size_bytes(
        fake_page, variant):
    image = _image_of(fake_page)

    with urllib.request.urlopen(image.urls[variant], timeout=5) as response:
        body = response.read()
    plain = AESGCM(bytes.fromhex(image.skey)).decrypt(body[:12], body[12:], None)

    assert plain == fake_image.png()
    assert len(plain) == image.data_size
