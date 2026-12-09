"""Submit and poll a small batch. Set TRANSCRIPTLAB_API_KEY before running."""

from transcriptlab import TranscriptLab


URLS = [
    "https://youtu.be/dQw4w9WgXcQ",
]

with TranscriptLab() as lab:
    result = lab.batch(urls=URLS, lang="en", metadata=True)
    print(result["job"]["state"])
    for item in result["items"]:
        print(item.get("video_id"), item.get("status"), item.get("error_code"))
