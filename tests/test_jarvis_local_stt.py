"""Unit tests for the isolated local Vosk adapter; no model or network required."""
import json
import sys
import types
import unittest
from unittest.mock import patch

from jarvis_local_stt import (
    MAX_PCM_BYTES,
    LocalSTTError,
    VoskTranscriber,
)


class FakeModel:
    def __init__(self, path):
        self.path = path


class FakeRecognizer:
    next_result = '{"text": " hello   Jarvis "}'
    def __init__(self, model, sample_rate):
        self.model = model
        self.sample_rate = sample_rate
    def SetWords(self, enabled):
        pass
    def AcceptWaveform(self, pcm):
        self.pcm = pcm
    def FinalResult(self):
        return self.next_result


class LocalSTTTests(unittest.TestCase):
    def make_transcriber(self):
        fake_vosk = types.ModuleType("vosk")
        fake_vosk.Model = FakeModel
        fake_vosk.KaldiRecognizer = FakeRecognizer
        with patch.dict(sys.modules, {"vosk": fake_vosk}):
            with patch("os.path.isdir", return_value=True):
                return VoskTranscriber("/tmp/fake-vosk-model")

    def test_transcribes_and_normalizes_text(self):
        transcriber = self.make_transcriber()
        self.assertEqual(transcriber.transcribe_pcm(b"\\x01\\x00" * 100), "hello Jarvis")

    def test_empty_audio_returns_empty(self):
        transcriber = self.make_transcriber()
        self.assertEqual(transcriber.transcribe_pcm(b""), "")

    def test_rejects_oversized_segment(self):
        transcriber = self.make_transcriber()
        with self.assertRaises(LocalSTTError):
            transcriber.transcribe_pcm(b"\\x00" * (MAX_PCM_BYTES + 2))

    def test_rejects_incomplete_sample(self):
        transcriber = self.make_transcriber()
        with self.assertRaises(LocalSTTError):
            transcriber.transcribe_pcm(b"\\x00")

    def test_missing_model_path_fails_closed(self):
        with self.assertRaises(LocalSTTError):
            VoskTranscriber("")


if __name__ == "__main__":
    unittest.main()
