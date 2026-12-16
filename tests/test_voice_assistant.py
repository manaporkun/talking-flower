"""Unit tests for voice_assistant.py helpers."""

import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

VOICE_ASSISTANT_PATH = (
    Path(__file__).resolve().parent.parent / "voice-assistant" / "voice_assistant.py"
)


def _load_voice_assistant():
    """Import voice_assistant.py without requiring audio hardware dependencies."""
    stubs = {}
    for mod_name in ("sounddevice", "requests"):
        if mod_name not in sys.modules:
            try:
                __import__(mod_name)
            except (ImportError, OSError):
                stubs[mod_name] = types.ModuleType(mod_name)

    if "dotenv" not in sys.modules:
        try:
            __import__("dotenv")
        except (ImportError, OSError):
            dotenv_stub = types.ModuleType("dotenv")
            dotenv_stub.load_dotenv = lambda *args, **kwargs: False
            stubs["dotenv"] = dotenv_stub

    spec = importlib.util.spec_from_file_location("voice_assistant", VOICE_ASSISTANT_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


va = _load_voice_assistant()


class TestResample(unittest.TestCase):
    def test_downsample_length_and_dtype(self):
        audio = np.linspace(-1.0, 1.0, 4800, dtype=np.float32)
        out = va.resample(audio, src_rate=48000, dst_rate=16000)

        self.assertIsInstance(out, np.ndarray)
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 1600)
        self.assertIsInstance(len(out), int)

    def test_upsample_length_and_dtype(self):
        audio = np.linspace(-0.5, 0.5, 800, dtype=np.float32)
        out = va.resample(audio, src_rate=16000, dst_rate=48000)

        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 2400)

    def test_fractional_rounding_length(self):
        # 10 / 44100 * 16000 = 3.6281... -> rounds to 4
        audio = np.ones(10, dtype=np.float32)
        out = va.resample(audio, src_rate=44100, dst_rate=16000)

        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 4)

    def test_minimum_length_clamped_to_one(self):
        # 1 / 48000 * 8000 = 0.1667... -> rounds to 0, clamped to 1
        audio = np.array([0.25], dtype=np.float32)
        out = va.resample(audio, src_rate=48000, dst_rate=8000)

        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(len(out), 1)

    def test_same_rate_returns_input(self):
        audio = np.array([0.1, 0.2, 0.3], dtype=np.float32)
        out = va.resample(audio, src_rate=16000, dst_rate=16000)
        self.assertIs(out, audio)

    def test_empty_audio_returns_input(self):
        audio = np.array([], dtype=np.float32)
        out = va.resample(audio, src_rate=48000, dst_rate=16000)
        self.assertIs(out, audio)


class TestPlayRandomSound(unittest.TestCase):
    def test_existing_directory_plays_wav_as_str(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            wav_a = tmp_path / "a.wav"
            wav_b = tmp_path / "b.wav"
            non_wav = tmp_path / "ignore.mp3"
            wav_a.write_bytes(b"RIFF")
            wav_b.write_bytes(b"RIFF")
            non_wav.write_bytes(b"ID3")

            expected_wavs = {str(wav_a), str(wav_b)}

            for directory in (tmp_path, str(tmp_path)):
                with mock.patch.object(va, "play_audio_file") as play_mock:
                    va.play_random_sound(directory)

                play_mock.assert_called_once()
                played_path = play_mock.call_args.args[0]
                self.assertIsInstance(played_path, str)
                self.assertIn(played_path, expected_wavs)

    def test_empty_directory_does_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(va, "play_audio_file") as play_mock:
                va.play_random_sound(Path(tmpdir))

            play_mock.assert_not_called()

    def test_missing_directory_does_not_raise_or_play(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_dir = Path(tmpdir) / "does_not_exist"
            with mock.patch.object(va, "play_audio_file") as play_mock:
                va.play_random_sound(missing_dir)

            play_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
