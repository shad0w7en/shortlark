"""Logging: console + rotating file (5 files x 1 MB) on the 'stream_clipper' logger.

Handlers are attached to our own logger (not the root logger) and are tagged, so
`teardown_logging()` removes exactly what `setup_logging()` added. Tests rely on that.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "stream_clipper"
FAILURES_LOGGER = f"{LOGGER_NAME}.failures"  # Shorts needing manual review
_TAG = "_stream_clipper_handler"
MAX_BYTES = 1_000_000
BACKUPS = 4  # 1 active + 4 backups = 5 files


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)


def silence_third_party() -> None:
    """obsws-python logs full tracebacks (and its connection line includes the password).
    We turn it off completely and report errors as plain sentences ourselves."""
    for name in ("obsws_python", "googleapiclient.discovery_cache", "websocket"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.CRITICAL + 10)
        lg.propagate = False
        if not any(isinstance(h, logging.NullHandler) for h in lg.handlers):
            lg.addHandler(logging.NullHandler())


def setup_logging(
    level: str = "INFO", log_file: Path | None = None, console: bool = True
) -> logging.Logger:
    teardown_logging()
    silence_third_party()
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level.upper())
    logger.propagate = False
    if console:
        ch = logging.StreamHandler(sys.stderr)
        ch.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        setattr(ch, _TAG, True)
        logger.addHandler(ch)
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            log_file, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True
        )
        fh.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
        )
        setattr(fh, _TAG, True)
        logger.addHandler(fh)
    return logger


def teardown_logging() -> None:
    logger = logging.getLogger(LOGGER_NAME)
    for h in list(logger.handlers):
        if getattr(h, _TAG, False):
            logger.removeHandler(h)
            try:
                h.close()
            except Exception:  # pragma: no cover
                pass
