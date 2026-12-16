"""Unit tests for record_until_silence in voice_assistant.py."""

import contextlib
import io
import queue
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import sounddevice  # noqa: F401
except (ImportError, OSError):
    _sd_stub = types.ModuleType("sounddevice")
    _sd_stub.InputStream = mock.MagicMock()
    sys.modules["sounddevice"] = _sd_stub

import voice_assistant as va


def _make_chunk(value, length):
    return np.full((length, 1), value, dtype=np.float32)


class FakeInputStream:
    """Minimal sounddevice.InputStream stand-in that feeds queued chunks via callback."""

    def __init__(self, chunks=None, events=None, **kwargs):
        self.kwargs = kwargs
        self.callback = kwargs["callback"]
        self._chunks = list(chunks or [])
        self.events = events if events is not None else []
        self.started = False
        self.stopped = 0
        self.closed = 0

    def start(self):
        self.started = True
        self.events.append("start")
        for chunk in self._chunks:
            self.callback(chunk, len(chunk), None, None)

    def stop(self):
        self.stopped += 1
        self.events.append("stop")

    def close(self):
        self.closed += 1
        self.events.append("close")


class RecordingQueue(queue.Queue):
    """Queue subclass that logs drain calls alongside stream lifecycle events."""

    def __init__(self, events):
        super().__init__()
        self._events = events

    def get_nowait(self):
        self._events.append("drain")
        return super().get_nowait()


class RecordUntilSilenceTests(unittest.TestCase):
    def _run_with_stream(self, chunks, rate=100, stop_check=None,
                         monotonic_values=None, silence_duration=None,
                         max_record_seconds=None, events=None, track_drain=False):
        events = events if events is not None else []
        created_streams = []

        def fake_input_stream(**kwargs):
            stream = FakeInputStream(chunks=chunks, events=events, **kwargs)
            created_streams.append(stream)
            return stream

        time_iter = iter(monotonic_values or [0.0, 0.1, 0.2, 0.3, 0.4, 0.5])

        def fake_monotonic():
            try:
                return next(time_iter)
            except StopIteration:
                return 0.5

        stdout = io.StringIO()
        patches = [
            mock.patch.object(va.sd, "InputStream", side_effect=fake_input_stream),
            mock.patch.object(va.time, "monotonic", side_effect=fake_monotonic),
        ]
        if silence_duration is not None:
            patches.append(mock.patch.object(va, "SILENCE_DURATION", silence_duration))
        if max_record_seconds is not None:
            patches.append(mock.patch.object(va, "MAX_RECORD_SECONDS", max_record_seconds))
        if track_drain:
            patches.append(
                mock.patch.object(va.queue, "Queue", side_effect=lambda: RecordingQueue(events))
            )

        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(stdout))
            audio, actual_rate = va.record_until_silence(0, rate, stop_check=stop_check)

        self.assertEqual(len(created_streams), 1)
        return audio, actual_rate, created_streams[0], stdout.getvalue(), events

    def test_stop_check_exit_drains_remaining_chunks_after_stream_teardown(self):
        c1 = _make_chunk(0.5, 10)
        c2 = _make_chunk(0.25, 10)
        checks = iter([False, True])
        events = []

        audio, rate, stream, output, events = self._run_with_stream(
            chunks=[c1, c2],
            rate=100,
            stop_check=lambda: next(checks),
            monotonic_values=[0.0, 0.1, 0.2],
            events=events,
            track_drain=True,
        )

        self.assertEqual(rate, 100)
        self.assertIn("Stopped.", output)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(events, ["start", "stop", "close", "drain"])
        expected = np.concatenate([c1, c2], axis=0).squeeze()
        np.testing.assert_array_equal(audio, expected)

    def test_silence_duration_exit_trims_trailing_silence(self):
        speech = _make_chunk(0.5, 20)
        silence = _make_chunk(0.0, 30)
        leftover = _make_chunk(0.0, 10)
        events = []

        audio, rate, stream, output, events = self._run_with_stream(
            chunks=[speech, silence, leftover],
            rate=100,
            silence_duration=0.2,
            # start_time=0.0, loop1 check=0.1, loop2 check=0.2,
            # silence_start=0.2, next silent segment check=0.4 (>= 0.2s elapsed)
            monotonic_values=[0.0, 0.1, 0.2, 0.2, 0.4],
            events=events,
            track_drain=True,
        )

        self.assertEqual(rate, 100)
        self.assertIn("Processing...", output)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(events, ["start", "stop", "close", "drain"])
        full = np.concatenate([speech, silence, leftover], axis=0).squeeze()
        trim = int(0.2 * 100)
        np.testing.assert_array_equal(audio, full[:-trim])

    def test_silence_duration_exit_skips_trim_when_audio_not_longer_than_trim(self):
        speech = _make_chunk(0.5, 10)
        silence = _make_chunk(0.0, 20)

        audio, rate, stream, output, _ = self._run_with_stream(
            chunks=[speech, silence],
            rate=100,
            silence_duration=1.5,  # trim = 150 samples, total audio = 30 samples
            monotonic_values=[0.0, 0.1, 0.2, 0.2, 2.0],
        )

        self.assertEqual(rate, 100)
        self.assertIn("Processing...", output)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        expected = np.concatenate([speech, silence], axis=0).squeeze()
        np.testing.assert_array_equal(audio, expected)

    def test_max_record_seconds_exit_returns_untrimmed_audio(self):
        c1 = _make_chunk(0.5, 10)
        c2 = _make_chunk(0.0, 10)
        events = []

        audio, rate, stream, output, events = self._run_with_stream(
            chunks=[c1, c2],
            rate=100,
            max_record_seconds=1.0,
            monotonic_values=[0.0, 0.5, 1.5],
            events=events,
            track_drain=True,
        )

        self.assertEqual(rate, 100)
        self.assertIn("Max duration reached.", output)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(events, ["start", "stop", "close", "drain"])
        expected = np.concatenate([c1, c2], axis=0).squeeze()
        np.testing.assert_array_equal(audio, expected)

    def test_keyboard_interrupt_exit_closes_stream_and_returns_captured_audio(self):
        c1 = _make_chunk(0.5, 10)
        c2 = _make_chunk(0.1, 10)
        calls = 0

        def interrupting_stop_check():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt
            return False

        events = []
        audio, rate, stream, _, events = self._run_with_stream(
            chunks=[c1, c2],
            rate=100,
            stop_check=interrupting_stop_check,
            monotonic_values=[0.0, 0.1, 0.2],
            events=events,
            track_drain=True,
        )

        self.assertEqual(rate, 100)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(events, ["start", "stop", "close", "drain"])
        expected = np.concatenate([c1, c2], axis=0).squeeze()
        np.testing.assert_array_equal(audio, expected)

    def test_empty_frames_on_stop_check_exit(self):
        audio, rate, stream, output, _ = self._run_with_stream(
            chunks=[],
            rate=16000,
            stop_check=lambda: True,
            monotonic_values=[0.0],
        )

        self.assertEqual(rate, 16000)
        self.assertIn("Stopped.", output)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(audio.size, 0)
        self.assertEqual(audio.dtype, np.float32)

    def test_empty_frames_on_max_record_seconds_exit(self):
        audio, rate, stream, output, _ = self._run_with_stream(
            chunks=[],
            rate=16000,
            max_record_seconds=1.0,
            monotonic_values=[0.0, 2.0],
        )

        self.assertEqual(rate, 16000)
        self.assertIn("Max duration reached.", output)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(audio.size, 0)
        self.assertEqual(audio.dtype, np.float32)

    def test_empty_frames_on_keyboard_interrupt_exit(self):
        def raise_interrupt():
            raise KeyboardInterrupt

        audio, rate, stream, _, _ = self._run_with_stream(
            chunks=[],
            rate=16000,
            stop_check=raise_interrupt,
            monotonic_values=[0.0],
        )

        self.assertEqual(rate, 16000)
        self.assertEqual(stream.stopped, 1)
        self.assertEqual(stream.closed, 1)
        self.assertEqual(audio.size, 0)
        self.assertEqual(audio.dtype, np.float32)


if __name__ == "__main__":
    unittest.main()
