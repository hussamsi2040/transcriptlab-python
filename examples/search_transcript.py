"""Search a cached transcript. Set TRANSCRIPTLAB_API_KEY before running."""

from transcriptlab import TranscriptLab


with TranscriptLab() as lab:
    result = lab.query(
        video_id="dQw4w9WgXcQ",
        mode="keyword",
        terms=["pricing", "free tier"],
    )
    print(result)
