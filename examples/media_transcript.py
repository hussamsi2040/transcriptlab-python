"""Transcribe a public media URL. Set TRANSCRIPTLAB_API_KEY before running."""

from transcriptlab import TranscriptLab


with TranscriptLab() as lab:
    transcript = lab.get_media_transcript(url="https://example.com/episode.mp3")
    print(transcript.get("text", transcript))
