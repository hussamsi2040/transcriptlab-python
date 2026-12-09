"""Official Python client for the TranscriptLab API."""

from .client import TranscriptLab, video_id_from_input
from .errors import (
    AuthenticationError,
    ConflictError,
    ForbiddenError,
    InsufficientCreditsError,
    InternalApiError,
    InvalidRequestError,
    NetworkError,
    NotFoundError,
    QuotaExceededError,
    RateLimitedError,
    StillProcessingError,
    TranscriptLabError,
    TranscriptUnavailableError,
    UpstreamError,
)
from .webhooks import verify_webhook

__all__ = [
    "TranscriptLab",
    "video_id_from_input",
    "verify_webhook",
    "TranscriptLabError",
    "InvalidRequestError",
    "AuthenticationError",
    "InsufficientCreditsError",
    "ForbiddenError",
    "NotFoundError",
    "ConflictError",
    "TranscriptUnavailableError",
    "RateLimitedError",
    "QuotaExceededError",
    "UpstreamError",
    "InternalApiError",
    "NetworkError",
    "StillProcessingError",
]

__version__ = "0.1.0"
