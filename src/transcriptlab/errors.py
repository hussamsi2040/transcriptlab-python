"""Exceptions raised by the TranscriptLab Python client."""

from typing import Optional


class TranscriptLabError(Exception):
    """Base error for API and client failures."""

    def __init__(
        self,
        message,
        *,
        status=None,
        code=None,
        request_id=None,
        retry_after=None,
    ):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.request_id = request_id
        self.retry_after = retry_after


class InvalidRequestError(TranscriptLabError):
    pass


class AuthenticationError(TranscriptLabError):
    pass


class InsufficientCreditsError(TranscriptLabError):
    pass


class ForbiddenError(TranscriptLabError):
    pass


class NotFoundError(TranscriptLabError):
    pass


class ConflictError(TranscriptLabError):
    pass


class TranscriptUnavailableError(TranscriptLabError):
    pass


class RateLimitedError(TranscriptLabError):
    pass


class QuotaExceededError(TranscriptLabError):
    pass


class UpstreamError(TranscriptLabError):
    pass


class InternalApiError(TranscriptLabError):
    pass


class NetworkError(TranscriptLabError):
    """The request could not reach the API after the configured retries."""

    def __init__(self, message, cause=None):
        super().__init__(message)
        self.cause = cause


class StillProcessingError(TranscriptLabError):
    """A wait budget expired before transcript/media/job processing finished."""

    def __init__(self, message, *, kind=None, video_id=None, media_id=None, job_id=None):
        super().__init__(message)
        self.kind = kind
        self.video_id = video_id
        self.media_id = media_id
        self.job_id = job_id


def api_error(status, body, retry_after=None):
    """Map a gateway error body to the most specific SDK exception."""
    if not isinstance(body, dict):
        body = {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    code = error.get("code") or ""
    message = error.get("message") or "HTTP %s" % status
    kwargs = {
        "status": status,
        "code": code,
        "request_id": error.get("request_id"),
        "retry_after": retry_after,
    }

    if status == 401 or code == "unauthorized":
        return AuthenticationError(message, **kwargs)
    if status == 403 or code == "forbidden":
        return ForbiddenError(message, **kwargs)
    if status == 404 or code in ("not_found", "video_not_found", "job_not_found"):
        return NotFoundError(message, **kwargs)
    if status == 409 or code == "conflict":
        return ConflictError(message, **kwargs)
    if status == 422 or code == "transcript_unavailable":
        return TranscriptUnavailableError(message, **kwargs)
    if code == "quota_exceeded":
        return QuotaExceededError(message, **kwargs)
    if code == "insufficient_credits":
        return InsufficientCreditsError(message, **kwargs)
    if code == "invalid_request":
        return InvalidRequestError(message, **kwargs)
    if code.startswith("upstream_"):
        return UpstreamError(message, **kwargs)
    if status == 429 or code == "rate_limited":
        return RateLimitedError(message, **kwargs)
    if status >= 500 or code == "internal_error":
        return InternalApiError(message, **kwargs)
    return TranscriptLabError(message, **kwargs)
