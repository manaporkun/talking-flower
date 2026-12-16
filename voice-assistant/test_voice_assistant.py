"""Concurrency, temp-file isolation, and idle chatter tests for voice_assistant."""

import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock


def _import_voice_assistant():
    """Import voice_assistant with lightweight stubs when optional deps are absent."""
    for mod_name in ("numpy", "requests", "sounddevice", "dotenv"):
        if mod_name not in sys.modules:
            try:
                __import__(mod_name)
            except ImportError:
                stub = types.ModuleType(mod_name)
                if mod_name == "dotenv":
                    stub.load_dotenv = lambda *args, **kwargs: None
                sys.modules[mod_name] = stub

    voice_dir = str(Path(__file__).resolve().parent)
    if voice_dir not in sys.path:
        sys.path.insert(0, voice_dir)

    import voice_assistant as va

    return va


va = _import_voice_assistant()


class AudioLockScopingTests(unittest.TestCase):
    def test_speak_does_not_hold_lock_during_tts_and_locks_during_playback(self):
        lock_states = {}

        def fake_tts(text):
            lock_states["in_tts"] = va._audio_lock.locked()
            return b"MP3_DATA"

        def fake_play(path):
            lock_states["in_play"] = va._audio_lock.locked()
            self.assertTrue(os.path.exists(path))

        with (
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file", side_effect=fake_play),
        ):
            va.speak("Howdy!")

        self.assertFalse(lock_states["in_tts"])
        self.assertTrue(lock_states["in_play"])
        self.assertFalse(va._audio_lock.locked())

    def test_speak_and_play_single_chunk_does_not_hold_lock_during_tts(self):
        lock_states = {}

        def fake_tts(text):
            lock_states["in_tts"] = va._audio_lock.locked()
            return b"MP3_SINGLE"

        def fake_play(path):
            lock_states["in_play"] = va._audio_lock.locked()
            self.assertTrue(os.path.exists(path))

        with (
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file", side_effect=fake_play),
        ):
            va.speak_and_play("Just one sentence.")

        self.assertFalse(lock_states["in_tts"])
        self.assertTrue(lock_states["in_play"])
        self.assertFalse(va._audio_lock.locked())

    def test_speak_and_play_multi_chunk_does_not_hold_lock_during_tts(self):
        tts_lock_states = []
        play_lock_states = []
        played_contents = []

        def fake_tts(text):
            tts_lock_states.append(va._audio_lock.locked())
            return text.encode("utf-8")

        def fake_play(path):
            play_lock_states.append(va._audio_lock.locked())
            with open(path, "rb") as f:
                played_contents.append(f.read().decode("utf-8"))

        text = (
            "This is the first long sentence so it is not merged with the next one. "
            "This is the second long sentence that should be synthesized separately."
        )

        with (
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file", side_effect=fake_play),
        ):
            va.speak_and_play(text)

        self.assertEqual(len(tts_lock_states), 2)
        self.assertEqual(tts_lock_states, [False, False])
        self.assertEqual(play_lock_states, [True, True])
        self.assertEqual(len(played_contents), 2)
        self.assertIn("first long sentence", played_contents[0])
        self.assertIn("second long sentence", played_contents[1])
        self.assertFalse(va._audio_lock.locked())

    def test_button_sounds_not_blocked_by_background_tts(self):
        in_tts = threading.Event()
        release_tts = threading.Event()
        played = []

        def slow_tts(text):
            in_tts.set()
            release_tts.wait(timeout=5.0)
            return b"SLOW_MP3"

        def fake_play(path):
            played.append(path)

        with tempfile.TemporaryDirectory() as tmp_dir:
            quips_dir = Path(tmp_dir) / "quips"
            indicators_dir = Path(tmp_dir) / "indicators"
            quips_dir.mkdir()
            indicators_dir.mkdir()
            quip_wav = quips_dir / "quip.wav"
            ind_wav = indicators_dir / "chatter_on.wav"
            quip_wav.write_bytes(b"RIFF")
            ind_wav.write_bytes(b"RIFF")

            with (
                mock.patch.object(va, "INDICATORS_DIR", indicators_dir),
                mock.patch.object(va, "tts_chunk", side_effect=slow_tts),
                mock.patch.object(va, "play_audio_file", side_effect=fake_play),
            ):
                bg = threading.Thread(target=va.speak, args=("idle line",))
                bg.start()
                self.assertTrue(in_tts.wait(timeout=2.0))

                t0 = time.perf_counter()
                va.play_random_sound(quips_dir)
                va.play_indicator("chatter_on")
                elapsed_ms = (time.perf_counter() - t0) * 1000.0

                release_tts.set()
                bg.join(timeout=2.0)

        self.assertLess(elapsed_ms, 50.0)
        self.assertEqual(played[0], str(quip_wav))
        self.assertEqual(played[1], str(ind_wav))
        self.assertEqual(len(played), 3)

    def test_speaker_playback_stays_serialized(self):
        active = 0
        max_active = 0
        counter_lock = threading.Lock()
        first_in_play = threading.Event()
        release_first = threading.Event()

        def fake_play(path):
            nonlocal active, max_active
            with counter_lock:
                active += 1
                max_active = max(max_active, active)
                is_first = not first_in_play.is_set()
            if is_first:
                first_in_play.set()
                release_first.wait(timeout=2.0)
            else:
                time.sleep(0.02)
            with counter_lock:
                active -= 1

        with (
            mock.patch.object(va, "tts_chunk", return_value=b"MP3"),
            mock.patch.object(va, "play_audio_file", side_effect=fake_play),
        ):
            t1 = threading.Thread(target=va.speak, args=("one",))
            t2 = threading.Thread(target=va.speak, args=("two",))
            t1.start()
            self.assertTrue(first_in_play.wait(timeout=2.0))
            t2.start()
            time.sleep(0.05)
            release_first.set()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

        self.assertEqual(max_active, 1)


class TempFileIsolationTests(unittest.TestCase):
    def test_concurrent_speak_uses_distinct_temp_paths_and_cleans_up(self):
        recorded_paths = []
        path_lock = threading.Lock()
        both_synthesized = threading.Barrier(2)

        def fake_tts(text):
            both_synthesized.wait(timeout=2.0)
            return text.encode("utf-8")

        def fake_play(path):
            # Simulate ffmpeg fallback creating a sibling .wav file
            wav_path = path.replace(".mp3", ".wav")
            with open(wav_path, "wb") as wf:
                wf.write(b"RIFF")
            with path_lock:
                recorded_paths.append((path, wav_path, os.path.dirname(path)))

        with tempfile.TemporaryDirectory() as cwd_dir:
            orig_cwd = os.getcwd()
            os.chdir(cwd_dir)
            try:
                with (
                    mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
                    mock.patch.object(va, "play_audio_file", side_effect=fake_play),
                ):
                    t1 = threading.Thread(target=va.speak, args=("alpha",))
                    t2 = threading.Thread(target=va.speak, args=("beta",))
                    t1.start()
                    t2.start()
                    t1.join(timeout=2.0)
                    t2.join(timeout=2.0)

                # Nothing written to working directory
                self.assertEqual(os.listdir(cwd_dir), [])
            finally:
                os.chdir(orig_cwd)

        self.assertEqual(len(recorded_paths), 2)
        self.assertNotEqual(recorded_paths[0][0], recorded_paths[1][0])
        self.assertNotEqual(recorded_paths[0][2], recorded_paths[1][2])
        for mp3_path, wav_path, tmp_dir in recorded_paths:
            self.assertFalse(os.path.exists(mp3_path))
            self.assertFalse(os.path.exists(wav_path))
            self.assertFalse(os.path.exists(tmp_dir))

    def test_temp_files_cleaned_up_on_playback_error(self):
        seen_paths = []

        def failing_play(path):
            wav_path = path.replace(".mp3", ".wav")
            with open(wav_path, "wb") as wf:
                wf.write(b"RIFF")
            seen_paths.append((path, wav_path, os.path.dirname(path)))
            raise RuntimeError("audio device failed")

        with (
            mock.patch.object(va, "tts_chunk", return_value=b"MP3"),
            mock.patch.object(va, "play_audio_file", side_effect=failing_play),
        ):
            with self.assertRaises(RuntimeError):
                va.speak("boom")
            with self.assertRaises(RuntimeError):
                va.speak_and_play("single boom.")

        self.assertEqual(len(seen_paths), 2)
        for mp3_path, wav_path, tmp_dir in seen_paths:
            self.assertFalse(os.path.exists(mp3_path))
            self.assertFalse(os.path.exists(wav_path))
            self.assertFalse(os.path.exists(tmp_dir))

    def test_multi_chunk_joins_worker_before_temp_dir_cleanup_on_error(self):
        second_chunk_started = threading.Event()
        release_second_chunk = threading.Event()
        worker_errors = []
        seen_dirs = []
        call_count = 0

        def fake_tts(text):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                second_chunk_started.set()
                release_second_chunk.wait(timeout=2.0)
            return b"MP3"

        def failing_play(path):
            seen_dirs.append(os.path.dirname(path))
            # Wait until worker is inside chunk 2 before failing playback of chunk 1
            self.assertTrue(second_chunk_started.wait(timeout=2.0))
            threading.Timer(0.05, release_second_chunk.set).start()
            raise RuntimeError("playback aborted")

        text = (
            "First sentence long enough to stay in its own chunk for testing. "
            "Second sentence long enough to stay in its own chunk for testing."
        )

        orig_print = print

        def capture_print(*args, **kwargs):
            msg = " ".join(str(a) for a in args)
            if "TTS error" in msg:
                worker_errors.append(msg)
            return orig_print(*args, **kwargs)

        with (
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file", side_effect=failing_play),
            mock.patch("builtins.print", side_effect=capture_print),
        ):
            with self.assertRaises(RuntimeError):
                va.speak_and_play(text)

        self.assertEqual(worker_errors, [])
        self.assertEqual(len(seen_dirs), 1)
        self.assertFalse(os.path.exists(seen_dirs[0]))


class CancelAndIdleChatterTests(unittest.TestCase):
    def test_speak_cancel_check_before_tts(self):
        with (
            mock.patch.object(va, "tts_chunk") as mock_tts,
            mock.patch.object(va, "play_audio_file") as mock_play,
        ):
            va.speak("skip me", cancel_check=lambda: True)

        mock_tts.assert_not_called()
        mock_play.assert_not_called()

    def test_speak_cancel_check_during_tts_skips_playback(self):
        cancelled = False

        def fake_tts(text):
            nonlocal cancelled
            cancelled = True
            return b"MP3"

        with (
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file") as mock_play,
        ):
            va.speak("stale line", cancel_check=lambda: cancelled)

        mock_play.assert_not_called()

    def test_speak_cancel_check_while_waiting_for_audio_lock(self):
        cancelled = threading.Event()
        tts_done = threading.Event()

        def fake_tts(text):
            tts_done.set()
            return b"MP3"

        with (
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file") as mock_play,
        ):
            va._audio_lock.acquire()
            try:
                t = threading.Thread(
                    target=va.speak,
                    args=("queued stale line",),
                    kwargs={"cancel_check": cancelled.is_set},
                )
                t.start()
                self.assertTrue(tts_done.wait(timeout=2.0))
                # Give thread a moment to block waiting on _audio_lock
                time.sleep(0.03)
                cancelled.set()
            finally:
                va._audio_lock.release()
            t.join(timeout=2.0)

        mock_play.assert_not_called()

    def test_idle_chatter_reset_drops_stale_in_flight_line(self):
        in_tts = threading.Event()
        release_tts = threading.Event()
        speak_returned = threading.Event()
        played = []
        tts_calls = 0

        def fake_tts(text):
            nonlocal tts_calls
            tts_calls += 1
            in_tts.set()
            release_tts.wait(timeout=2.0)
            return b"IDLE_MP3"

        def tracked_speak(text, cancel_check=None):
            try:
                va.speak(text, cancel_check=cancel_check)
            finally:
                speak_returned.set()

        # First cycle fires immediately (0s), subsequent cycle waits 60s
        wait_values = iter([0, 60])

        with (
            mock.patch("random.randint", side_effect=lambda a, b: next(wait_values, 60)),
            mock.patch.object(va, "get_idle_line", return_value="Hello there!"),
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file", side_effect=played.append),
        ):
            timer = va.IdleChatterTimer(tracked_speak)
            timer.start()
            self.assertTrue(in_tts.wait(timeout=2.0))

            # User interacts while idle chatter is still synthesizing (do NOT stop yet)
            timer.reset()
            release_tts.set()
            self.assertTrue(speak_returned.wait(timeout=2.0))

            timer.stop()
            timer._thread.join(timeout=2.0)

        self.assertEqual(tts_calls, 1)
        self.assertEqual(played, [])

    def test_idle_chatter_stop_drops_stale_in_flight_line(self):
        in_tts = threading.Event()
        release_tts = threading.Event()
        played = []

        def fake_tts(text):
            in_tts.set()
            release_tts.wait(timeout=2.0)
            return b"IDLE_MP3"

        with (
            mock.patch.object(va, "IDLE_INTERVAL_MIN", 0),
            mock.patch.object(va, "IDLE_INTERVAL_MAX", 0),
            mock.patch.object(va, "get_idle_line", return_value="Still here!"),
            mock.patch.object(va, "tts_chunk", side_effect=fake_tts),
            mock.patch.object(va, "play_audio_file", side_effect=played.append),
        ):
            timer = va.IdleChatterTimer(va.speak)
            timer.start()
            self.assertTrue(in_tts.wait(timeout=2.0))

            timer.stop()
            release_tts.set()
            timer._thread.join(timeout=2.0)

        self.assertEqual(played, [])

    def test_idle_chatter_supports_single_arg_speak_fn(self):
        called = threading.Event()
        received = []

        def custom_speak(text):
            received.append(text)
            called.set()

        with (
            mock.patch.object(va, "IDLE_INTERVAL_MIN", 0),
            mock.patch.object(va, "IDLE_INTERVAL_MAX", 0),
            mock.patch.object(va, "get_idle_line", return_value="Custom line"),
        ):
            timer = va.IdleChatterTimer(custom_speak)
            timer.start()
            self.assertTrue(called.wait(timeout=2.0))
            timer.stop()
            timer._thread.join(timeout=2.0)

        self.assertGreaterEqual(len(received), 1)
        self.assertEqual(received[0], "Custom line")


if __name__ == "__main__":
    unittest.main()
