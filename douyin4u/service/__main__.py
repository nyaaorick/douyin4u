# encoding:utf-8

"""``python -m douyin4u.service``: the service as the container runs it.

It reads its environment and nothing else (config.py: the contract's
Configuration variables, and the image's browser, flags file, profile,
debug port and active hours), refuses a configuration it cannot run with --
one line on stderr, a non-zero exit, nothing started; an index made for
another chat page among them -- and then serves until it is stopped.

The bearer token leaves the process environment once it is read: the Chrome
the service starts, and anything else it might start, never inherits it
(browser.chrome_environment keeps it from Chrome a second way).

A stop (SIGTERM from compose, which allows 30 s) is uvicorn's: it stops
taking requests, waits a few seconds for open ones, and the app's lifespan
stops the service -- the job executor first (nothing new starts, a send not
yet started is withdrawn), then the page side, which waits for its page
thread a few seconds and stops the Chrome it started either way.
"""

import logging
import os
import sqlite3
import sys

from douyin4u.service import app
from douyin4u.service.adapter import DouyinChannel
from douyin4u.service.config import ConfigError, load_settings, page_options
from douyin4u.service.store import IndexMadeElsewhere


def _refuse(why: str) -> int:
    print("douyin4u: " + " ".join(why.split()), file=sys.stderr)
    return 2


def main(serve=None) -> int:
    """Read the environment, build the service, serve it; the exit code.
    ``serve`` stands in for uvicorn in a test."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings(os.environ)
        options = page_options(os.environ)
    except ConfigError as e:
        return _refuse(str(e))
    os.environ.pop("DOUYIN4U_MCP_TOKEN", None)
    channel = DouyinChannel(options.pop("cdp_url"), chat_url=settings.chat_url, **options)
    try:
        service = app.Service(settings, channel)
    except IndexMadeElsewhere as e:
        return _refuse(f"the index in DOUYIN4U_DATA_DIR ({settings.data_dir}) {e}")
    except (OSError, sqlite3.Error) as e:
        return _refuse(f"the index in DOUYIN4U_DATA_DIR ({settings.data_dir}) cannot be opened: {e}")
    try:
        (serve or app.serve)(service)
    finally:
        # Serving has ended and the lifespan has stopped the service: close the
        # index's one connection so SQLite checkpoints its WAL on the way out.
        service.store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
