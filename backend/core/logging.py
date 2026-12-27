"""
Single logging configuration for the whole app.

Call `configure_logging()` once at startup. Every module uses
`logging.getLogger(__name__)` and inherits this format.
"""

from __future__ import annotations

import logging
import os
import sys


_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# Third-party loggers that get noisy at DEBUG/INFO.
_QUIET = {
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "urllib3": logging.WARNING,
    "asyncio": logging.WARNING,
}


def configure_logging() -> None:
    """Idempotent — safe to call more than once."""
    level = os.getenv("LOG_LEVEL", "INFO").upper()

    root = logging.getLogger()
    if root.handlers:
        # Already configured (uvicorn pre-configures too).
        root.setLevel(level)
        return

    logging.basicConfig(
        level=level,
        format=_FORMAT,
        handlers=[logging.StreamHandler(sys.stdout)],
    )

    for name, lvl in _QUIET.items():
        logging.getLogger(name).setLevel(lvl)
