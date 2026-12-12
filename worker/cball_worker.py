"""Private execution adapter for an explicitly provisioned, fixed CBALL runtime."""
import argparse
import base64
import hashlib
import os
import tempfile
from importlib.metadata import version
from pathlib import Path

from selfhost_models import cball as lab
from selfhost_models import home_api as home


def verified_assets(root, manifest, binding):
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != binding.model_version:
        raise ValueError("Model manifest digest mismatch")
    spec = home.json_object(raw)
    if spec["model"] != binding.model or spec["backend"] != binding.backend:
        raise ValueError("Model manifest identity mismatch")
    files = spec["files"]
    if not isinstance(files, dict) or not files or root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid immutable asset directory")
    actual = set()
    for path in root.rglob("*"):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Linked model asset")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        if name not in files or not path.is_file():
            raise ValueError("Unexpected model asset")
        actual.add(name)
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != files[name]:
                raise ValueError("Model asset digest mismatch")
    if actual != set(files):
        raise ValueError("Incomplete model asset directory")
    return spec


class ModelEngine:
    def __init__(self, binding, root, manifest):
        spec = verified_assets(root, manifest, binding)
        self.backend = binding.backend
        packages = spec["packages"]
        required = {"llama_cpp": {"llama-cpp-python"}, "all19_hf": {"transformers", "torch", "safetensors"},
                    "faster_whisper": {"faster-whisper", "ctranslate2"}}[self.backend]
        if not isinstance(packages, dict) or not required.issubset(packages):
            raise ValueError("Runtime package pins are incomplete")
        if any(version(name) != expected for name, expected in packages.items()):
            raise ValueError("Installed runtime differs from the approved manifest")
        if self.backend == "llama_cpp":
            from llama_cpp import Llama
            name = spec["entrypoint"]
            if name not in spec["files"] or not name.endswith(".gguf"):
                raise ValueError("A verified GGUF entrypoint is required")
            self.engine = Llama(model_path=str(root / name), n_gpu_layers=-1, verbose=False,
                                n_ctx=spec["context_length"])
        elif self.backend == "all19_hf":
            from services.whisper.all19_asr import All19ASRRuntime
            self.engine = All19ASRRuntime(root)
            self.engine._load_model()
        else:
            from faster_whisper import WhisperModel
            if not {"model.bin", "config.json", "tokenizer.json"}.issubset(spec["files"]):
                raise ValueError("The complete local CTranslate2 model and tokenizer are required")
            self.engine = WhisperModel(str(root), device="cuda", compute_type="float16", local_files_only=True)

    def suggest(self, path, start, end):
        if self.backend == "all19_hf":
            return self.engine.reinfer(path, start, end)
        rows, _ = self.engine.transcribe(path, language="zh", clip_timestamps=[start, end])
        return " ".join(row.text.strip() for row in rows)

    def run(self, operation, payload):
        if operation == lab.CHAT:
            result = self.engine.create_chat_completion(**payload)
            return {"choices": result["choices"], "object": "chat.completion", "usage": result.get("usage")}
        raw = base64.b64decode(payload["wav_base64"], validate=True)
        lab.validate_wav(raw)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audio.wav"
            path.write_bytes(raw)
            if operation == lab.SUGGEST:
                start, end, offset = (payload[k] for k in ("start_sec", "end_sec", "audio_offset_sec"))
                text = self.suggest(str(path), start - offset, end - offset)
                return {"start_sec": start, "end_sec": end, "text": text}
            if self.backend == "all19_hf":
                spans = payload["segments"]
                if payload.get("segment_mode") == "native_sentences":
                    rows, _ = self.engine.transcribe(str(path), segments=spans)
                    return {"segments": rows, "segment_mode": "native_sentences"}
                result = []
                for span in spans:
                    rows, _ = self.engine.transcribe(str(path), segments=[span])
                    result.append(dict(span, text=" ".join(row["text"] for row in rows)))
                return {"segments": result}
            rows, _ = self.engine.transcribe(str(path), language="zh")
            return {"segments": [{"start": r.start, "end": r.end, "text": r.text} for r in rows]}


class Worker(home.BoundedServer):
    identify = home.GatewayServer.identify

    def __init__(self, port, token_file, binding, engine, active_file):
        self.clients = {"gateway": token_file}
        self.binding = binding
        self.engine = engine
        self.active_file = active_file
        super().__init__(port, WorkerHandler)

    def ready(self):
        parent = self.active_file.parent
        return parent.is_dir() and os.access(parent, os.W_OK) and not os.path.lexists(self.active_file)

    def execute(self, request):
        binding = self.binding
        if not binding.matches(request):
            raise lab.error(409, "runtime_id_mismatch")
        operation = request["operation"]
        if lab.CAPABILITY.get(operation) not in lab.CAPABILITIES[binding.backend]:
            raise lab.error(400, "unsupported_capability")
        try:
            fd = os.open(self.active_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise lab.error(429, "worker_busy") from None
        os.close(fd)
        # An uncertain engine failure or process death leaves the slot fenced.
        # A client disconnect does not interrupt the owning execution thread.
        try:
            result = self.engine.run(operation, request["input"])
        except Exception:
            raise lab.error(502, "execution_failed", dispatched=True) from None
        self.active_file.unlink()
        return {**result, **binding.identity()}


class WorkerHandler(home.LocalHandler):
    def route(self, method):
        try:
            if not self.server.identify(self.headers.get_all("Authorization", [])):
                raise lab.error(401, "unauthorized")
            if method == "GET" and self.path == "/ready":
                b = self.server.binding
                self.reply(200, {**b.identity(), "backend": b.backend, "ready": self.server.ready()})
            elif method == "POST" and self.path == "/execute":
                request = self.read_body(1600 * 1024)
                self.ingress.cancel()
                self.reply(200, self.server.execute(request))
            else:
                raise lab.error(404, "not_found")
        except home.ApiError as exc:
            self.reply(exc.status, exc.body)
        except (ValueError, KeyError, TypeError):
            self.reply(400, lab.error(400, "invalid_request").body)
        except OSError:
            self.reply(503, lab.error(503, "worker_state_unavailable", dispatched=True).body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    row = home.json_object(parser.parse_args().config.read_bytes())
    binding = lab.Binding(**row["binding"])
    active = home.private_path(row["active_file"])
    if active.exists() or not active.parent.is_dir():
        raise ValueError("Resolve the outstanding execution or missing state directory before loading")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    engine = ModelEngine(binding, home.private_path(row["assets"]), home.private_path(row["manifest"]))
    with Worker(home.bounded_integer(row["port"], 1, 65535), home.private_path(row["token_file"]),
                binding, engine, active) as worker:
        worker.serve_forever()


if __name__ == "__main__":
    main()
