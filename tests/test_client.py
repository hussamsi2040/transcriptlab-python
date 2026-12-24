import hashlib
import hmac
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import httpx

from transcriptlab import (
    AuthenticationError,
    QuotaExceededError,
    StillProcessingError,
    UpstreamError,
    TranscriptLab,
    video_id_from_input,
    verify_webhook,
)


def client_with_handler(handler, **kwargs):
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    return TranscriptLab("test-key", http_client=http_client, **kwargs)


class VideoIdTests(unittest.TestCase):
    def test_extracts_common_youtube_ids(self):
        self.assertEqual(video_id_from_input("dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(video_id_from_input("https://youtu.be/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(video_id_from_input("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s"), "dQw4w9WgXcQ")
        self.assertEqual(video_id_from_input("https://www.youtube.com/shorts/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertIsNone(video_id_from_input("not a youtube link"))


class ClientTests(unittest.TestCase):
    def test_missing_key_raises(self):
        old = os.environ.pop("TRANSCRIPTLAB_API_KEY", None)
        try:
            with self.assertRaises(ValueError):
                TranscriptLab()
        finally:
            if old is not None:
                os.environ["TRANSCRIPTLAB_API_KEY"] = old

    def test_request_transcript_posts_expected_body_and_auth(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["authorization"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content.decode())
            return httpx.Response(200, json={"v": 1, "video_id": "dQw4w9WgXcQ", "text": "hello"})

        lab = client_with_handler(handler)
        result = lab.request_transcript(url="https://youtu.be/dQw4w9WgXcQ", lang="en", cleanup=True)

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["transcript"]["text"], "hello")
        self.assertEqual(seen["authorization"], "Bearer test-key")
        self.assertEqual(seen["body"]["url"], "https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(seen["body"]["lang"], "en")
        self.assertTrue(seen["body"]["cleanup"])
        self.assertEqual(seen["body"]["format"], "json")

    def test_get_transcript_polls_processing_result(self):
        calls = []

        def handler(request):
            calls.append((request.method, request.url.path))
            if request.method == "POST":
                return httpx.Response(
                    202,
                    json={"video_id": "dQw4w9WgXcQ", "state": "processing"},
                    headers={"Retry-After": "0.01", "Location": "https://transcriptlab.dev/v1/transcripts/dQw4w9WgXcQ"},
                )
            return httpx.Response(200, json={"video_id": "dQw4w9WgXcQ", "text": "ready"})

        lab = client_with_handler(handler, wait_timeout=1)
        result = lab.get_transcript(video_id="dQw4w9WgXcQ")
        self.assertEqual(result["text"], "ready")
        self.assertEqual(calls[0], ("POST", "/v1/transcripts"))
        self.assertEqual(calls[1], ("GET", "/v1/transcripts/dQw4w9WgXcQ"))


    def test_pending_transcript_polls_root_relative_location_query(self):
        seen = []
        location = "/v1/transcripts/dQw4w9WgXcQ?engine=stt&deadline_ms=1000&chunks=1&max_tokens=256"

        def handler(request):
            seen.append((request.method, str(request.url)))
            if request.method == "POST":
                return httpx.Response(
                    202,
                    json={"video_id": "dQw4w9WgXcQ", "state": "processing"},
                    headers={"Retry-After": "0.01", "Location": location},
                )
            return httpx.Response(200, json={"video_id": "dQw4w9WgXcQ", "chunks": []})

        lab = client_with_handler(handler, wait_timeout=1)
        result = lab.get_transcript(video_id="dQw4w9WgXcQ", engine="auto", chunks={"max_tokens": 256})
        self.assertEqual(result["video_id"], "dQw4w9WgXcQ")
        get_urls = [url for method, url in seen if method == "GET"]
        self.assertEqual(len(get_urls), 1)
        self.assertIn("engine=stt", get_urls[0])
        self.assertIn("deadline_ms=1000", get_urls[0])
        self.assertIn("chunks=1", get_urls[0])
        self.assertIn("max_tokens=256", get_urls[0])
        self.assertTrue(get_urls[0].startswith("https://api.transcriptlab.dev/v1/transcripts/dQw4w9WgXcQ?"))


    def test_location_polling_timeout_includes_video_id(self):
        def handler(request):
            if request.method == "POST":
                return httpx.Response(
                    202,
                    json={"video_id": "dQw4w9WgXcQ"},
                    headers={"Retry-After": "0.01", "Location": "/v1/transcripts/dQw4w9WgXcQ?engine=stt"},
                )
            return httpx.Response(202, json={"state": "processing"}, headers={"Retry-After": "0.01"})

        lab = client_with_handler(handler, wait_timeout=0.01)
        with self.assertRaises(StillProcessingError) as cm:
            lab.get_transcript(video_id="dQw4w9WgXcQ")
        self.assertEqual(cm.exception.video_id, "dQw4w9WgXcQ")

    def test_error_mapping_authentication(self):
        def handler(request):
            return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "bad key", "request_id": "req_1"}})

        lab = client_with_handler(handler, max_retries=0)
        with self.assertRaises(AuthenticationError) as cm:
            lab.list_transcripts()
        self.assertEqual(cm.exception.status, 401)
        self.assertEqual(cm.exception.code, "unauthorized")
        self.assertEqual(cm.exception.request_id, "req_1")

    def test_retries_server_error(self):
        calls = []

        def handler(request):
            calls.append(1)
            if len(calls) == 1:
                return httpx.Response(500, json={"error": {"code": "internal_error", "message": "boom"}})
            return httpx.Response(200, json={"items": [], "has_more": False, "next_cursor": None})

        lab = client_with_handler(handler, max_retries=1)
        result = lab.list_transcripts()
        self.assertEqual(result["items"], [])
        self.assertEqual(len(calls), 2)

    def test_job_items_paginates(self):
        cursors = []

        def handler(request):
            cursor = request.url.params.get("cursor")
            cursors.append(cursor)
            if cursor is None:
                return httpx.Response(200, json={"items": [{"video_id": "one"}], "has_more": True, "next_cursor": "next"})
            return httpx.Response(200, json={"items": [{"video_id": "two"}], "has_more": False, "next_cursor": None})

        lab = client_with_handler(handler)
        self.assertEqual([item["video_id"] for item in lab.job_items("job_1")], ["one", "two"])
        self.assertEqual(cursors, [None, "next"])


    def test_transcribe_playlist_body_and_idempotency_header(self):
        seen = {}

        def handler(request):
            seen["body"] = json.loads(request.content.decode())
            seen["idempotency"] = request.headers.get("idempotency-key")
            return httpx.Response(200, json={"id": "job_1", "state": "waiting"})

        lab = client_with_handler(handler)
        job = lab.transcribe_playlist(
            playlist="https://www.youtube.com/playlist?list=PLtest",
            mode="transcribe",
            max_videos=25,
            lang="en",
            idempotency_key="playlist-1",
        )
        self.assertEqual(job["id"], "job_1")
        self.assertEqual(seen["body"]["playlist"], "https://www.youtube.com/playlist?list=PLtest")
        self.assertEqual(seen["body"]["mode"], "transcribe")
        self.assertEqual(seen["body"]["max_videos"], 25)
        self.assertEqual(seen["body"]["lang"], "en")
        self.assertNotIn("also", seen["body"])
        self.assertEqual(seen["idempotency"], "playlist-1")

    def test_create_and_update_monitor(self):
        seen = []

        def handler(request):
            seen.append((request.method, request.url.path, request.content.decode()))
            return httpx.Response(200, json={"id": "mon_1", "status": "active"})

        lab = client_with_handler(handler)
        created = lab.create_monitor(url="https://www.youtube.com/@example", transcripts=True, mode="captions")
        updated = lab.update_monitor("mon_1", status="paused", interval_minutes=360, unknown="ignored")
        self.assertEqual(created["id"], "mon_1")
        self.assertEqual(updated["status"], "active")
        self.assertEqual(seen[0][0:2], ("POST", "/v1/monitors"))
        self.assertEqual(seen[1][0:2], ("PATCH", "/v1/monitors/mon_1"))
        patch_body = json.loads(seen[1][2])
        self.assertEqual(patch_body, {"status": "paused", "interval_minutes": 360})


    def test_default_base_url_is_api_host(self):
        seen = {}

        def handler(request):
            seen["host"] = request.url.host
            return httpx.Response(200, json={"items": [], "has_more": False, "next_cursor": None})

        lab = client_with_handler(handler)
        lab.list_transcripts()
        self.assertEqual(seen["host"], "api.transcriptlab.dev")

    def test_transcript_chunks_body_and_get_query_contract(self):
        seen = []

        def handler(request):
            seen.append((request.method, str(request.url), request.content.decode()))
            if request.method == "POST":
                return httpx.Response(202, json={"video_id": "dQw4w9WgXcQ"}, headers={"Retry-After": "0.01"})
            return httpx.Response(200, json={"video_id": "dQw4w9WgXcQ", "chunks": []})

        lab = client_with_handler(handler, wait_timeout=1)
        result = lab.get_transcript(video_id="dQw4w9WgXcQ", chunks={"max_tokens": 256, "overlap_tokens": 32}, markdown=True)
        self.assertEqual(result["video_id"], "dQw4w9WgXcQ")
        post_body = json.loads(seen[0][2])
        self.assertEqual(post_body["chunks"], {"max_tokens": 256, "overlap_tokens": 32})
        self.assertTrue(post_body["markdown"])
        # The polling URL comes from Location when supplied; without it, read serialization must use the GET contract.
        lab.read_transcript("dQw4w9WgXcQ", chunks={"max_tokens": 256, "overlap_tokens": 32})
        read_url = seen[-1][1]
        self.assertIn("chunks=true", read_url)
        self.assertIn("max_tokens=256", read_url)
        self.assertIn("overlap_tokens=32", read_url)
        self.assertNotIn("%7B", read_url)

    def test_quota_exceeded_is_not_retried_and_maps_correctly(self):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(
                429,
                json={"error": {"code": "quota_exceeded", "message": "monthly quota exhausted"}},
                headers={"Retry-After": "3600"},
            )

        lab = client_with_handler(handler, max_retries=2, wait_timeout=0.01)
        with self.assertRaises(QuotaExceededError):
            lab.discover("dQw4w9WgXcQ")
        self.assertEqual(len(calls), 1)

    def test_upstream_error_precedes_generic_5xx(self):
        def handler(request):
            return httpx.Response(503, json={"error": {"code": "upstream_unavailable", "message": "provider down"}})

        lab = client_with_handler(handler, max_retries=0)
        with self.assertRaises(UpstreamError):
            lab.list_transcripts()

    def test_batch_generates_stable_idempotency_key_across_retries(self):
        keys = []

        def handler(request):
            keys.append(request.headers.get("idempotency-key"))
            if len(keys) == 1:
                return httpx.Response(500, json={"error": {"code": "internal_error", "message": "lost"}} , headers={"Retry-After": "0.01"})
            return httpx.Response(200, json={"id": "job_1", "state": "waiting"})

        lab = client_with_handler(handler, max_retries=1)
        job = lab.create_batch(urls=["https://youtu.be/dQw4w9WgXcQ"])
        self.assertEqual(job["id"], "job_1")
        self.assertEqual(len(keys), 2)
        self.assertTrue(keys[0])
        self.assertEqual(keys[0], keys[1])

    def test_monitor_create_is_not_retried_without_idempotency_contract(self):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(500, json={"error": {"code": "internal_error", "message": "lost"}})

        lab = client_with_handler(handler, max_retries=2)
        with self.assertRaises(Exception):
            lab.create_monitor(url="https://www.youtube.com/@example")
        self.assertEqual(len(calls), 1)


    def test_media_waits_then_uses_returned_transcript_url(self):
        seen = []

        def handler(request):
            seen.append((request.method, str(request.url)))
            if request.method == "POST" and request.url.path == "/v1/media":
                return httpx.Response(202, json={
                    "media_id": "med_1",
                    "job_id": "job_1",
                    "poll_url": "https://api.transcriptlab.dev/v1/jobs/job_1",
                    "transcript_url": "https://api.transcriptlab.dev/v1/media/med_1/transcript?chunks=1&max_tokens=256&overlap_tokens=32",
                })
            if request.method == "GET" and request.url.path == "/v1/jobs/job_1":
                return httpx.Response(200, json={"id": "job_1", "state": "done", "terminal": True})
            if request.method == "GET" and request.url.path == "/v1/media/med_1/transcript":
                return httpx.Response(200, json={"video_id": "med_1", "chunks": []})
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "missing"}})

        lab = client_with_handler(handler, wait_timeout=1)
        result = lab.get_media_transcript(
            url="https://example.com/audio.mp3",
            chunks={"max_tokens": 256, "overlap_tokens": 32},
        )
        self.assertEqual(result["video_id"], "med_1")
        transcript_calls = [url for method, url in seen if method == "GET" and "/v1/media/med_1/transcript" in url]
        self.assertEqual(len(transcript_calls), 1)
        self.assertIn("chunks=1", transcript_calls[0])
        self.assertIn("max_tokens=256", transcript_calls[0])
        self.assertIn("overlap_tokens=32", transcript_calls[0])
        self.assertNotIn("%7B", transcript_calls[0])

    def test_media_convenience_rejects_webhook_url(self):
        lab = client_with_handler(lambda request: httpx.Response(500))
        with self.assertRaises(ValueError):
            lab.get_media_transcript(url="https://example.com/a.mp3", webhook_url="https://example.com/hook")

    def test_wait_for_job_raises_timeout(self):
        def handler(request):
            return httpx.Response(200, json={"id": "job_1", "state": "processing", "terminal": False})

        lab = client_with_handler(handler, wait_timeout=0.01)
        with self.assertRaises(StillProcessingError):
            lab.wait_for_job("job_1", poll_interval=0)


class WebhookTests(unittest.TestCase):
    def test_verify_webhook_round_trip(self):
        body = '{"type":"job.completed","job":{"id":"job_1"}}'
        secret = "whsec_test"
        now = int(time.time())
        digest = hmac.new(secret.encode(), ("%d." % now).encode() + body.encode(), hashlib.sha256).hexdigest()
        event = verify_webhook(body, "t=%d,v1=%s" % (now, digest), secret, now=now)
        self.assertEqual(event["job"]["id"], "job_1")

    def test_verify_webhook_rejects_bad_signature(self):
        with self.assertRaises(ValueError):
            verify_webhook("{}", "t=%d,v1=%s" % (int(time.time()), "0" * 64), "secret")

    def test_get_comments_polls_and_omits_refresh_on_delivery(self):
        calls = []
        doc = {
            "v": 1,
            "kind": "comments",
            "video_id": "dQw4w9WgXcQ",
            "summary": {"comments": 1, "pages": 1, "truncated": False},
            "comments": [{"position": 1, "id": "c1", "reply_count": 0}],
        }

        def handler(request):
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            calls.append((request.method, request.url.path, body, request.headers.get("Idempotency-Key")))
            if len(calls) == 1:
                return httpx.Response(202, json={"id": "job_c1", "type": "comments", "status": "queued", "state": "waiting", "terminal": False})
            if len(calls) == 2:
                return httpx.Response(200, json={"id": "job_c1", "type": "comments", "status": "succeeded", "state": "done", "terminal": True})
            return httpx.Response(200, json=doc)

        client = client_with_handler(handler)
        result = client.get_comments(
            "https://youtu.be/dQw4w9WgXcQ",
            max=25,
            sort="top",
            include_replies=False,
            refresh=True,
            idempotency_key="idem-c1",
            poll_interval=0.0,
        )
        self.assertEqual(result["comments"][0]["id"], "c1")
        self.assertEqual(calls[0][1], "/v1/tools/comments")
        self.assertEqual(calls[0][2]["refresh"], True)
        self.assertEqual(calls[0][3], "idem-c1")
        self.assertEqual(calls[1][1], "/v1/jobs/job_c1")
        self.assertNotIn("refresh", calls[2][2])

    def test_get_comments_csv_returns_text(self):
        csv_body = "position,id,parent_id,author,author_id,verified,text,published,like_count,reply_count\n"
        client = client_with_handler(lambda request: httpx.Response(200, text=csv_body, headers={"Content-Type": "text/csv"}))
        self.assertEqual(client.get_comments("dQw4w9WgXcQ", format="csv"), csv_body)

    def test_get_comments_csv_polls_json_202_then_returns_text(self):
        csv_body = "position,id,parent_id,author,author_id,verified,text,published,like_count,reply_count\n"
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if len(calls) == 1:
                return httpx.Response(202, json={"id": "job_csv1", "type": "comments", "status": "queued", "state": "waiting", "terminal": False})
            if len(calls) == 2:
                return httpx.Response(200, json={"id": "job_csv1", "type": "comments", "status": "succeeded", "state": "done", "terminal": True})
            return httpx.Response(200, text=csv_body, headers={"Content-Type": "text/csv"})

        client = client_with_handler(handler)
        self.assertEqual(client.get_comments("dQw4w9WgXcQ", format="csv", poll_interval=0.0), csv_body)
        self.assertEqual(calls[1], "/v1/jobs/job_csv1")

    def test_export_comments_polls_and_returns_csv_summary(self):
        calls = []
        summary = {"video_id": "dQw4w9WgXcQ", "total": 45, "truncated_by_cap": True, "csv": "https://r2.test/export.csv"}

        def handler(request):
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            calls.append((request.method, request.url.path, body))
            if len(calls) == 1:
                return httpx.Response(202, json={"id": "job_e1", "type": "comments_export", "status": "queued", "state": "waiting", "terminal": False})
            if len(calls) == 2:
                return httpx.Response(200, json={"id": "job_e1", "type": "comments_export", "status": "succeeded", "state": "done", "terminal": True})
            return httpx.Response(200, json=summary)

        client = client_with_handler(handler)
        out = client.export_comments("dQw4w9WgXcQ", sort="top", max_total=45, poll_interval=0.0)
        self.assertEqual(out["csv"], "https://r2.test/export.csv")
        self.assertEqual(calls[0][1], "/v1/tools/comments/export")
        self.assertEqual(calls[0][2], {"video_id": "dQw4w9WgXcQ", "sort": "top", "max_total": 45})


if __name__ == "__main__":
    unittest.main()
