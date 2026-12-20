"""Unit tests for ALSA output device resolution and startup warnings."""

import importlib
import os
import subprocess
import sys
import types
import unittest
from unittest import mock


def _import_voice_assistant():
    """Import voice_assistant with lightweight stubs if runtime deps are absent."""
    stubs = {}
    for mod_name in ("numpy", "requests", "sounddevice", "dotenv"):
        if mod_name not in sys.modules:
            try:
                importlib.import_module(mod_name)
            except ImportError:
                stub = types.ModuleType(mod_name)
                if mod_name == "dotenv":
                    stub.load_dotenv = lambda *args, **kwargs: False
                stubs[mod_name] = stub

    with mock.patch.dict(sys.modules, stubs):
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["aplay"], 0, stdout="", stderr="")):
            if "voice_assistant" in sys.modules:
                return importlib.reload(sys.modules["voice_assistant"])
            return importlib.import_module("voice_assistant")


APLAY_L_CARDS = """\
**** List of PLAYBACK Hardware Devices ****
card 0: Device [USB Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 1: MAX98357A [MAX98357A], device 0: bcm2835-i2s-HiFi HiFi-0 [bcm2835-i2s-HiFi HiFi-0]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
"""

APLAY_UPPER_L_WITH_SPEAKER = """\
null
    Discard all samples (playback) or generate zero samples (capture)
default
dmixer
softvol
speaker
sysdefault:CARD=MAX98357A
    MAX98357A, bcm2835-i2s-HiFi HiFi-0
    Default Audio Device
"""

APLAY_UPPER_L_WITHOUT_SPEAKER = """\
null
    Discard all samples (playback) or generate zero samples (capture)
default
sysdefault:CARD=MAX98357A
    MAX98357A, bcm2835-i2s-HiFi HiFi-0
    Default Audio Device (speaker)
speaker_other
    Another PCM whose name starts with speaker
"""


class OutputDeviceResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.va = _import_voice_assistant()

    def test_default_output_device_hint_is_empty(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            va = _import_voice_assistant()
            self.assertEqual(va.OUTPUT_DEVICE_HINT, "")

    def test_explicit_output_device_overrides_hint_and_speaker(self):
        with mock.patch.dict(os.environ, {"OUTPUT_DEVICE": "custom_pcm"}, clear=False):
            with mock.patch.object(self.va, "OUTPUT_DEVICE_HINT", "USB"):
                with mock.patch("subprocess.run") as mock_run:
                    device, source = self.va.resolve_output_device_with_source()
                    self.assertEqual(device, "custom_pcm")
                    self.assertEqual(source, "OUTPUT_DEVICE env")
                    self.assertEqual(self.va.resolve_output_device(), "custom_pcm")
                    mock_run.assert_not_called()

    def test_explicit_speaker_overrides_usb_hint(self):
        with mock.patch.dict(os.environ, {"OUTPUT_DEVICE": "speaker"}, clear=False):
            with mock.patch.object(self.va, "OUTPUT_DEVICE_HINT", "USB"):
                with mock.patch("subprocess.run") as mock_run:
                    self.assertEqual(self.va.resolve_output_device(), "speaker")
                    mock_run.assert_not_called()

    def test_defaults_to_alsa_speaker_pcm_when_present(self):
        env = {k: v for k, v in os.environ.items() if k != "OUTPUT_DEVICE"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(self.va, "OUTPUT_DEVICE_HINT", ""):
                with mock.patch(
                    "subprocess.run",
                    return_value=subprocess.CompletedProcess(["aplay", "-L"], 0, stdout=APLAY_UPPER_L_WITH_SPEAKER),
                ):
                    device, source = self.va.resolve_output_device_with_source()
                    self.assertEqual(device, "speaker")
                    self.assertEqual(source, "ALSA speaker PCM")
                    self.assertEqual(self.va.resolve_output_device(), "speaker")

    def test_speaker_pcm_takes_precedence_over_hint(self):
        env = {k: v for k, v in os.environ.items() if k != "OUTPUT_DEVICE"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(self.va, "OUTPUT_DEVICE_HINT", "USB"):
                with mock.patch(
                    "subprocess.run",
                    return_value=subprocess.CompletedProcess(["aplay", "-L"], 0, stdout=APLAY_UPPER_L_WITH_SPEAKER),
                ):
                    self.assertEqual(self.va.resolve_output_device(), "speaker")

    def test_has_alsa_pcm_ignores_indented_descriptions_and_partial_names(self):
        with mock.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["aplay", "-L"], 0, stdout=APLAY_UPPER_L_WITHOUT_SPEAKER),
        ):
            self.assertFalse(self.va.has_alsa_pcm("speaker"))
            self.assertTrue(self.va.has_alsa_pcm("default"))
            self.assertTrue(self.va.has_alsa_pcm("speaker_other"))

    def test_empty_or_whitespace_hint_returns_none(self):
        with mock.patch("subprocess.run") as mock_run:
            self.assertIsNone(self.va.find_alsa_device_by_hint(""))
            self.assertIsNone(self.va.find_alsa_device_by_hint("   "))
            self.assertIsNone(self.va.find_alsa_device_by_hint(None))
            mock_run.assert_not_called()

    def test_hint_matches_usb_card_when_speaker_pcm_absent(self):
        env = {k: v for k, v in os.environ.items() if k != "OUTPUT_DEVICE"}

        def fake_run(cmd, **kwargs):
            if cmd == ["aplay", "-L"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=APLAY_UPPER_L_WITHOUT_SPEAKER)
            if cmd == ["aplay", "-l"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=APLAY_L_CARDS)
            raise AssertionError(f"Unexpected command: {cmd}")

        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(self.va, "OUTPUT_DEVICE_HINT", "USB"):
                with mock.patch("subprocess.run", side_effect=fake_run):
                    device, source = self.va.resolve_output_device_with_source()
                    self.assertEqual(device, "plughw:0,0")
                    self.assertEqual(source, "OUTPUT_DEVICE_HINT='USB'")
                    self.assertEqual(self.va.resolve_output_device(), "plughw:0,0")

    def test_fallback_to_default_when_nothing_configured(self):
        env = {k: v for k, v in os.environ.items() if k != "OUTPUT_DEVICE"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(self.va, "OUTPUT_DEVICE_HINT", ""):
                with mock.patch(
                    "subprocess.run",
                    return_value=subprocess.CompletedProcess(["aplay", "-L"], 0, stdout=APLAY_UPPER_L_WITHOUT_SPEAKER),
                ):
                    device, source = self.va.resolve_output_device_with_source()
                    self.assertEqual(device, "default")
                    self.assertEqual(source, "fallback default")

    def test_warning_for_raw_plughw_device(self):
        warning = self.va.get_output_device_warning("plughw:0,0", "OUTPUT_DEVICE_HINT='USB'")
        self.assertIsNotNone(warning)
        self.assertIn("plughw:0,0", warning)
        self.assertIn("~/.asoundrc", warning)

    def test_warning_for_missing_speaker_on_max98357a(self):
        with mock.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["aplay", "-l"], 0, stdout=APLAY_L_CARDS),
        ):
            warning = self.va.get_output_device_warning("default", "fallback default")
            self.assertIsNotNone(warning)
            self.assertIn("MAX98357A", warning)
            self.assertIn("~/.asoundrc", warning)

    def test_no_warning_when_using_speaker_pcm(self):
        with mock.patch("subprocess.run") as mock_run:
            self.assertIsNone(self.va.get_output_device_warning("speaker", "ALSA speaker PCM"))
            mock_run.assert_not_called()

    def test_play_audio_file_preserves_command_compatibility(self):
        with mock.patch.object(self.va, "OUTPUT_DEVICE", "speaker"):
            with mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "mpg123" else None):
                with mock.patch("subprocess.run") as mock_run:
                    self.va.play_audio_file("reply.mp3")
                    mock_run.assert_called_once_with(["mpg123", "-q", "-a", "speaker", "reply.mp3"])

            with mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "aplay" else None):
                with mock.patch("subprocess.run") as mock_run:
                    self.va.play_audio_file("reply.wav")
                    mock_run.assert_called_once_with(
                        ["aplay", "-D", "speaker", "reply.wav"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )

            with mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "ffplay" else None):
                with mock.patch("subprocess.run") as mock_run:
                    self.va.play_audio_file("reply.mp3")
                    mock_run.assert_called_once_with(
                        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "reply.mp3"]
                    )


if __name__ == "__main__":
    unittest.main()
