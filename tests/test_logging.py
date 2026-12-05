from __future__ import annotations

import logging

from stream_clipper.log import FAILURES_LOGGER, get_logger, setup_logging, teardown_logging

# Built from parts so the repository secret scanner doesn't flag these fakes.
SECRETS = [
    "AIza" + "SyA1234567890abcdefghijklmnopqrstuv",       # Google API key
    "sk-" + "ant-api03-abcdefghijklmnopqrstuvwxyz012345",  # Anthropic key
    "sk-" + "proj-abcdefghijklmnopqrstuvwxyz0123456789",   # OpenAI key
    "ya29" + ".a0AfH6SMBexampleaccesstoken1234567890",     # Google access token
    "1//" + "0gexampleRefreshTokenValue1234567890abcd",    # Google refresh token
]


def test_secrets_never_reach_any_log_file(tmp_path):
    log_file = tmp_path / "logs" / "stream-clipper.log"
    setup_logging("DEBUG", log_file, console=False)
    log = get_logger("t")
    for secret in SECRETS:
        log.info("value %s here", secret)
    log.warning("Authorization: Bearer abc.def.ghi and x-goog-api-key: plainkey123")
    log.error('{"refresh_token": "r-123", "client_secret": "cs-456", "password": "p"}')
    log.info("url https://example.test/v1?key=querykey789&alt=json")
    get_logger(FAILURES_LOGGER.removeprefix("stream_clipper.")).error("api_key=k-999")
    teardown_logging()

    text = log_file.read_text(encoding="utf-8")
    text += (tmp_path / "logs" / "failures.log").read_text(encoding="utf-8")
    for leaked in [*SECRETS, "abc.def.ghi", "plainkey123", "r-123", "cs-456", '"p"',
                   "querykey789", "k-999"]:
        assert leaked not in text
    assert "value [redacted] here" in text and "&alt=json" in text


def test_failures_log_is_separate_and_rotates(tmp_path):
    log_file = tmp_path / "logs" / "stream-clipper.log"
    setup_logging("INFO", log_file, console=False)
    failures = logging.getLogger(FAILURES_LOGGER)
    handler = next(h for h in failures.handlers if getattr(h, "_stream_clipper_handler", 0))
    assert handler.maxBytes == 1_000_000 and handler.backupCount == 4

    get_logger("shorts_scheduler").info("ordinary line")
    failures.error("NEEDS MANUAL REVIEW: clip")
    teardown_logging()

    failures_text = (tmp_path / "logs" / "failures.log").read_text(encoding="utf-8")
    assert "NEEDS MANUAL REVIEW: clip" in failures_text
    assert "ordinary line" not in failures_text
    assert "NEEDS MANUAL REVIEW: clip" in log_file.read_text(encoding="utf-8")
    assert not [h for h in failures.handlers if getattr(h, "_stream_clipper_handler", 0)]
