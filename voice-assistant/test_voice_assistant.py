#!/usr/bin/env python3
"""Tests for cancellable Popen playback controller and threaded turn worker."""

import os
import pty
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

# Ensure voice-assistant directory is importable
VOICE_ASSISTANT_DIR = Path(__file__).resolve().parent
if str(VOICE_ASSISTANT_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_ASSISTANT_DIR))


def _install_stub_deps():
    """Install lightweight stubs for optional Pi/API deps when not present."""
    if "numpy" not in sys.modules:
        np_stub = types.ModuleType("numpy")

        class _FakeArray:
            def __init__(self, data):
                self._data = list(data)
                self.size = len(self._data)
                self.shape = (len(self._data),)

            def __abs__(self):
                return _FakeArray([abs(x) for x in self._data])

            def __iter__(self):
                return iter(self._data)

        np_stub.float32 = float
        np_stub.int16 = int
        np_stub.array = lambda data, dtype=None: _FakeArray(data)
        np_stub.abs = lambda arr: abs(arr)
        np_stub.max = lambda arr: max(arr) if arr.size else 0.0
        np_stub.clip = lambda arr, a, b: arr
        sys.modules["numpy"] = np_stub

    if "requests" not in sys.modules:
        req_stub = types.ModuleType("requests")
        req_stub.post = mock.MagicMock()
        sys.modules["requests"] = req_stub

    if "sounddevice" not in sys.modules:
        sd_stub = types.ModuleType("sounddevice")
        sd_stub.query_devices = lambda: []
        sd_stub.InputStream = mock.MagicMock()
        sys.modules["sounddevice"] = sd_stub

    if "dotenv" not in sys.modules:
        dotenv_stub = types.ModuleType("dotenv")
        dotenv_stub.load_dotenv = lambda *a, **kw: None
        sys.modules["dotenv"] = dotenv_stub


_install_stub_deps()

import voice_assistant as va  # noqa: E402


class _FakeGPIOButton:
    """Thread-safe simulated gpiozero.Button driven by scripted events."""

    def __init__(self):
        self._cond = threading.Condition()
        self._pressed = False
        self._closed = False

    @property
    def is_pressed(self):
        with self._cond:
            return self._pressed

    def press(self):
        with self._cond:
            self._pressed = True
            self._cond.notify_all()

    def release(self):
        with self._cond:
            self._pressed = False
            self._cond.notify_all()

    def abort(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def wait_for_press(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while not self._pressed:
                if self._closed:
                    raise KeyboardInterrupt()
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return False
                    self._cond.wait(timeout=rem)
                else:
                    self._cond.wait(timeout=0.05)
            return True

    def wait_for_release(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while self._pressed:
                if self._closed:
                    raise KeyboardInterrupt()
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return False
                    self._cond.wait(timeout=rem)
                else:
                    self._cond.wait(timeout=0.05)
            return True


def _count_child_zombies():
    """Count zombie child processes belonging to this Python process via /proc."""
    my_pid = str(os.getpid())
    zombies = 0
    proc_root = Path("/proc")
    if not proc_root.exists():
        return 0
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat_text = (entry / "stat").read_text()
        except OSError:
            continue
        # Format: pid (comm) state ppid ...
        rparen = stat_text.rfind(")")
        if rparen == -1:
            continue
        fields = stat_text[rparen + 2:].split()
        if len(fields) >= 2 and fields[0] == "Z" and fields[1] == my_pid:
            zombies += 1
    return zombies


class TestAudioPlayer(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_cwd = os.getcwd()
        os.chdir(self.tmpdir.name)

    def tearDown(self):
        os.chdir(self.orig_cwd)
        self.tmpdir.cleanup()

    def test_stop_terminates_active_process_under_200ms(self):
        player = va.AudioPlayer()
        started = threading.Event()
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            # Replace mpg123 with a real sleeping Python subprocess
            started.set()
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])

        with mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/mpg123" if c == "mpg123" else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):
            t = threading.Thread(target=player.play, args=("reply.mp3",))
            t.start()
            self.assertTrue(started.wait(timeout=2.0))
            time.sleep(0.02)
            self.assertTrue(player.is_playing)

            t0 = time.monotonic()
            was_active = player.stop()
            t.join(timeout=2.0)
            elapsed = time.monotonic() - t0

        self.assertTrue(was_active)
        self.assertFalse(t.is_alive())
        self.assertFalse(player.is_playing)
        self.assertLess(elapsed, 0.2, f"stop() took {elapsed:.3f}s (>= 200ms)")

    def test_stop_escalates_to_sigkill_after_150ms(self):
        player = va.AudioPlayer(kill_timeout=0.15)
        ready_file = Path(self.tmpdir.name) / "ready"
        real_popen = subprocess.Popen

        # Child ignores SIGTERM and touches ready_file once handler is installed
        stub_script = (
            "import signal, time, pathlib; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"pathlib.Path({str(ready_file)!r}).write_text('ok'); "
            "time.sleep(10)"
        )

        def fake_popen(cmd, **kwargs):
            return real_popen([sys.executable, "-c", stub_script])

        with mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/aplay" if c == "aplay" else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):
            t = threading.Thread(target=player.play, args=("reply.wav",))
            t.start()
            deadline = time.monotonic() + 2.0
            while not ready_file.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready_file.exists())

            t0 = time.monotonic()
            player.stop()
            t.join(timeout=2.0)
            elapsed = time.monotonic() - t0

        self.assertFalse(t.is_alive())
        self.assertGreaterEqual(elapsed, 0.14)
        self.assertLess(elapsed, 0.6)
        self.assertEqual(_count_child_zombies(), 0)

    def test_ten_consecutive_interrupts_leave_zero_zombies(self):
        player = va.AudioPlayer()
        real_popen = subprocess.Popen

        # Cycle across all backends: mpg123, ffmpeg+aplay, ffplay, and picoclaw
        for i in range(10):
            if i % 4 == 3:
                # Test ask_picoclaw cancellation
                cancel_ev = threading.Event()
                started = threading.Event()

                def fake_picoclaw_popen(cmd, **kwargs):
                    started.set()
                    return real_popen(
                        [sys.executable, "-c", "import time; time.sleep(10)"],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    )

                with mock.patch.object(va.subprocess, "Popen", side_effect=fake_picoclaw_popen):
                    res = []
                    t = threading.Thread(target=lambda: res.append(va.ask_picoclaw("hi", cancel_event=cancel_ev)))
                    t.start()
                    self.assertTrue(started.wait(timeout=2.0))
                    cancel_ev.set()
                    t.join(timeout=2.0)
                    self.assertFalse(t.is_alive())
                    self.assertEqual(res, [None])
            else:
                backend = ["mpg123", "aplay", "ffplay"][i % 3]
                started = threading.Event()

                def fake_audio_popen(cmd, **kwargs):
                    started.set()
                    return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])

                with mock.patch.object(va.shutil, "which", side_effect=lambda c, b=backend: f"/usr/bin/{b}" if c == b else None), \
                     mock.patch.object(va.subprocess, "Popen", side_effect=fake_audio_popen):
                    ext = ".mp3" if backend in ("mpg123", "ffplay") else ".wav"
                    t = threading.Thread(target=player.play, args=(f"clip_{i}{ext}",))
                    t.start()
                    self.assertTrue(started.wait(timeout=2.0))
                    time.sleep(0.01)
                    player.stop()
                    t.join(timeout=2.0)
                    self.assertFalse(t.is_alive())

        self.assertEqual(_count_child_zombies(), 0)


class TestSpeakCancellationAndCleanup(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_cwd = os.getcwd()
        os.chdir(self.tmpdir.name)

    def tearDown(self):
        os.chdir(self.orig_cwd)
        self.tmpdir.cleanup()

    def test_multi_sentence_interrupt_stops_tts_calls_and_deletes_queued_mp3s(self):
        tts_calls = []
        chunk0_playing = threading.Event()
        chunk1_queued = threading.Event()
        allow_chunk2 = threading.Event()

        def fake_tts(chunk):
            idx = len(tts_calls)
            tts_calls.append(chunk)
            if idx == 1:
                # Signal once second chunk is generated and about to be queued
                chunk1_queued.set()
            elif idx >= 2:
                # Gate later chunks slightly so interrupt lands while chunk 0 plays
                allow_chunk2.wait(timeout=0.5)
            return b"FAKE_MP3_DATA"

        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            chunk0_playing.set()
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])

        long_text = (
            "This is the very first long sentence that will start playing immediately. "
            "This is the second long sentence that gets queued while the first plays. "
            "This is the third long sentence that should never be synthesized after cancel. "
            "This is the fourth long sentence that should also never be synthesized."
        )

        with mock.patch.object(va, "tts_chunk", side_effect=fake_tts), \
             mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/mpg123" if c == "mpg123" else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):
            t = threading.Thread(target=va.speak_and_play, args=(long_text,))
            t.start()

            self.assertTrue(chunk0_playing.wait(timeout=2.0))
            self.assertTrue(chunk1_queued.wait(timeout=2.0))
            time.sleep(0.03)  # Allow response_1.mp3 to be written & queued

            t0 = time.monotonic()
            va.audio_player.stop()
            allow_chunk2.set()
            t.join(timeout=2.0)
            elapsed = time.monotonic() - t0

        self.assertFalse(t.is_alive())
        self.assertLess(elapsed, 0.2, f"Interrupt took {elapsed:.3f}s")
        # Must not have synthesized all 4 sentences
        self.assertLess(len(tts_calls), 4, f"Expected early stop, got {len(tts_calls)} TTS calls")
        # Leftover queued MP3 files must be deleted
        remaining_mp3s = list(Path(self.tmpdir.name).glob("response_*.mp3"))
        self.assertEqual(remaining_mp3s, [], f"Leftover MP3 files not cleaned up: {remaining_mp3s}")
        # _audio_lock must be released
        acquired = va._audio_lock.acquire(blocking=False)
        self.assertTrue(acquired, "_audio_lock was not released after abort")
        if acquired:
            va._audio_lock.release()


class TestIdleChatterAndGpioMode(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_cwd = os.getcwd()
        os.chdir(self.tmpdir.name)

    def tearDown(self):
        os.chdir(self.orig_cwd)
        self.tmpdir.cleanup()

    def test_idle_chatter_reset_and_stop_interrupt_active_speech(self):
        player = va.AudioPlayer()
        playing = threading.Event()
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            playing.set()
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])

        def fake_speak(line):
            with va._audio_lock:
                ev = player.begin_utterance()
                try:
                    player.play("idle.mp3", cancel_event=ev)
                finally:
                    player.end_utterance(ev)

        with mock.patch.object(va, "IDLE_INTERVAL_MIN", 0), \
             mock.patch.object(va, "IDLE_INTERVAL_MAX", 0), \
             mock.patch.object(va, "get_idle_line", return_value="Bored flower."), \
             mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/mpg123" if c == "mpg123" else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):
            timer = va.IdleChatterTimer(fake_speak, player=player)
            timer.start()
            self.assertTrue(playing.wait(timeout=2.0))
            time.sleep(0.02)
            self.assertTrue(timer.is_speaking)

            t0 = time.monotonic()
            timer.stop()
            # Wait for _audio_lock to become immediately available
            acquired = va._audio_lock.acquire(timeout=0.3)
            elapsed = time.monotonic() - t0
            self.assertTrue(acquired, "_audio_lock stayed blocked after IdleChatterTimer.stop()")
            va._audio_lock.release()
            self.assertLess(elapsed, 0.2)

    def test_gpio_single_tap_stops_reply_without_quip_and_hold_barges_in(self):
        fake_button = _FakeGPIOButton()
        gpiozero_stub = types.ModuleType("gpiozero")
        gpiozero_stub.Button = lambda *a, **kw: fake_button

        quips_played = []
        record_calls = []
        concurrent_mics = []
        active_mics = 0
        mic_count_lock = threading.Lock()
        reply_playing = threading.Event()
        second_record_started = threading.Event()
        real_popen = subprocess.Popen

        def fake_record(dev_idx, rate, stop_check=None):
            nonlocal active_mics
            with mic_count_lock:
                active_mics += 1
                concurrent_mics.append(active_mics)
            try:
                call_num = len(record_calls) + 1
                record_calls.append(call_num)
                if call_num == 2:
                    second_record_started.set()
                while stop_check and not stop_check():
                    time.sleep(0.01)
                return va.np.array([0.5] * 16000, dtype=va.np.float32), 16000
            finally:
                with mic_count_lock:
                    active_mics -= 1

        def fake_popen(cmd, **kwargs):
            reply_playing.set()
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])

        with mock.patch.dict(sys.modules, {"gpiozero": gpiozero_stub}), \
             mock.patch.object(va, "IDLE_CHATTER", False), \
             mock.patch.object(va, "STARTUP_MESSAGE", ""), \
             mock.patch.object(va, "get_time_greeting", return_value=None), \
             mock.patch.object(va, "HOLD_THRESHOLD", 0.08), \
             mock.patch.object(va, "TAP_WINDOW", 0.08), \
             mock.patch.object(va, "record_until_silence", side_effect=fake_record), \
             mock.patch.object(va, "save_wav"), \
             mock.patch.object(va, "transcribe", return_value="tell me a story"), \
             mock.patch.object(va, "ask_picoclaw", return_value="Sentence one is fairly long here. Sentence two is also fairly long here."), \
             mock.patch.object(va, "tts_chunk", return_value=b"MP3"), \
             mock.patch.object(va, "play_random_sound", side_effect=lambda d: quips_played.append(d)), \
             mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/mpg123" if c == "mpg123" else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):

            gpio_thread = threading.Thread(target=va.run_gpio_mode, args=(0, 16000))
            gpio_thread.start()
            time.sleep(0.05)

            # 1) Hold to start first turn, then release to trigger reply playback
            fake_button.press()
            time.sleep(0.12)
            fake_button.release()
            self.assertTrue(reply_playing.wait(timeout=2.0))
            time.sleep(0.02)

            # 2) Single tap during playback -> must stop audio in < 200ms and NOT play quip
            t0 = time.monotonic()
            fake_button.press()
            time.sleep(0.02)
            fake_button.release()
            deadline = time.monotonic() + 0.5
            while va.audio_player.is_playing and time.monotonic() < deadline:
                time.sleep(0.005)
            stop_elapsed = time.monotonic() - t0
            self.assertFalse(va.audio_player.is_playing)
            self.assertLess(stop_elapsed, 0.2)

            # Wait past TAP_WINDOW so single-tap handling finishes
            time.sleep(0.15)
            self.assertEqual(quips_played, [], "Single tap during speech must not play a quip")

            # 3) Start another reply, then barge-in with a hold during playback
            reply_playing.clear()
            fake_button.press()
            time.sleep(0.12)
            fake_button.release()
            self.assertTrue(second_record_started.wait(timeout=2.0))
            self.assertTrue(reply_playing.wait(timeout=2.0))
            time.sleep(0.02)

            # Barge-in hold while reply 2 is playing
            fake_button.press()
            time.sleep(0.12)  # past HOLD_THRESHOLD -> starts recording #3
            fake_button.release()
            time.sleep(0.1)

            fake_button.abort()
            gpio_thread.join(timeout=2.0)

        self.assertFalse(gpio_thread.is_alive())
        self.assertGreaterEqual(len(record_calls), 3)
        self.assertEqual(max(concurrent_mics), 1, "Concurrent mic streams were opened!")

    def test_gpio_double_tap_during_idle_chatter_plays_chatter_off_immediately(self):
        fake_button = _FakeGPIOButton()
        gpiozero_stub = types.ModuleType("gpiozero")
        gpiozero_stub.Button = lambda *a, **kw: fake_button

        idle_playing = threading.Event()
        indicators_played = []
        indicator_time = []
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            idle_playing.set()
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])

        def fake_play_indicator(name):
            # Acquire _audio_lock just like real play_indicator to verify no contention
            with va._audio_lock:
                indicators_played.append(name)
                indicator_time.append(time.monotonic())

        with mock.patch.dict(sys.modules, {"gpiozero": gpiozero_stub}), \
             mock.patch.object(va, "IDLE_CHATTER", True), \
             mock.patch.object(va, "IDLE_INTERVAL_MIN", 0), \
             mock.patch.object(va, "IDLE_INTERVAL_MAX", 0), \
             mock.patch.object(va, "STARTUP_MESSAGE", ""), \
             mock.patch.object(va, "get_time_greeting", return_value=None), \
             mock.patch.object(va, "get_idle_line", return_value="Hello there!"), \
             mock.patch.object(va, "HOLD_THRESHOLD", 0.08), \
             mock.patch.object(va, "TAP_WINDOW", 0.12), \
             mock.patch.object(va, "tts_chunk", return_value=b"MP3"), \
             mock.patch.object(va, "play_indicator", side_effect=fake_play_indicator), \
             mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/mpg123" if c == "mpg123" else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):

            gpio_thread = threading.Thread(target=va.run_gpio_mode, args=(0, 16000))
            gpio_thread.start()
            self.assertTrue(idle_playing.wait(timeout=2.0))
            time.sleep(0.02)

            # Double tap while idle chatter is speaking
            t_start = time.monotonic()
            fake_button.press()
            time.sleep(0.02)
            fake_button.release()
            time.sleep(0.02)
            fake_button.press()
            time.sleep(0.02)
            fake_button.release()

            deadline = time.monotonic() + 1.0
            while not indicators_played and time.monotonic() < deadline:
                time.sleep(0.01)

            fake_button.abort()
            gpio_thread.join(timeout=2.0)

        self.assertEqual(indicators_played, ["chatter_off"])
        # Total time includes TAP_WINDOW (0.12s) + two brief taps, no 10s _audio_lock stall
        self.assertLess(indicator_time[0] - t_start, 0.5)


class TestKeyboardMode(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_cwd = os.getcwd()
        os.chdir(self.tmpdir.name)

    def tearDown(self):
        os.chdir(self.orig_cwd)
        self.tmpdir.cleanup()

    def test_space_cancels_playback_and_q_exits_restoring_terminal(self):
        master_fd, slave_fd = pty.openpty()
        orig_attrs = termios.tcgetattr(slave_fd)
        slave_file = os.fdopen(slave_fd, "r", buffering=1)

        reply_playing = threading.Event()
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            reply_playing.set()
            return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])

        def fake_record(dev_idx, rate, stop_check=None):
            return va.np.array([0.5] * 16000, dtype=va.np.float32), 16000

        try:
            with mock.patch.object(sys, "stdin", slave_file), \
                 mock.patch.object(va, "IDLE_CHATTER", False), \
                 mock.patch.object(va, "STARTUP_MESSAGE", ""), \
                 mock.patch.object(va, "get_time_greeting", return_value=None), \
                 mock.patch.object(va, "record_until_silence", side_effect=fake_record), \
                 mock.patch.object(va, "save_wav"), \
                 mock.patch.object(va, "transcribe", return_value="hello"), \
                 mock.patch.object(va, "ask_picoclaw", return_value="Hello human!"), \
                 mock.patch.object(va, "tts_chunk", return_value=b"MP3"), \
                 mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/mpg123" if c == "mpg123" else None), \
                 mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):

                kb_thread = threading.Thread(target=va.run_keyboard_mode, args=(0, 16000))
                kb_thread.start()
                time.sleep(0.05)

                # Press Space to start a turn
                os.write(master_fd, b" ")
                self.assertTrue(reply_playing.wait(timeout=2.0))
                time.sleep(0.02)
                self.assertTrue(va.audio_player.is_playing)

                # Press Space during active playback -> cancels immediately
                t0 = time.monotonic()
                os.write(master_fd, b" ")
                deadline = time.monotonic() + 0.5
                while va.audio_player.is_playing and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertFalse(va.audio_player.is_playing)
                self.assertLess(time.monotonic() - t0, 0.2)

                # Start a second turn, then press 'q' during playback -> stops and exits cleanly
                reply_playing.clear()
                os.write(master_fd, b" ")
                self.assertTrue(reply_playing.wait(timeout=2.0))
                time.sleep(0.02)

                t1 = time.monotonic()
                os.write(master_fd, b"q")
                kb_thread.join(timeout=2.0)
                exit_elapsed = time.monotonic() - t1

            self.assertFalse(kb_thread.is_alive())
            self.assertFalse(va.audio_player.is_playing)
            self.assertLess(exit_elapsed, 0.3)

            # Terminal settings must be restored
            restored_attrs = termios.tcgetattr(slave_file.fileno())
            self.assertEqual(restored_attrs, orig_attrs)
        finally:
            slave_file.close()
            os.close(master_fd)


class TestRegressionAndEdgeCases(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.orig_cwd = os.getcwd()
        os.chdir(self.tmpdir.name)

    def tearDown(self):
        os.chdir(self.orig_cwd)
        self.tmpdir.cleanup()

    def test_ask_picoclaw_normal_response_parsing(self):
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            return real_popen(
                [sys.executable, "-c", "print('\\U0001f99e Howdy! I am Flowey.')"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )

        with mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):
            reply = va.ask_picoclaw("hi")
        self.assertEqual(reply, "Howdy! I am Flowey.")

    def test_alsa_output_device_preserved_and_ffmpeg_cancel_cleans_wav(self):
        player = va.AudioPlayer()
        seen_cmds = []
        started = threading.Event()
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            seen_cmds.append(cmd)
            if cmd[0] == "ffmpeg":
                Path(cmd[-1]).write_bytes(b"PARTIAL_WAV")
                started.set()
                return real_popen([sys.executable, "-c", "import time; time.sleep(10)"])
            return real_popen([sys.executable, "-c", "pass"])

        with mock.patch.object(va, "OUTPUT_DEVICE", "speaker"), \
             mock.patch.object(va.shutil, "which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("aplay", "ffmpeg") else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):
            t = threading.Thread(target=player.play, args=("clip.mp3",))
            t.start()
            self.assertTrue(started.wait(timeout=2.0))
            time.sleep(0.02)
            player.stop()
            t.join(timeout=2.0)

        self.assertFalse(t.is_alive())
        # Should have invoked ffmpeg and NOT proceeded to aplay after cancel
        self.assertEqual(len(seen_cmds), 1)
        self.assertEqual(seen_cmds[0][0], "ffmpeg")
        self.assertFalse(Path("clip.wav").exists())

        # Normal aplay preserves -D OUTPUT_DEVICE
        seen_cmds.clear()
        with mock.patch.object(va, "OUTPUT_DEVICE", "speaker"), \
             mock.patch.object(va.shutil, "which", side_effect=lambda c: "/usr/bin/aplay" if c == "aplay" else None), \
             mock.patch.object(va.subprocess, "Popen", side_effect=fake_popen):
            ok = player.play("clip.wav")
        self.assertTrue(ok)
        self.assertEqual(seen_cmds[0], ["aplay", "-D", "speaker", "clip.wav"])

    def test_rapid_double_hold_serializes_microphone_access(self):
        worker = va.TurnWorker(va.AudioPlayer())
        active_mics = 0
        max_concurrent = 0
        lock = threading.Lock()
        first_entered = threading.Event()

        def fake_record(dev_idx, rate, stop_check=None):
            nonlocal active_mics, max_concurrent
            with lock:
                active_mics += 1
                max_concurrent = max(max_concurrent, active_mics)
            first_entered.set()
            try:
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if stop_check and stop_check():
                        break
                    time.sleep(0.01)
                return va.np.array([], dtype=va.np.float32), 16000
            finally:
                with lock:
                    active_mics -= 1

        with mock.patch.object(va, "record_until_silence", side_effect=fake_record):
            t1 = worker.start(0, 16000)
            self.assertTrue(first_entered.wait(timeout=2.0))
            # Immediately start a second turn while first is recording
            t2 = worker.start(0, 16000)
            worker.cancel()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

        self.assertEqual(max_concurrent, 1)


if __name__ == "__main__":
    unittest.main()
