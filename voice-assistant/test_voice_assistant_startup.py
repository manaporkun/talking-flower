"""Unit tests for shared input-mode startup initialization."""

import contextlib
import importlib
import io
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

VOICE_ASSISTANT_DIR = Path(__file__).resolve().parent


def _load_voice_assistant():
    """Import voice_assistant with lightweight stubs when optional deps are absent."""
    if str(VOICE_ASSISTANT_DIR) not in sys.path:
        sys.path.insert(0, str(VOICE_ASSISTANT_DIR))

    stubs = {}
    for mod_name in ("numpy", "requests", "sounddevice", "dotenv"):
        if mod_name in sys.modules:
            continue
        try:
            importlib.import_module(mod_name)
        except (ImportError, OSError):
            stub = types.ModuleType(mod_name)
            if mod_name == "dotenv":
                stub.load_dotenv = lambda *args, **kwargs: False
            stubs[mod_name] = stub

    with (
        mock.patch.dict(sys.modules, stubs),
        mock.patch.object(
            subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["aplay", "-l"], 0, "", ""),
        ),
    ):
        return importlib.import_module("voice_assistant")


voice_assistant = _load_voice_assistant()


class TestInitModeStartup(unittest.TestCase):
    """Tests for voice_assistant._init_mode_startup."""

    def test_startup_message_takes_precedence_over_time_greeting(self):
        mock_speak = mock.MagicMock()
        mock_greeting = mock.MagicMock(return_value="Good morning!")
        mock_timer_instance = mock.MagicMock()
        mock_timer_cls = mock.MagicMock(return_value=mock_timer_instance)

        with (
            mock.patch.object(voice_assistant, "STARTUP_MESSAGE", "Howdy!"),
            mock.patch.object(voice_assistant, "get_time_greeting", mock_greeting),
            mock.patch.object(voice_assistant, "speak", mock_speak),
            mock.patch.object(voice_assistant, "IdleChatterTimer", mock_timer_cls),
        ):
            result = voice_assistant._init_mode_startup(enable_idle_chatter=True)

        mock_speak.assert_called_once_with("Howdy!")
        mock_greeting.assert_not_called()
        mock_timer_cls.assert_called_once_with(mock_speak)
        mock_timer_instance.start.assert_called_once_with()
        self.assertIs(result, mock_timer_instance)

    def test_falls_back_to_time_greeting_when_startup_message_empty(self):
        mock_speak = mock.MagicMock()
        mock_greeting = mock.MagicMock(return_value="Good evening!")
        mock_timer_cls = mock.MagicMock()

        with (
            mock.patch.object(voice_assistant, "STARTUP_MESSAGE", ""),
            mock.patch.object(voice_assistant, "get_time_greeting", mock_greeting),
            mock.patch.object(voice_assistant, "speak", mock_speak),
            mock.patch.object(voice_assistant, "IdleChatterTimer", mock_timer_cls),
        ):
            result = voice_assistant._init_mode_startup(enable_idle_chatter=False)

        mock_greeting.assert_called_once_with()
        mock_speak.assert_called_once_with("Good evening!")
        mock_timer_cls.assert_not_called()
        self.assertIsNone(result)

    def test_skips_speak_when_both_greetings_empty_and_starts_timer(self):
        mock_speak = mock.MagicMock()
        mock_greeting = mock.MagicMock(return_value="")
        mock_timer_instance = mock.MagicMock()
        mock_timer_cls = mock.MagicMock(return_value=mock_timer_instance)

        with (
            mock.patch.object(voice_assistant, "STARTUP_MESSAGE", ""),
            mock.patch.object(voice_assistant, "get_time_greeting", mock_greeting),
            mock.patch.object(voice_assistant, "speak", mock_speak),
            mock.patch.object(voice_assistant, "IdleChatterTimer", mock_timer_cls),
        ):
            result = voice_assistant._init_mode_startup(enable_idle_chatter=True)

        mock_greeting.assert_called_once_with()
        mock_speak.assert_not_called()
        mock_timer_cls.assert_called_once_with(mock_speak)
        mock_timer_instance.start.assert_called_once_with()
        self.assertIs(result, mock_timer_instance)

    def test_speak_error_is_printed_and_timer_still_starts(self):
        mock_speak = mock.MagicMock(side_effect=RuntimeError("TTS offline"))
        mock_greeting = mock.MagicMock(return_value="Hello!")
        mock_timer_instance = mock.MagicMock()
        mock_timer_cls = mock.MagicMock(return_value=mock_timer_instance)
        stdout = io.StringIO()

        with (
            mock.patch.object(voice_assistant, "STARTUP_MESSAGE", ""),
            mock.patch.object(voice_assistant, "get_time_greeting", mock_greeting),
            mock.patch.object(voice_assistant, "speak", mock_speak),
            mock.patch.object(voice_assistant, "IdleChatterTimer", mock_timer_cls),
            contextlib.redirect_stdout(stdout),
        ):
            result = voice_assistant._init_mode_startup(enable_idle_chatter=True)

        self.assertIn("Startup speak error: TTS offline", stdout.getvalue())
        mock_timer_cls.assert_called_once_with(mock_speak)
        mock_timer_instance.start.assert_called_once_with()
        self.assertIs(result, mock_timer_instance)

    def test_speak_error_returns_none_when_idle_chatter_disabled(self):
        mock_speak = mock.MagicMock(side_effect=OSError("audio busy"))
        mock_timer_cls = mock.MagicMock()
        stdout = io.StringIO()

        with (
            mock.patch.object(voice_assistant, "STARTUP_MESSAGE", "Hi!"),
            mock.patch.object(voice_assistant, "speak", mock_speak),
            mock.patch.object(voice_assistant, "IdleChatterTimer", mock_timer_cls),
            contextlib.redirect_stdout(stdout),
        ):
            result = voice_assistant._init_mode_startup(enable_idle_chatter=False)

        self.assertIn("Startup speak error: audio busy", stdout.getvalue())
        mock_timer_cls.assert_not_called()
        self.assertIsNone(result)


class TestInputModeStartupDelegation(unittest.TestCase):
    """Verify run_gpio_mode and run_keyboard_mode delegate startup to _init_mode_startup."""

    def test_run_gpio_mode_delegates_startup_and_stops_chatter_on_exit(self):
        mock_button = mock.MagicMock()
        mock_button.wait_for_press.side_effect = KeyboardInterrupt
        fake_gpiozero = types.ModuleType("gpiozero")
        fake_gpiozero.Button = mock.MagicMock(return_value=mock_button)
        mock_chatter = mock.MagicMock()
        stdout = io.StringIO()

        with (
            mock.patch.dict(sys.modules, {"gpiozero": fake_gpiozero}),
            mock.patch.object(voice_assistant, "IDLE_CHATTER", True),
            mock.patch.object(
                voice_assistant,
                "_init_mode_startup",
                return_value=mock_chatter,
            ) as mock_init,
            contextlib.redirect_stdout(stdout),
        ):
            voice_assistant.run_gpio_mode(0, 16000)

        mock_init.assert_called_once_with(True)
        mock_chatter.stop.assert_called_once_with()
        output = stdout.getvalue()
        self.assertIn("GPIO mode:", output)
        self.assertIn("Ready.", output)
        self.assertIn("Bye!", output)

    def test_run_keyboard_mode_delegates_startup_and_stops_chatter_on_quit(self):
        fake_termios = types.ModuleType("termios")
        fake_termios.TCSADRAIN = 1
        fake_termios.tcgetattr = mock.MagicMock(return_value="old_settings")
        fake_termios.tcsetattr = mock.MagicMock()

        fake_tty = types.ModuleType("tty")
        fake_tty.setraw = mock.MagicMock()

        fake_stdin = mock.MagicMock()
        fake_stdin.fileno.return_value = 0
        fake_stdin.read.return_value = "q"

        mock_chatter = mock.MagicMock()
        stdout = io.StringIO()

        with (
            mock.patch.dict(
                sys.modules,
                {"termios": fake_termios, "tty": fake_tty},
            ),
            mock.patch.object(sys, "stdin", fake_stdin),
            mock.patch.object(voice_assistant, "IDLE_CHATTER", False),
            mock.patch.object(
                voice_assistant,
                "_init_mode_startup",
                return_value=mock_chatter,
            ) as mock_init,
            contextlib.redirect_stdout(stdout),
        ):
            voice_assistant.run_keyboard_mode(0, 16000)

        mock_init.assert_called_once_with(False)
        mock_chatter.stop.assert_called_once_with()
        fake_termios.tcsetattr.assert_called_once_with(
            fake_stdin, fake_termios.TCSADRAIN, "old_settings"
        )
        output = stdout.getvalue()
        self.assertIn("Keyboard mode:", output)
        self.assertIn("Bye!", output)


if __name__ == "__main__":
    unittest.main()
