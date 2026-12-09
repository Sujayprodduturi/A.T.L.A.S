"""ATLAS v4 — Text-to-Speech service.

Provider-abstracted: swap between Kokoro (local, free) and ElevenLabs (cloud, paid)
by changing TTS_PROVIDER in .env. Default is Kokoro.

Kokoro-82M via kokoro-onnx — 54 voices, faster than real time on CPU, Apache 2.0.
"""

import io
import logging
import struct
import wave
from abc import ABC, abstractmethod
from typing import Optional

import numpy as np

import config

logger = logging.getLogger("atlas.tts")


class TTSProvider(ABC):
    """Protocol for TTS providers."""

    media_type: str = "audio/wav"

    @abstractmethod
    async def synthesize(self, text: str, voice: Optional[str] = None) -> bytes:
        """Convert text to audio bytes."""
        ...

    @abstractmethod
    def available_voices(self) -> list[str]:
        """Return list of available voice IDs."""
        ...


class EdgeNeuralTTS(TTSProvider):
    """Natural neural TTS via Microsoft Edge Neural voices (`edge-tts`).

    Far warmer and less robotic than 82M local voices, with automatic fallback
    to local Kokoro if offline.
    """

    media_type: str = "audio/mpeg"

    def __init__(self, default_voice: str = "en-GB-RyanNeural", rate: str = "+4%"):
        self._default_voice = default_voice if "Neural" in (default_voice or "") else "en-GB-RyanNeural"
        self._rate = rate
        self._fallback: Optional[KokoroTTS] = None

    async def synthesize(self, text: str, voice: Optional[str] = None) -> bytes:
        chosen = voice if (voice and "Neural" in voice) else self._default_voice
        try:
            import edge_tts
            comm = edge_tts.Communicate(text=text, voice=chosen, rate=self._rate)
            chunks: list[bytes] = []
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    chunks.append(chunk["data"])
            audio = b"".join(chunks)
            if audio:
                self.media_type = "audio/mpeg"
                logger.info("Edge Neural TTS: %d chars -> %d bytes (voice=%s)", len(text), len(audio), chosen)
                return audio
        except Exception as exc:
            logger.warning("Edge Neural TTS unavailable (%s), falling back to Kokoro", exc)

        # Offline fallback to Kokoro
        if self._fallback is None:
            self._fallback = KokoroTTS(default_voice="bm_george")
        self.media_type = "audio/wav"
        return await self._fallback.synthesize(text)

    def available_voices(self) -> list[str]:
        return [
            "en-GB-RyanNeural",
            "en-GB-ThomasNeural",
            "en-GB-SoniaNeural",
            "en-US-AndrewNeural",
            "en-US-BrianNeural",
            "en-US-AriaNeural",
        ]


class KokoroTTS(TTSProvider):
    """Local TTS via kokoro-onnx. Free, fast, 54 voices."""

    def __init__(self, default_voice: str = "bm_george"):
        self._default_voice = default_voice
        self._model = None

    def _ensure_model(self):
        """Lazy-load the Kokoro model on first use."""
        if self._model is None:
            try:
                from kokoro_onnx import Kokoro
                self._model = Kokoro("kokoro-v1.0.onnx", "voices-v1.0.bin")
                logger.info("Kokoro TTS model loaded")
            except Exception as e:
                logger.error("Failed to load Kokoro model: %s", e)
                raise

    async def synthesize(self, text: str, voice: Optional[str] = None) -> bytes:
        """Generate WAV audio from text using Kokoro."""
        self._ensure_model()
        voice = voice or self._default_voice

        try:
            # kokoro-onnx returns (samples, sample_rate)
            samples, sample_rate = self._model.create(
                text,
                voice=voice,
                speed=1.0,
            )

            # Convert float32 numpy array to WAV bytes
            wav_bytes = _float32_to_wav(samples, sample_rate)
            logger.info(
                "TTS synthesized: %d chars → %d bytes audio (voice=%s)",
                len(text), len(wav_bytes), voice,
            )
            return wav_bytes

        except Exception as e:
            logger.error("TTS synthesis failed: %s", e)
            raise

    def warm(self):
        """Load the model and run one tiny synth so the first real request is hot.
        Synchronous + CPU-bound — call via asyncio.to_thread from startup."""
        self._ensure_model()
        try:
            self._model.create("Online.", voice=self._default_voice, speed=1.0)
            logger.info("Kokoro TTS pre-warmed")
        except Exception as e:
            logger.warning("TTS warm synth failed: %s", e)

    def available_voices(self) -> list[str]:
        """Return Kokoro voice IDs. British male voices recommended for ATLAS."""
        return [
            # British male (recommended)
            "bm_george", "bm_lewis", "bm_daniel", "bm_fable",
            # American male
            "am_adam", "am_michael", "am_echo",
            # British female
            "bf_emma", "bf_isabella", "bf_alice",
            # American female
            "af_sarah", "af_nicole", "af_sky",
        ]


def _float32_to_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    """Convert float32 numpy array to WAV bytes."""
    # Clamp to [-1, 1] and convert to int16
    samples = np.clip(samples, -1.0, 1.0)
    int16_data = (samples * 32767).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)  # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(int16_data.tobytes())

    return buf.getvalue()


# ─── Factory ───

_provider: Optional[TTSProvider] = None


def get_provider() -> TTSProvider:
    """Return the configured TTS provider singleton."""
    global _provider
    if _provider is None:
        if config.TTS_PROVIDER == "edge":
            _provider = EdgeNeuralTTS(default_voice=config.TTS_VOICE)
        elif config.TTS_PROVIDER == "kokoro":
            _provider = KokoroTTS(default_voice=config.TTS_VOICE)
        else:
            raise ValueError(f"Unknown TTS_PROVIDER: {config.TTS_PROVIDER}")
    return _provider
