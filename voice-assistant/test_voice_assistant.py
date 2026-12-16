"""Unit tests for gesture state persistence in voice_assistant.py."""

import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

# Ensure voice-assistant directory is importable regardless of working directory.
VOICE_ASSISTANT_DIR = Path(__file__).resolve().parent
if str(VOICE_ASSISTANT_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_ASSISTANT_DIR))

# Stub optional hardware/third-party modules if not installed in the test environment
# so unit tests can run without PortAudio or Raspberry Pi GPIO libraries.
for _mod_name in ("numpy", "requests", "sounddevice"):
    if _mod_name not in sys.modules:
        try:
            __import__(_mod_name)
        except ImportError:
            sys.modules[_mod_name] = types.ModuleType(_mod_name)

if "dotenv" not in sys.modules:
    try:
        __import__("dotenv")
    except ImportError:
        _dotenv = types.ModuleType("dotenv")
        _dotenv.load_dotenv = lambda *args, **kwargs: None
        sys.modules["dotenv"] = _dotenv

import voice_assistant as va


class TestStatePersistence(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.state_file = self.tmp_path / "nested" / "voice_assistant_state.json"

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_load_state_returns_defaults_when_file_missing(self):
        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "PICOCLAW_SESSION", "voice:default"),
            mock.patch.object(va, "IDLE_CHATTER", True),
            mock.patch("sys.stderr", new=io.StringIO()) as stderr,
        ):
            session, idle_chatter_on = va.load_state()

        self.assertEqual(session, "voice:default")
        self.assertTrue(idle_chatter_on)
        self.assertEqual(stderr.getvalue(), "")

    def test_load_state_falls_back_on_corrupt_json(self):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("{not valid json", encoding="utf-8")

        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "PICOCLAW_SESSION", "voice:default"),
            mock.patch.object(va, "IDLE_CHATTER", False),
            mock.patch("sys.stderr", new=io.StringIO()) as stderr,
        ):
            session, idle_chatter_on = va.load_state()

        self.assertEqual(session, "voice:default")
        self.assertFalse(idle_chatter_on)
        self.assertIn("Warning: failed to load state", stderr.getvalue())

    def test_load_state_falls_back_on_non_dict_or_invalid_fields(self):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text('["unexpected", "list"]', encoding="utf-8")

        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "PICOCLAW_SESSION", "voice:default"),
            mock.patch.object(va, "IDLE_CHATTER", True),
            mock.patch("sys.stderr", new=io.StringIO()) as stderr,
        ):
            self.assertEqual(va.load_state(), ("voice:default", True))
            self.assertIn("invalid state format", stderr.getvalue())

        self.state_file.write_text(
            json.dumps({"session": "   ", "idle_chatter_on": "yes"}),
            encoding="utf-8",
        )
        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "PICOCLAW_SESSION", "voice:default"),
            mock.patch.object(va, "IDLE_CHATTER", True),
            mock.patch("sys.stderr", new=io.StringIO()) as stderr,
        ):
            self.assertEqual(va.load_state(), ("voice:default", True))
            self.assertIn("invalid 'session'", stderr.getvalue())
            self.assertIn("invalid 'idle_chatter_on'", stderr.getvalue())

    def test_load_state_falls_back_on_os_error(self):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("{}", encoding="utf-8")

        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "PICOCLAW_SESSION", "voice:default"),
            mock.patch.object(va, "IDLE_CHATTER", True),
            mock.patch.object(Path, "read_text", side_effect=OSError("permission denied")),
            mock.patch("sys.stderr", new=io.StringIO()) as stderr,
        ):
            session, idle_chatter_on = va.load_state()

        self.assertEqual(session, "voice:default")
        self.assertTrue(idle_chatter_on)
        self.assertIn("permission denied", stderr.getvalue())

    def test_save_and_load_round_trip_creates_parents_and_overwrites_atomically(self):
        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "PICOCLAW_SESSION", "voice:default"),
            mock.patch.object(va, "IDLE_CHATTER", True),
        ):
            va.save_state("voice:1700000001", False)
            self.assertTrue(self.state_file.exists())
            self.assertEqual(va.load_state(), ("voice:1700000001", False))

            va.save_state("voice:1700000002", True)
            self.assertEqual(va.load_state(), ("voice:1700000002", True))

        # No leftover temporary files should remain after atomic replace.
        remaining = list(self.state_file.parent.iterdir())
        self.assertEqual(remaining, [self.state_file])

    def test_save_state_handles_write_error_gracefully_and_cleans_up_temp(self):
        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch("voice_assistant.os.replace", side_effect=OSError("disk full")),
            mock.patch("sys.stderr", new=io.StringIO()) as stderr,
        ):
            va.save_state("voice:1700000003", False)

        self.assertIn("Error: failed to save state", stderr.getvalue())
        self.assertIn("disk full", stderr.getvalue())
        self.assertFalse(self.state_file.exists())
        self.assertEqual(list(self.state_file.parent.iterdir()), [])


class _FakeGPIOButton:
    """Minimal GPIO button stub for testing run_gpio_mode gestures."""

    def __init__(self, events):
        # events: list of ("tap", count) or ("hold",)
        self._events = list(events)
        self._current = None
        self.is_pressed = False

    def wait_for_press(self, timeout=None):
        if not self._events:
            raise KeyboardInterrupt()
        self._current = self._events.pop(0)
        self.is_pressed = True
        return True

    def wait_for_release(self, timeout=None):
        if self._current and self._current[0] == "tap":
            self.is_pressed = False
            return True
        self.is_pressed = False
        return False


class TestModeIntegration(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.state_file = Path(self._tmpdir.name) / "voice_assistant_state.json"

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_run_gpio_mode_reloads_and_persists_double_and_triple_taps(self):
        # Seed persisted state with idle chatter OFF and a prior reset session.
        with mock.patch.object(va, "STATE_FILE", self.state_file):
            va.save_state("voice:initial", False)

        fake_button = _FakeGPIOButton([
            ("tap", 2),   # double-tap -> turns idle chatter ON
            ("tap", 3),   # triple-tap -> resets session
            ("hold",),    # push-to-talk -> should receive updated session
        ])
        tap_counts = iter([2, 3])
        fake_gpiozero = types.ModuleType("gpiozero")
        fake_gpiozero.Button = lambda *args, **kwargs: fake_button

        timer_instances = []

        class _FakeTimer:
            def __init__(self, speak_fn):
                self.started = 0
                self.stopped = 0
                self.resets = 0
                timer_instances.append(self)

            def start(self):
                self.started += 1

            def stop(self):
                self.stopped += 1

            def reset(self):
                self.resets += 1

        with (
            mock.patch.dict(sys.modules, {"gpiozero": fake_gpiozero}),
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "STARTUP_MESSAGE", ""),
            mock.patch.object(va, "get_time_greeting", return_value=None),
            mock.patch.object(va, "IdleChatterTimer", _FakeTimer),
            mock.patch.object(va, "count_taps", side_effect=lambda _btn: next(tap_counts)),
            mock.patch.object(va, "play_indicator") as mock_indicator,
            mock.patch.object(va, "handle_turn") as mock_handle_turn,
            mock.patch("voice_assistant.time.time", return_value=1700001234),
        ):
            va.run_gpio_mode(dev_idx=0, rate=16000)

        # Startup did not start timer (persisted False), double-tap created and started it.
        self.assertEqual(len(timer_instances), 1)
        self.assertEqual(timer_instances[0].started, 1)
        self.assertEqual(timer_instances[0].stopped, 1)  # stopped on KeyboardInterrupt

        # Hold used the newly reset session.
        mock_handle_turn.assert_called_once()
        self.assertEqual(mock_handle_turn.call_args.kwargs["session"], "voice:1700001234")

        # Indicators played for both gestures.
        mock_indicator.assert_any_call("chatter_on")
        mock_indicator.assert_any_call("memory_cleared")

        # Persisted file reflects both gestures.
        with mock.patch.object(va, "STATE_FILE", self.state_file):
            self.assertEqual(va.load_state(), ("voice:1700001234", True))

    def test_run_gpio_mode_keeps_in_memory_state_when_save_fails(self):
        fake_button = _FakeGPIOButton([
            ("tap", 3),
            ("hold",),
        ])
        fake_gpiozero = types.ModuleType("gpiozero")
        fake_gpiozero.Button = lambda *args, **kwargs: fake_button

        with (
            mock.patch.dict(sys.modules, {"gpiozero": fake_gpiozero}),
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "PICOCLAW_SESSION", "voice:default"),
            mock.patch.object(va, "IDLE_CHATTER", False),
            mock.patch.object(va, "STARTUP_MESSAGE", ""),
            mock.patch.object(va, "get_time_greeting", return_value=None),
            mock.patch.object(va, "count_taps", return_value=3),
            mock.patch.object(va, "play_indicator"),
            mock.patch.object(va, "handle_turn") as mock_handle_turn,
            mock.patch("voice_assistant.os.replace", side_effect=OSError("read-only fs")),
            mock.patch("voice_assistant.time.time", return_value=1700009999),
            mock.patch("sys.stderr", new=io.StringIO()) as stderr,
        ):
            va.run_gpio_mode(dev_idx=0, rate=16000)

        self.assertIn("read-only fs", stderr.getvalue())
        self.assertEqual(mock_handle_turn.call_args.kwargs["session"], "voice:1700009999")

    def test_run_keyboard_mode_loads_persisted_state(self):
        with mock.patch.object(va, "STATE_FILE", self.state_file):
            va.save_state("voice:keyboard-persisted", False)

        keys = iter([" ", "q"])
        fake_stdin = mock.MagicMock()
        fake_stdin.fileno.return_value = 0
        fake_stdin.read.side_effect = lambda _n: next(keys)

        with (
            mock.patch.object(va, "STATE_FILE", self.state_file),
            mock.patch.object(va, "IDLE_CHATTER", True),
            mock.patch.object(va, "STARTUP_MESSAGE", ""),
            mock.patch.object(va, "get_time_greeting", return_value=None),
            mock.patch.object(va, "IdleChatterTimer") as mock_timer,
            mock.patch.object(va, "handle_turn") as mock_handle_turn,
            mock.patch("sys.stdin", fake_stdin),
            mock.patch("termios.tcgetattr", return_value=[]),
            mock.patch("termios.tcsetattr"),
            mock.patch("tty.setraw"),
        ):
            va.run_keyboard_mode(dev_idx=0, rate=16000)

        mock_timer.assert_not_called()
        mock_handle_turn.assert_called_once_with(0, 16000, session="voice:keyboard-persisted")


if __name__ == "__main__":
    unittest.main()
