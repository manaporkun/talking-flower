"""Unit tests for bundled gesture sound paths and missing-asset warnings."""

import importlib
import io
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

VOICE_ASSISTANT_DIR = Path(__file__).resolve().parent
if str(VOICE_ASSISTANT_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_ASSISTANT_DIR))


def _ensure_optional_stubs():
    """Stub heavy runtime dependencies if unavailable in the test environment."""
    for mod_name in ("numpy", "requests", "sounddevice"):
        if mod_name not in sys.modules:
            try:
                importlib.import_module(mod_name)
            except ImportError:
                sys.modules[mod_name] = types.ModuleType(mod_name)

    if "dotenv" not in sys.modules:
        try:
            importlib.import_module("dotenv")
        except ImportError:
            dotenv_stub = types.ModuleType("dotenv")
            dotenv_stub.load_dotenv = lambda *args, **kwargs: False
            sys.modules["dotenv"] = dotenv_stub


def _load_module(env_overrides=None):
    """Import or reload voice_assistant with controlled environment variables."""
    _ensure_optional_stubs()
    env = dict(os.environ)
    env.pop("QUIPS_DIR", None)
    env.pop("INDICATORS_DIR", None)
    if env_overrides:
        for key, value in env_overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value

    with mock.patch.dict(os.environ, env, clear=True):
        with mock.patch("dotenv.load_dotenv", return_value=False), mock.patch(
            "subprocess.run",
            return_value=mock.Mock(stdout="", stderr="", returncode=0),
        ):
            if "voice_assistant" in sys.modules:
                return importlib.reload(sys.modules["voice_assistant"])
            return importlib.import_module("voice_assistant")


class TestGestureSoundPaths(unittest.TestCase):
    def test_defaults_resolve_to_bundled_wavs(self):
        va = _load_module()
        expected_quips = VOICE_ASSISTANT_DIR / "sounds" / "quips"
        expected_indicators = VOICE_ASSISTANT_DIR / "sounds" / "indicators"

        self.assertEqual(va.QUIPS_DIR, expected_quips)
        self.assertEqual(va.INDICATORS_DIR, expected_indicators)
        self.assertTrue(va.QUIPS_DIR.is_dir())
        self.assertTrue(va.INDICATORS_DIR.is_dir())

        quip_files = sorted(p.name for p in va.QUIPS_DIR.glob("*.wav"))
        self.assertGreaterEqual(len(quip_files), 15)
        self.assertIn("quip_01.wav", quip_files)

        for indicator in ("chatter_on.wav", "chatter_off.wav", "memory_cleared.wav"):
            self.assertTrue((va.INDICATORS_DIR / indicator).is_file())

    def test_empty_env_values_fall_back_to_bundled_dirs(self):
        va = _load_module({"QUIPS_DIR": "", "INDICATORS_DIR": "   "})
        self.assertEqual(va.QUIPS_DIR, VOICE_ASSISTANT_DIR / "sounds" / "quips")
        self.assertEqual(va.INDICATORS_DIR, VOICE_ASSISTANT_DIR / "sounds" / "indicators")

    def test_custom_env_overrides_and_tilde_expansion(self):
        va = _load_module({
            "QUIPS_DIR": "~/custom_quips",
            "INDICATORS_DIR": "/tmp/custom_indicators",
        })
        self.assertEqual(va.QUIPS_DIR, Path.home() / "custom_quips")
        self.assertEqual(va.INDICATORS_DIR, Path("/tmp/custom_indicators"))

    def test_play_random_sound_plays_bundled_quip(self):
        va = _load_module()
        stderr = io.StringIO()
        with mock.patch.object(va, "play_audio_file") as mock_play, redirect_stderr(stderr):
            va.play_random_sound(va.QUIPS_DIR)

        self.assertEqual(stderr.getvalue(), "")
        mock_play.assert_called_once()
        played_path = Path(mock_play.call_args[0][0])
        self.assertEqual(played_path.parent, va.QUIPS_DIR)
        self.assertEqual(played_path.suffix, ".wav")
        self.assertTrue(played_path.is_file())

    def test_play_random_sound_warns_when_dir_missing(self):
        va = _load_module()
        missing_dir = Path("/tmp/nonexistent-talking-flower-quips-dir")
        stderr = io.StringIO()
        with mock.patch.object(va, "play_audio_file") as mock_play, redirect_stderr(stderr):
            va.play_random_sound(missing_dir)

        mock_play.assert_not_called()
        self.assertIn("Warning:", stderr.getvalue())
        self.assertIn(str(missing_dir), stderr.getvalue())

    def test_play_random_sound_warns_when_dir_has_no_wavs(self):
        va = _load_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            stderr = io.StringIO()
            with mock.patch.object(va, "play_audio_file") as mock_play, redirect_stderr(stderr):
                va.play_random_sound(tmpdir)

        mock_play.assert_not_called()
        self.assertIn("Warning:", stderr.getvalue())
        self.assertIn(tmpdir, stderr.getvalue())

    def test_play_indicator_plays_bundled_indicators(self):
        va = _load_module()
        for name in ("chatter_on", "chatter_off", "memory_cleared"):
            stderr = io.StringIO()
            with mock.patch.object(va, "play_audio_file") as mock_play, redirect_stderr(stderr):
                va.play_indicator(name)
            self.assertEqual(stderr.getvalue(), "")
            mock_play.assert_called_once_with(str(va.INDICATORS_DIR / f"{name}.wav"))

    def test_play_indicator_warns_when_file_missing(self):
        va = _load_module()
        stderr = io.StringIO()
        with mock.patch.object(va, "play_audio_file") as mock_play, redirect_stderr(stderr):
            va.play_indicator("does_not_exist")

        mock_play.assert_not_called()
        self.assertIn("Warning:", stderr.getvalue())
        self.assertIn("does_not_exist.wav", stderr.getvalue())

    def test_validate_config_warns_non_fatally_for_missing_or_empty_sound_dirs(self):
        with tempfile.TemporaryDirectory() as empty_dir:
            va = _load_module({
                "ELEVENLABS_API_KEY": "test-key",
                "ELEVENLABS_VOICE_ID": "test-voice",
                "STT_PROVIDER": "elevenlabs",
                "QUIPS_DIR": "/tmp/nonexistent-talking-flower-quips",
                "INDICATORS_DIR": empty_dir,
            })
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                va.validate_config()

        output = stderr.getvalue()
        self.assertIn("Warning: QUIPS_DIR directory does not exist", output)
        self.assertIn("Warning: INDICATORS_DIR contains no WAV files", output)

    def test_validate_config_no_warnings_with_bundled_defaults(self):
        va = _load_module({
            "ELEVENLABS_API_KEY": "test-key",
            "ELEVENLABS_VOICE_ID": "test-voice",
            "STT_PROVIDER": "elevenlabs",
        })
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            va.validate_config()

        self.assertEqual(stderr.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
