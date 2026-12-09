"""ATLAS v4 — Voice API routes.

POST /voice/tts   — text → streaming WAV audio
POST /voice/stt   — audio upload → text transcript
"""

import logging
from typing import Optional

from fastapi import APIRouter, File, UploadFile, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from services.tts import get_provider
from services import stt as stt_service

logger = logging.getLogger("atlas.voice")

router = APIRouter(prefix="/voice", tags=["voice"])


class TTSRequest(BaseModel):
    text: str
    voice: Optional[str] = None


@router.post("/tts")
async def text_to_speech(req: TTSRequest):
    """Convert text to speech audio (WAV)."""
    from services.agent_registry import registry
    try:
        provider = get_provider()
        audio_bytes = await provider.synthesize(req.text, voice=req.voice)
        media_type = getattr(provider, "media_type", "audio/wav")
        ext = "mp3" if "mpeg" in media_type else "wav"
        registry.update(
            "vox", state="online",
            stats=[["TTS", provider.__class__.__name__], ["STT", "faster-whisper"], ["VOICE", req.voice or "default"]],
            line=f"Spoke: {req.text[:60]}",
        )
        return Response(
            content=audio_bytes,
            media_type=media_type,
            headers={"Content-Disposition": f"inline; filename=atlas-speech.{ext}"},
        )
    except Exception as e:
        logger.error("TTS failed: %s", e)
        raise HTTPException(500, f"TTS synthesis failed: {e}")


@router.post("/stt")
async def speech_to_text(audio: UploadFile = File(...)):
    """Transcribe uploaded audio to text."""
    from services.agent_registry import registry
    try:
        audio_bytes = await audio.read()
        if len(audio_bytes) == 0:
            raise HTTPException(400, "Empty audio file")

        result = await stt_service.transcribe(audio_bytes)
        text = (result.get("text") or "")[:60] if isinstance(result, dict) else ""
        registry.update("vox", line=f"Heard: {text}" if text else "Transcription done")
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error("STT failed: %s", e)
        raise HTTPException(500, f"STT transcription failed: {e}")


@router.get("/voices")
async def list_voices():
    """List available TTS voices."""
    try:
        provider = get_provider()
        return {"voices": provider.available_voices()}
    except Exception as e:
        raise HTTPException(500, f"Failed to list voices: {e}")
