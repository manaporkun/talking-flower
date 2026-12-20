"""Unit tests for quiet hours, lazy disk TTS caching, and configurable city lines."""

import importlib
import os
import sys
import tempfile
import threading
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

VOICE_ASSISTANT_DIR = Path(__file__).resolve().parents[1]
if str(VOICE_ASSISTANT_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_ASSISTANT_DIR))

import idle_chatter  # noqa: E402


def _import_voice_assistant():
    """Import voice_assistant with lightweight stubs if hardware/third-party deps are absent."""
    stubs = {}
    for mod_name in ("numpy", "requests", "sounddevice", "dotenv"):
        if mod_name not in sys.modules:
            try:
                importlib.import_module(mod_name)
            except ImportError:
                stub = types.ModuleType(mod_name)
                if mod_name == "dotenv":
                    stub.load_dotenv = lambda *a, **kw: False
                stubs[mod_name] = stub

    with mock.patch.dict(sys.modules, stubs):
        if "voice_assistant" in sys.modules:
            return importlib.reload(sys.modules["voice_assistant"])
        return importlib.import_module("voice_assistant")


voice_assistant = _import_voice_assistant()


class TestCityTemplating(unittest.TestCase):
    def test_no_hardcoded_dresden_in_shipped_lines(self):
        all_lines = (
            idle_chatter.IDLE_LINES
            + idle_chatter.MORNING_GREETINGS
            + idle_chatter.AFTERNOON_GREETINGS
            + idle_chatter.EVENING_GREETINGS
            + idle_chatter.NIGHT_GREETINGS
        )
        for line in all_lines:
            self.assertNotIn("Dresden", line)

    def test_render_line_uses_user_city_or_neutral_fallback(self):
        template = "I am the coolest flower in {city}."
        with mock.patch.dict(os.environ, {"USER_CITY": "Kyoto"}, clear=False):
            self.assertEqual(idle_chatter.render_line(template), "I am the coolest flower in Kyoto.")
        with mock.patch.dict(os.environ, {"USER_CITY": "  "}, clear=False):
            self.assertEqual(idle_chatter.render_line(template), "I am the coolest flower in town.")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("USER_CITY", None)
            self.assertEqual(idle_chatter.render_line(template), "I am the coolest flower in town.")

    def test_idle_and_evening_city_lines_render(self):
        with mock.patch.dict(os.environ, {"USER_CITY": "Seattle"}, clear=False):
            rendered_idle = [idle_chatter.render_line(l) for l in idle_chatter.IDLE_LINES]
            rendered_evening = [idle_chatter.render_line(l) for l in idle_chatter.EVENING_GREETINGS]
        self.assertTrue(any("Seattle" in l for l in rendered_idle))
        self.assertTrue(any("Seattle" in l for l in rendered_evening))
        self.assertFalse(any("{city}" in l for l in rendered_idle + rendered_evening))


class TestQuietHours(unittest.TestCase):
    def test_overnight_default_window_22_to_8(self):
        for hour in (22, 23, 0, 1, 7):
            self.assertTrue(
                voice_assistant.is_quiet_hours(now=datetime(2026, 1, 1, hour, 30), start=22, end=8),
                f"Expected hour {hour} to be quiet",
            )
        for hour in (8, 9, 12, 18, 21):
            self.assertFalse(
                voice_assistant.is_quiet_hours(now=datetime(2026, 1, 1, hour, 30), start=22, end=8),
                f"Expected hour {hour} to be active",
            )

    def test_same_day_window(self):
        for hour in (13, 14):
            self.assertTrue(
                voice_assistant.is_quiet_hours(now=datetime(2026, 1, 1, hour, 0), start=13, end=15)
            )
        for hour in (12, 15, 22, 0):
            self.assertFalse(
                voice_assistant.is_quiet_hours(now=datetime(2026, 1, 1, hour, 0), start=13, end=15)
            )

    def test_disabled_quiet_hours(self):
        for hour in (0, 3, 8, 14, 22, 23):
            now = datetime(2026, 1, 1, hour, 0)
            self.assertFalse(voice_assistant.is_quiet_hours(now=now, start=None, end=None))
            self.assertFalse(voice_assistant.is_quiet_hours(now=now, start=22, end=22))
            self.assertFalse(voice_assistant.is_quiet_hours(now=now, start=None, end=8))

    def test_validate_config_quiet_hours(self):
        with mock.patch.object(voice_assistant, "ELEVENLABS_API_KEY", "test-key"), \
             mock.patch.object(voice_assistant, "ELEVENLABS_VOICE_ID", "test-voice"), \
             mock.patch.object(voice_assistant, "STT_PROVIDER", "elevenlabs"):

            # Valid defaults
            with mock.patch.object(voice_assistant, "IDLE_QUIET_START_RAW", "22"), \
                 mock.patch.object(voice_assistant, "IDLE_QUIET_END_RAW", "8"):
                voice_assistant.validate_config()

            # Explicitly disabled
            for disabled in ("", "off", "none", "disabled"):
                with mock.patch.object(voice_assistant, "IDLE_QUIET_START_RAW", disabled), \
                     mock.patch.object(voice_assistant, "IDLE_QUIET_END_RAW", disabled):
                    voice_assistant.validate_config()

            # Invalid hours must fail fast
            for bad in ("24", "-1", "abc", "22:00", "99"):
                with mock.patch.object(voice_assistant, "IDLE_QUIET_START_RAW", bad), \
                     mock.patch.object(voice_assistant, "IDLE_QUIET_END_RAW", "8"), \
                     self.assertRaises(SystemExit) as ctx:
                    voice_assistant.validate_config()
                self.assertEqual(ctx.exception.code, 1)

    def test_idle_chatter_timer_skips_during_quiet_hours(self):
        spoken = []
        stop_after_ticks = 0

        def fake_sleep(_sec):
            nonlocal stop_after_ticks
            stop_after_ticks += 1
            if stop_after_ticks >= 2:
                timer.stop()

        timer = voice_assistant.IdleChatterTimer(spoken.append)
        with mock.patch.object(voice_assistant, "IDLE_INTERVAL_MIN", 0), \
             mock.patch.object(voice_assistant, "IDLE_INTERVAL_MAX", 0), \
             mock.patch.object(voice_assistant, "is_quiet_hours", return_value=True), \
             mock.patch.object(voice_assistant, "get_idle_line", return_value="hello") as mock_line, \
             mock.patch("random.randint", return_value=1), \
             mock.patch.object(voice_assistant.time, "sleep", side_effect=fake_sleep):
            timer._loop()

        self.assertEqual(spoken, [])
        mock_line.assert_not_called()

    def test_idle_chatter_timer_speaks_outside_quiet_hours(self):
        spoken = []

        def fake_speak(line):
            spoken.append(line)
            timer.stop()

        timer = voice_assistant.IdleChatterTimer(fake_speak)
        with mock.patch.object(voice_assistant, "is_quiet_hours", return_value=False), \
             mock.patch.object(voice_assistant, "get_idle_line", return_value="hello world"), \
             mock.patch("random.randint", return_value=1), \
             mock.patch.object(voice_assistant.time, "sleep", return_value=None):
            timer._loop()

        self.assertEqual(spoken, ["hello world"])


class TestLazyDiskTTSCache(unittest.TestCase):
    def test_speak_caches_audio_and_skips_repeat_tts_calls(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir)
            played = []

            with mock.patch.object(idle_chatter, "CHATTER_DIR", cache_dir), \
                 mock.patch.object(voice_assistant, "ELEVENLABS_VOICE_ID", "voice-a"), \
                 mock.patch.object(voice_assistant, "ELEVENLABS_MODEL_ID", "eleven_v3"), \
                 mock.patch.object(voice_assistant, "tts_chunk", return_value=b"FAKE-MP3") as mock_tts, \
                 mock.patch.object(voice_assistant, "play_audio_file", side_effect=played.append):
                line = idle_chatter.render_line(idle_chatter.IDLE_LINES[0])
                voice_assistant.speak(line)
                voice_assistant.speak(line)

            self.assertEqual(mock_tts.call_count, 1)
            mp3_files = list(cache_dir.glob("*.mp3"))
            self.assertEqual(len(mp3_files), 1)
            self.assertEqual(mp3_files[0].read_bytes(), b"FAKE-MP3")
            self.assertEqual(played, [str(mp3_files[0]), str(mp3_files[0])])

    def test_cache_key_changes_with_voice_model_or_city(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir)
            template = "Coolest flower in {city}."
            line_town = idle_chatter.render_line(template, user_city="")
            line_berlin = idle_chatter.render_line(template, user_city="Berlin")

            p1 = voice_assistant.get_chatter_cache_path(
                line_town, voice_id="voice-1", model_id="model-1", cache_dir=cache_dir
            )
            p2 = voice_assistant.get_chatter_cache_path(
                line_town, voice_id="voice-2", model_id="model-1", cache_dir=cache_dir
            )
            p3 = voice_assistant.get_chatter_cache_path(
                line_town, voice_id="voice-1", model_id="model-2", cache_dir=cache_dir
            )
            p4 = voice_assistant.get_chatter_cache_path(
                line_berlin, voice_id="voice-1", model_id="model-1", cache_dir=cache_dir
            )

            self.assertEqual(len({p1, p2, p3, p4}), 4)

    def test_atomic_write_cleans_temp_file_on_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "test.mp3"
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    voice_assistant._write_file_atomic(target, b"partial-data")
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(tmpdir).iterdir()), [])

    def test_speak_and_play_does_not_write_to_chatter_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "chatter_cache"
            cache_dir.mkdir()
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                with mock.patch.object(idle_chatter, "CHATTER_DIR", cache_dir), \
                     mock.patch.object(voice_assistant, "tts_chunk", return_value=b"DYNAMIC-MP3") as mock_tts, \
                     mock.patch.object(voice_assistant, "play_audio_file"):
                    voice_assistant.speak_and_play("Dynamic LLM reply.")
                    voice_assistant.speak_and_play("Dynamic LLM reply.")
            finally:
                os.chdir(orig_cwd)

            self.assertEqual(mock_tts.call_count, 2)
            self.assertEqual(list(cache_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
