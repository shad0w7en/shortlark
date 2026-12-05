"""Errors shared by the Shorts scheduler modules."""

from __future__ import annotations


class SchedulerError(Exception):
    pass


class TranscriptRateLimitError(SchedulerError):
    """yt-dlp hit HTTP 429 or a bot check."""

    def __init__(
        self,
        message: str,
        transcript: tuple[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.transcript = transcript


class LimitedError(SchedulerError):
    """A rate or quota limit. Not counted as an attempt."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AIConfigError(SchedulerError):
    """The AI key, model or account is wrong; no video can succeed until it is fixed."""
