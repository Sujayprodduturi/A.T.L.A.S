"""ATLAS v4 — Speech-to-Text service via faster-whisper.

Local, free, unlimited. First call downloads the model (~150MB).
Uses the 'base' model by default — good balance of speed and accuracy.
"""

import io
import logging
import tempfile
from pathlib import Path
from typing import Optional

import config

logger = logging.getLogger("atlas.stt")

_model = None


def _ensure_model():
    """Lazy-load the faster-whisper model."""
    global _model
    if _model is None:
        try:
            from faster_whisper import WhisperModel
            _model = WhisperModel(
                "base",
                device="auto",   # Uses GPU if available, else CPU
                compute_type="default",
            )
            logger.info("faster-whisper model loaded (base)")
        except Exception as e:
            logger.error("Failed to load faster-whisper: %s", e)
            raise


async def transcribe(audio_bytes: bytes) -> dict:
    """Transcribe audio bytes to text.

    Args:
        audio_bytes: WAV or MP3 audio data

    Returns:
        {"text": str, "language": str, "segments": list}
    """
    _ensure_model()

    # Write audio to temp file (faster-whisper needs a file path)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(audio_bytes)
        temp_path = f.name

    try:
        segments, info = _model.transcribe(
            temp_path,
            beam_size=5,
            language="en",
        )

        # Collect all segments
        text_parts = []
        segment_data = []
        for seg in segments:
            text_parts.append(seg.text.strip())
            segment_data.append({
                "start": round(seg.start, 2),
                "end": round(seg.end, 2),
                "text": seg.text.strip(),
            })

        full_text = " ".join(text_parts)
        logger.info("STT transcribed: %.1fs audio → '%s'", info.duration, full_text[:80])

        return {
            "text": full_text,
            "language": info.language,
            "duration": round(info.duration, 2),
            "segments": segment_data,
        }

    except Exception as e:
        logger.error("STT transcription failed: %s", e)
        raise
    finally:
        Path(temp_path).unlink(missing_ok=True)
