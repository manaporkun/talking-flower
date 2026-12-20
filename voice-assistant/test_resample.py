"""Unit and memory-regression tests for voice_assistant.resample."""

import gc
import importlib.util
import sys
import tracemalloc
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np


def _load_voice_assistant():
    """Import voice_assistant without requiring PortAudio or optional deps."""
    stubs = {
        "requests": types.ModuleType("requests"),
        "sounddevice": types.ModuleType("sounddevice"),
        "dotenv": types.ModuleType("dotenv"),
    }
    stubs["dotenv"].load_dotenv = lambda *args, **kwargs: False

    module_path = Path(__file__).resolve().parent / "voice_assistant.py"
    spec = importlib.util.spec_from_file_location("voice_assistant_under_test", module_path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs), mock.patch(
        "subprocess.run", side_effect=FileNotFoundError("aplay unavailable in tests")
    ):
        spec.loader.exec_module(module)
    return module


_VA = _load_voice_assistant()
resample = _VA.resample


def _reference_resample(audio, src_rate, dst_rate):
    if src_rate == dst_rate or audio.size == 0:
        return audio
    duration = audio.shape[0] / float(src_rate)
    dst_len = max(1, int(round(duration * dst_rate)))
    src_x = np.linspace(0, duration, num=audio.shape[0], endpoint=False)
    dst_x = np.linspace(0, duration, num=dst_len, endpoint=False)
    return np.interp(dst_x, src_x, audio).astype(np.float32)


class TestResample(unittest.TestCase):
    DST_RATE = 16000
    TEST_RATES = (48000, 44100, 32000, 8000)

    def test_empty_and_same_rate_passthrough(self):
        empty = np.array([], dtype=np.float32)
        for rate in self.TEST_RATES:
            out = resample(empty, rate, self.DST_RATE)
            self.assertIs(out, empty)
            self.assertEqual(out.dtype, np.float32)
            self.assertEqual(out.shape, (0,))

        same = np.array([0.1, -0.2, 0.3], dtype=np.float32)
        out_same = resample(same, self.DST_RATE, self.DST_RATE)
        self.assertIs(out_same, same)

    def test_matches_reference_across_rates_and_lengths(self):
        rng = np.random.default_rng(12345)
        for src_rate in self.TEST_RATES:
            lengths = (
                0,
                1,
                3,
                7,
                13,
                101,
                src_rate * 30,
                src_rate * 30 + 1,
            )
            for n_src in lengths:
                with self.subTest(src_rate=src_rate, n_src=n_src):
                    audio = rng.uniform(-1.0, 1.0, size=n_src).astype(np.float32)
                    expected = _reference_resample(audio, src_rate, self.DST_RATE)
                    actual = resample(audio, src_rate, self.DST_RATE)

                    self.assertEqual(actual.shape, expected.shape)
                    self.assertEqual(actual.dtype, np.float32)
                    if n_src > 0:
                        self.assertTrue(actual.flags["C_CONTIGUOUS"])
                    np.testing.assert_allclose(actual, expected, atol=1e-5, rtol=0.0)

    def test_integer_decimation_does_not_pin_source_buffer(self):
        audio = np.linspace(-1.0, 1.0, num=48000 * 30, dtype=np.float32)
        out = resample(audio, 48000, self.DST_RATE)
        self.assertEqual(out.shape, (self.DST_RATE * 30,))
        self.assertEqual(out.dtype, np.float32)
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        self.assertFalse(np.shares_memory(out, audio))

    def test_tracemalloc_peak_memory_regression(self):
        max_peak_mib = 3.0
        for src_rate in (48000, 44100):
            with self.subTest(src_rate=src_rate):
                audio = np.linspace(-1.0, 1.0, num=src_rate * 30, dtype=np.float32)
                gc.collect()
                tracemalloc.start()
                try:
                    out = resample(audio, src_rate, self.DST_RATE)
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                peak_mib = peak / (1024 * 1024)
                self.assertEqual(out.shape, (self.DST_RATE * 30,))
                self.assertEqual(out.dtype, np.float32)
                self.assertLessEqual(
                    peak_mib,
                    max_peak_mib,
                    f"Peak allocation {peak_mib:.2f} MiB exceeded {max_peak_mib:.2f} MiB",
                )
                del out, audio
                gc.collect()


if __name__ == "__main__":
    unittest.main()
