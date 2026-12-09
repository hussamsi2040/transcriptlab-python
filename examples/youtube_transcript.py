"""Fetch one YouTube transcript. Set TRANSCRIPTLAB_API_KEY before running."""

from transcriptlab import TranscriptLab


with TranscriptLab() as lab:
    transcript = lab.get_transcript(url="https://youtu.be/dQw4w9WgXcQ")
    print(transcript["text"])
