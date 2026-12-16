"""Tests for offline error earcons, failure-path audio cues, and wifi-watchdog.sh."""

import importlib.util
import os
import stat
import subprocess
import sys
import threading
import time
import types
import wave
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
VOICE_ASSISTANT_PATH = REPO_ROOT / "voice-assistant" / "voice_assistant.py"
ERRORS_DIR = REPO_ROOT / "voice-assistant" / "sounds" / "errors"
WATCHDOG_SCRIPT = REPO_ROOT / "scripts" / "wifi-watchdog.sh"

EXPECTED_ERROR_WAVS = [
    "config_error",
    "mic_error",
    "didnt_hear",
    "network_error",
    "service_error",
    "wifi_restored",
]


@pytest.fixture
def va(monkeypatch, tmp_path):
    """Import voice_assistant with mocked sounddevice and isolated cooldown dir."""
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.query_devices = mock.Mock(return_value=[])
    fake_sd.InputStream = mock.Mock()
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    spec = importlib.util.spec_from_file_location("voice_assistant", VOICE_ASSISTANT_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch("subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["aplay", "-l"], returncode=0, stdout="", stderr=""
        )
        spec.loader.exec_module(module)

    monkeypatch.setattr(module, "STARTUP_ERROR_COOLDOWN_DIR", tmp_path)
    monkeypatch.setattr(module, "STARTUP_ERROR_COOLDOWN", 600)
    monkeypatch.setattr(module, "ERRORS_DIR", ERRORS_DIR)
    return module


# --- Bundled WAV asset checks ---


@pytest.mark.parametrize("name", EXPECTED_ERROR_WAVS)
def test_bundled_error_wav_format(name):
    wav_path = ERRORS_DIR / f"{name}.wav"
    assert wav_path.exists(), f"Missing bundled error WAV: {wav_path}"
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 1, f"{name}.wav must be mono"
        assert wf.getsampwidth() == 2, f"{name}.wav must be 16-bit PCM"
        assert wf.getframerate() == 48000, f"{name}.wav should match 48kHz bundled assets"
        frames = wf.readframes(wf.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16)
    assert samples.size > 0
    peak = float(np.max(np.abs(samples))) / 32767.0
    assert 0.1 < peak <= 0.75, f"{name}.wav peak {peak:.3f} outside safe range"


def test_bundled_error_wavs_are_distinct():
    digests = {}
    for name in EXPECTED_ERROR_WAVS:
        data = (ERRORS_DIR / f"{name}.wav").read_bytes()
        assert data not in digests.values(), f"{name}.wav duplicates another error WAV"
        digests[name] = data


# --- Error playback, locking, and fallback beep ---


def test_play_error_sound_uses_bundled_wav_and_audio_lock(va, monkeypatch):
    played = []
    lock_was_held = []

    def fake_play(path):
        played.append(path)
        # Non-blocking acquire must fail because _audio_lock is held
        lock_was_held.append(not va._audio_lock.acquire(blocking=False))

    monkeypatch.setattr(va, "play_audio_file", fake_play)
    va.play_error_sound("didnt_hear")

    assert played == [str(ERRORS_DIR / "didnt_hear.wav")]
    assert lock_was_held == [True]
    # Lock must be released afterwards
    assert va._audio_lock.acquire(blocking=False)
    va._audio_lock.release()


def test_missing_wav_synthesizes_fallback_beep_and_cleans_up(va, monkeypatch, tmp_path):
    empty_errors_dir = tmp_path / "empty_errors"
    empty_errors_dir.mkdir()
    monkeypatch.setattr(va, "ERRORS_DIR", empty_errors_dir)

    inspected = {}

    def fake_play(path):
        p = Path(path)
        assert p.exists(), "Fallback beep WAV must exist during playback"
        with wave.open(str(p), "rb") as wf:
            inspected["channels"] = wf.getnchannels()
            inspected["sampwidth"] = wf.getsampwidth()
            inspected["frames"] = wf.getnframes()
        inspected["path"] = p

    monkeypatch.setattr(va, "play_audio_file", fake_play)
    va.play_error_sound("network_error")

    assert inspected["channels"] == 1
    assert inspected["sampwidth"] == 2
    assert inspected["frames"] > 0
    assert not inspected["path"].exists(), "Temp fallback beep WAV should be deleted after playback"


# --- Error classification ---


def test_classify_error_network_vs_service(va):
    assert va.classify_error(requests.ConnectionError("unreachable")) == "network_error"
    assert va.classify_error(requests.Timeout("timed out")) == "network_error"
    assert va.classify_error(subprocess.TimeoutExpired(["picoclaw"], 120)) == "network_error"
    assert va.classify_error(RuntimeError("picoclaw failed: dial tcp: lookup api.example: no such host; connection refused")) == "network_error"
    assert va.classify_error(RuntimeError("ElevenLabs TTS: 500 Internal Server Error")) == "service_error"
    assert va.classify_error(RuntimeError("ElevenLabs STT: 401 Unauthorized")) == "service_error"


# --- All 8 handle_turn failure branches ---


def test_handle_turn_all_eight_failure_branches(va, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    played = []
    monkeypatch.setattr(va, "play_error_sound", lambda name: played.append(name))

    good_audio = np.ones(16000, dtype=np.float32) * 0.2

    # 1. Empty audio
    monkeypatch.setattr(va, "record_until_silence", lambda *a, **k: (np.array([], dtype=np.float32), 16000))
    va.handle_turn(0, 16000)
    assert played[-1] == "didnt_hear"

    # 2. Too short
    short_audio = np.ones(1000, dtype=np.float32) * 0.2
    monkeypatch.setattr(va, "record_until_silence", lambda *a, **k: (short_audio, 16000))
    va.handle_turn(0, 16000)
    assert played[-1] == "didnt_hear"

    # 3. Too quiet
    quiet_audio = np.ones(16000, dtype=np.float32) * 0.001
    monkeypatch.setattr(va, "record_until_silence", lambda *a, **k: (quiet_audio, 16000))
    va.handle_turn(0, 16000)
    assert played[-1] == "didnt_hear"

    # 4. Transcribe exception (network + service)
    monkeypatch.setattr(va, "record_until_silence", lambda *a, **k: (good_audio, 16000))
    monkeypatch.setattr(va, "transcribe", mock.Mock(side_effect=requests.ConnectionError("offline")))
    va.handle_turn(0, 16000)
    assert played[-1] == "network_error"

    monkeypatch.setattr(va, "transcribe", mock.Mock(side_effect=RuntimeError("ElevenLabs STT: 500")))
    va.handle_turn(0, 16000)
    assert played[-1] == "service_error"

    # 5. Empty transcript
    monkeypatch.setattr(va, "transcribe", lambda *a, **k: "a")
    va.handle_turn(0, 16000)
    assert played[-1] == "didnt_hear"

    # 6. ask_picoclaw exception (network + service)
    monkeypatch.setattr(va, "transcribe", lambda *a, **k: "Hello Flowey")
    monkeypatch.setattr(va, "ask_picoclaw", mock.Mock(side_effect=subprocess.TimeoutExpired("picoclaw", 120)))
    va.handle_turn(0, 16000)
    assert played[-1] == "network_error"

    monkeypatch.setattr(va, "ask_picoclaw", mock.Mock(side_effect=RuntimeError("picoclaw failed: exit 1")))
    va.handle_turn(0, 16000)
    assert played[-1] == "service_error"

    # 7. Empty / [no response] reply
    monkeypatch.setattr(va, "ask_picoclaw", lambda *a, **k: "[no response]")
    va.handle_turn(0, 16000)
    assert played[-1] == "service_error"

    # 8. speak_and_play exception
    monkeypatch.setattr(va, "ask_picoclaw", lambda *a, **k: "Hi there!")
    monkeypatch.setattr(va, "speak_and_play", mock.Mock(side_effect=RuntimeError("ElevenLabs TTS: 503")))
    va.handle_turn(0, 16000)
    assert played[-1] == "service_error"

    assert len(played) == 10


# --- speak_and_play dropped chunks ---


def test_speak_and_play_dropped_chunk_plays_error_without_deadlock(va, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    played_files = []
    monkeypatch.setattr(va, "play_audio_file", lambda p: played_files.append(p))

    call_count = {"n": 0}

    def fake_tts(chunk):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise requests.ConnectionError("network dropped mid-reply")
        return b"FAKE_MP3"

    monkeypatch.setattr(va, "tts_chunk", fake_tts)

    # Two long enough sentences so split_sentences produces 2 chunks
    text = (
        "This is a sufficiently long first sentence to avoid merging with the next one. "
        "This is a sufficiently long second sentence that will trigger a chunk error."
    )
    va.speak_and_play(text)

    assert "response_0.mp3" in played_files
    assert str(ERRORS_DIR / "network_error.wav") in played_files


# --- Startup errors and cooldown throttling ---


def test_validate_config_plays_config_error_and_throttles_crash_loop(va, monkeypatch):
    played = []
    monkeypatch.setattr(va, "play_error_sound", lambda name: played.append(name))
    monkeypatch.setattr(va, "ELEVENLABS_API_KEY", "")
    monkeypatch.setattr(va, "ELEVENLABS_VOICE_ID", "voice123")

    with pytest.raises(SystemExit):
        va.validate_config()
    with pytest.raises(SystemExit):
        va.validate_config()

    # Played once, throttled on immediate restart
    assert played == ["config_error"]

    # After cooldown expires, plays again
    ts_path = va._startup_cooldown_path("config_error")
    ts_path.write_text(f"{time.time() - 601}\n")
    with pytest.raises(SystemExit):
        va.validate_config()
    assert played == ["config_error", "config_error"]


def test_mic_errors_play_mic_error_and_throttle(va, monkeypatch):
    played = []
    monkeypatch.setattr(va, "play_error_sound", lambda name: played.append(name))

    # resolve_input_device fails when no input devices exist
    va.sd.query_devices.return_value = [{"name": "speaker", "max_input_channels": 0}]
    with pytest.raises(RuntimeError, match="No input audio device"):
        va.resolve_input_device()
    assert played == ["mic_error"]

    # Repeated failure within cooldown is throttled
    with pytest.raises(RuntimeError, match="No input audio device"):
        va.resolve_input_device()
    assert played == ["mic_error"]

    # Clear cooldown and verify find_working_rate failure also plays mic_error
    va.clear_startup_error_cooldown("mic_error")
    va.sd.InputStream.side_effect = RuntimeError("unsupported rate")
    with pytest.raises(RuntimeError, match="No supported sample rate"):
        va.find_working_rate(0)
    assert played == ["mic_error", "mic_error"]


# --- Startup greeting failures ---


def test_run_gpio_mode_startup_greeting_error_plays_error_sound(va, monkeypatch):
    played = []
    monkeypatch.setattr(va, "play_error_sound", lambda name: played.append(name))
    monkeypatch.setattr(va, "STARTUP_MESSAGE", "Hello!")
    monkeypatch.setattr(va, "IDLE_CHATTER", False)
    monkeypatch.setattr(va, "speak", mock.Mock(side_effect=requests.ConnectionError("offline")))

    fake_gpiozero = types.ModuleType("gpiozero")

    class FakeButton:
        def __init__(self, *a, **k):
            pass

        def wait_for_press(self):
            raise KeyboardInterrupt()

    fake_gpiozero.Button = FakeButton
    monkeypatch.setitem(sys.modules, "gpiozero", fake_gpiozero)

    va.run_gpio_mode(0, 16000)
    assert played == ["network_error"]


# --- Idle chatter error suppression ---


def test_idle_chatter_loop_suppresses_audible_errors(va, monkeypatch):
    played = []
    monkeypatch.setattr(va, "play_error_sound", lambda name: played.append(name))
    monkeypatch.setattr(va, "IDLE_INTERVAL_MIN", 0)
    monkeypatch.setattr(va, "IDLE_INTERVAL_MAX", 0)
    monkeypatch.setattr(va, "get_idle_line", lambda: "Water me!")

    timer_done = threading.Event()
    timer = None

    def failing_speak(line):
        timer.stop()
        timer_done.set()
        raise requests.ConnectionError("offline at 3am")

    timer = va.IdleChatterTimer(failing_speak)
    timer._loop()
    assert timer_done.is_set()
    assert played == [], "IdleChatterTimer failures must not play audible error sounds"


# --- scripts/wifi-watchdog.sh state tracking & audio alerts ---


def test_wifi_watchdog_disconnect_sustained_and_recovery(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "watchdog.log"
    state_file = tmp_path / "wifi-down"
    aplay_log = tmp_path / "aplay.log"
    ping_state = tmp_path / "ping_results"

    # Mock ping reads next exit code from ping_state (one per line, last repeats)
    fake_ping = bin_dir / "ping"
    fake_ping.write_text(
        f"""#!/usr/bin/env bash
line="$(head -n 1 "{ping_state}")"
tail -n +2 "{ping_state}" > "{ping_state}.tmp"
if [ -s "{ping_state}.tmp" ]; then
    mv "{ping_state}.tmp" "{ping_state}"
else
    rm -f "{ping_state}.tmp"
fi
exit "${{line:-0}}"
"""
    )
    fake_ping.chmod(fake_ping.stat().st_mode | stat.S_IEXEC)

    # Mock aplay logs invocations
    fake_aplay = bin_dir / "aplay"
    fake_aplay.write_text(
        f"""#!/usr/bin/env bash
if [ "$1" = "-l" ]; then
    exit 0
fi
echo "$@" >> "{aplay_log}"
"""
    )
    fake_aplay.chmod(fake_aplay.stat().st_mode | stat.S_IEXEC)

    env = os.environ.copy()
    env.update(
        {
            "PING_BIN": str(fake_ping),
            "APLAY_BIN": str(fake_aplay),
            "IP_CMD": "true",
            "WIFI_WATCHDOG_LOG": str(log_file),
            "WIFI_WATCHDOG_STATE_FILE": str(state_file),
            "WIFI_WATCHDOG_SLEEP_DOWN": "0",
            "WIFI_WATCHDOG_SLEEP_UP": "0",
            "ERRORS_DIR": str(ERRORS_DIR),
        }
    )

    def run_watchdog():
        res = subprocess.run(["bash", str(WATCHDOG_SCRIPT)], env=env, capture_output=True, text=True)
        assert res.returncode == 0, res.stderr

    # 1. Healthy Wi-Fi -> silent
    ping_state.write_text("0\n")
    run_watchdog()
    assert not aplay_log.exists()
    assert not state_file.exists()

    # 2. Disconnect and still down after wlan0 restart -> plays network_error once
    ping_state.write_text("1\n1\n")
    run_watchdog()
    assert state_file.exists()
    lines = aplay_log.read_text().strip().splitlines()
    assert len(lines) == 1
    assert "network_error.wav" in lines[0]

    # 3. Sustained outage on next cron tick -> does NOT replay network_error
    ping_state.write_text("1\n1\n")
    run_watchdog()
    assert state_file.exists()
    lines = aplay_log.read_text().strip().splitlines()
    assert len(lines) == 1

    # 4. Wi-Fi recovers on next cron tick -> removes state file and plays wifi_restored once
    ping_state.write_text("0\n")
    run_watchdog()
    assert not state_file.exists()
    lines = aplay_log.read_text().strip().splitlines()
    assert len(lines) == 2
    assert "wifi_restored.wav" in lines[1]

    # 5. Next healthy tick -> silent again
    ping_state.write_text("0\n")
    run_watchdog()
    lines = aplay_log.read_text().strip().splitlines()
    assert len(lines) == 2

    # 6. Disconnect that recovers immediately after wlan0 restart -> plays network_error then wifi_restored
    ping_state.write_text("1\n0\n")
    run_watchdog()
    assert not state_file.exists()
    lines = aplay_log.read_text().strip().splitlines()
    assert len(lines) == 4
    assert "network_error.wav" in lines[2]
    assert "wifi_restored.wav" in lines[3]
