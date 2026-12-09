# TranscriptLab Python SDK

Official Python client for the [TranscriptLab API](https://transcriptlab.dev/docs): YouTube captions, audio/video transcription, transcript search, batch jobs, caption discovery, and webhook verification.

> Local preview package. The intended public repository is `https://github.com/hussamsi2040/transcriptlab-python`; publish only after review.

## Install

```bash
pip install transcriptlab
```

For this local checkout:

```bash
pip install -e ./sdk-python
```

## Quickstart

Get an API key from [transcriptlab.dev](https://transcriptlab.dev), then:

```python
from transcriptlab import TranscriptLab

lab = TranscriptLab("ytgw_...")
# or set TRANSCRIPTLAB_API_KEY and use TranscriptLab()

transcript = lab.get_transcript(
    url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    format="json",
)
print(transcript["text"])
```

Guests can pull three YouTube captions a month at [transcriptlab.dev](https://transcriptlab.dev). A free account includes 25 one-time credits. Starter is $6.99/month for 1,000 monthly credits; a $7.99 one-time pack includes 1,000 credits.

## YouTube transcripts

```python
# One POST attempt; returns either ready or processing.
result = lab.request_transcript(
    url="https://youtu.be/dQw4w9WgXcQ",
    lang="en",
    cleanup=True,
)

if result["status"] == "ready":
    print(result["transcript"]["text"])
else:
    print("poll later:", result["processing"]["location"])

# Submit and poll in one call.
doc = lab.get_transcript(video_id="dQw4w9WgXcQ")

# Cache-only read; does not start new upstream work.
cached = lab.read_transcript("dQw4w9WgXcQ", format="srt")
```

Supported render formats are `json`, `text`, `srt`, `vtt`, and `markdown`. Non-JSON formats return strings.

## Caption discovery

```python
tracks = lab.discover("https://youtu.be/dQw4w9WgXcQ")
for track in tracks["available_transcripts"]:
    print(track["language_code"], track["language"], track["is_generated"])
```

## Search a cached transcript

```python
matches = lab.query(
    video_id="dQw4w9WgXcQ",
    mode="keyword",
    terms=["pricing", "free tier"],
    case_sensitive=False,
)
```

## Batch and channel jobs

```python
job = lab.create_batch(
    urls=[
        "https://youtu.be/dQw4w9WgXcQ",
        "https://www.youtube.com/watch?v=anotherVideo",
    ],
    lang="en",
    metadata=True,
    idempotency_key="batch-2026-12-04-001",
)

final = lab.wait_for_job(job["id"])
print(final["state"], final["completed_items"], final["failed_items"])

# Batch/channel/playlist submissions automatically use one generated
# Idempotency-Key across SDK retries. Pass your own key if the caller
# must recover the same logical submission after a process crash.

for item in lab.job_items(job["id"]):
    print(item.get("video_id"), item.get("status"), item.get("error_code"))
```

Batch jobs can include up to 250 videos when the plan allows it.

## Audio, video, podcast, and social media URLs

```python
submitted = lab.transcribe_media(
    url="https://example.com/episode.mp3",
    format="json",
    cleanup=True,
)

if submitted["status"] == "cached":
    print(submitted["result"])
else:
    print(submitted["pending"]["poll_url"])

# Or submit and wait in one call:
doc = lab.get_media_transcript(url="https://example.com/episode.mp3")
```

Direct media links and supported Apple Podcasts, Spotify, RSS/Atom, TikTok, and Instagram links are accepted by the API. YouTube URLs belong in the YouTube transcript methods instead.



`batch()` also returns the original submission under `result["submission"]`; persist it when `webhook_url` is configured because it is the only response containing `webhook_secret`.

## Playlist jobs and channel monitors

```python
playlist_job = lab.transcribe_playlist(
    playlist="https://www.youtube.com/playlist?list=PL...",
    mode="transcribe",
    max_videos=100,
)

monitor = lab.create_monitor(
    url="https://www.youtube.com/@example",
    transcripts=True,
    mode="captions",
    interval_minutes=60,
)

events = lab.list_monitor_events(monitor["id"])
lab.update_monitor(monitor["id"], status="paused")
```

Monitor `mode="captions"` reads built-in captions only. Speech-to-text modes are billed per audio minute by the API.


For webhook-enabled media jobs, call `transcribe_media()` directly and persist the submission response before waiting. It is the only response that contains `webhook_secret`; the `get_media_transcript()` convenience method rejects `webhook_url` rather than silently losing it.

## Webhooks

Pass `webhook_url` when creating a job. The API returns a one-time `webhook_secret`; store it and verify the exact raw callback body:

```python
from transcriptlab import verify_webhook

event = verify_webhook(
    raw_body=request.body,
    signature=request.headers["X-YTGW-Signature"],
    secret=stored_webhook_secret,
)
print(event["type"], event["job"]["id"])
```

## Errors and retries

Specific exceptions expose `status`, `code`, `request_id`, and `retry_after` where available:

```python
from transcriptlab import (
    InsufficientCreditsError,
    RateLimitedError,
    StillProcessingError,
    TranscriptUnavailableError,
)

try:
    doc = lab.get_transcript(video_id="dQw4w9WgXcQ")
except InsufficientCreditsError:
    print("add credits or lower the workload")
except TranscriptUnavailableError:
    print("no usable transcript is available for these options")
except RateLimitedError as exc:
    print("retry after", exc.retry_after)
except StillProcessingError as exc:
    print("still processing", exc.video_id)
```

The client retries transient network failures, HTTP 429, and 5xx responses with exponential backoff. Configure behavior with:

```python
lab = TranscriptLab(
    base_url="https://api.transcriptlab.dev",
    timeout=60,
    max_retries=2,
    wait_timeout=300,
)
```

## Development

```bash
cd sdk-python
python3 -m unittest discover -s tests
python3 -m compileall -q src tests examples
```

The test suite uses `httpx.MockTransport`; it does not need network access or a real API key.
