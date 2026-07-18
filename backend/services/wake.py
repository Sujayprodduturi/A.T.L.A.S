"""ATLAS v4 — Wake word detector via openWakeWord.

Listens for "Hey ATLAS" using a custom ONNX model trained via openwakeword.com/train.
Runs in a background thread from backend boot. On detection → triggers mic capture → STT.

Configurable:
  WAKE_WORD_ENABLED=true/false
  WAKE_WORD_THRESHOLD=0.5
  WAKE_WORD_MODEL=./models/hey_atlas.onnx
"""

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np

import config

logger = logging.getLogger("atlas.wake")

_listener_thread: Optional[threading.Thread] = None
_running = False


def start_listener(on_wake: Callable[[], None]):
    """Start the wake word listener in a background thread.

    Args:
        on_wake: Callback invoked (from background thread) when "Hey ATLAS" is detected.
    """
    global _listener_thread, _running

    if not config.WAKE_WORD_ENABLED:
        logger.info("Wake word disabled (WAKE_WORD_ENABLED=false)")
        return

    model_path = config.WAKE_WORD_MODEL
    if not model_path.exists():
        logger.warning(
            "Wake word model not found at %s — listener not started. "
            "Train one at openwakeword.com/train",
            model_path,
        )
        return

    _running = True
    _listener_thread = threading.Thread(
        target=_listen_loop,
        args=(model_path, config.WAKE_WORD_THRESHOLD, on_wake),
        daemon=True,
        name="atlas-wake-word",
    )
    _listener_thread.start()
    logger.info("Wake word listener started (threshold=%.2f)", config.WAKE_WORD_THRESHOLD)


def stop_listener():
    """Stop the wake word listener."""
    global _running
    _running = False
    logger.info("Wake word listener stopped")


def _listen_loop(
    model_path: Path,
    threshold: float,
    on_wake: Callable[[], None],
):
    """Background thread: continuously listen for the wake word."""
    try:
        import openwakeword
        from openwakeword.model import Model
        import sounddevice as sd

        # Load the custom wake word model
        oww_model = Model(
            wakeword_models=[str(model_path)],
            inference_framework="onnx",
        )
        logger.info("openWakeWord model loaded: %s", model_path.name)

        # Audio stream config
        sample_rate = 16000
        chunk_size = 1280  # 80ms at 16kHz

        # Cooldown to avoid rapid re-triggers
        last_trigger = 0.0
        cooldown_secs = 3.0

        def audio_callback(indata, frames, time_info, status):
            nonlocal last_trigger
            if not _running:
                raise sd.CallbackAbort

            # Feed audio to wake word model
            audio = indata[:, 0]  # mono
            prediction = oww_model.predict(audio)

            # Check if any model exceeds threshold
            for model_name, score in prediction.items():
                if score >= threshold:
                    now = time.time()
                    if now - last_trigger > cooldown_secs:
                        last_trigger = now
                        logger.info(
                            "Wake word detected! model=%s score=%.3f",
                            model_name,
                            score,
                        )
                        on_wake()

        with sd.InputStream(
            samplerate=sample_rate,
            channels=1,
            dtype="float32",
            blocksize=chunk_size,
            callback=audio_callback,
        ):
            logger.info("Wake word audio stream open")
            while _running:
                time.sleep(0.1)

    except ImportError as e:
        logger.error("Wake word dependencies missing: %s", e)
    except Exception as e:
        if _running:
            logger.error("Wake word listener error: %s", e)


async def capture_audio(duration: float = 5.0, sample_rate: int = 16000) -> bytes:
    """Capture audio from the microphone for the given duration.

    Returns WAV bytes suitable for STT.
    """
    import sounddevice as sd
    import io
    import wave

    logger.info("Capturing audio for %.1fs...", duration)

    # Record
    recording = sd.rec(
        int(duration * sample_rate),
        samplerate=sample_rate,
        channels=1,
        dtype="float32",
    )
    sd.wait()

    # Convert to WAV bytes
    int16_data = (np.clip(recording[:, 0], -1.0, 1.0) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(int16_data.tobytes())

    wav_bytes = buf.getvalue()
    logger.info("Captured %d bytes of audio", len(wav_bytes))
    return wav_bytes
