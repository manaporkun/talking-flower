"""Unit and regression tests for shared HTTP session pooling and concurrent TTS prefetch."""

import ast
import importlib.util
import json
import os
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests


VOICE_ASSISTANT_PATH = Path(__file__).resolve().parent.parent / "voice_assistant.py"


def _load_voice_assistant(module_name="voice_assistant_under_test", env_overrides=None):
    """Import voice_assistant.py safely even without PortAudio installed."""
    if "sounddevice" not in sys.modules:
        try:
            import sounddevice  # noqa: F401
        except OSError:
            stub = types.ModuleType("sounddevice")
            stub.query_devices = lambda: []
            sys.modules["sounddevice"] = stub

    old_env = {}
    if env_overrides:
        for key, val in env_overrides.items():
            old_env[key] = os.environ.get(key)
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    try:
        spec = importlib.util.spec_from_file_location(module_name, VOICE_ASSISTANT_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if env_overrides:
            for key, prev in old_env.items():
                if prev is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = prev


class KeepAliveTestServer:
    """Local HTTP/1.1 keep-alive server that tracks TCP connections and concurrency."""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self._lock = threading.Lock()
        self.tcp_connections = 0
        self.requests_seen = []
        self.in_flight = 0
        self.max_in_flight = 0

        outer = self

        class _Server(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

            def get_request(self):
                conn, addr = super().get_request()
                with outer._lock:
                    outer.tcp_connections += 1
                return conn, addr

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                with outer._lock:
                    outer.in_flight += 1
                    if outer.in_flight > outer.max_in_flight:
                        outer.max_in_flight = outer.in_flight
                    outer.requests_seen.append(
                        {
                            "path": self.path,
                            "headers": dict(self.headers.items()),
                            "body": body,
                            "client_addr": self.client_address,
                        }
                    )
                try:
                    status, content_type, payload = outer.handler_fn(
                        self.path, dict(self.headers.items()), body
                    )
                finally:
                    with outer._lock:
                        outer.in_flight -= 1

                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(payload)

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def reset_counters(self):
        with self._lock:
            self.tcp_connections = 0
            self.requests_seen.clear()
            self.max_in_flight = 0

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


@pytest.fixture
def va(tmp_path, monkeypatch):
    mod = _load_voice_assistant()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mod, "ELEVENLABS_API_KEY", "test-el-key")
    monkeypatch.setattr(mod, "ELEVENLABS_VOICE_ID", "test-voice")
    monkeypatch.setattr(mod, "OPENAI_API_KEY", "test-oa-key")
    session = mod._create_http_session(max_workers=2)
    monkeypatch.setattr(mod, "_http_session", session)
    yield mod
    session.close()


def test_no_top_level_requests_post_in_source():
    source = VOICE_ASSISTANT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    offending = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "requests"
                and node.func.attr == "post"
            ):
                offending.append(node.lineno)
    assert offending == [], f"Found top-level requests.post calls at lines: {offending}"


def test_http_session_pool_sizing_and_header_isolation(va):
    assert isinstance(va._http_session, requests.Session)
    min_pool = va.TTS_MAX_WORKERS + 2
    for scheme in ("https://", "http://"):
        adapter = va._http_session.get_adapter(scheme + "example.com")
        assert adapter._pool_connections >= min_pool
        assert adapter._pool_maxsize >= min_pool

    header_keys = {k.lower() for k in va._http_session.headers.keys()}
    assert "xi-api-key" not in header_keys
    assert "authorization" not in header_keys


def test_tts_max_workers_clamped_to_at_least_one():
    mod_zero = _load_voice_assistant("va_zero", env_overrides={"TTS_MAX_WORKERS": "0"})
    mod_neg = _load_voice_assistant("va_neg", env_overrides={"TTS_MAX_WORKERS": "-5"})
    mod_four = _load_voice_assistant("va_four", env_overrides={"TTS_MAX_WORKERS": "4"})
    assert mod_zero.TTS_MAX_WORKERS == 1
    assert mod_neg.TTS_MAX_WORKERS == 1
    assert mod_four.TTS_MAX_WORKERS == 4
    adapter = mod_four._http_session.get_adapter("https://api.elevenlabs.io")
    assert adapter._pool_maxsize >= 6
    mod_zero._http_session.close()
    mod_neg._http_session.close()
    mod_four._http_session.close()


def test_stt_and_speak_reuse_tcp_connections_and_isolate_headers(va, tmp_path, monkeypatch):
    def handler(path, headers, body):
        if path == "/v1/speech-to-text":
            return 200, "application/json", json.dumps({"text": "hello elevenlabs"}).encode()
        if path == "/v1/audio/transcriptions":
            return 200, "application/json", json.dumps({"text": "hello openai"}).encode()
        if path.startswith("/v1/text-to-speech/"):
            return 200, "audio/mpeg", b"FAKE_MP3"
        return 404, "text/plain", b"not found"

    server = KeepAliveTestServer(handler)
    try:
        monkeypatch.setattr(va, "ELEVENLABS_STT_URL", f"{server.base_url}/v1/speech-to-text")
        monkeypatch.setattr(va, "OPENAI_STT_URL", f"{server.base_url}/v1/audio/transcriptions")
        monkeypatch.setattr(
            va, "ELEVENLABS_TTS_URL_TEMPLATE", f"{server.base_url}/v1/text-to-speech/{{voice_id}}"
        )
        played = []
        monkeypatch.setattr(va, "play_audio_file", lambda path: played.append(path))

        wav = tmp_path / "sample.wav"
        wav.write_bytes(b"RIFF....WAVE")

        # Warm up a single keep-alive connection.
        assert va.transcribe_elevenlabs(str(wav)) == "hello elevenlabs"
        assert server.tcp_connections == 1

        # Steady-state calls to ElevenLabs STT, OpenAI STT, and speak() reuse the socket.
        server.reset_counters()
        assert va.transcribe_elevenlabs(str(wav)) == "hello elevenlabs"
        assert va.transcribe_openai(str(wav)) == "hello openai"
        va.speak("Hello there!")

        assert server.tcp_connections == 0
        assert played == ["speak_tmp.mp3"]
        assert (tmp_path / "speak_tmp.mp3").read_bytes() == b"FAKE_MP3"

        # Verify per-request auth headers did not leak across providers.
        el_req = server.requests_seen[0]["headers"]
        oa_req = server.requests_seen[1]["headers"]
        assert el_req.get("xi-api-key") == "test-el-key"
        assert "Authorization" not in el_req
        assert oa_req.get("Authorization") == "Bearer test-oa-key"
        assert "xi-api-key" not in oa_req
    finally:
        server.close()


def test_speak_and_play_single_chunk_fast_path_skips_executor(va, tmp_path, monkeypatch):
    def handler(path, headers, body):
        return 200, "audio/mpeg", b"SINGLE_MP3"

    server = KeepAliveTestServer(handler)
    try:
        monkeypatch.setattr(
            va, "ELEVENLABS_TTS_URL_TEMPLATE", f"{server.base_url}/v1/text-to-speech/{{voice_id}}"
        )
        played = []
        monkeypatch.setattr(va, "play_audio_file", lambda path: played.append(path))

        def _forbid_executor(*args, **kwargs):
            raise AssertionError("Single-chunk speak_and_play must not spawn ThreadPoolExecutor")

        monkeypatch.setattr(va, "ThreadPoolExecutor", _forbid_executor)

        va.speak_and_play("Just one short sentence.")
        assert played == ["response_0.mp3"]
        assert (tmp_path / "response_0.mp3").read_bytes() == b"SINGLE_MP3"
        assert server.tcp_connections == 1

        # Second single-chunk call reuses the keep-alive connection.
        server.reset_counters()
        va.speak_and_play("Another short sentence.")
        assert server.tcp_connections == 0
    finally:
        server.close()


def test_speak_and_play_preserves_strict_order_when_chunk_1_finishes_first(va, tmp_path, monkeypatch):
    completion_order = []
    comp_lock = threading.Lock()

    def handler(path, headers, body):
        payload = json.loads(body.decode("utf-8"))
        text = payload["text"]
        if "First sentence" in text:
            time.sleep(0.14)
            tag = "chunk0"
        elif "Second sentence" in text:
            time.sleep(0.01)
            tag = "chunk1"
        elif "Third sentence" in text:
            time.sleep(0.01)
            tag = "chunk2"
        else:
            tag = "chunk3"
        with comp_lock:
            completion_order.append(tag)
        return 200, "audio/mpeg", f"AUDIO:{tag}".encode("utf-8")

    server = KeepAliveTestServer(handler)
    try:
        monkeypatch.setattr(
            va, "ELEVENLABS_TTS_URL_TEMPLATE", f"{server.base_url}/v1/text-to-speech/{{voice_id}}"
        )
        monkeypatch.setattr(va, "TTS_MAX_WORKERS", 2)

        played = []
        played_contents = []

        def fake_play(path):
            played.append(path)
            played_contents.append(Path(path).read_bytes())

        monkeypatch.setattr(va, "play_audio_file", fake_play)

        text = (
            "First sentence is definitely long enough to stay its own chunk. "
            "Second sentence is also long enough to stay its own chunk. "
            "Third sentence is also long enough to stay its own chunk. "
            "Fourth sentence is also long enough to stay its own chunk."
        )
        va.speak_and_play(text)

        # Chunk 1 finished on the server before chunk 0, yet playback stayed strictly ordered.
        assert completion_order.index("chunk1") < completion_order.index("chunk0")
        assert played == [
            "response_0.mp3",
            "response_1.mp3",
            "response_2.mp3",
            "response_3.mp3",
        ]
        assert played_contents == [
            b"AUDIO:chunk0",
            b"AUDIO:chunk1",
            b"AUDIO:chunk2",
            b"AUDIO:chunk3",
        ]
    finally:
        server.close()


def test_speak_and_play_http_500_logs_and_plays_remaining_chunks_in_order(
    va, tmp_path, monkeypatch, capsys
):
    def handler(path, headers, body):
        payload = json.loads(body.decode("utf-8"))
        text = payload["text"]
        if "Second sentence" in text:
            return 500, "text/plain", b"internal server error"
        return 200, "audio/mpeg", f"OK:{text[:6]}".encode("utf-8")

    server = KeepAliveTestServer(handler)
    try:
        monkeypatch.setattr(
            va, "ELEVENLABS_TTS_URL_TEMPLATE", f"{server.base_url}/v1/text-to-speech/{{voice_id}}"
        )
        monkeypatch.setattr(va, "TTS_MAX_WORKERS", 2)

        played = []
        monkeypatch.setattr(va, "play_audio_file", lambda path: played.append(path))

        text = (
            "First sentence is definitely long enough to stay its own chunk. "
            "Second sentence is also long enough to stay its own chunk. "
            "Third sentence is also long enough to stay its own chunk."
        )
        va.speak_and_play(text)

        captured = capsys.readouterr()
        assert "\n  TTS error on chunk 1: ElevenLabs TTS: 500 internal server error" in captured.out
        assert played == ["response_0.mp3", "response_2.mp3"]
        assert not (tmp_path / "response_1.mp3").exists()
    finally:
        server.close()


def test_speak_and_play_max_workers_1_disables_parallel_tts_with_pooling(va, monkeypatch):
    def handler(path, headers, body):
        time.sleep(0.03)
        return 200, "audio/mpeg", b"MP3"

    server = KeepAliveTestServer(handler)
    try:
        monkeypatch.setattr(
            va, "ELEVENLABS_TTS_URL_TEMPLATE", f"{server.base_url}/v1/text-to-speech/{{voice_id}}"
        )
        monkeypatch.setattr(va, "TTS_MAX_WORKERS", 1)
        monkeypatch.setattr(va, "play_audio_file", lambda path: None)

        text = (
            "First sentence is definitely long enough to stay its own chunk. "
            "Second sentence is also long enough to stay its own chunk. "
            "Third sentence is also long enough to stay its own chunk."
        )
        va.speak_and_play(text)
        assert server.max_in_flight == 1
        assert server.tcp_connections == 1

        server.reset_counters()
        va.speak_and_play(text)
        assert server.max_in_flight == 1
        assert server.tcp_connections == 0
    finally:
        server.close()


def test_regression_concurrent_tts_prefetch_not_sequential(va, monkeypatch):
    """Fails if speak_and_play reverts to sequential synthesis."""
    delay = 0.08

    def handler(path, headers, body):
        time.sleep(delay)
        return 200, "audio/mpeg", b"MP3"

    server = KeepAliveTestServer(handler)
    try:
        monkeypatch.setattr(
            va, "ELEVENLABS_TTS_URL_TEMPLATE", f"{server.base_url}/v1/text-to-speech/{{voice_id}}"
        )
        monkeypatch.setattr(va, "TTS_MAX_WORKERS", 2)
        monkeypatch.setattr(va, "play_audio_file", lambda path: None)

        text = (
            "First sentence is definitely long enough to stay its own chunk. "
            "Second sentence is also long enough to stay its own chunk. "
            "Third sentence is also long enough to stay its own chunk. "
            "Fourth sentence is also long enough to stay its own chunk."
        )
        # Warm up connections first.
        va.speak_and_play(text)
        server.reset_counters()

        t0 = time.perf_counter()
        va.speak_and_play(text)
        elapsed = time.perf_counter() - t0

        # 4 chunks * 80ms sequential = 320ms+; 2 workers should finish in ~160ms.
        assert server.max_in_flight >= 2, "Expected concurrent TTS synthesis with 2 workers"
        assert elapsed < delay * 3.2, f"TTS appears sequential: {elapsed:.3f}s for 4x{delay}s"
        assert server.tcp_connections == 0, (
            f"Expected 0 new TCP connections in steady state, got {server.tcp_connections}"
        )
    finally:
        server.close()


def test_regression_tts_chunk_reuses_tcp_connection(va, monkeypatch):
    """Fails if tts_chunk opens a new TCP connection on each call."""
    def handler(path, headers, body):
        return 200, "audio/mpeg", b"MP3"

    server = KeepAliveTestServer(handler)
    try:
        monkeypatch.setattr(
            va, "ELEVENLABS_TTS_URL_TEMPLATE", f"{server.base_url}/v1/text-to-speech/{{voice_id}}"
        )
        # Warm up first connection.
        assert va.tts_chunk("Warmup sentence.") == b"MP3"
        assert server.tcp_connections == 1

        server.reset_counters()
        for i in range(5):
            assert va.tts_chunk(f"Sentence number {i}.") == b"MP3"
        assert server.tcp_connections == 0, (
            f"tts_chunk opened {server.tcp_connections} new TCP connections instead of reusing pool"
        )
    finally:
        server.close()
