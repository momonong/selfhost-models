"""CPU contract tests with the real HTTP gateway and worker, using synthetic engines."""
import hashlib
import importlib.util
import io
import json
import os
import secrets
import socket
import struct
import threading
import time
import wave
from contextlib import ExitStack
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from selfhost_models import cball as lab
from selfhost_models import home_api as home
from worker.cball_worker import ModelEngine, Worker, verified_assets


FIX = json.loads((Path(__file__).parent / "fixtures/cball-contract-v1.json").read_bytes())


class NativeEngine:
    def transcribe(self, path, *, segments):
        assert Path(path).name == "audio.wav"
        assert segments == FIX["der"]
        return FIX["sentences"], {}

    def reinfer(self, path, start, end):
        assert Path(path).read_bytes()[:4] == b"RIFF"
        assert (start, end) == (0.25, 1.5)
        return "OK"


class ChatEngine:
    def create_chat_completion(self, messages, **options):
        assert messages == [{"role": "user", "content": "test"}]
        return {"choices": [{"message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}]}


class WhisperEngine:
    def transcribe(self, path, *, language, clip_timestamps=None):
        assert Path(path).name == "audio.wav" and language == "zh"
        start, end = clip_timestamps or (0, 2)
        return iter([SimpleNamespace(start=start, end=end, text="plain")]), None


@pytest.fixture
def api(tmp_path, monkeypatch):
    with ExitStack() as stack:
        def run(server):
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            stack.callback(server.server_close)
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            return server

        def key(name):
            path = tmp_path / name
            path.write_bytes(secrets.token_hex(24).encode())
            path.chmod(0o600)
            return path

        if os.name == "nt":
            # Production secret-file ACLs are Linux-only. HTTP Bearer checking stays real.
            monkeypatch.setattr(home, "read_bearer", Path.read_bytes)
        public = key("client")
        bindings = [
            lab.Binding(**{k: FIX[k] for k in ("model", "model_version", "runtime_id", "backend")}),
            lab.Binding("fixture-chat", "a" * 64, "fixture-chat-1", "llama_cpp"),
            lab.Binding("fixture-whisper", "b" * 64, "fixture-whisper-1", "faster_whisper"),
        ]
        deployments = []
        workers = []
        for b, inner in zip(bindings, (NativeEngine(), ChatEngine(), WhisperEngine()), strict=True):
            engine = ModelEngine.__new__(ModelEngine)
            engine.backend, engine.engine = b.backend, inner
            token = key(b.model)
            worker = run(Worker(0, token, b, engine, tmp_path / (b.model + ".active")))
            workers.append(worker)
            deployments.append(lab.Deployment(b, home.Upstream(worker.server_port, token)))
        gateway = run(lab.LabGateway(0, {"app": public}, deployments, {"app": {b.model for b in bindings}}))
        url = f"http://127.0.0.1:{gateway.server_port}/selfhost/v1"
        http = stack.enter_context(httpx.Client(base_url=url + "/", trust_env=False,
                                   headers={"Authorization": "Bearer " + public.read_text()}))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            stream.writeframes(bytes(64000))
        audio = tmp_path / "synthetic.wav"
        audio.write_bytes(buf.getvalue())
        yield SimpleNamespace(http=http, url=url, key=public, audio=audio, workers=workers,
                              deployments=deployments, gateway=gateway)


def upload(api, route, **fields):
    data = {"model": FIX["model"], "model_version": FIX["model_version"],
            "expected_runtime_id": FIX["runtime_id"], **fields}
    return api.http.post(route, data=data, files={"file": ("audio.wav", api.audio.read_bytes(), "audio/wav")})


def test_four_routes_and_management(api):
    catalog = api.http.get("models").json()["data"]
    assert all(row["ready"] is True for row in catalog)
    assert catalog[0]["runtime_id"] == FIX["runtime_id"]
    page = api.http.get(api.url.removesuffix("/v1")).text
    for label in ("文件＆使用方法", "模型使用", "新增模型", "現場錄音", "匯入音檔"):
        assert label in page
    chat = api.http.post(lab.CHAT, json={"model": "fixture-chat", "model_version": "a"*64,
                                        "messages": [{"role": "user", "content": "test"}]})
    assert chat.json()["choices"][0]["message"]["content"] == "OK"
    native = upload(api, lab.TRANSCRIBE, response_format="verbose_json",
                    segment_mode="native_sentences", segments=json.dumps(FIX["der"])).json()
    assert native["segments"] == FIX["sentences"] and native["segment_mode"] == "native_sentences"
    times = {k: v for k, v in FIX["suggestion"].items() if k != "text"}
    response = upload(api, lab.SUGGEST, **times)
    assert response.json() == {**api.workers[0].binding.identity(), "start_sec": 12.25, "end_sec": 13.5, "text": "OK"}


def test_rejections_and_dispatch_evidence(api, monkeypatch):
    assert api.http.get("models", headers={"Authorization": "Bearer invalid"}).status_code == 401
    args = {"start_sec": 12.25, "end_sec": 14.25, "audio_offset_sec": 12}
    assert upload(api, lab.SUGGEST, **args).status_code == 422
    assert upload(api, lab.SUGGEST, model_version="0"*64, **args).status_code == 404
    assert upload(api, lab.SUGGEST, expected_runtime_id="wrong", **args).status_code == 409
    args["end_sec"] = 13.5
    api.workers[0].active_file.touch()
    assert api.http.get("models").json()["data"][0]["ready"] is False
    assert upload(api, lab.SUGGEST, **args).status_code == 503
    api.workers[0].active_file.unlink()
    monkeypatch.setattr(api.workers[0], "execute", lambda request, path: {"runtime_id": "wrong", "text": "hidden"})
    response = upload(api, lab.SUGGEST, **args)
    assert response.status_code == 502 and response.json()["error"]["dispatched"] is True
    assert "hidden" not in response.text


def test_generic_and_plain_transcription(api):
    generic = upload(api, lab.TRANSCRIBE, response_format="verbose_json",
                     segments=json.dumps(FIX["der"])).json()
    assert generic["segments"] == [dict(FIX["der"][0], text="one two")]
    plain = dict(model="fixture-whisper", model_version="b"*64, expected_runtime_id="fixture-whisper-1")
    result = upload(api, lab.TRANSCRIBE, **plain, response_format="verbose_json").json()
    assert result["segments"] == [dict(start=0, end=2, text="plain")]
    denied = upload(api, lab.TRANSCRIBE, **plain, response_format="verbose_json",
                    segment_mode="native_sentences", segments="[]")
    assert denied.status_code == 400 and denied.json()["error"]["dispatched"] is False
    api.gateway.grants["app"] = {"fixture-chat"}
    assert [m["id"] for m in api.http.get("models").json()["data"]] == ["fixture-chat"]
    assert upload(api, lab.TRANSCRIBE, **plain, response_format="verbose_json").status_code == 403


def test_engine_failure_keeps_fence(api, monkeypatch):
    def failed(*args):
        raise RuntimeError("private diagnostic")
    monkeypatch.setattr(api.workers[0].engine, "run", failed)
    response = upload(api, lab.SUGGEST, start_sec=0, end_sec=1, audio_offset_sec=0)
    assert response.status_code == 502 and "private diagnostic" not in response.text
    assert api.workers[0].active_file.exists()
    assert api.http.get("models").json()["data"][0]["ready"] is False


def test_asset_pin_includes_all_files(tmp_path):
    root = tmp_path / "model"
    root.mkdir()
    asset = root / "test.gguf"
    asset.write_bytes(b"synthetic")
    spec = dict(model="fixture-chat", backend="llama_cpp", entrypoint=asset.name,
                files={asset.name: hashlib.sha256(asset.read_bytes()).hexdigest()})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(spec))
    b = lab.Binding("fixture-chat", hashlib.sha256(manifest.read_bytes()).hexdigest(), "fixture-runtime", "llama_cpp")
    assert verified_assets(root, manifest, b) == spec
    asset.write_bytes(b"modified")
    with pytest.raises(ValueError, match="digest"):
        verified_assets(root, manifest, b)


def neuroai_client(api):
    if not os.getenv("CBALL_NEUROAI_CLIENT"):
        pytest.skip("Optional separate NeuroAI checkout")
    spec = importlib.util.spec_from_file_location("neuroai_cball", os.environ["CBALL_NEUROAI_CLIENT"])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.CballClient.from_env(dict(CBALL_BASE_URL=api.url, CBALL_API_KEY_FILE=str(api.key),
        CBALL_ASR_MODEL=FIX["model"], CBALL_ASR_VERSION=FIX["model_version"], CBALL_ASR_RUNTIME_ID=FIX["runtime_id"],
        WHISPER_BACKEND=FIX["backend"], CBALL_LLM_RUNTIME_ID="fixture-chat-1"))


def test_actual_neuroai_client(api):
    client = neuroai_client(api)
    assert client.asr_status()["ready"] is True
    assert client.transcribe(api.audio, segments=FIX["der"])["results"] == FIX["sentences"]
    assert client.suggest(api.audio, start_sec=12.25, end_sec=13.5, audio_offset_sec=12) == "OK"
    result = client.chat_completion([{"role":"user", "content":"test"}], model="fixture-chat", model_version="a"*64)
    assert result["choices"][0]["message"]["content"] == "OK"


@pytest.mark.parametrize("seconds", [60, 240])
@pytest.mark.parametrize("use_product_client", [False, True])
def test_long_audio_preserves_native_span_and_absolute_time(api, seconds, use_product_client):
    spans = [{"start": 29.25, "end": seconds - 0.25, "speaker": "Child"}]
    rows = [dict(start=29.5, end=31.5, speaker="Child", text="crossing"),
            dict(start=32, end=seconds - 0.5, speaker="Child", text="end", review_state="pending")]
    with wave.open(str(api.audio), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for _ in range(seconds):
            out.writeframesraw(bytes(32000))

    class LongAudio:
        def transcribe(self, path, *, segments):
            with wave.open(path) as src:
                assert src.getnframes() == seconds * 16000
            assert segments == spans
            return rows, {}

        def reinfer(self, path, start, end):
            assert Path(path).stat().st_size == 44 + seconds * 32000
            assert (start, end) == (29.5, 31.5)
            return "crossing"

    api.workers[0].engine.engine = LongAudio()
    catalog = api.http.get("models").json()["data"]
    assert (catalog[0]["max_audio_seconds"], catalog[0]["max_der_spans"]) == (1800, 512)
    assert catalog[2]["max_der_spans"] == 0
    times = dict(audio_offset_sec=100, start_sec=129.5, end_sec=131.5)
    if use_product_client:
        client = neuroai_client(api)
        assert client.transcribe(api.audio, segments=spans)["results"] == rows
        assert client.suggest(api.audio, **times) == "crossing"
    else:
        native = upload(api, lab.TRANSCRIBE, response_format="verbose_json",
                        segment_mode="native_sentences", segments=json.dumps(spans)).json()
        assert native["segments"] == rows
        result = upload(api, lab.SUGGEST, **times).json()
        assert (result["start_sec"], result["end_sec"], result["text"]) == (129.5, 131.5, "crossing")
    assert not list(api.workers[0].active_file.parent.glob("*.audio-*"))


def test_long_audio_negative_limits(api):
    original = api.audio.read_bytes()
    invalid = bytearray(original[:44])
    samples = lab.audio.MAX_SECONDS * 32000 + 2
    struct.pack_into("<I", invalid, 4, samples + 36)
    struct.pack_into("<I", invalid, 40, samples)
    api.audio.write_bytes(invalid)
    assert upload(api, lab.TRANSCRIBE, response_format="verbose_json").status_code == 413
    api.audio.write_bytes(original + b"trailing")
    assert upload(api, lab.TRANSCRIBE, response_format="verbose_json").status_code == 422
    api.audio.write_bytes(original)
    assert upload(api, lab.TRANSCRIBE, response_format="verbose_json",
                  segments=json.dumps(FIX["der"] * 513)).status_code == 422
    assert not api.workers[0].active_file.exists()
    with lab.audio.upload_slot(api.gateway), lab.audio.upload_slot(api.gateway):
        catalog = api.http.get("models").json()["data"]
        assert catalog[0]["ready"] is False and catalog[1]["ready"] is True
        assert upload(api, lab.SUGGEST, start_sec=0, end_sec=1, audio_offset_sec=0).status_code == 429


def test_maximum_wav_copied_in_bounded_blocks():
    size = lab.audio.MAX_SECONDS * 32000
    header = struct.pack("<4sI8sIHHIIHH4sI", b"RIFF", size + 36, b"WAVEfmt ", 16, 1, 1,
                         16000, 32000, 2, 16, b"data", size)

    class Source:
        first = True

        def read(self, n):
            assert 0 < n <= 65536
            if self.first:
                self.first = False
                assert n == len(header)
                return header
            return bytes(n)

    class Sink:
        total = 0

        def write(self, block):
            assert len(block) <= 65536
            self.total += len(block)

    headers = Message()
    headers["Content-Length"] = str(size + 44)
    body = lab.audio.Body(SimpleNamespace(headers=headers, rfile=Source()))
    sink = Sink()
    assert body.wav(sink) == 1800
    assert body.remaining == 0 and sink.total == size + 44


def test_disconnect_keeps_worker_audio_and_fence_until_terminal(api, monkeypatch):
    started, finish = threading.Event(), threading.Event()
    paths = []

    def slow(operation, payload, path):
        paths.append(path)
        started.set()
        assert finish.wait(8) and path.exists()
        return {"text": "OK", "start_sec": 0, "end_sec": 1}

    worker = api.workers[0]
    monkeypatch.setattr(worker.engine, "run", slow)
    request = api.http.build_request("POST", lab.SUGGEST,
        data=dict(model=FIX["model"], model_version=FIX["model_version"], expected_runtime_id=FIX["runtime_id"],
                  start_sec=0, end_sec=1, audio_offset_sec=0),
        files={"file": ("audio.wav", api.audio.read_bytes(), "audio/wav")})
    header = b"\r\n".join(k + b": " + v for k, v in request.headers.raw)
    try:
        with socket.create_connection(api.gateway.server_address, timeout=5) as client:
            client.sendall(b"POST " + request.url.raw_path + b" HTTP/1.1\r\n" + header + b"\r\n\r\n" + request.read())
            assert started.wait(4)
        assert worker.active_file.exists() and paths[0].exists()
        assert api.http.get("models").json()["data"][0]["ready"] is False
    finally:
        finish.set()
    deadline = time.monotonic() + 4
    while paths[0].parent.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not paths[0].parent.exists() and not worker.active_file.exists()
