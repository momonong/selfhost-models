"""Version-pinned CBALL profile of the loopback gateway."""
import tempfile
import threading
from contextlib import ExitStack
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

from . import home_api as home
from . import cball_audio as audio

BASE = "/selfhost/v1/"
CHAT = "chat/completions"
TRANSCRIBE = "audio/transcriptions"
SUGGEST = "audio/segment-suggestions"
CAPABILITY = {CHAT: "chat", TRANSCRIBE: "transcription", SUGGEST: "segment_suggestions"}
CAPABILITIES = {
    "llama_cpp": {"chat"},
    "all19_hf": {"transcription", "der_segments", "native_sentences", "segment_suggestions"},
    "faster_whisper": {"transcription", "segment_suggestions"},
}


def error(status, code, *, dispatched=False):
    return home.ApiError(status, code, code.replace("_", " "), dispatched=dispatched)


def number(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


@dataclass(frozen=True)
class Binding:
    model: str
    model_version: str
    runtime_id: str
    backend: str

    def __post_init__(self):
        for name in (self.model, self.runtime_id):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", name):
                raise ValueError("Invalid deployment identity")
        if not re.fullmatch(r"[a-f0-9]{64}", self.model_version) or self.backend not in CAPABILITIES:
            raise ValueError("Invalid model manifest digest or backend")

    def identity(self):
        return dict(model=self.model, model_version=self.model_version, runtime_id=self.runtime_id)

    def matches(self, reply):
        return isinstance(reply, dict) and all(reply.get(k) == v for k, v in self.identity().items())


def prepare_audio(route, fields, binding, duration):
    payload = {}
    if route == SUGGEST:
        if fields.keys() != {"start_sec", "end_sec", "audio_offset_sec"}:
            raise error(400, "invalid_fields")
        times = {k: float(v) for k, v in fields.items()}
        start, end, offset = (times[k] for k in ("start_sec", "end_sec", "audio_offset_sec"))
        if not all(number(t) for t in times.values()) or not offset <= start < end <= offset + duration:
            raise error(422, "segment_out_of_bounds")
        return {**payload, **times}
    if fields.pop("response_format", None) != "verbose_json" or fields.keys() - {"segments", "segment_mode"}:
        raise error(400, "invalid_fields")
    caps = CAPABILITIES[binding.backend]
    if "segment_mode" in fields:
        if fields["segment_mode"] != "native_sentences" or "native_sentences" not in caps or "segments" not in fields:
            raise error(400, "unsupported_segment_mode")
        payload["segment_mode"] = fields["segment_mode"]
    if "segments" in fields:
        if "der_segments" not in caps:
            raise error(400, "unsupported_der_segments")
        spans = json.loads(fields["segments"])
        if not isinstance(spans, list) or len(spans) > audio.MAX_SPANS:
            raise error(422, "invalid_segments")
        for span in spans:
            if (not isinstance(span, dict) or not number(span.get("start")) or not number(span.get("end"))
                    or not span["start"] < span["end"] <= duration or
                    span.get("speaker") not in ("Adult", "Child", "Overlap")):
                raise error(422, "invalid_segments")
        payload["segments"] = spans
    elif binding.backend == "all19_hf":
        raise error(422, "der_segments_required")
    return payload


def prepare_chat(fields):
    if fields.keys() - {"messages", "max_tokens", "temperature", "top_p", "response_format"}:
        raise error(400, "invalid_fields")
    messages = fields.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 64:
        raise error(400, "invalid_messages")
    for row in messages:
        if (not isinstance(row, dict) or row.keys() != {"role", "content"}
                or row["role"] not in ("system", "user", "assistant") or not isinstance(row["content"], str)):
            raise error(400, "invalid_messages")
    maximum = fields.get("max_tokens", 512)
    if type(maximum) is not int or not 1 <= maximum <= 8192:
        raise error(400, "invalid_token_limit")
    for key, high in (("temperature", 2), ("top_p", 1)):
        if key in fields and (not number(fields[key]) or fields[key] > high):
            raise error(400, "invalid_sampling")
    if "response_format" in fields and fields["response_format"] != {"type": "json_object"}:
        raise error(400, "unsupported_response_format")
    return dict(fields, max_tokens=maximum)


class Deployment:
    def __init__(self, binding, upstream):
        self.binding = binding
        self.upstream = upstream

    def ready(self):
        try:
            probe = self.upstream.request("GET", "/ready", 2)
            return (self.binding.matches(probe) and probe.get("backend") == self.binding.backend
                    and probe.get("ready") is True
                    and (self.binding.backend == "llama_cpp" or probe.get("audio_wire") == audio.WIRE))
        except (home.TransportError, OSError, ValueError):
            return False

    def run(self, route, payload, wav=None):
        if not self.ready():
            raise error(503, "worker_not_ready")
        request = {**self.binding.identity(), "operation": route, "input": payload}
        if wav is None:
            exchange = self.upstream.response("POST", "/execute", 580, request)
        else:
            chunks, length = audio.private_body(request, wav)
            exchange = self.upstream.response("POST", "/execute-audio", 580, body_stream=chunks,
                                              content_length=length, content_type=audio.WIRE)
        try:
            with exchange as response:
                result = home.json_response(response, limit=4 * 1024 * 1024 if wav is not None else home.MAX_UPSTREAM_BODY)
                if response.status != 200:
                    info = (result or {}).get("error")
                    if isinstance(info, dict) and info.get("dispatched") is False and response.status in (409, 429, 503):
                        raise error(response.status, "runtime_id_mismatch" if response.status == 409 else "worker_unavailable")
                    raise error(502, "execution_failed", dispatched=True)
        except home.TransportError as exc:
            raise home.transport_failure(exc, generation=True) from None
        if not self.binding.matches(result):
            raise error(502, "execution_runtime_mismatch", dispatched=True)
        return result


class LabGateway(home.BoundedServer):
    identify = home.GatewayServer.identify

    def allowed_models(self, headers):
        caller = self.identify(headers.get_all("Authorization", []))
        return self.grants.get(caller) if caller else None

    def __init__(self, port, clients, deployments, grants):
        self.audio_slots = threading.BoundedSemaphore(2)
        self.clients = clients
        self.deployments = {}
        self.grants = grants
        for deployment in deployments:
            b = deployment.binding
            key = (b.model, b.model_version)
            if key in self.deployments:
                raise ValueError("Duplicate model version")
            self.deployments[key] = deployment
        super().__init__(port, LabHandler)


class LabHandler(home.LocalHandler):
    def route(self, method):
        try:
            if self.path in ("/selfhost", "/selfhost/") and method == "GET":
                page = Path(__file__).with_name("cball_ui.html").read_bytes()
                self.response_headers(200, "text/html; charset=utf-8", len(page), {"Referrer-Policy": "no-referrer"})
                self.wfile.write(page)
                return
            if not self.path.startswith(BASE):
                raise error(404, "not_found")
            allowed = self.server.allowed_models(self.headers)
            if allowed is None:
                raise error(401, "unauthorized")
            route = self.path[len(BASE):]
            if route == "models" and method == "GET":
                self.ingress.cancel()
                records = []
                upload_available = self.server.audio_slots.acquire(blocking=False)
                if upload_available:
                    self.server.audio_slots.release()
                for dep in self.server.deployments.values():
                    b = dep.binding
                    if b.model in allowed:
                        asr = "transcription" in CAPABILITIES[b.backend]
                        records.append(dict(id=b.model, model_version=b.model_version, runtime_id=b.runtime_id,
                                            backend=b.backend, capabilities=dict.fromkeys(CAPABILITIES[b.backend], True),
                                            ready=(upload_available or not asr) and dep.ready()))
                        if asr:
                            records[-1].update(max_audio_seconds=audio.MAX_SECONDS,
                                               max_der_spans=audio.MAX_SPANS if b.backend == "all19_hf" else 0)
                self.reply(200, {"object": "list", "data": records})
                return
            if route not in CAPABILITY:
                raise error(404, "not_found")
            if method != "POST":
                raise error(405, "method_not_allowed")
            with ExitStack() as scope:
                wav = None
                if route == CHAT:
                    fields = self.read_body(65536)
                else:
                    scope.enter_context(audio.upload_slot(self.server))
                    try:
                        wav = scope.enter_context(tempfile.TemporaryFile())
                        with audio.upload_deadline(self):
                            fields, duration = audio.multipart(self, wav)
                        wav.flush()
                    except OSError:
                        raise error(503, "upload_unavailable") from None
                model = fields.pop("model")
                version = fields.pop("model_version")
                if model not in allowed:
                    raise error(403, "model_forbidden")
                dep = self.server.deployments.get((model, version))
                if dep is None:
                    raise error(404, "model_version_unavailable")
                if CAPABILITY[route] not in CAPABILITIES[dep.binding.backend]:
                    raise error(400, "unsupported_capability")
                if route != CHAT and fields.pop("expected_runtime_id") != dep.binding.runtime_id:
                    raise error(409, "runtime_id_mismatch")
                payload = prepare_chat(fields) if route == CHAT else prepare_audio(route, fields, dep.binding, duration)
                self.ingress.cancel()
                self.reply(200, dep.run(route, payload, wav))
        except home.ApiError as exc:
            audio.reply_error(self, exc)
        except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
            audio.reply_error(self, error(400, "invalid_request"))


def serve(path, *, server_class=LabGateway):
    config = home.json_object(Path(path).read_bytes())
    port = home.bounded_integer(config["port"], 1, 65535)
    clients = {name: home.private_path(row["token_file"]) for name, row in config["clients"].items()}
    grants = {}
    for name, row in config["clients"].items():
        models = row["models"]
        if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
            raise ValueError("Configure each caller's explicit list of model IDs")
        grants[name] = set(models)
    ports = {port}
    tokens = set()
    deployments = []
    files = list(clients.values())
    for row in config["deployments"]:
        worker_port = home.bounded_integer(row["port"], 1, 65535)
        if worker_port in ports:
            raise ValueError("Duplicate service port")
        ports.add(worker_port)
        token_file = home.private_path(row["token_file"])
        files.append(token_file)
        deployments.append(Deployment(Binding(**row["binding"]), home.Upstream(worker_port, token_file)))
    for path in files:
        token = home.read_bearer(path)
        if not token or token in tokens:
            raise ValueError("Each caller and worker needs a distinct bearer")
        tokens.add(token)
    with server_class(port, clients, deployments, grants) as server:
        server.serve_forever()
