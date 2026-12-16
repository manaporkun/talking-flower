"""Unit tests for the lazy content-addressed TTS disk cache in CHATTER_DIR."""

import io
import os
import random
import stat
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

# Ensure voice-assistant modules are importable even in headless environments
# without hardware audio libraries installed.
VOICE_ASSISTANT_DIR = Path(__file__).resolve().parent.parent
if str(VOICE_ASSISTANT_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_ASSISTANT_DIR))

for _mod_name in ("numpy", "requests", "sounddevice", "dotenv"):
    if _mod_name not in sys.modules:
        _stub = types.ModuleType(_mod_name)
        if _mod_name == "dotenv":
            _stub.load_dotenv = lambda *a, **kw: None
        sys.modules[_mod_name] = _stub

import idle_chatter
import voice_assistant


class ChatterDiskCacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="chatter_cache_test_")
        self.work_dir = Path(self._tmp.name)
        self.cache_dir = self.work_dir / "chatter_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self._orig_cwd = os.getcwd()
        os.chdir(self.work_dir)

        self._orig_idle_chatter_dir = idle_chatter.CHATTER_DIR
        self._orig_va_chatter_dir = voice_assistant.CHATTER_DIR
        self._orig_voice_id = voice_assistant.ELEVENLABS_VOICE_ID
        self._orig_model_id = voice_assistant.ELEVENLABS_MODEL_ID
        self._orig_voice_settings = dict(voice_assistant.TTS_VOICE_SETTINGS)

        idle_chatter.CHATTER_DIR = self.cache_dir
        voice_assistant.CHATTER_DIR = None
        voice_assistant.ELEVENLABS_VOICE_ID = "test-voice-1"
        voice_assistant.ELEVENLABS_MODEL_ID = "eleven_v3"
        voice_assistant.TTS_VOICE_SETTINGS = {"stability": 0.5, "similarity_boost": 0.75}

    def tearDown(self):
        # Restore permissions in case a test made cache_dir read-only
        if self.cache_dir.exists():
            os.chmod(self.cache_dir, 0o755)
        os.chdir(self._orig_cwd)
        idle_chatter.CHATTER_DIR = self._orig_idle_chatter_dir
        voice_assistant.CHATTER_DIR = self._orig_va_chatter_dir
        voice_assistant.ELEVENLABS_VOICE_ID = self._orig_voice_id
        voice_assistant.ELEVENLABS_MODEL_ID = self._orig_model_id
        voice_assistant.TTS_VOICE_SETTINGS = self._orig_voice_settings
        self._tmp.cleanup()

    def test_repeated_idle_line_hits_cache_after_first_call(self):
        played = []
        tts_mock = mock.Mock(side_effect=lambda text: f"mp3:{text}".encode("utf-8"))

        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file", side_effect=played.append):
            for _ in range(10):
                voice_assistant.speak(idle_chatter.IDLE_LINES[0])

        self.assertEqual(tts_mock.call_count, 1)
        self.assertEqual(len(played), 10)
        expected_path = str(self.cache_dir / f"{voice_assistant._tts_cache_key(idle_chatter.IDLE_LINES[0])}.mp3")
        self.assertTrue(all(p == expected_path for p in played))
        self.assertEqual(len(list(self.cache_dir.glob("*.mp3"))), 1)

    def test_50_random_idle_cycles_and_warm_second_run(self):
        rng = random.Random(42)
        lines = [rng.choice(idle_chatter.IDLE_LINES) for _ in range(50)]
        unique_count = len(set(lines))
        self.assertLessEqual(unique_count, 23)

        tts_mock = mock.Mock(side_effect=lambda text: f"mp3:{text}".encode("utf-8"))
        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file"):
            for line in lines:
                voice_assistant.speak(line)
            self.assertEqual(tts_mock.call_count, unique_count)

            # Second identical run should make 0 live TTS calls
            tts_mock.reset_mock()
            for line in lines:
                voice_assistant.speak(line)
            self.assertEqual(tts_mock.call_count, 0)

    def test_cache_invalidation_on_voice_model_settings_or_text_change(self):
        tts_mock = mock.Mock(side_effect=lambda text: f"mp3:{text}".encode("utf-8"))
        line = idle_chatter.IDLE_LINES[0]

        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file"):
            voice_assistant.speak(line)
            key_initial = voice_assistant._tts_cache_key(line)

            # Change voice ID
            voice_assistant.ELEVENLABS_VOICE_ID = "test-voice-2"
            key_voice = voice_assistant._tts_cache_key(line)
            self.assertNotEqual(key_initial, key_voice)
            voice_assistant.speak(line)

            # Change model ID
            voice_assistant.ELEVENLABS_MODEL_ID = "eleven_turbo_v2"
            key_model = voice_assistant._tts_cache_key(line)
            self.assertNotEqual(key_voice, key_model)
            voice_assistant.speak(line)

            # Change voice settings
            voice_assistant.TTS_VOICE_SETTINGS = {"stability": 0.7, "similarity_boost": 0.85}
            key_settings = voice_assistant._tts_cache_key(line)
            self.assertNotEqual(key_model, key_settings)
            voice_assistant.speak(line)

            # Change text
            voice_assistant.speak(line + "!")

        self.assertEqual(tts_mock.call_count, 5)
        self.assertEqual(len(list(self.cache_dir.glob("*.mp3"))), 5)

    def test_zero_byte_cache_file_is_treated_as_miss_and_replaced_atomically(self):
        line = idle_chatter.IDLE_LINES[1]
        cache_path = self.cache_dir / f"{voice_assistant._tts_cache_key(line)}.mp3"
        cache_path.write_bytes(b"")
        self.assertEqual(cache_path.stat().st_size, 0)

        tts_mock = mock.Mock(return_value=b"valid-mp3-bytes")
        played = []
        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file", side_effect=played.append):
            voice_assistant.speak(line)

        self.assertEqual(tts_mock.call_count, 1)
        self.assertEqual(cache_path.read_bytes(), b"valid-mp3-bytes")
        self.assertEqual(played, [str(cache_path)])
        # Ensure no leftover .tmp files exist in CHATTER_DIR
        self.assertEqual(list(self.cache_dir.glob("*.tmp")), [])

    def test_fallback_when_chatter_dir_is_unwritable_chmod_0555(self):
        if os.geteuid() == 0:
            self.skipTest("chmod 0555 does not restrict root")

        os.chmod(self.cache_dir, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        line = idle_chatter.IDLE_LINES[2]
        tts_mock = mock.Mock(return_value=b"fallback-audio")
        played = []
        stderr_buf = io.StringIO()

        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file", side_effect=played.append), \
             redirect_stderr(stderr_buf):
            voice_assistant.speak(line)

        self.assertEqual(tts_mock.call_count, 1)
        self.assertEqual(played, ["speak_tmp.mp3"])
        self.assertEqual((self.work_dir / "speak_tmp.mp3").read_bytes(), b"fallback-audio")
        self.assertIn("Warning: TTS cache write failed", stderr_buf.getvalue())

    def test_fallback_and_tmp_cleanup_on_os_replace_error(self):
        line = idle_chatter.IDLE_LINES[3]
        tts_mock = mock.Mock(return_value=b"fallback-audio-2")
        played = []
        stderr_buf = io.StringIO()

        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file", side_effect=played.append), \
             mock.patch("os.replace", side_effect=OSError("disk full")), \
             redirect_stderr(stderr_buf):
            voice_assistant.speak(line)

        self.assertEqual(tts_mock.call_count, 1)
        self.assertEqual(played, ["speak_tmp.mp3"])
        self.assertEqual(list(self.cache_dir.glob("*.tmp")), [])
        self.assertEqual(list(self.cache_dir.glob("*.mp3")), [])
        self.assertIn("disk full", stderr_buf.getvalue())

    def test_speak_and_play_remains_uncached(self):
        tts_mock = mock.Mock(return_value=b"dynamic-llm-reply")
        played = []

        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file", side_effect=played.append):
            voice_assistant.speak_and_play("Dynamic response.")
            voice_assistant.speak_and_play("Dynamic response.")

        self.assertEqual(tts_mock.call_count, 2)
        self.assertEqual(played, ["response_0.mp3", "response_0.mp3"])
        self.assertEqual(list(self.cache_dir.glob("*.mp3")), [])

    def test_startup_greetings_and_idle_chatter_timer_use_cache(self):
        # Regression test: verify IdleChatterTimer and startup greetings benefit from cache
        greeting = idle_chatter.MORNING_GREETINGS[0]
        idle_line = idle_chatter.IDLE_LINES[0]
        tts_mock = mock.Mock(side_effect=lambda text: f"mp3:{text}".encode("utf-8"))

        # Test IdleChatterTimer directly invoking speak on two consecutive expirations
        timer = voice_assistant.IdleChatterTimer(voice_assistant.speak)
        with mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file"), \
             mock.patch.object(voice_assistant, "get_idle_line", return_value=idle_line):
            timer._speak(voice_assistant.get_idle_line())
            timer._speak(voice_assistant.get_idle_line())
        self.assertEqual(tts_mock.call_count, 1)

        # Test run_gpio_mode startup greeting uses cached speak()
        tts_mock.reset_mock()
        fake_gpiozero = types.ModuleType("gpiozero")

        class _FakeButton:
            def __init__(self, *args, **kwargs):
                pass

            def wait_for_press(self):
                raise KeyboardInterrupt()

        fake_gpiozero.Button = _FakeButton

        with mock.patch.dict(sys.modules, {"gpiozero": fake_gpiozero}), \
             mock.patch.object(voice_assistant, "tts_chunk", tts_mock), \
             mock.patch.object(voice_assistant, "play_audio_file"), \
             mock.patch.object(voice_assistant, "get_time_greeting", return_value=greeting), \
             mock.patch.object(voice_assistant, "IDLE_CHATTER", False), \
             mock.patch.object(voice_assistant, "STARTUP_MESSAGE", ""):
            voice_assistant.run_gpio_mode(0, 16000)
            voice_assistant.run_gpio_mode(0, 16000)

        self.assertEqual(tts_mock.call_count, 1)

    def test_idle_chatter_helpers_return_plain_strings(self):
        self.assertIsInstance(idle_chatter.get_idle_line(), str)
        self.assertIsInstance(idle_chatter.get_time_greeting(), str)


if __name__ == "__main__":
    unittest.main()
