"""Tests for async audio cues, PTT hold recording, and thinking playback."""

import importlib
import sys
import threading
import time
import types
import wave
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

VOICE_ASSISTANT_DIR = Path(__file__).resolve().parent.parent
if str(VOICE_ASSISTANT_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_ASSISTANT_DIR))


def _import_voice_assistant():
    """Import voice_assistant with sounddevice stubbed if PortAudio is unavailable."""
    if "sounddevice" not in sys.modules:
        try:
            import sounddevice  # noqa: F401
        except OSError:
            stub = types.ModuleType("sounddevice")
            stub.query_devices = lambda: []
            stub.InputStream = mock.MagicMock()
            sys.modules["sounddevice"] = stub
    if "voice_assistant" in sys.modules:
        return sys.modules["voice_assistant"]
    with mock.patch("subprocess.run", side_effect=FileNotFoundError):
        return importlib.import_module("voice_assistant")


va = _import_voice_assistant()


class FakeProcess:
    """Controllable mock subprocess.Popen for testing interruptible playback."""

    def __init__(self, duration=1.0, on_start=None, on_end=None):
        self._done = threading.Event()
        self.terminated = False
        self.killed = False
        self.returncode = None
        self._duration = duration
        self._on_start = on_start
        self._on_end = on_end
        if on_start:
            on_start()
        self._timer = threading.Timer(duration, self._finish)
        self._timer.daemon = True
        self._timer.start()

    def _finish(self):
        if self.returncode is None:
            self.returncode = 0
            self._done.set()
            if self._on_end:
                self._on_end()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        finished = self._done.wait(timeout=timeout)
        if not finished:
            raise va.subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
        return self.returncode

    def terminate(self):
        self.terminated = True
        self._timer.cancel()
        if self.returncode is None:
            self.returncode = -15
            self._done.set()
            if self._on_end:
                self._on_end()

    def kill(self):
        self.killed = True
        self._timer.cancel()
        if self.returncode is None:
            self.returncode = -9
            self._done.set()
            if self._on_end:
                self._on_end()


class FakeInputStream:
    """Simulates sounddevice.InputStream feeding predetermined chunks via callback."""

    def __init__(self, chunks, chunk_interval=0.01):
        self._chunks = list(chunks)
        self._chunk_interval = chunk_interval
        self.started = False
        self.stopped = False
        self.closed = False
        self._callback = None
        self._thread = None
        self._stop_feeding = threading.Event()

    def bind(self, callback):
        self._callback = callback
        return self

    def start(self):
        self.started = True

        def feed():
            for chunk in self._chunks:
                if self._stop_feeding.is_set():
                    break
                if self._callback:
                    self._callback(chunk, len(chunk), None, None)
                time.sleep(self._chunk_interval)

        self._thread = threading.Thread(target=feed, daemon=True)
        self._thread.start()

    def stop(self):
        self.stopped = True
        self._stop_feeding.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    def close(self):
        self.closed = True


# --- Cue Synthesis Tests ---

def test_synthesize_cues_distinct_valid_mono_wavs(tmp_path):
    """Start, stop, and error chimes produce distinct valid 16-bit mono WAV files."""
    waveforms = {}
    for name in ("start", "stop", "error"):
        wav_path = tmp_path / f"{name}.wav"
        va._synthesize_cue_wav(wav_path, va._CUE_TONES[name], sample_rate=48000, volume=0.35)
        assert wav_path.exists()
        with wave.open(str(wav_path), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 48000
            raw = wf.readframes(wf.getnframes())
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32767.0
            assert samples.size > 1000
            peak = float(np.max(np.abs(samples)))
            assert 0.25 <= peak <= 0.40
            waveforms[name] = samples

    # Error cue is longer than start/stop chimes
    assert waveforms["error"].size > waveforms["start"].size
    assert waveforms["error"].size > waveforms["stop"].size
    # Start and stop waveforms are distinct
    min_len = min(waveforms["start"].size, waveforms["stop"].size)
    assert not np.allclose(waveforms["start"][:min_len], waveforms["stop"][:min_len])


def test_play_cue_disabled_is_noop():
    """Setting AUDIO_CUES_ENABLED=False skips cue playback."""
    with mock.patch.object(va, "AUDIO_CUES_ENABLED", False), \
         mock.patch.object(va, "play_audio_file") as mock_play:
        va.play_cue("start")
        assert va.play_cue_async("stop") is None
        mock_play.assert_not_called()


# --- Thinking Directory Resolution Tests ---

def test_resolve_thinking_dir_uses_bundled_fallback(tmp_path):
    """Falls back to bundled voice-assistant/sounds/thinking/ when THINKING_DIR is empty/missing."""
    missing_dir = tmp_path / "does_not_exist"
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()

    assert va.resolve_thinking_dir(missing_dir) == va.BUNDLED_THINKING_DIR
    assert va.resolve_thinking_dir(empty_dir) == va.BUNDLED_THINKING_DIR
    bundled_wavs = list(va.BUNDLED_THINKING_DIR.glob("*.wav"))
    assert len(bundled_wavs) == 12


def test_resolve_thinking_dir_prefers_valid_custom_dir(tmp_path):
    """Uses custom THINKING_DIR when it contains at least one WAV file."""
    custom_wav = tmp_path / "custom.wav"
    va._synthesize_cue_wav(custom_wav, [(440.0, 0.05)], volume=0.2)
    assert va.resolve_thinking_dir(tmp_path) == tmp_path


# --- Recording & Echo Avoidance & PTT Hold Tests ---

def test_record_plays_start_cue_discards_chime_frames_and_plays_stop_cue():
    """Start cue plays after stream opens, chime frames are discarded, and stop cue plays async."""
    rate = 16000
    events = []
    # First 2 chunks simulate chime echo captured while start cue plays (amplitude 0.9),
    # followed by user speech chunks (amplitude 0.25).
    chime_chunk = np.full((1600, 1), 0.9, dtype=np.float32)
    speech_chunk = np.full((1600, 1), 0.25, dtype=np.float32)
    fake_stream = FakeInputStream([chime_chunk, chime_chunk, speech_chunk, speech_chunk], chunk_interval=0.02)

    stop_flag = threading.Event()

    def fake_play_cue(name):
        events.append(f"cue:{name}:stream_started={fake_stream.started}")
        # Wait long enough for the 2 chime echo chunks to land in the queue
        time.sleep(0.05)

    def fake_play_cue_async(name):
        events.append(f"cue_async:{name}")
        return None

    def make_stream(device, samplerate, channels, dtype, callback):
        return fake_stream.bind(callback)

    # Release button after speech chunks arrive
    timer = threading.Timer(0.12, stop_flag.set)
    timer.start()
    try:
        with mock.patch.object(va.sd, "InputStream", side_effect=make_stream), \
             mock.patch.object(va, "play_cue", side_effect=fake_play_cue), \
             mock.patch.object(va, "play_cue_async", side_effect=fake_play_cue_async):
            audio, out_rate = va.record_until_silence(0, rate, stop_check=stop_flag.is_set)
    finally:
        timer.cancel()

    assert out_rate == rate
    assert fake_stream.stopped and fake_stream.closed
    assert events == ["cue:start:stream_started=True", "cue_async:stop"]
    # Chime echo chunks (0.9) were discarded; only speech chunks (0.25) remain
    assert audio.size > 0
    assert float(np.max(np.abs(audio))) < 0.5


def test_ptt_hold_does_not_auto_stop_on_silence():
    """In PTT hold mode (stop_check provided), mid-sentence silence does not auto-stop recording."""
    rate = 16000
    speech = np.full((1600, 1), 0.2, dtype=np.float32)
    silence = np.zeros((1600, 1), dtype=np.float32)
    # Speech -> 0.25s silence (exceeds patched SILENCE_DURATION=0.1s) -> more speech
    chunks = [speech, silence, silence, silence, silence, speech]
    fake_stream = FakeInputStream(chunks, chunk_interval=0.04)

    released = threading.Event()
    # Release button only after all chunks (including second speech) have arrived
    timer = threading.Timer(0.32, released.set)
    timer.start()

    def make_stream(device, samplerate, channels, dtype, callback):
        return fake_stream.bind(callback)

    try:
        with mock.patch.object(va.sd, "InputStream", side_effect=make_stream), \
             mock.patch.object(va, "SILENCE_DURATION", 0.1), \
             mock.patch.object(va, "play_cue"), \
             mock.patch.object(va, "play_cue_async"):
            audio, _ = va.record_until_silence(0, rate, stop_check=released.is_set)
    finally:
        timer.cancel()

    # Should have kept recording through silence until button release (all 6 chunks)
    assert audio.size >= 5 * 1600


def test_keyboard_mode_keeps_vad_auto_stop():
    """In keyboard mode (stop_check=None), VAD silence auto-stop still triggers."""
    rate = 16000
    speech = np.full((1600, 1), 0.2, dtype=np.float32)
    silence = np.zeros((1600, 1), dtype=np.float32)
    chunks = [speech, speech] + [silence] * 15
    fake_stream = FakeInputStream(chunks, chunk_interval=0.025)

    stop_cues = []

    def make_stream(device, samplerate, channels, dtype, callback):
        return fake_stream.bind(callback)

    with mock.patch.object(va.sd, "InputStream", side_effect=make_stream), \
         mock.patch.object(va, "SILENCE_DURATION", 0.1), \
         mock.patch.object(va, "MAX_RECORD_SECONDS", 5.0), \
         mock.patch.object(va, "play_cue"), \
         mock.patch.object(va, "play_cue_async", side_effect=lambda name: stop_cues.append(name)):
        t0 = time.monotonic()
        audio, _ = va.record_until_silence(0, rate, stop_check=None)
        elapsed = time.monotonic() - t0

    assert elapsed < 1.0  # Stopped by VAD, not MAX_RECORD_SECONDS
    assert audio.size > 0
    assert stop_cues == ["stop"]


# --- ThinkingPlayer Tests ---

def test_thinking_player_skips_on_fast_response():
    """If stop() is called before THINKING_DELAY, no thinking clip plays."""
    started_paths = []
    with mock.patch.object(va, "start_audio_process", side_effect=lambda p: started_paths.append(p)):
        player = va.ThinkingPlayer(delay=0.3)
        assert player.start() is True
        time.sleep(0.05)
        player.stop()

    assert started_paths == []


def test_thinking_player_plays_and_terminates_cleanly_without_overlap():
    """During a slow wait, thinking WAV plays and terminates cleanly before reply acquires _audio_lock."""
    active_count = 0
    max_concurrent = 0
    active_lock = threading.Lock()
    thinking_started = threading.Event()
    created_procs = []

    def fake_start_proc(path):
        nonlocal active_count, max_concurrent

        def on_start():
            nonlocal active_count, max_concurrent
            with active_lock:
                active_count += 1
                max_concurrent = max(max_concurrent, active_count)

        def on_end():
            nonlocal active_count
            with active_lock:
                active_count -= 1

        proc = FakeProcess(duration=5.0, on_start=on_start, on_end=on_end)
        created_procs.append((path, proc))
        thinking_started.set()
        return proc

    with mock.patch.object(va, "start_audio_process", side_effect=fake_start_proc):
        player = va.ThinkingPlayer(delay=0.05)
        assert player.start() is True
        assert thinking_started.wait(timeout=1.0)
        assert len(created_procs) == 1
        assert created_procs[0][0].endswith(".wav")

        # Stop thinking playback — must terminate process and release _audio_lock before returning
        player.stop()
        assert created_procs[0][1].terminated is True
        assert active_count == 0
        # _audio_lock must be immediately acquirable with zero contention
        assert va._audio_lock.acquire(blocking=False) is True
        va._audio_lock.release()
        assert max_concurrent == 1


def test_thinking_player_respects_audio_lock_serialization():
    """ThinkingPlayer waits for _audio_lock to be free and never overlaps existing audio."""
    thinking_started = threading.Event()
    lock_released = threading.Event()
    started_while_locked = False

    def fake_start_proc(path):
        nonlocal started_while_locked
        if not lock_released.is_set():
            started_while_locked = True
        proc = FakeProcess(duration=2.0)
        thinking_started.set()
        return proc

    va._audio_lock.acquire()
    try:
        with mock.patch.object(va, "start_audio_process", side_effect=fake_start_proc):
            player = va.ThinkingPlayer(delay=0.02)
            assert player.start() is True
            # While _audio_lock is held, thinking playback must not start
            assert thinking_started.wait(timeout=0.12) is False
            lock_released.set()
            va._audio_lock.release()
            assert thinking_started.wait(timeout=1.0) is True
            player.stop()
    finally:
        if not lock_released.is_set():
            va._audio_lock.release()

    assert started_while_locked is False


def test_record_max_duration_plays_stop_cue():
    """Hitting MAX_RECORD_SECONDS exits recording cleanly and plays the stop cue."""
    rate = 16000
    speech = np.full((1600, 1), 0.2, dtype=np.float32)
    fake_stream = FakeInputStream([speech] * 20, chunk_interval=0.03)
    stop_cues = []

    def make_stream(device, samplerate, channels, dtype, callback):
        return fake_stream.bind(callback)

    with mock.patch.object(va.sd, "InputStream", side_effect=make_stream), \
         mock.patch.object(va, "MAX_RECORD_SECONDS", 0.12), \
         mock.patch.object(va, "play_cue"), \
         mock.patch.object(va, "play_cue_async", side_effect=lambda name: stop_cues.append(name)):
        audio, _ = va.record_until_silence(0, rate, stop_check=lambda: False)

    assert audio.size > 0
    assert stop_cues == ["stop"]


# --- speak_and_play & handle_turn Integration Tests ---

def test_speak_and_play_stops_thinking_after_first_chunk_synthesis_and_before_playback(tmp_path, monkeypatch):
    """First sentence synthesizes while thinking plays; on_first_chunk_ready fires before playback."""
    monkeypatch.chdir(tmp_path)
    events = []

    def fake_tts(chunk):
        events.append(f"tts:{chunk}")
        time.sleep(0.05)
        return b"fake-mp3"

    def fake_play(path):
        events.append(f"play:{path}")

    def on_ready():
        events.append("stop_thinking")

    with mock.patch.object(va, "tts_chunk", side_effect=fake_tts), \
         mock.patch.object(va, "play_audio_file", side_effect=fake_play):
        va.speak_and_play(
            "This is the first sentence of the reply. And here is the second sentence of the reply!",
            on_first_chunk_ready=on_ready,
        )

    assert events.index("stop_thinking") > events.index("tts:This is the first sentence of the reply.")
    assert events.index("stop_thinking") < events.index("play:response_0.mp3")
    assert "play:response_1.mp3" in events


@pytest.mark.parametrize("case,audio_fn,transcribe_side_effect,llm_side_effect,tts_side_effect", [
    ("empty_audio", lambda: np.array([], dtype=np.float32), None, None, None),
    ("short_audio", lambda: np.full(1600, 0.2, dtype=np.float32), None, None, None),
    ("quiet_audio", lambda: np.full(16000, 0.001, dtype=np.float32), None, None, None),
    ("empty_transcript", lambda: np.full(16000, 0.2, dtype=np.float32), lambda _: "", None, None),
    ("stt_error", lambda: np.full(16000, 0.2, dtype=np.float32), RuntimeError("STT down"), None, None),
    ("llm_error", lambda: np.full(16000, 0.2, dtype=np.float32), lambda _: "Hello flower", RuntimeError("LLM down"), None),
    ("empty_reply", lambda: np.full(16000, 0.2, dtype=np.float32), lambda _: "Hello flower", lambda *a, **kw: "[no response]", None),
    ("tts_error_single", lambda: np.full(16000, 0.2, dtype=np.float32), lambda _: "Hello flower", lambda *a, **kw: "Hi there!", RuntimeError("TTS down")),
    ("tts_error_multi", lambda: np.full(16000, 0.2, dtype=np.float32), lambda _: "Hello flower", lambda *a, **kw: "First sentence that is long enough. Second sentence that is also long enough!", RuntimeError("TTS down")),
])
def test_handle_turn_plays_error_cue_on_all_failure_modes(
    tmp_path, monkeypatch, case, audio_fn, transcribe_side_effect, llm_side_effect, tts_side_effect
):
    """Every early exit or service exception stops thinking playback and plays the error cue."""
    monkeypatch.chdir(tmp_path)
    cues = []

    with mock.patch.object(va, "record_until_silence", return_value=(audio_fn(), 16000)), \
         mock.patch.object(va, "play_cue", side_effect=lambda name: cues.append(name)), \
         mock.patch.object(va, "THINKING_DELAY", 0.01), \
         mock.patch.object(va, "start_audio_process", side_effect=lambda p: FakeProcess(duration=2.0)), \
         mock.patch.object(va, "transcribe", side_effect=transcribe_side_effect), \
         mock.patch.object(va, "ask_picoclaw", side_effect=llm_side_effect), \
         mock.patch.object(va, "tts_chunk", side_effect=tts_side_effect):
        va.handle_turn(0, 16000)

    assert cues == ["error"], f"Expected error cue for {case}, got {cues}"
    # Ensure _audio_lock was cleanly released
    assert va._audio_lock.acquire(blocking=False) is True
    va._audio_lock.release()


def test_handle_turn_full_happy_path_with_thinking_playback(tmp_path, monkeypatch):
    """Normal turn starts thinking during slow cloud calls, stops it before speaking, and plays no error cue."""
    monkeypatch.chdir(tmp_path)
    events = []
    thinking_procs = []

    def fake_start_proc(path):
        events.append(f"start:{Path(path).name}")
        proc = FakeProcess(duration=3.0 if "thinking" in path else 0.02)
        if "thinking" in path:
            thinking_procs.append(proc)
        return proc

    def slow_transcribe(_):
        time.sleep(0.08)
        events.append("stt_done")
        return "What is the weather?"

    def slow_llm(text, session=None):
        time.sleep(0.05)
        events.append("llm_done")
        return "It is sunny and fabulous, just like me!"

    def fake_tts(chunk):
        events.append("tts_done")
        return b"mp3-bytes"

    cues = []
    with mock.patch.object(va, "record_until_silence", return_value=(np.full(16000, 0.2, dtype=np.float32), 16000)), \
         mock.patch.object(va, "play_cue", side_effect=lambda name: cues.append(name)), \
         mock.patch.object(va, "THINKING_DELAY", 0.03), \
         mock.patch.object(va, "start_audio_process", side_effect=fake_start_proc), \
         mock.patch.object(va, "transcribe", side_effect=slow_transcribe), \
         mock.patch.object(va, "ask_picoclaw", side_effect=slow_llm), \
         mock.patch.object(va, "tts_chunk", side_effect=fake_tts):
        va.handle_turn(0, 16000)

    assert cues == []
    assert len(thinking_procs) == 1
    assert thinking_procs[0].terminated is True
    assert any(e.startswith("start:thinking_") for e in events)
    assert "start:response_0.mp3" in events
    assert events.index("tts_done") < events.index("start:response_0.mp3")


def test_tap_gestures_and_indicators_preserved(tmp_path):
    """play_random_sound and play_indicator continue to work cleanly under _audio_lock."""
    played = []
    quip = tmp_path / "quip_1.wav"
    ind = tmp_path / "chatter_on.wav"
    va._synthesize_cue_wav(quip, [(440.0, 0.05)], volume=0.2)
    va._synthesize_cue_wav(ind, [(660.0, 0.05)], volume=0.2)

    with mock.patch.object(va, "play_audio_file", side_effect=lambda p: played.append(Path(p).name)), \
         mock.patch.object(va, "INDICATORS_DIR", tmp_path):
        va.play_random_sound(tmp_path)
        va.play_indicator("chatter_on")

    assert len(played) == 2
    assert played[1] == "chatter_on.wav"
