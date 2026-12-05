"""Logging: console + rotating file (5 files x 1 MB) on the 'stream_clipper' logger, plus a
separate rotating failures.log for Shorts that need manual review.

Handlers are attached to our own loggers (not the root logger) and are tagged, so
`teardown_logging()` removes exactly what `setup_logging()` added. Tests rely on that.
Every handler removes keys, tokens, passwords and authorization headers from messages.
"""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "stream_clipper"
FAILURES_LOGGER = f"{LOGGER_NAME}.failures"  # Shorts needing manual review
FAILURES_FILE = "failures.log"
_TAG = "_stream_clipper_handler"
MAX_BYTES = 1_000_000
BACKUPS = 4  # 1 active + 4 backups = 5 files
REDACTED = "[redacted]"
_SECRET_VALUES = [
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),            # Google API key
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),            # OpenAI / Anthropic key
    re.compile(r"\bya29\.[0-9A-Za-z_\-.]+"),            # Google access token
    re.compile(r"\b1//[0-9A-Za-z_\-]{20,}"),            # Google refresh token
]
_SECRET_FIELDS = [
    re.compile(r"(?i)(\bbearer\s+)[^\s\"',]+"),
    re.compile(
        r"(?i)(\b(?:api[_-]?key|x-goog-api-key|x-api-key|key|access_token|refresh_token|"
        r"client_secret|password|token|cookie)\b\"?\s*[:=]\s*\"?)[^\s\"'&,}]+"
    ),
]


def redact(text: str) -> str:
    for pattern in _SECRET_VALUES:
        text = pattern.sub(REDACTED, text)
    for pattern in _SECRET_FIELDS:
        text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
    return text


class _RedactSecrets(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return True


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


def _file_handler(path: Path) -> RotatingFileHandler:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    return handler


def _attach(logger: logging.Logger, handler: logging.Handler) -> None:
    handler.addFilter(_RedactSecrets())
    setattr(handler, _TAG, True)
    logger.addHandler(handler)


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
        _attach(logger, ch)
    if log_file is not None:
        _attach(logger, _file_handler(log_file))
        _attach(logging.getLogger(FAILURES_LOGGER), _file_handler(
            log_file.parent / FAILURES_FILE))
    return logger


def teardown_logging() -> None:
    for name in (LOGGER_NAME, FAILURES_LOGGER):
        logger = logging.getLogger(name)
        for h in list(logger.handlers):
            if getattr(h, _TAG, False):
                logger.removeHandler(h)
                try:
                    h.close()
                except Exception:  # pragma: no cover
                    pass
