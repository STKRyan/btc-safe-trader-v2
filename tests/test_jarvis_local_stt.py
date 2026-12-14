"""Unit tests for the isolated local Vosk adapter; no model or network required."""
import sys
import types
import unittest
from unittest.mock import patch

from jarvis_local_stt import MAX_PCM_BYTES, LocalSTTError, VoskTranscriber


class FakeModel:
    def __init__(self, path):
        self.path = path


class FakeRecognizer:
    def __init__(self, model, sample_rate):
        self.model = model
        self.sample_rate = sample_rate
    def SetWords(self, enabled):
        pass
    def AcceptWaveform(self, pcm):
        self.pcm = pcm
    def FinalResult(self):
        return '{"text": " hello   Jarvis "}'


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
        self.assertEqual(transcriber.transcribe_pcm(bytes([1, 0]) * 100), "hello Jarvis")

    def test_empty_audio_returns_empty(self):
        self.assertEqual(self.make_transcriber().transcribe_pcm(b""), "")

    def test_rejects_oversized_segment(self):
        with self.assertRaises(LocalSTTError):
            self.make_transcriber().transcribe_pcm(bytes(MAX_PCM_BYTES + 2))

    def test_rejects_incomplete_sample(self):
        with self.assertRaises(LocalSTTError):
            self.make_transcriber().transcribe_pcm(bytes([0]))

    def test_missing_model_path_fails_closed(self):
        with self.assertRaises(LocalSTTError):
            VoskTranscriber("")


if __name__ == "__main__":
    unittest.main()
