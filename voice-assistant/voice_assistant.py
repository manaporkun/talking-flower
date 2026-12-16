#!/usr/bin/env python3
"""Talking Flower Voice Assistant — press a button, talk, get a response."""

import os
import queue
import random
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import requests
import sounddevice as sd
from dotenv import load_dotenv

load_dotenv()

# --- Config ---

ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "")
ELEVENLABS_MODEL_ID = os.getenv("ELEVENLABS_MODEL_ID", "eleven_v3")
ELEVENLABS_STT_MODEL = os.getenv("ELEVENLABS_STT_MODEL", "scribe_v1")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_TRANSCRIBE_MODEL = os.getenv("OPENAI_TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
OPENAI_TRANSCRIBE_LANGUAGE = os.getenv("OPENAI_TRANSCRIBE_LANGUAGE", "en")

STT_PROVIDER = os.getenv("STT_PROVIDER", "elevenlabs")
SAMPLE_RATE = int(os.getenv("SAMPLE_RATE", "16000"))
INPUT_DEVICE_HINT = os.getenv("INPUT_DEVICE_HINT", "USB")
OUTPUT_DEVICE_HINT = os.getenv("OUTPUT_DEVICE_HINT", "USB")

PICOCLAW_BIN = os.getenv("PICOCLAW_BIN", os.path.expanduser("~/picoclaw"))
PICOCLAW_MODEL = os.getenv("PICOCLAW_MODEL", "kimi-turbo")
PICOCLAW_SESSION = os.getenv("PICOCLAW_SESSION", "voice:assistant")

SILENCE_THRESHOLD = float(os.getenv("SILENCE_THRESHOLD", "0.015"))
SILENCE_DURATION = float(os.getenv("SILENCE_DURATION", "1.5"))
MIN_SPEECH_DURATION = float(os.getenv("MIN_SPEECH_DURATION", "0.5"))
MAX_RECORD_SECONDS = float(os.getenv("MAX_RECORD_SECONDS", "30"))

GPIO_BUTTON_PIN = int(os.getenv("GPIO_BUTTON_PIN", "17"))
INPUT_MODE = os.getenv("INPUT_MODE", "auto")  # "gpio", "keyboard", or "auto"
STARTUP_MESSAGE = os.getenv("STARTUP_MESSAGE", "")
IDLE_CHATTER = os.getenv("IDLE_CHATTER", "1").lower() not in ("0", "false", "no", "off")
IDLE_INTERVAL_MIN = int(os.getenv("IDLE_INTERVAL_MIN", "5"))
IDLE_INTERVAL_MAX = int(os.getenv("IDLE_INTERVAL_MAX", "15"))

HOLD_THRESHOLD = float(os.getenv("HOLD_THRESHOLD", "0.3"))
TAP_WINDOW = float(os.getenv("TAP_WINDOW", "0.4"))
QUIPS_DIR = Path(os.getenv("QUIPS_DIR", str(Path.home() / ".picoclaw/workspace/skills/flowey-telegram-voice/quips_wav")))
INDICATORS_DIR = Path(os.getenv("INDICATORS_DIR", str(Path.home() / ".picoclaw/workspace/skills/flowey-telegram-voice/indicators_wav")))

INPUT_FALLBACK_RATES = [16000, 48000, 44100, 32000, 8000]

# Serializes all audio output so idle chatter, quips, indicators, and replies
# never overlap or trigger concurrent ElevenLabs calls.
_audio_lock = threading.Lock()
# Serializes USB microphone access so rapid double-holds never open two
# concurrent sounddevice.InputStream instances.
_mic_lock = threading.Lock()

PROCESS_KILL_TIMEOUT = 0.15


def _safe_remove(path):
    """Delete a temporary file if it exists, ignoring missing-file errors."""
    try:
        os.remove(path)
    except OSError:
        pass


def _terminate_process(proc, timeout=PROCESS_KILL_TIMEOUT):
    """Terminate a Popen child with SIGTERM, escalating to SIGKILL after timeout, and reap it."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                proc.wait()
        else:
            proc.wait()
    except OSError:
        pass


# --- Config validation ---

def validate_config():
    """Fail fast on missing/invalid config rather than mid-conversation."""
    errors = []
    if not ELEVENLABS_API_KEY:
        errors.append("ELEVENLABS_API_KEY is not set")
    if not ELEVENLABS_VOICE_ID:
        errors.append("ELEVENLABS_VOICE_ID is not set")
    if STT_PROVIDER not in ("elevenlabs", "openai"):
        errors.append(f"STT_PROVIDER must be 'elevenlabs' or 'openai', got {STT_PROVIDER!r}")
    if STT_PROVIDER == "openai" and not OPENAI_API_KEY:
        errors.append("STT_PROVIDER=openai but OPENAI_API_KEY is not set")
    if errors:
        print("Configuration errors:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)


# --- Audio Device Detection ---

def find_alsa_device_by_hint(hint, cmd="aplay"):
    """Find ALSA plughw device string by name hint. Survives reboots."""
    try:
        result = subprocess.run([cmd, "-l"], capture_output=True, text=True)
        for line in result.stdout.split("\n"):
            if "card" in line and hint.lower() in line.lower():
                card = line.split("card ")[1].split(":")[0].strip()
                device = line.split("device ")[1].split(":")[0].strip()
                return f"plughw:{card},{device}"
    except Exception as e:
        print(f"ALSA device probe failed ({cmd}): {e}", file=sys.stderr)
    return None


def resolve_output_device():
    """Find the ALSA output device by hint, falling back to default."""
    dev = find_alsa_device_by_hint(OUTPUT_DEVICE_HINT, cmd="aplay")
    if dev:
        return dev
    return os.getenv("OUTPUT_DEVICE", "default")


def resolve_input_device():
    """Find sounddevice input index by hint."""
    devices = sd.query_devices()
    needle = INPUT_DEVICE_HINT.lower()
    for i, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) > 0 and needle in dev["name"].lower():
            return i, dev["name"]
    for i, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) > 0:
            return i, dev["name"]
    raise RuntimeError("No input audio device found")


def find_working_rate(device_idx):
    for rate in INPUT_FALLBACK_RATES:
        try:
            test = sd.InputStream(device=device_idx, samplerate=rate,
                                  channels=1, dtype="float32")
            test.close()
            return rate
        except Exception:
            continue
    raise RuntimeError("No supported sample rate found")


OUTPUT_DEVICE = resolve_output_device()


# --- Recording ---

def record_until_silence(device_idx, rate, stop_check=None):
    """Record audio. Stop on silence after speech, or when stop_check() is true."""
    q = queue.Queue()
    frames = []
    speech_detected = False
    silence_start = None

    def callback(indata, frame_count, time_info, status):
        q.put(indata.copy())

    stream = sd.InputStream(device=device_idx, samplerate=rate,
                            channels=1, dtype="float32", callback=callback)
    stream.start()

    start_time = time.monotonic()
    chunk_samples = int(rate * 0.1)
    buf = np.array([], dtype=np.float32)

    try:
        while True:
            if stop_check and stop_check():
                print("\r\033[K Stopped.", flush=True)
                while not q.empty():
                    frames.append(q.get_nowait())
                stream.stop()
                stream.close()
                if not frames:
                    return np.array([], dtype=np.float32), rate
                return np.concatenate(frames, axis=0).squeeze(), rate

            if time.monotonic() - start_time > MAX_RECORD_SECONDS:
                print("\r\033[K Max duration reached.", flush=True)
                break

            try:
                chunk = q.get(timeout=0.05)
                frames.append(chunk)
                buf = np.concatenate([buf, chunk.squeeze()])
            except queue.Empty:
                continue

            while buf.size >= chunk_samples:
                segment = buf[:chunk_samples]
                buf = buf[chunk_samples:]
                rms = float(np.sqrt(np.mean(np.square(segment))))

                if rms > SILENCE_THRESHOLD:
                    speech_detected = True
                    silence_start = None
                    bar = "#" * min(40, int(rms * 400))
                    print(f"\r\033[K [{bar:<40}]", end="", flush=True)
                elif speech_detected:
                    if silence_start is None:
                        silence_start = time.monotonic()
                    elif time.monotonic() - silence_start >= SILENCE_DURATION:
                        print("\r\033[K Processing...", flush=True)
                        while not q.empty():
                            frames.append(q.get_nowait())
                        stream.stop()
                        stream.close()
                        if not frames:
                            return np.array([], dtype=np.float32), rate
                        audio = np.concatenate(frames, axis=0).squeeze()
                        trim = int(SILENCE_DURATION * rate)
                        if audio.size > trim:
                            audio = audio[:-trim]
                        return audio, rate
                else:
                    print("\r\033[K Listening...", end="", flush=True)

    except KeyboardInterrupt:
        pass

    stream.stop()
    stream.close()
    while not q.empty():
        frames.append(q.get_nowait())
    if not frames:
        return np.array([], dtype=np.float32), rate
    return np.concatenate(frames, axis=0).squeeze(), rate


# --- Audio Helpers ---

def resample(audio, src_rate, dst_rate):
    if src_rate == dst_rate or audio.size == 0:
        return audio
    duration = audio.shape[0] / float(src_rate)
    dst_len = max(1, int(round(duration * dst_rate)))
    src_x = np.linspace(0, duration, num=audio.shape[0], endpoint=False)
    dst_x = np.linspace(0, duration, num=dst_len, endpoint=False)
    return np.interp(dst_x, src_x, audio).astype(np.float32)


def save_wav(path, audio, rate):
    audio16 = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(audio16.tobytes())


# --- STT ---

def transcribe_elevenlabs(wav_path):
    with open(wav_path, "rb") as f:
        r = requests.post(
            "https://api.elevenlabs.io/v1/speech-to-text",
            headers={"xi-api-key": ELEVENLABS_API_KEY},
            files={"file": (Path(wav_path).name, f, "audio/wav")},
            data={"model_id": ELEVENLABS_STT_MODEL, "language_code": "en"},
            timeout=120,
        )
    if not r.ok:
        raise RuntimeError(f"ElevenLabs STT: {r.status_code} {r.text}")
    return r.json().get("text", "").strip()


def transcribe_openai(wav_path):
    with open(wav_path, "rb") as f:
        data = {"model": OPENAI_TRANSCRIBE_MODEL}
        if OPENAI_TRANSCRIBE_LANGUAGE:
            data["language"] = OPENAI_TRANSCRIBE_LANGUAGE
        r = requests.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
            files={"file": (Path(wav_path).name, f, "audio/wav")},
            data=data, timeout=120,
        )
    if not r.ok:
        raise RuntimeError(f"OpenAI STT: {r.status_code} {r.text}")
    return r.json().get("text", "").strip()


def transcribe(wav_path):
    if STT_PROVIDER == "elevenlabs":
        return transcribe_elevenlabs(wav_path)
    return transcribe_openai(wav_path)


# --- LLM ---

def ask_picoclaw(message, session=None, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        return None

    proc = subprocess.Popen(
        [PICOCLAW_BIN, "agent", "-m", message,
         "--model", PICOCLAW_MODEL, "-s", session or PICOCLAW_SESSION],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.monotonic() + 120
    stdout = ""
    stderr = ""
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                _terminate_process(proc)
                try:
                    proc.communicate(timeout=0.1)
                except Exception:
                    pass
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_process(proc)
                try:
                    proc.communicate(timeout=0.1)
                except Exception:
                    pass
                raise subprocess.TimeoutExpired(proc.args, 120)
            try:
                stdout, stderr = proc.communicate(timeout=min(0.05, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if proc.poll() is None:
            _terminate_process(proc)
        else:
            proc.wait()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    if proc.returncode != 0:
        err = (stderr or stdout).strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"picoclaw failed: {err}")
    output = stdout + stderr
    lines = output.split("\n")
    collecting = False
    response_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("\U0001f99e"):
            collecting = True
            first = stripped.lstrip("\U0001f99e").strip()
            if first:
                response_lines.append(first)
            continue
        if collecting:
            response_lines.append(line)
    if response_lines:
        return "\n".join(response_lines).strip()
    for line in lines:
        if "Response:" in line:
            idx = line.index("Response:") + len("Response:")
            return line[idx:].strip()
    return output.strip().split("\n")[-1] if output.strip() else "[no response]"


# --- TTS ---

def split_sentences(text):
    parts = re.split(r'(?<=[.!?])\s+', text.strip())
    chunks = []
    for part in parts:
        clean = re.sub(r'\*\*|__|\*|_|#{1,6}\s*|`{1,3}', '', part.strip())
        clean = re.sub(r'^\s*[-*]\s+', '', clean).strip()
        if not clean:
            continue
        if chunks and len(chunks[-1]) < 40:
            chunks[-1] += " " + clean
        else:
            chunks.append(clean)
    return chunks if chunks else [text.strip()]


def tts_chunk(text):
    r = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVENLABS_VOICE_ID}",
        headers={
            "xi-api-key": ELEVENLABS_API_KEY,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
        json={
            "text": text,
            "model_id": ELEVENLABS_MODEL_ID,
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
        },
        timeout=120,
    )
    if not r.ok:
        raise RuntimeError(f"ElevenLabs TTS: {r.status_code} {r.text}")
    return r.content


class AudioPlayer:
    """Cancellable subprocess.Popen playback controller with per-utterance cancel flags."""

    def __init__(self, kill_timeout=PROCESS_KILL_TIMEOUT):
        self._state_lock = threading.Lock()
        self._proc = None
        self._cancel_event = None
        self._utterance_active = False
        self._kill_timeout = kill_timeout

    @property
    def is_playing(self):
        with self._state_lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if (
                self._utterance_active
                and self._cancel_event is not None
                and not self._cancel_event.is_set()
            ):
                return True
            return False

    def begin_utterance(self, cancel_event=None):
        """Start tracking a new utterance and return its cancel event."""
        ev = cancel_event if cancel_event is not None else threading.Event()
        with self._state_lock:
            self._cancel_event = ev
            self._utterance_active = True
        return ev

    def end_utterance(self, cancel_event):
        """Mark the tracked utterance finished if it is still the active one."""
        with self._state_lock:
            if self._cancel_event is cancel_event:
                self._utterance_active = False

    def stop(self):
        """Set the active cancel flag and terminate any running playback process."""
        with self._state_lock:
            was_active = (
                (self._proc is not None and self._proc.poll() is None)
                or (
                    self._utterance_active
                    and self._cancel_event is not None
                    and not self._cancel_event.is_set()
                )
            )
            if self._cancel_event is not None:
                self._cancel_event.set()
            proc = self._proc
        if proc is not None:
            _terminate_process(proc, timeout=self._kill_timeout)
        return was_active

    def _run_cancellable(self, cmd, cancel_event, **popen_kwargs):
        with self._state_lock:
            if cancel_event is not None and cancel_event.is_set():
                return False
            proc = subprocess.Popen(cmd, **popen_kwargs)
            self._proc = proc
        try:
            proc.wait()
        finally:
            if proc.poll() is None:
                _terminate_process(proc, timeout=self._kill_timeout)
            else:
                proc.wait()
            with self._state_lock:
                if self._proc is proc:
                    self._proc = None
        return not (cancel_event is not None and cancel_event.is_set())

    def _play_with_cancel(self, path, cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            return False
        if shutil.which("mpg123") and path.endswith(".mp3"):
            return self._run_cancellable(
                ["mpg123", "-q", "-a", OUTPUT_DEVICE, path], cancel_event
            )
        elif shutil.which("aplay"):
            wav_created = False
            wav_path = path.replace(".mp3", ".wav")
            if path.endswith(".mp3") and shutil.which("ffmpeg"):
                ok = self._run_cancellable(
                    ["ffmpeg", "-y", "-i", path, wav_path],
                    cancel_event,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                wav_created = True
                if not ok:
                    _safe_remove(wav_path)
                    return False
                path = wav_path
            ok = self._run_cancellable(
                ["aplay", "-D", OUTPUT_DEVICE, path],
                cancel_event,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if wav_created and not ok:
                _safe_remove(wav_path)
            return ok
        elif shutil.which("ffplay"):
            return self._run_cancellable(
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path],
                cancel_event,
            )
        return False

    def play(self, path, cancel_event=None):
        """Play an audio file via subprocess.Popen; returns False if cancelled."""
        if cancel_event is not None:
            return self._play_with_cancel(path, cancel_event)
        ev = self.begin_utterance()
        try:
            return self._play_with_cancel(path, ev)
        finally:
            self.end_utterance(ev)


audio_player = AudioPlayer()


def play_audio_file(path, cancel_event=None):
    return audio_player.play(path, cancel_event=cancel_event)


def _drain_and_delete(audio_queue):
    """Drain any remaining queued audio file paths and delete them from disk."""
    while True:
        try:
            leftover = audio_queue.get_nowait()
        except queue.Empty:
            break
        _safe_remove(leftover)


def speak_and_play(text, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        return
    with _audio_lock:
        if cancel_event is not None and cancel_event.is_set():
            return
        ev = audio_player.begin_utterance(cancel_event)
        try:
            chunks = split_sentences(text)

            if len(chunks) == 1:
                if ev.is_set():
                    return
                mp3_data = tts_chunk(chunks[0])
                if ev.is_set():
                    return
                with open("response_0.mp3", "wb") as f:
                    f.write(mp3_data)
                if ev.is_set():
                    _safe_remove("response_0.mp3")
                    return
                played = play_audio_file("response_0.mp3", cancel_event=ev)
                if not played or ev.is_set():
                    _safe_remove("response_0.mp3")
                return

            audio_queue = queue.Queue()
            gen_done = threading.Event()

            def generate_worker():
                try:
                    for i, chunk in enumerate(chunks):
                        if ev.is_set():
                            break
                        try:
                            mp3_data = tts_chunk(chunk)
                            if ev.is_set():
                                break
                            path = f"response_{i}.mp3"
                            with open(path, "wb") as f:
                                f.write(mp3_data)
                            if ev.is_set():
                                _safe_remove(path)
                                break
                            audio_queue.put(path)
                            if ev.is_set():
                                _drain_and_delete(audio_queue)
                                break
                        except Exception as e:
                            if ev.is_set():
                                break
                            print(f"\n  TTS error on chunk {i}: {e}", flush=True)
                finally:
                    gen_done.set()

            threading.Thread(target=generate_worker, daemon=True).start()

            try:
                while not ev.is_set():
                    try:
                        path = audio_queue.get(timeout=0.1)
                    except queue.Empty:
                        if gen_done.is_set() and audio_queue.empty():
                            break
                        continue
                    if ev.is_set():
                        _safe_remove(path)
                        break
                    played = play_audio_file(path, cancel_event=ev)
                    if not played or ev.is_set():
                        _safe_remove(path)
                        break
            finally:
                if ev.is_set():
                    _drain_and_delete(audio_queue)
        finally:
            audio_player.end_utterance(ev)


def speak(text, cancel_event=None):
    """Convenience: TTS and play a single string."""
    if cancel_event is not None and cancel_event.is_set():
        return
    with _audio_lock:
        if cancel_event is not None and cancel_event.is_set():
            return
        ev = audio_player.begin_utterance(cancel_event)
        try:
            if ev.is_set():
                return
            mp3_data = tts_chunk(text)
            if ev.is_set():
                return
            with open("speak_tmp.mp3", "wb") as f:
                f.write(mp3_data)
            if ev.is_set():
                _safe_remove("speak_tmp.mp3")
                return
            played = play_audio_file("speak_tmp.mp3", cancel_event=ev)
            if not played or ev.is_set():
                _safe_remove("speak_tmp.mp3")
        finally:
            audio_player.end_utterance(ev)


# --- Idle Chatter ---

def get_idle_line():
    """Get a random idle chatter line."""
    try:
        from idle_chatter import get_idle_line as _get
        return _get()
    except ImportError:
        return None


def get_time_greeting():
    """Get a time-aware greeting."""
    try:
        from idle_chatter import get_time_greeting as _get
        return _get()
    except ImportError:
        return None


class IdleChatterTimer:
    """Speaks random lines when idle. Resets on any interaction."""

    def __init__(self, speak_fn, player=None):
        self._speak = speak_fn
        self._player = player if player is not None else audio_player
        self._stop = threading.Event()
        self._reset = threading.Event()
        self._speaking = threading.Event()
        self._thread = None

    @property
    def is_speaking(self):
        return self._speaking.is_set()

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def reset(self):
        self._reset.set()
        if self._speaking.is_set():
            self._player.stop()

    def stop(self):
        self._stop.set()
        if self._speaking.is_set():
            self._player.stop()

    def _loop(self):
        import random
        while not self._stop.is_set():
            wait = random.randint(IDLE_INTERVAL_MIN * 60, IDLE_INTERVAL_MAX * 60)
            # Wait, but break early if reset or stopped
            for _ in range(wait):
                if self._stop.is_set():
                    return
                if self._reset.is_set():
                    self._reset.clear()
                    break
                time.sleep(1)
            else:
                # Timer expired without reset — say something
                line = get_idle_line()
                if line and not self._stop.is_set() and not self._reset.is_set():
                    self._speaking.set()
                    try:
                        self._speak(line)
                    except Exception as e:
                        print(f"Idle chatter error: {e}", flush=True)
                    finally:
                        self._speaking.clear()


# --- Button Sounds ---

def play_random_sound(directory):
    """Play a random WAV from a directory."""
    import glob as _glob
    sounds = _glob.glob(str(Path(directory) / "*.wav"))
    if sounds:
        with _audio_lock:
            play_audio_file(random.choice(sounds))


def play_indicator(name):
    """Play a named indicator sound (e.g. 'chatter_on', 'memory_cleared')."""
    path = INDICATORS_DIR / f"{name}.wav"
    if path.exists():
        with _audio_lock:
            play_audio_file(str(path))


# --- Conversation Turn ---

def handle_turn(dev_idx, rate, session=None, stop_check=None, cancel_event=None):
    """One full conversation turn: record → transcribe → LLM → speak."""
    if cancel_event is not None and cancel_event.is_set():
        return

    def _should_stop():
        if cancel_event is not None and cancel_event.is_set():
            return True
        return bool(stop_check()) if stop_check is not None else False

    with _mic_lock:
        if cancel_event is not None and cancel_event.is_set():
            return
        audio, actual_rate = record_until_silence(dev_idx, rate, stop_check=_should_stop)

    if cancel_event is not None and cancel_event.is_set():
        return

    if audio.size == 0:
        print(" No audio captured.")
        return

    duration = audio.size / actual_rate
    peak = float(np.max(np.abs(audio)))
    print(f" Captured {duration:.1f}s (peak={peak:.3f})")

    if duration < MIN_SPEECH_DURATION:
        print(" Too short, skipping.")
        return
    if peak < 0.01:
        print(" Too quiet, skipping.")
        return

    if actual_rate != SAMPLE_RATE:
        audio = resample(audio, actual_rate, SAMPLE_RATE)
    save_wav("last_input.wav", audio, SAMPLE_RATE)

    if cancel_event is not None and cancel_event.is_set():
        return

    print(" Transcribing...", end=" ", flush=True)
    try:
        text = transcribe("last_input.wav")
    except Exception as e:
        print(f"error: {e}")
        return
    if cancel_event is not None and cancel_event.is_set():
        return
    print(f'You: "{text}"')

    if not text or len(text) < 2:
        print(" Empty transcript, skipping.")
        return

    print(" Thinking...", end=" ", flush=True)
    try:
        reply = ask_picoclaw(text, session=session, cancel_event=cancel_event)
    except Exception as e:
        print(f"error: {e}")
        return
    if cancel_event is not None and cancel_event.is_set():
        print(" Cancelled.")
        return
    print(f'Flowey: "{reply}"')

    if not reply or reply == "[no response]":
        print(" No response.")
        return

    print(" Speaking...", flush=True)
    try:
        speak_and_play(reply, cancel_event=cancel_event)
    except Exception as e:
        print(f" TTS error: {e}")


class TurnWorker:
    """Runs conversation turns on a cancellable background thread."""

    def __init__(self, player=None):
        self._player = player if player is not None else audio_player
        self._lock = threading.Lock()
        self._thread = None
        self._cancel_event = None

    @property
    def is_active(self):
        with self._lock:
            return (
                self._thread is not None
                and self._thread.is_alive()
                and self._cancel_event is not None
                and not self._cancel_event.is_set()
            )

    def cancel(self):
        """Cancel any active turn and stop active audio playback."""
        with self._lock:
            was_active = (
                self._thread is not None
                and self._thread.is_alive()
                and self._cancel_event is not None
                and not self._cancel_event.is_set()
            )
            if self._cancel_event is not None:
                self._cancel_event.set()
        stopped_audio = self._player.stop()
        return was_active or stopped_audio

    def start(self, dev_idx, rate, session=None, stop_check=None, on_done=None):
        """Serialize turn startup: cancel prior turn, wait for release, start new turn."""
        with self._lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            prev_thread = self._thread
            self._player.stop()
            if prev_thread is not None and prev_thread.is_alive():
                prev_thread.join(timeout=0.5)

            cancel_event = threading.Event()

            def _run():
                try:
                    handle_turn(
                        dev_idx,
                        rate,
                        session=session,
                        stop_check=stop_check,
                        cancel_event=cancel_event,
                    )
                finally:
                    if on_done is not None:
                        on_done(cancel_event.is_set())

            thread = threading.Thread(target=_run, daemon=True)
            self._cancel_event = cancel_event
            self._thread = thread
            thread.start()
            return thread


# --- Input Modes ---

def count_taps(button):
    """After a tap is detected, count additional taps within TAP_WINDOW."""
    taps = 1
    deadline = time.monotonic() + TAP_WINDOW
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if button.wait_for_press(timeout=remaining):
            button.wait_for_release()
            taps += 1
            deadline = time.monotonic() + TAP_WINDOW
        else:
            break
    return taps


def run_gpio_mode(dev_idx, rate):
    """Use a physical button on GPIO with multi-press gestures.

    Hold:        Push-to-talk recording (or barge-in during playback)
    Single tap:  Stop active speech, or play random Flowey quip when idle
    Double tap:  Toggle idle chatter on/off
    Triple tap:  Clear conversation memory (new session)
    """
    from gpiozero import Button as GPIOButton

    button = GPIOButton(GPIO_BUTTON_PIN, pull_up=True, bounce_time=0.05)
    print(f"GPIO mode: pin {GPIO_BUTTON_PIN}")
    print("  Hold=speak | Tap=stop/quip | 2x=toggle chatter | 3x=reset memory\n")

    session = PICOCLAW_SESSION
    idle_chatter_on = IDLE_CHATTER
    turn_worker = TurnWorker(audio_player)

    # Time-aware startup greeting
    greeting = STARTUP_MESSAGE or get_time_greeting()
    if greeting:
        try:
            speak(greeting)
        except Exception as e:
            print(f"Startup speak error: {e}")

    # Start idle chatter
    chatter = None
    if idle_chatter_on:
        chatter = IdleChatterTimer(speak, player=audio_player)
        chatter.start()

    print("Ready.")

    try:
        while True:
            button.wait_for_press()

            was_busy = (
                turn_worker.is_active
                or audio_player.is_playing
                or (chatter is not None and chatter.is_speaking)
            )
            if chatter:
                chatter.reset()
            if was_busy:
                turn_worker.cancel()

            # Wait up to HOLD_THRESHOLD for release. Released first = tap; else = hold.
            released = button.wait_for_release(timeout=HOLD_THRESHOLD)

            if released:
                # --- Tap gesture ---
                taps = count_taps(button)

                if taps == 1:
                    if was_busy:
                        print(" Tap — stopped")
                        print("Ready.")
                    else:
                        print(" Tap — quip")
                        play_random_sound(QUIPS_DIR)
                elif taps == 2:
                    idle_chatter_on = not idle_chatter_on
                    state = "ON" if idle_chatter_on else "OFF"
                    print(f" Double-tap — idle chatter {state}")
                    if idle_chatter_on:
                        if not chatter:
                            chatter = IdleChatterTimer(speak, player=audio_player)
                        chatter.start()
                    else:
                        if chatter:
                            chatter.stop()
                            chatter = None
                    play_indicator("chatter_on" if idle_chatter_on else "chatter_off")
                elif taps >= 3:
                    session = f"voice:{int(time.time())}"
                    print(f" Triple-tap — memory cleared (new session: {session})")
                    play_indicator("memory_cleared")
                continue

            # --- Hold: still pressed after HOLD_THRESHOLD. Record now, stop on release. ---
            print("\n--- Recording (release to stop) ---")

            def _on_turn_done(cancelled):
                if chatter:
                    chatter.reset()
                if not cancelled:
                    print("\nReady.")

            turn_worker.start(
                dev_idx,
                rate,
                session=session,
                stop_check=lambda: not button.is_pressed,
                on_done=_on_turn_done,
            )
            button.wait_for_release()
    except KeyboardInterrupt:
        print("\nBye!")
    finally:
        if chatter:
            chatter.stop()
        turn_worker.cancel()


def run_keyboard_mode(dev_idx, rate):
    """Use Space key to trigger recording or cancel playback (for development/testing)."""
    import termios
    import tty

    print("Keyboard mode: press SPACE to talk (or cancel), 'q' to quit.\n")
    turn_worker = TurnWorker(audio_player)

    # Time-aware startup greeting
    greeting = STARTUP_MESSAGE or get_time_greeting()
    if greeting:
        try:
            speak(greeting)
        except Exception as e:
            print(f"Startup speak error: {e}")

    # Start idle chatter
    chatter = None
    if IDLE_CHATTER:
        chatter = IdleChatterTimer(speak, player=audio_player)
        chatter.start()

    old_settings = termios.tcgetattr(sys.stdin)
    try:
        tty.setcbreak(sys.stdin.fileno())

        while True:
            ready, _, _ = select.select([sys.stdin], [], [], 0.05)
            if not ready:
                continue
            key = sys.stdin.read(1)
            if not key or key in ('q', 'Q', '\x03'):
                if chatter:
                    chatter.stop()
                turn_worker.cancel()
                break
            if key == ' ':
                was_busy = (
                    turn_worker.is_active
                    or audio_player.is_playing
                    or (chatter is not None and chatter.is_speaking)
                )
                if chatter:
                    chatter.reset()
                if was_busy:
                    turn_worker.cancel()
                    print("\n[Stopped — SPACE to speak, q to quit]\n", flush=True)
                else:
                    def _on_turn_done(cancelled):
                        if chatter:
                            chatter.reset()
                        if not cancelled:
                            print("\n[SPACE] to speak, [q] to quit\n", flush=True)

                    turn_worker.start(dev_idx, rate, on_done=_on_turn_done)
    except KeyboardInterrupt:
        pass
    finally:
        if chatter:
            chatter.stop()
        turn_worker.cancel()
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)
        print("\nBye!")


def has_gpio():
    """Check if we're running on a Pi with GPIO available."""
    try:
        from gpiozero import Button as GPIOButton
        GPIOButton(GPIO_BUTTON_PIN, pull_up=True).close()
        return True
    except Exception:
        return False


# --- Main ---

def main():
    validate_config()
    dev_idx, dev_name = resolve_input_device()
    rate = find_working_rate(dev_idx)

    print("=== Talking Flower Voice Assistant ===")
    print(f"Input:  {dev_name} ({rate}Hz)")
    print(f"Output: {OUTPUT_DEVICE}")
    print(f"Model:  {PICOCLAW_MODEL}")
    print(f"STT:    {STT_PROVIDER} ({ELEVENLABS_STT_MODEL if STT_PROVIDER == 'elevenlabs' else OPENAI_TRANSCRIBE_MODEL})")
    print(f"TTS:    {ELEVENLABS_MODEL_ID}")
    print()

    if INPUT_MODE == "gpio":
        run_gpio_mode(dev_idx, rate)
    elif INPUT_MODE == "keyboard":
        run_keyboard_mode(dev_idx, rate)
    else:  # auto
        if has_gpio():
            print("GPIO detected, using button input.")
            run_gpio_mode(dev_idx, rate)
        else:
            print("No GPIO, using keyboard input.")
            run_keyboard_mode(dev_idx, rate)


if __name__ == "__main__":
    main()
