"""Unit tests for onboarding sound paths, audio device defaults, and config validation."""

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

VOICE_ASSISTANT_DIR = Path(__file__).resolve().parent
VOICE_ASSISTANT_PATH = VOICE_ASSISTANT_DIR / "voice_assistant.py"

ENV_KEYS = (
    "ELEVENLABS_API_KEY",
    "ELEVENLABS_VOICE_ID",
    "STT_PROVIDER",
    "OPENAI_API_KEY",
    "PICOCLAW_BIN",
    "QUIPS_DIR",
    "INDICATORS_DIR",
    "OUTPUT_DEVICE_HINT",
    "OUTPUT_DEVICE",
)


def _make_stub_modules():
    dotenv_mod = types.ModuleType("dotenv")
    dotenv_mod.load_dotenv = lambda *args, **kwargs: False

    return {
        "numpy": types.ModuleType("numpy"),
        "sounddevice": types.ModuleType("sounddevice"),
        "requests": types.ModuleType("requests"),
        "dotenv": dotenv_mod,
    }


def _load_voice_assistant(env_overrides=None, aplay_stdout=""):
    """Load voice_assistant.py in isolation with controlled env and stubbed audio deps."""
    clean_env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    if env_overrides:
        clean_env.update(env_overrides)

    fake_proc = types.SimpleNamespace(stdout=aplay_stdout, stderr="", returncode=0)

    with (
        mock.patch.dict(os.environ, clean_env, clear=True),
        mock.patch.dict(sys.modules, _make_stub_modules()),
        mock.patch("subprocess.run", return_value=fake_proc),
    ):
        spec = importlib.util.spec_from_file_location("voice_assistant_under_test", VOICE_ASSISTANT_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class OnboardingConfigTests(unittest.TestCase):
    def test_bundled_sound_dir_defaults(self):
        va = _load_voice_assistant()

        expected_quips = VOICE_ASSISTANT_DIR / "sounds" / "quips"
        expected_indicators = VOICE_ASSISTANT_DIR / "sounds" / "indicators"

        self.assertEqual(va.QUIPS_DIR.resolve(), expected_quips.resolve())
        self.assertEqual(va.INDICATORS_DIR.resolve(), expected_indicators.resolve())
        self.assertTrue(any(va.QUIPS_DIR.glob("*.wav")))
        self.assertTrue(any(va.INDICATORS_DIR.glob("*.wav")))
        self.assertEqual(va.OUTPUT_DEVICE_HINT, "MAX98357A")
        self.assertEqual(va.PICOCLAW_BIN, os.path.expanduser("~/picoclaw"))

    def test_custom_env_overrides_and_tilde_expansion(self):
        va = _load_voice_assistant(
            {
                "PICOCLAW_BIN": "~/custom/bin/picoclaw",
                "QUIPS_DIR": "~/custom_quips",
                "INDICATORS_DIR": "~/custom_indicators",
                "OUTPUT_DEVICE_HINT": "USB",
            }
        )

        self.assertEqual(va.PICOCLAW_BIN, os.path.expanduser("~/custom/bin/picoclaw"))
        self.assertEqual(va.QUIPS_DIR, Path(os.path.expanduser("~/custom_quips")))
        self.assertEqual(va.INDICATORS_DIR, Path(os.path.expanduser("~/custom_indicators")))
        self.assertEqual(va.OUTPUT_DEVICE_HINT, "USB")

    def test_validate_config_no_warnings_with_bundled_sounds(self):
        va = _load_voice_assistant(
            {
                "ELEVENLABS_API_KEY": "test-key",
                "ELEVENLABS_VOICE_ID": "test-voice",
            }
        )

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            va.validate_config()

        self.assertEqual(stderr.getvalue(), "")

    def test_validate_config_warns_non_fatally_when_sound_dirs_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_quips = str(Path(tmpdir) / "no_quips")
            missing_indicators = str(Path(tmpdir) / "no_indicators")

            va = _load_voice_assistant(
                {
                    "ELEVENLABS_API_KEY": "test-key",
                    "ELEVENLABS_VOICE_ID": "test-voice",
                    "QUIPS_DIR": missing_quips,
                    "INDICATORS_DIR": missing_indicators,
                }
            )

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                va.validate_config()

            output = stderr.getvalue()
            self.assertIn("Warning: QUIPS_DIR directory not found", output)
            self.assertIn("Warning: INDICATORS_DIR directory not found", output)

    def test_validate_config_warns_non_fatally_when_sound_dirs_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_quips = Path(tmpdir) / "quips"
            empty_indicators = Path(tmpdir) / "indicators"
            empty_quips.mkdir()
            empty_indicators.mkdir()

            va = _load_voice_assistant(
                {
                    "ELEVENLABS_API_KEY": "test-key",
                    "ELEVENLABS_VOICE_ID": "test-voice",
                    "QUIPS_DIR": str(empty_quips),
                    "INDICATORS_DIR": str(empty_indicators),
                }
            )

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                va.validate_config()

            output = stderr.getvalue()
            self.assertIn("Warning: QUIPS_DIR contains no WAV files", output)
            self.assertIn("Warning: INDICATORS_DIR contains no WAV files", output)

    def test_play_random_sound_warns_when_missing_and_plays_when_present(self):
        va = _load_voice_assistant()

        with tempfile.TemporaryDirectory() as tmpdir:
            stderr = io.StringIO()
            with (
                mock.patch.object(va, "play_audio_file") as mock_play,
                contextlib.redirect_stderr(stderr),
            ):
                va.play_random_sound(tmpdir)

            mock_play.assert_not_called()
            self.assertIn("Warning: no WAV files found", stderr.getvalue())

            wav_file = Path(tmpdir) / "test.wav"
            wav_file.write_bytes(b"RIFF")

            stderr = io.StringIO()
            with (
                mock.patch.object(va, "play_audio_file") as mock_play,
                contextlib.redirect_stderr(stderr),
            ):
                va.play_random_sound(tmpdir)

            mock_play.assert_called_once_with(str(wav_file))
            self.assertEqual(stderr.getvalue(), "")

    def test_play_indicator_warns_when_missing_and_plays_when_present(self):
        va = _load_voice_assistant()

        stderr = io.StringIO()
        with (
            mock.patch.object(va, "play_audio_file") as mock_play,
            contextlib.redirect_stderr(stderr),
        ):
            va.play_indicator("does_not_exist")

        mock_play.assert_not_called()
        self.assertIn("Warning: indicator sound not found", stderr.getvalue())

        stderr = io.StringIO()
        with (
            mock.patch.object(va, "play_audio_file") as mock_play,
            contextlib.redirect_stderr(stderr),
        ):
            va.play_indicator("chatter_on")

        mock_play.assert_called_once_with(str(va.INDICATORS_DIR / "chatter_on.wav"))
        self.assertEqual(stderr.getvalue(), "")

    def test_resolve_output_device_prefers_explicit_output_device(self):
        va = _load_voice_assistant()

        with (
            mock.patch.dict(os.environ, {"OUTPUT_DEVICE": "speaker"}, clear=False),
            mock.patch.object(va, "find_alsa_device_by_hint", return_value="plughw:1,0") as mock_find,
        ):
            self.assertEqual(va.resolve_output_device(), "speaker")
            mock_find.assert_not_called()

    def test_resolve_output_device_matches_hint_when_explicit_unset(self):
        va = _load_voice_assistant()

        with (
            mock.patch.dict(os.environ, {"OUTPUT_DEVICE": ""}, clear=False),
            mock.patch.object(va, "find_alsa_device_by_hint", return_value="plughw:1,0") as mock_find,
        ):
            self.assertEqual(va.resolve_output_device(), "plughw:1,0")
            mock_find.assert_called_once_with("MAX98357A", cmd="aplay")

    def test_resolve_output_device_falls_back_to_default(self):
        va = _load_voice_assistant()

        clean_env = {k: v for k, v in os.environ.items() if k != "OUTPUT_DEVICE"}
        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.object(va, "find_alsa_device_by_hint", return_value=None) as mock_find,
        ):
            self.assertEqual(va.resolve_output_device(), "default")
            mock_find.assert_called_once_with("MAX98357A", cmd="aplay")


if __name__ == "__main__":
    unittest.main()
