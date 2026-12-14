"""Optional local Vosk transcription for the isolated Jarvis voice experiment.

Input contract: decoded, mono, signed 16-bit little-endian PCM at 16 kHz.
No network calls or model downloads are performed by this module.
"""
from __future__ import annotations

import json
import os
from typing import Any

SAMPLE_RATE = 16_000
SAMPLE_WIDTH_BYTES = 2
MAX_SEGMENT_SECONDS = 15
MAX_PCM_BYTES = SAMPLE_RATE * SAMPLE_WIDTH_BYTES * MAX_SEGMENT_SECONDS


class LocalSTTError(RuntimeError):
    """Raised when local speech recognition is unavailable or misconfigured."""


class VoskTranscriber:
    def __init__(self, model_path: str | None = None) -> None:
        self.model_path = model_path or os.getenv("JARVIS_VOSK_MODEL_PATH", "")
        if not self.model_path:
            raise LocalSTTError("Set JARVIS_VOSK_MODEL_PATH to an already-installed local Vosk model.")
        try:
            from vosk import Model  # type: ignore[import-not-found]
        except ImportError as exc:
            raise LocalSTTError("Vosk is not installed. Install the optional experiment requirements.") from exc
        if not os.path.isdir(self.model_path):
            raise LocalSTTError("The configured Vosk model directory does not exist.")
        try:
            self._model: Any = Model(self.model_path)
        except Exception as exc:
            raise LocalSTTError("Vosk could not load the local model.") from exc

    def transcribe_pcm(self, pcm: bytes) -> str:
        """Transcribe one bounded 16 kHz mono PCM utterance; empty speech returns ''."""
        if not pcm:
            return ""
        if len(pcm) > MAX_PCM_BYTES:
            raise LocalSTTError("Audio segment exceeds the 15-second experiment limit.")
        if len(pcm) % SAMPLE_WIDTH_BYTES:
            raise LocalSTTError("PCM byte length must contain complete 16-bit samples.")
        try:
            from vosk import KaldiRecognizer  # type: ignore[import-not-found]
            recognizer = KaldiRecognizer(self._model, SAMPLE_RATE)
            recognizer.SetWords(False)
            recognizer.AcceptWaveform(pcm)
            result = json.loads(recognizer.FinalResult() or "{}")
        except Exception as exc:
            raise LocalSTTError("Local Vosk transcription failed.") from exc
        text = result.get("text", "")
        return " ".join(str(text).split())[:500]
