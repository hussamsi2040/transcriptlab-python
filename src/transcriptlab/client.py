"""Synchronous TranscriptLab API client."""

import json
import os
import random
import re
import time
import uuid
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional
from urllib.parse import quote, unquote, urlparse, parse_qs

import httpx

from .errors import (
    NetworkError,
    StillProcessingError,
    TranscriptLabError,
    TranscriptUnavailableError,
    api_error,
)

DEFAULT_BASE_URL = "https://api.transcriptlab.dev"
DEFAULT_TIMEOUT = 60.0
DEFAULT_WAIT_TIMEOUT = 300.0
DEFAULT_MAX_RETRIES = 2
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

JsonDict = Dict[str, Any]


def video_id_from_input(value):
    """Extract an 11-character YouTube video ID from a URL or return an existing ID."""
    text = str(value).strip()
    if VIDEO_ID_RE.match(text):
        return text
    try:
        parsed = urlparse(text if re.match(r"^https?://", text, re.I) else "https://" + text)
    except Exception:
        return None
    host = parsed.hostname or ""
    host = re.sub(r"^(www\.|m\.)", "", host)
    if host == "youtu.be":
        candidate = parsed.path.lstrip("/").split("/")[0]
        return candidate if VIDEO_ID_RE.match(candidate) else None
    if host in ("youtube.com", "youtube-nocookie.com", "music.youtube.com"):
        query_id = parse_qs(parsed.query).get("v", [None])[0]
        if query_id and VIDEO_ID_RE.match(query_id):
            return query_id
        match = re.match(r"^/(shorts|embed|live|v)/([A-Za-z0-9_-]{11})", parsed.path)
        if match:
            return match.group(2)
    return None


def _drop_none(values):
    return {key: value for key, value in values.items() if value is not None}


def _transcript_options_body(options):
    return _drop_none({
        "lang": options.get("lang"),
        "translate": options.get("translate"),
        "type": options.get("type"),
        "also": options.get("also"),
        "metadata": options.get("metadata"),
        "cleanup": options.get("cleanup"),
        "engine": options.get("engine"),
        "tier": options.get("tier"),
        "diarize": options.get("diarize"),
        "speakers": options.get("speakers"),
        "markdown": options.get("markdown"),
        "chunks": options.get("chunks"),
    })


def _chunks_query(values, chunks):
    if isinstance(chunks, dict):
        values["chunks"] = "true"
        if chunks.get("max_tokens") is not None:
            values["max_tokens"] = chunks.get("max_tokens")
        if chunks.get("overlap_tokens") is not None:
            values["overlap_tokens"] = chunks.get("overlap_tokens")
    elif chunks is True:
        values["chunks"] = "true"
    return values


def _media_options_query(options):
    values = _drop_none({
        "lang": options.get("lang"),
        "engine": options.get("engine"),
        "cleanup": options.get("cleanup"),
        "diarize": options.get("diarize"),
        "tier": options.get("tier"),
        "speakers": options.get("speakers"),
        "also": ",".join(options["also"]) if isinstance(options.get("also"), (list, tuple)) else options.get("also"),
        "markdown": options.get("markdown"),
        "chunks": options.get("chunks"),
        "format": options.get("format"),
    })
    values.pop("chunks", None)
    values = _chunks_query(values, options.get("chunks"))
    return {key: _query_value(value) for key, value in values.items()}


def _transcript_options_query(options):
    values = dict(_transcript_options_body(options))
    if isinstance(values.get("also"), (list, tuple)):
        values["also"] = ",".join(values["also"])
    values["format"] = options.get("format")
    values = _drop_none(values)
    values.pop("chunks", None)
    values = _chunks_query(values, options.get("chunks"))
    return {key: _query_value(value) for key, value in values.items()}


def _job_transcript_options(options):
    return _drop_none({
        "lang": options.get("lang"),
        "translate": options.get("translate"),
        "type": options.get("type"),
        "metadata": options.get("metadata"),
    })


def _query_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, separators=(",", ":"))
    return value


def _retry_after(headers, fallback):
    raw = headers.get("retry-after") if headers is not None else None
    if raw is None:
        return fallback
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return fallback
    return seconds if seconds > 0 else fallback


def _backoff(attempt):
    return 0.5 * (2 ** attempt) * (1 + random.random() * 0.25)


def _validated_same_origin_url(raw_url, base_url, path_pattern):
    """Validate an absolute or root-relative API URL without following redirects/hosts."""
    text = str(raw_url or "")
    if not text:
        return None
    parsed = urlparse(text)
    base = urlparse(base_url)
    if parsed.netloc:
        if parsed.scheme != "https" or parsed.netloc != base.netloc:
            return None
    elif parsed.scheme or not text.startswith("/"):
        return None
    if not re.match(path_pattern, parsed.path):
        return None
    return parsed.path + (("?" + parsed.query) if parsed.query else "")


def _job_id_from_poll_url(poll_url):
    match = re.search(r"/v1/jobs/([^/?#]+)", poll_url or "")
    return match.group(1) if match else None


class TranscriptLab:
    """Synchronous client for the TranscriptLab API.

    The API key can be passed directly or read from ``TRANSCRIPTLAB_API_KEY``.
    Methods return decoded JSON dictionaries (or strings for text/SRT/VTT/markdown
    render formats), matching the public API schema rather than hiding it behind
    a large model layer.
    """

    def __init__(
        self,
        api_key=None,
        *,
        base_url=DEFAULT_BASE_URL,
        timeout=DEFAULT_TIMEOUT,
        max_retries=DEFAULT_MAX_RETRIES,
        wait_timeout=DEFAULT_WAIT_TIMEOUT,
        http_client=None,
    ):
        self.api_key = api_key or os.environ.get("TRANSCRIPTLAB_API_KEY")
        if not self.api_key:
            raise ValueError(
                "TranscriptLab: missing API key. Pass api_key or set TRANSCRIPTLAB_API_KEY."
            )
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.wait_timeout = float(wait_timeout)
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=self.timeout)

    def close(self):
        if self._owns_client:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    # ------------------------------------------------------------------
    # Transcripts
    # ------------------------------------------------------------------

    def request_transcript(self, *, video_id=None, url=None, format="json", deadline_ms=None, **options):
        """POST ``/v1/transcripts`` once and return a ready/processing result."""
        if (video_id is None) == (url is None):
            raise ValueError("Pass exactly one of video_id or url")
        body = {"video_id": video_id} if video_id is not None else {"url": url}
        body.update(_transcript_options_body(options))
        body["format"] = format
        if deadline_ms is not None:
            body["deadline_ms"] = deadline_ms
        status, headers, payload = self._request("POST", "/v1/transcripts", json_body=body, format=format)
        if status == 200:
            return {"status": "ready", "transcript": payload}
        if not isinstance(payload, dict):
            payload = {}
        processing = dict(payload)
        processing.setdefault("video_id", video_id_from_input(video_id or url or "") or "")
        processing["state"] = "processing"
        if headers.get("location"):
            processing["location"] = headers.get("location")
        else:
            processing.setdefault("location", None)
        processing["retry_after"] = _retry_after(headers, 2.0)
        return {"status": "processing", "processing": processing}

    def get_transcript(self, *, video_id=None, url=None, format="json", wait=None, **options):
        """Request a transcript and poll until ready, or raise ``StillProcessingError``."""
        first = self.request_transcript(video_id=video_id, url=url, format=format, **options)
        if first["status"] == "ready":
            return first["transcript"]
        processing = first["processing"]
        location = _validated_same_origin_url(
            processing.get("location"), self.base_url, r"^/v1/transcripts/[^/]+$"
        )
        if location is not None:
            return self._wait_for_transcript_location(location, format=format, wait=wait)
        resolved = video_id_from_input(video_id or url or "") or processing.get("video_id")
        return self.wait_for_transcript(resolved, format=format, wait=wait, **options)

    def _wait_for_transcript_location(self, location, *, format="json", wait=None):
        """Poll the exact same-origin read URL returned by a transcript submission."""
        deadline = time.monotonic() + self._wait_budget(wait)
        while True:
            status, headers, payload = self._request("GET", location, format=format, deadline=deadline)
            if status == 200:
                return payload
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                match = re.match(r"^/v1/transcripts/([^/?]+)", location)
                video_id = unquote(match.group(1)) if match else None
                raise StillProcessingError(
                    "Transcript for %s still processing" % (video_id or "requested video"),
                    kind="transcript",
                    video_id=video_id,
                )
            time.sleep(min(_retry_after(headers, 2.0), max(0.0, remaining)))

    def read_transcript(self, video_id_or_url, *, format="json", **options):
        """Cache-only read of a transcript; never starts upstream work."""
        video_id = video_id_from_input(video_id_or_url) or video_id_or_url
        query = _transcript_options_query(dict(options, format=format))
        status, headers, payload = self._request(
            "GET", "/v1/transcripts/" + quote(str(video_id), safe=""), params=query, format=format
        )
        if status == 200:
            return {"status": "ready", "transcript": payload}
        return {
            "status": "processing",
            "processing": {
                "video_id": video_id,
                "state": "processing",
                "location": headers.get("location") or "",
                "retry_after": _retry_after(headers, 2.0),
            },
        }

    def wait_for_transcript(self, video_id_or_url, *, format="json", wait=None, **options):
        """Resume polling a transcript until ready or the wait budget expires."""
        video_id = video_id_from_input(video_id_or_url) or video_id_or_url
        deadline = time.monotonic() + self._wait_budget(wait)
        while True:
            result = self.read_transcript(video_id, format=format, **options)
            if result["status"] == "ready":
                return result["transcript"]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StillProcessingError(
                    "Transcript for %s still processing" % video_id,
                    kind="transcript",
                    video_id=video_id,
                )
            time.sleep(min(float(result["processing"].get("retry_after") or 2.0), max(0.0, remaining)))

    def discover(self, video_id_or_url, *, deadline_ms=None, wait=None):
        """List available caption tracks for a YouTube video, polling 202 responses."""
        video_id = video_id_from_input(video_id_or_url) or video_id_or_url
        deadline = time.monotonic() + self._wait_budget(wait)
        params = {"deadline_ms": deadline_ms} if deadline_ms is not None else None
        while True:
            status, headers, payload = self._request(
                "GET", "/v1/transcripts/" + quote(str(video_id), safe="") + "/discover", params=params, deadline=deadline
            )
            if status == 200:
                return payload
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StillProcessingError(
                    "Discovery for %s still processing" % video_id,
                    kind="transcript",
                    video_id=video_id,
                )
            time.sleep(min(_retry_after(headers, 2.0), max(0.0, remaining)))

    def list_transcripts(self, *, cursor=None, limit=None, search=None):
        """List the account's paid transcript library."""
        _, _, payload = self._request(
            "GET", "/v1/transcripts", params=_drop_none({"cursor": cursor, "limit": limit, "search": search})
        )
        return payload

    def query(self, *, video_id=None, url=None, mode=None, **options):
        """Run a regex, keyword, or chunk query over a cached transcript."""
        if (video_id is None) == (url is None):
            raise ValueError("Pass exactly one of video_id or url")
        if mode not in ("regex", "keyword", "chunk"):
            raise ValueError("mode must be one of: regex, keyword, chunk")
        body = {"video_id": video_id} if video_id is not None else {"url": url}
        body["mode"] = mode
        body.update(_transcript_options_body(options))
        body.update(_drop_none({
            "context_chars": options.get("context_chars"),
            "pattern": options.get("pattern"),
            "flags": options.get("flags"),
            "terms": options.get("terms"),
            "case_sensitive": options.get("case_sensitive"),
            "target_tokens": options.get("target_tokens"),
            "max_tokens": options.get("max_tokens"),
            "overlap_snippets": options.get("overlap_snippets"),
        }))
        _, _, payload = self._request("POST", "/v1/transcripts/query", json_body=body)
        return payload

    # ------------------------------------------------------------------
    # Batch, channel, and media jobs
    # ------------------------------------------------------------------

    def create_batch(self, *, urls, webhook_url=None, idempotency_key=None, **options):
        """POST ``/v1/transcripts/batch`` and return the created job."""
        body = {"urls": list(urls)}
        body.update(_job_transcript_options(options))
        body.update(_drop_none({"formats": options.get("formats"), "webhook_url": webhook_url}))
        idempotency_key = idempotency_key or str(uuid.uuid4())
        headers = {"Idempotency-Key": idempotency_key}
        _, _, payload = self._request("POST", "/v1/transcripts/batch", json_body=body, headers=headers)
        return payload

    def batch(self, *, urls, wait=None, **options):
        """Submit a batch, wait for completion, and return job, items, and the submission response."""
        job = self.create_batch(urls=urls, **options)
        final = self.wait_for_job(job["id"], wait=wait)
        return {"job": final, "items": list(self.job_items(job["id"])), "submission": job}

    def transcribe_channel(self, *, channel, mode=None, max_videos=None, webhook_url=None, idempotency_key=None, **options):
        """POST ``/v1/channels/transcribe`` for one to ten channel references."""
        body = {"channel": channel}
        body.update(_job_transcript_options(options))
        body.update(_drop_none({
            "mode": mode,
            "max_videos": max_videos,
            "formats": options.get("formats"),
            "webhook_url": webhook_url,
        }))
        idempotency_key = idempotency_key or str(uuid.uuid4())
        headers = {"Idempotency-Key": idempotency_key}
        _, _, payload = self._request("POST", "/v1/channels/transcribe", json_body=body, headers=headers)
        return payload

    def transcribe_media(self, *, url, format="json", webhook_url=None, **options):
        """POST ``/v1/media`` and return a cached or pending media result."""
        body = {"url": url, "format": format}
        body.update(_drop_none({
            "lang": options.get("lang"),
            "engine": options.get("engine"),
            "cleanup": options.get("cleanup"),
            "diarize": options.get("diarize"),
            "tier": options.get("tier"),
            "speakers": options.get("speakers"),
            "also": options.get("also"),
            "markdown": options.get("markdown"),
            "chunks": options.get("chunks"),
            "webhook_url": webhook_url,
        }))
        status, _, payload = self._request("POST", "/v1/media", json_body=body)
        if status == 200:
            return {"status": "cached", "result": payload}
        return {"status": "pending", "pending": payload}

    def read_media_transcript(self, media_id, *, format="json", **options):
        """Read a media transcript. Returns ready/processing; it does not start work."""
        query = _media_options_query(dict(options, format=format))
        status, headers, payload = self._request(
            "GET", "/v1/media/" + quote(str(media_id), safe="") + "/transcript", params=query, format=format
        )
        if status == 200:
            return {"status": "ready", "transcript": payload}
        return {
            "status": "processing",
            "processing": {
                "media_id": media_id,
                "state": "processing",
                "location": headers.get("location") or "",
                "retry_after": _retry_after(headers, 2.0),
            },
        }

    def get_media_transcript(self, *, url, format="json", wait=None, **options):
        """Submit a media URL and wait for its transcript."""
        if options.get("webhook_url") is not None:
            raise ValueError("webhook_url requires transcribe_media(); the submission response is the only place webhook_secret is returned")
        submitted = self.transcribe_media(url=url, format=format, **options)
        if submitted["status"] == "cached":
            result = submitted["result"]
            return result.get("document", result)
        pending = submitted["pending"]
        job_id = _job_id_from_poll_url(pending.get("poll_url", ""))
        media_id = pending.get("media_id")
        if job_id:
            self.wait_for_job(job_id, wait=wait)
            transcript_path = _validated_same_origin_url(
                pending.get("transcript_url"), self.base_url, r"^/v1/media/[^/]+/transcript$"
            )
            if transcript_path is not None:
                status, _, payload = self._request("GET", transcript_path, format=format)
                if status == 200:
                    return payload
            result = self.read_media_transcript(media_id, format=format, **options)
            if result["status"] == "ready":
                return result["transcript"]
            raise StillProcessingError("Media %s still processing" % media_id, kind="media", media_id=media_id)

        deadline = time.monotonic() + self._wait_budget(wait)
        while True:
            result = self.read_media_transcript(media_id, format=format, **options)
            if result["status"] == "ready":
                return result["transcript"]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StillProcessingError("Media %s still processing" % media_id, kind="media", media_id=media_id)
            time.sleep(min(float(result["processing"].get("retry_after") or 2.0), max(0.0, remaining)))

    def transcribe_playlist(self, *, playlist, mode=None, max_videos=None, webhook_url=None, idempotency_key=None, **options):
        """POST ``/v1/playlists/transcribe`` for one to ten playlist references."""
        body = {"playlist": playlist}
        body.update(_job_transcript_options(options))
        body.update(_drop_none({
            "mode": mode,
            "max_videos": max_videos,
            "formats": options.get("formats"),
            "webhook_url": webhook_url,
        }))
        idempotency_key = idempotency_key or str(uuid.uuid4())
        headers = {"Idempotency-Key": idempotency_key}
        _, _, payload = self._request("POST", "/v1/playlists/transcribe", json_body=body, headers=headers)
        return payload

    # ------------------------------------------------------------------
    # Channel monitors
    # ------------------------------------------------------------------

    def list_monitors(self):
        """List channel monitors."""
        _, _, payload = self._request("GET", "/v1/monitors")
        return payload

    def create_monitor(self, *, url, platform=None, tab=None, interval_minutes=None, transcripts=None,
                       mode=None, markdown=None, chunks=None, webhook_url=None, seed_latest=None):
        """Create a channel monitor for YouTube, TikTok, or Instagram uploads."""
        body = _drop_none({
            "url": url,
            "platform": platform,
            "tab": tab,
            "interval_minutes": interval_minutes,
            "transcripts": transcripts,
            "mode": mode,
            "markdown": markdown,
            "chunks": chunks,
            "webhook_url": webhook_url,
            "seed_latest": seed_latest,
        })
        _, _, payload = self._request("POST", "/v1/monitors", json_body=body)
        return payload

    def get_monitor(self, monitor_id):
        """Read one channel monitor."""
        _, _, payload = self._request("GET", "/v1/monitors/" + quote(str(monitor_id), safe=""))
        return payload

    def update_monitor(self, monitor_id, **changes):
        """Update monitor fields such as interval, status, transcripts, mode, or webhook URL."""
        allowed = {"interval_minutes", "status", "transcripts", "mode", "markdown", "chunks", "webhook_url"}
        body = {key: value for key, value in changes.items() if key in allowed and value is not None}
        _, _, payload = self._request(
            "PATCH", "/v1/monitors/" + quote(str(monitor_id), safe=""), json_body=body
        )
        return payload

    def delete_monitor(self, monitor_id):
        """Delete one channel monitor."""
        _, _, payload = self._request("DELETE", "/v1/monitors/" + quote(str(monitor_id), safe=""))
        return payload

    def list_monitor_events(self, monitor_id):
        """List recent events for one monitor."""
        _, _, payload = self._request(
            "GET", "/v1/monitors/" + quote(str(monitor_id), safe="") + "/events"
        )
        return payload

    def check_monitor(self, monitor_id):
        """Request an immediate monitor check."""
        _, _, payload = self._request(
            "POST", "/v1/monitors/" + quote(str(monitor_id), safe="") + "/check"
        )
        return payload

    # ------------------------------------------------------------------
    # Service metadata
    # ------------------------------------------------------------------

    def health(self):
        """Read the public API health endpoint."""
        _, _, payload = self._request("GET", "/healthz")
        return payload

    def openapi(self):
        """Fetch the public OpenAPI document."""
        _, _, payload = self._request("GET", "/openapi.json")
        return payload

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------

    def list_jobs(self, *, cursor=None, limit=None, type=None, status=None):
        """List jobs visible to the account."""
        _, _, payload = self._request(
            "GET", "/v1/jobs", params=_drop_none({"cursor": cursor, "limit": limit, "type": type, "status": status})
        )
        return payload

    def get_job(self, job_id):
        """Read one job."""
        _, _, payload = self._request("GET", "/v1/jobs/" + quote(str(job_id), safe=""))
        return payload

    def wait_for_job(self, job_id, *, wait=None, poll_interval=2.0):
        """Poll a job until its stable state is ``done`` or ``failed``."""
        deadline = time.monotonic() + self._wait_budget(wait)
        while True:
            job = self.get_job(job_id)
            if job.get("terminal") or job.get("state") in ("done", "failed"):
                return job
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StillProcessingError("Job %s still processing" % job_id, kind="job", job_id=job_id)
            time.sleep(min(float(poll_interval), max(0.0, remaining)))

    def cancel_job(self, job_id):
        """Cancel a running job."""
        _, _, payload = self._request("DELETE", "/v1/jobs/" + quote(str(job_id), safe=""))
        return payload

    def list_job_items(self, job_id, *, cursor=None, limit=None):
        """Read one page of job items."""
        _, _, payload = self._request(
            "GET",
            "/v1/jobs/" + quote(str(job_id), safe="") + "/items",
            params=_drop_none({"cursor": cursor, "limit": limit}),
        )
        return payload

    def job_items(self, job_id, *, limit=None):
        """Iterate all items of a job, following the cursor pagination contract."""
        cursor = None
        while True:
            page = self.list_job_items(job_id, cursor=cursor, limit=limit)
            for item in page.get("items", []):
                yield item
            if not page.get("has_more") or not page.get("next_cursor"):
                return
            cursor = page["next_cursor"]

    # ------------------------------------------------------------------
    # YouTube comments
    # ------------------------------------------------------------------

    def get_comments(
        self,
        url_or_id,
        *,
        max=None,
        sort=None,
        include_replies=None,
        refresh=None,
        format="json",
        idempotency_key=None,
        wait=None,
        poll_interval=2.0,
    ):
        """Fetch up to 1,000 YouTube comments (JSON dict or CSV string).

        On a cache miss (202), waits for the job to finish and repeats the POST
        without ``refresh`` so the newly cached document is returned.
        """
        video_id = video_id_from_input(url_or_id)
        target = {"video_id": video_id} if video_id is not None else {"url": str(url_or_id)}

        def make_body(refresh_value):
            return _drop_none(
                {
                    **target,
                    "max": max,
                    "sort": sort,
                    "include_replies": include_replies,
                    "refresh": refresh_value,
                    "format": format,
                }
            )

        headers = {"Idempotency-Key": idempotency_key} if idempotency_key is not None else None
        response_format = "text" if format == "csv" else "json"
        status, _, payload = self._request(
            "POST",
            "/v1/tools/comments",
            json_body=make_body(refresh),
            headers=headers,
            format=response_format,
        )
        if status != 202:
            return payload
        job_payload = json.loads(payload) if isinstance(payload, str) else payload
        job = self.wait_for_job(job_payload["id"], wait=wait, poll_interval=poll_interval)
        if job.get("status") != "succeeded":
            raise TranscriptLabError(
                job.get("error") or ("Comments job %s ended with status %s" % (job.get("id"), job.get("status"))),
                code=job.get("error_code") or "upstream_error",
                status=502,
            )
        _, _, delivered = self._request(
            "POST",
            "/v1/tools/comments",
            json_body=make_body(None),
            format=response_format,
        )
        return delivered

    def export_comments(
        self,
        url_or_id,
        *,
        sort=None,
        max_total=None,
        idempotency_key=None,
        wait=None,
        poll_interval=2.0,
    ):
        """Bulk export top-level YouTube comments (up to 1,000,000) to a presigned CSV URL."""
        video_id = video_id_from_input(url_or_id)
        target = {"video_id": video_id} if video_id is not None else {"url": str(url_or_id)}
        body = _drop_none({**target, "sort": sort, "max_total": max_total})
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key is not None else None
        status, _, payload = self._request(
            "POST",
            "/v1/tools/comments/export",
            json_body=body,
            headers=headers,
        )
        if status != 202:
            return payload
        job_payload = json.loads(payload) if isinstance(payload, str) else payload
        job = self.wait_for_job(job_payload["id"], wait=wait, poll_interval=poll_interval)
        if job.get("status") != "succeeded":
            raise TranscriptLabError(
                job.get("error") or ("Comments export job %s ended with status %s" % (job.get("id"), job.get("status"))),
                code=job.get("error_code") or "upstream_error",
                status=502,
            )
        _, _, delivered = self._request("POST", "/v1/tools/comments/export", json_body=body)
        return delivered

    # ------------------------------------------------------------------
    # HTTP core
    # ------------------------------------------------------------------

    @staticmethod
    def _mutation_retry_allowed(method, headers):
        if method.upper() not in ("POST", "PATCH", "PUT"):
            return True
        return any(str(key).lower() == "idempotency-key" for key in headers)

    def _wait_budget(self, wait):
        if wait is None:
            return self.wait_timeout
        if isinstance(wait, Mapping):
            return float(wait.get("timeout", wait.get("timeout_seconds", self.wait_timeout)))
        return float(wait)

    def _request(self, method, path, *, params=None, json_body=None, headers=None, format="json", deadline=None):
        url = path if str(path).startswith("https://") else self.base_url + path
        request_headers = {
            "Authorization": "Bearer " + self.api_key,
            "Accept": "text/plain" if format != "json" else "application/json",
            "User-Agent": "transcriptlab-python/0.1.0",
        }
        if json_body is not None:
            request_headers["Content-Type"] = "application/json"
        if headers:
            request_headers.update(headers)

        attempt = 0
        while True:
            try:
                response = self._client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=request_headers,
                    timeout=self.timeout,
                )
            except httpx.TransportError as exc:
                if attempt < self.max_retries and self._mutation_retry_allowed(method, request_headers):
                    delay = _backoff(attempt)
                    if deadline is not None:
                        delay = min(delay, max(0.0, deadline - time.monotonic()))
                    time.sleep(delay)
                    attempt += 1
                    continue
                raise NetworkError(
                    "TranscriptLab request failed after %d attempt(s): %s" % (attempt + 1, path), exc
                )

            text = response.text
            if response.status_code < 400 and format != "json":
                payload = text
            else:
                try:
                    payload = response.json()
                except ValueError:
                    payload = text

            if response.status_code < 400 or response.status_code == 202:
                return response.status_code, response.headers, payload

            retry_after = _retry_after(response.headers, 0.0)
            error_code = payload.get("error", {}).get("code") if isinstance(payload, dict) and isinstance(payload.get("error"), dict) else ""
            retryable_error = error_code not in ("quota_exceeded", "insufficient_credits", "invalid_request")
            if attempt < self.max_retries and retryable_error and self._mutation_retry_allowed(method, request_headers) and (response.status_code == 429 or response.status_code >= 500):
                delay = retry_after if retry_after > 0 else _backoff(attempt)
                if deadline is not None:
                    delay = min(delay, max(0.0, deadline - time.monotonic()))
                time.sleep(delay)
                attempt += 1
                continue
            raise api_error(response.status_code, payload, retry_after or None)
