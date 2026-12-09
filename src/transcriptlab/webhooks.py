"""Webhook signature verification for TranscriptLab job callbacks."""

import hashlib
import hmac
import json
import time


def verify_webhook(raw_body, signature, secret, tolerance_seconds=300, now=None):
    """Verify ``X-YTGW-Signature`` and return the parsed webhook event.

    ``raw_body`` must be the exact request body bytes or text. The signature is
    ``HMAC-SHA256(secret, "<timestamp>.<raw-body>")``. Any parsing, freshness,
    or signature failure raises ``ValueError``; treat all of them as rejected
    deliveries.
    """
    if isinstance(raw_body, str):
        body_bytes = raw_body.encode("utf-8")
        body_text = raw_body
    else:
        body_bytes = bytes(raw_body)
        body_text = body_bytes.decode("utf-8")

    timestamp = None
    supplied = None
    for part in str(signature).split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "t":
            timestamp = value
        elif key == "v1":
            supplied = value

    if timestamp is None or supplied is None:
        raise ValueError("Malformed X-YTGW-Signature header")
    try:
        timestamp_int = int(timestamp)
    except ValueError:
        raise ValueError("Malformed X-YTGW-Signature timestamp")
    if len(supplied) != 64 or any(c not in "0123456789abcdefABCDEF" for c in supplied):
        raise ValueError("Malformed X-YTGW-Signature digest")

    current = time.time() if now is None else float(now)
    if abs(current - timestamp_int) > tolerance_seconds:
        raise ValueError("Webhook timestamp outside tolerance")

    signed = str(timestamp_int).encode("ascii") + b"." + body_bytes
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, supplied.lower()):
        raise ValueError("Invalid webhook signature")
    return json.loads(body_text)
