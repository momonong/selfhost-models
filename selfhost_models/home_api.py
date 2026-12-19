#!/usr/bin/env python3
"""Loopback gateway for Selfhost text models and private H3 video jobs."""

import argparse
import collections
from contextlib import ExitStack, contextmanager
import hmac
import http.client
import json
import os
import re
import secrets
import select
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from selfhost_models.h3_media import MAX_SECONDS, MAX_VIDEO_REQUEST, decode_guide, segment_lengths

LOOPBACK = "127.0.0.1"
MODELS_PATH = "/v1/models"
CHAT_PATH = "/v1/chat/completions"
WORKBENCH_STATE = "/v1/workbench/state"
VIDEO_MODEL = "minimax-h3"
VIDEO_ID = re.compile(r"[0-9a-f]{32}")
VIDEO_STATUSES = ("queued", "in_progress", "completed", "failed")
VIDEO_RANGE = re.compile(r"bytes=([0-9]{0,12})-([0-9]{0,12})")
MAX_VIDEO_BYTES = 64 * 1024 * 1024
VIDEO_RETRY_SECONDS = "15"
METHODS = {MODELS_PATH: "GET", CHAT_PATH: "POST"}
QWEN = "qwen4-35b-a3b"
DEEPSEEK = "deepseek-v4-flash"
PUBLIC_MODELS = (QWEN, DEEPSEEK)
STREAM_TOKEN_LIMIT = 8192
STREAM_TIMEOUT = 1200
KNOWLEDGE_CLIENT = "knowledge-hub"
MAX_STREAM_REQUEST = 256 * 1024
UPSTREAM_CHAT = "/v1/chat/completions"
MAX_BODY = 32 * 1024
MAX_CHUNKS = 1024
MAX_UPSTREAM_BODY = 256 * 1024
MAX_TEXT = 8000
NOTES_CHAT_BODY = 128 * 1024
NOTES_CHAT_TEXT = 24_000
TOKEN = re.compile(rb"[A-Za-z0-9._~+/-]{1,512}=*")
REQUEST_KEY = re.compile(r"[A-Za-z0-9._~-]{1,128}")
LOAD_WAIT_SECONDS = 5
KEY_RETENTION_SECONDS = 600
MAX_REQUEST_KEYS = 2048
SYSTEMD_CREDENTIAL_DIRECTORY = Path("/run/credentials/momonong-selfhost.service")
SYSTEMD_BEARER_NAMES = frozenset(("spark.key", "qwen.key", "integration.key", "notes-client.key", "web-portal.key",
                                  "knowledge-hub-client.key", "kaching-client.key", "chapters-client.key"))
PORTAL_CREDENTIAL_DIRECTORY = Path("/run/credentials/momonong-selfhost-web.service")
PORTAL_CLIENT = "web-portal"
MEMBER_HEADER = "X-Selfhost-Member"


class ApiError(Exception):
    def __init__(self, status, code, message, *, dispatched=False, headers=None):
        super().__init__(message)
        self.status = status
        self.body = {"error": {"type": code, "code": code, "message": message, "dispatched": dispatched}}
        self.headers = headers or {}


class TransportError(Exception):
    def __init__(self, sent, timed_out):
        self.sent = sent
        self.timed_out = timed_out


def service_acl_only(fd, uid, permission):
    # Linux system.posix_acl_access v2 stores (tag, permission, id) entries.
    # The stat group bits reflect the mask, not the owning group's ACL entry.
    no_id = 0xffffffff
    entries = (
        (0x01, permission, no_id),  # Owner
        (0x02, permission, uid),    # Only this service user
        (0x04, 0, no_id),          # Owning group
        (0x10, permission, no_id), # Mask
        (0x20, 0, no_id),          # Other
    )
    expected = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)
    try:
        return os.getxattr(fd, "system.posix_acl_access") == expected
    except OSError:
        return False


def is_systemd_bearer(directory, fd, info):
    uid = os.geteuid()
    if directory is None or uid == 0 or stat.S_IMODE(info.st_mode) != 0o440:
        return False
    parent = os.fstat(directory)
    return (info.st_uid == info.st_gid == parent.st_uid == parent.st_gid == 0 and info.st_nlink == 1
            and stat.S_IMODE(parent.st_mode) == 0o550
            and service_acl_only(directory, uid, 5) and service_acl_only(fd, uid, 4))


def read_bearer(path):
    path = Path(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with ExitStack() as files:
        directory = None
        unit_file = ((path.parent == SYSTEMD_CREDENTIAL_DIRECTORY and path.name in SYSTEMD_BEARER_NAMES)
                     or (path.parent == PORTAL_CREDENTIAL_DIRECTORY and path.name == "web-portal.key"))
        if unit_file and os.environ.get("CREDENTIALS_DIRECTORY") == str(path.parent):
            directory = os.open(path.parent, flags | os.O_DIRECTORY)
            files.callback(os.close, directory)
        fd = os.open(path.name if directory is not None else path, flags, dir_fd=directory)
        stream = files.enter_context(os.fdopen(fd, "rb"))
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode)
                or (info.st_mode & 0o077 and not is_systemd_bearer(directory, fd, info))):
            raise ValueError("Bearer files must be private regular files.")
        raw = stream.read(1025)
    token = raw.rstrip(b"\r\n")
    if len(raw) > 1024 or (token and not TOKEN.fullmatch(token)):
        raise ValueError("Invalid bearer file contents.")
    return token or None


def private_path(value):
    if not isinstance(value, str) or not Path(value).is_absolute() or "\x00" in value:
        raise ValueError("Bearer file paths must be absolute.")
    return Path(value)


def bounded_integer(value, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"An integer between {lower} and {upper} is required.")
    return value


def model_id(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or not value.isascii() or not value.isprintable():
        raise ValueError("Invalid configured llama.cpp model ID.")
    return value


def json_object(data):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key.")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError("Invalid JSON constant.")

    result = json.loads(data.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=invalid_constant)
    if not isinstance(result, dict):
        raise ValueError("A JSON object is required.")
    return result


@dataclass(frozen=True)
class Upstream:
    port: int
    token_file: Path

    @contextmanager
    def response(self, method, path, timeout, payload=None, *, before_send=None, owner=None, byte_range=None):
        try:
            token = read_bearer(self.token_file)
        except (OSError, ValueError):
            raise TransportError(False, False) from None
        if token is None:
            raise TransportError(False, False)
        headers = {"Authorization": "Bearer " + token.decode("ascii"), "Accept": "application/json"}
        if payload is not None and payload.get("stream") is True:
            headers["Accept"] = "text/event-stream"
        if owner is not None:
            headers["X-Selfhost-Owner"] = owner
        if byte_range is not None:
            headers["Range"] = byte_range
        if path.endswith("/content"):
            headers["Accept"] = "video/mp4"
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=path == "/videos").encode("utf-8")
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection(LOOPBACK, self.port, timeout=timeout)
        deadline = time.monotonic() + timeout
        expired = threading.Event()
        timer = None
        sent = False
        try:
            connection.connect()
            upstream_socket = connection.sock
            if before_send is not None:
                before_send()

            def terminate():
                expired.set()
                interrupt_socket(upstream_socket)

            timer = threading.Timer(max(0, deadline - time.monotonic()), terminate)
            timer.daemon = True
            timer.start()
            sent = True
            connection.request(method, path, body, headers)
            with connection.getresponse() as response:
                yield response
                if expired.is_set():
                    raise TransportError(True, True)
        except (OSError, http.client.HTTPException) as error:
            raise TransportError(sent, expired.is_set() or isinstance(error, TimeoutError)) from None
        finally:
            if timer is not None:
                timer.cancel()
            connection.close()

    def request(self, method, path, timeout, payload=None, *, before_send=None):
        with self.response(method, path, timeout, payload, before_send=before_send) as response:
            data = json_response(response)
            return data if response.status == 200 else None


def json_response(response):
    data = response.read(MAX_UPSTREAM_BODY + 1)
    if len(data) > MAX_UPSTREAM_BODY or response.length not in (None, 0):
        raise TransportError(True, False)
    try:
        return json_object(data)
    except (ValueError, RecursionError):
        return None


@dataclass(frozen=True)
class Config:
    listen_port: int
    clients: dict
    qwen: Upstream
    spark: Upstream
    model_ids: dict
    control_timeout: int
    upstream_timeout: int
    client_models: dict
    borrow_client: str | None = None
    borrow_socket: Path | None = None
    borrow_pending: Path | None = None
    video: Upstream | None = None
    video_owner_file: Path | None = None

    @classmethod
    def load(cls, path):
        try:
            return cls.from_dict(json_object(Path(path).read_bytes()))
        except (OSError, RecursionError) as error:
            raise ValueError("Gateway configuration could not be read.") from error

    @classmethod
    def from_dict(cls, raw):
        try:
            if raw.keys() - {"listen_port", "clients", "qwen", "spark",
                             "control_timeout_seconds", "upstream_timeout_seconds", "video", "client_models", "spark_borrow"}:
                raise ValueError("Unknown gateway setting.")
            clients = raw["clients"]
            if not isinstance(clients, dict) or not 1 <= len(clients) <= 64:
                raise ValueError("Configure between 1 and 64 client bearer files.")
            clients = {name: private_path(file) for name, file in clients.items()}
            qwen_config, spark_config = raw["qwen"], raw["spark"]
            if set(qwen_config) != {"port", "token_file", "model"}:
                raise ValueError("Invalid Qwen settings.")
            if set(spark_config) != {"port", "token_file", "models"}:
                raise ValueError("Invalid Spark settings.")
            if not isinstance(spark_config["models"], dict) or set(spark_config["models"]) - {DEEPSEEK}:
                raise ValueError("Configure the DeepSeek Spark model ID.")
            models = {QWEN: model_id(qwen_config["model"])}
            models.update({alias: model_id(value) for alias, value in spark_config["models"].items()})
            qwen = Upstream(bounded_integer(qwen_config["port"], 1, 65535), private_path(qwen_config["token_file"]))
            spark = Upstream(bounded_integer(spark_config["port"], 1, 65535), private_path(spark_config["token_file"]))
            listen = bounded_integer(raw.get("listen_port", 18601), 1, 65535)
            if len({qwen.port, spark.port, listen}) != 3:
                raise ValueError("Gateway and upstream ports must differ.")
            if len({*clients.values(), qwen.token_file, spark.token_file}) != len(clients) + 2:
                raise ValueError("Each client and upstream requires a separate bearer file.")
            tokens = [read_bearer(qwen.token_file), read_bearer(spark.token_file)]
            if None in tokens:
                raise ValueError("Both upstream bearer files must be populated.")
            used_ports = {qwen.port, spark.port, listen}
            used_paths = {*clients.values(), qwen.token_file, spark.token_file}
            grants = raw.get("client_models", {})
            if not isinstance(grants, dict) or grants.keys() - clients.keys():
                raise ValueError("Model grants must belong to configured clients.")
            policies = {}
            for name in clients:
                defaults = (*models, VIDEO_MODEL)
                if "client_models" in raw and name not in ("integration", PORTAL_CLIENT, "demo") and name not in grants:
                    raise ValueError("Configure explicit model grants for the application.")
                names = grants.get(name, list(defaults))
                supported = set(defaults)
                if name == KNOWLEDGE_CLIENT and names != [QWEN]:
                    raise ValueError("Knowledge Hub requires an explicit Qwen-only grant.")
                if not isinstance(names, list) or not names or any(
                        not isinstance(item, str) or item not in supported for item in names):
                    raise ValueError("Unknown or unavailable client model grant.")
                policies[name] = frozenset(names)
            borrow_client, borrow_socket, borrow_pending = None, None, None
            if "spark_borrow" in raw:
                entry = raw["spark_borrow"]
                if not isinstance(entry, dict) or set(entry) != {"client", "socket", "pending_file"}:
                    raise ValueError("Invalid Spark borrow configuration.")
                borrow_client = entry["client"]
                if (borrow_client in (PORTAL_CLIENT, "integration", "demo")
                        or policies.get(borrow_client) != {DEEPSEEK}):
                    raise ValueError("Spark borrow requires a dedicated single-model caller.")
                borrow_socket = private_path(entry["socket"])
                borrow_pending = private_path(entry["pending_file"])
                parent = borrow_pending.parent.stat()
                if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o077
                        or borrow_socket == borrow_pending or used_paths.intersection((borrow_socket, borrow_pending))):
                    raise ValueError("Use a separate borrow socket and service-private state directory.")
                used_paths.update((borrow_socket, borrow_pending))
            for file in clients.values():
                try:
                    token = read_bearer(file)
                except FileNotFoundError:
                    continue
                if token is not None:
                    tokens.append(token)
            if len(set(tokens)) != len(tokens):
                raise ValueError("Each client and upstream requires a distinct bearer.")
            control_timeout = bounded_integer(raw.get("control_timeout_seconds", 10), 1, 30)
            upstream_timeout = bounded_integer(raw.get("upstream_timeout_seconds", 85), 1, 100)
            if control_timeout + upstream_timeout > 110:
                raise ValueError("Combined upstream timeouts must be at most 110 seconds.")
            video, owner_file = None, None
            if "video" in raw:
                settings = raw["video"]
                if not isinstance(settings, dict) or settings.keys() != {"port", "owner_key_file"}:
                    raise ValueError("Invalid video settings.")
                port = bounded_integer(settings["port"], 1, 65535)
                if port in used_ports:
                    raise ValueError("The video upstream requires a distinct port.")
                owner_file = private_path(settings["owner_key_file"])
                if owner_file in used_paths:
                    raise ValueError("The video owner key must have a distinct path.")
                video = Upstream(port, spark.token_file)
            return cls(listen, clients, qwen, spark, models, control_timeout, upstream_timeout,
                       policies, borrow_client, borrow_socket, borrow_pending, video, owner_file)
        except (KeyError, TypeError, OSError, RecursionError) as error:
            raise ValueError("Gateway settings or bearer files could not be read.") from error


def text_request(raw, *, native_qwen=None, character_limit=MAX_TEXT):
    # Existing local OpenAI clients use the worker's canonical ID and completion-token field.
    streaming = raw.get("stream", False)
    if type(streaming) is not bool:
        raise ValueError("stream must be a boolean.")
    maximum_limit = STREAM_TOKEN_LIMIT if streaming else 512
    if native_qwen is not None and raw.get("model") in (QWEN, native_qwen):
        raw = dict(raw, model=QWEN)
        if "max_completion_tokens" in raw:
            if "max_tokens" in raw:
                raise ValueError("Provide one output token limit.")
            raw["max_tokens"] = raw.pop("max_completion_tokens")
            maximum_limit = STREAM_TOKEN_LIMIT if streaming else 1024
    if "stream_options" in raw:
        options = raw["stream_options"]
        if (not streaming or not isinstance(options, dict) or set(options) != {"include_usage"}
                or type(options["include_usage"]) is not bool):
            raise ValueError("stream_options requires streaming and a boolean include_usage.")
    if raw.keys() - {"model", "messages", "max_tokens", "stream", "stream_options"}:
        raise ValueError("Unsupported text request field.")
    model = raw.get("model")
    if model not in PUBLIC_MODELS:
        raise ValueError("Choose one of the listed models.")
    maximum = bounded_integer(raw.get("max_tokens", maximum_limit if streaming else None), 1, maximum_limit)
    messages = text_messages(raw, 8, character_limit)
    return model, maximum, messages


def text_messages(raw, count_limit, character_limit):
    messages = raw.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= count_limit:
        raise ValueError("Invalid message count.")
    characters = 0
    for message in messages:
        if not isinstance(message, dict) or message.keys() != {"role", "content"}:
            raise ValueError("Messages must contain role and content.")
        if message["role"] not in ("system", "user", "assistant"):
            raise ValueError("Choose system, user or assistant as the message role.")
        content = message["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Message content must be nonempty text.")
        content.encode("utf-8")
        characters += len(content)
    if characters > character_limit:
        raise ValueError("Message content exceeds the character limit.")
    return messages


def knowledge_request(raw):
    # This private client needs long documents and a JSON schema on the shared desktop slot.
    if raw.get("model") != QWEN:
        raise forbidden()
    if raw.keys() - {"model", "messages", "max_tokens", "stream", "stream_options",
                     "reasoning_effort", "temperature", "response_format"}:
        raise ValueError("Unsupported Knowledge Hub option.")
    if raw.get("stream") is not True or raw.get("reasoning_effort", "none") != "none":
        raise ValueError("Knowledge Hub requires a text stream without reasoning.")
    if "stream_options" in raw:
        options = raw["stream_options"]
        if not isinstance(options, dict) or set(options) != {"include_usage"} or options["include_usage"] is not True:
            raise ValueError("Invalid stream options.")
    maximum = bounded_integer(raw.get("max_tokens"), 1, 4096)
    messages = text_messages(raw, 128, MAX_STREAM_REQUEST)
    structured = {}
    if "temperature" in raw:
        temperature = raw["temperature"]
        if type(temperature) not in (float, int) or not 0 <= temperature <= 2:
            raise ValueError("Invalid temperature.")
        structured["temperature"] = temperature
    if "response_format" in raw:
        fmt = raw["response_format"]
        if fmt != {"type": "json_object"}:
            if (not isinstance(fmt, dict) or set(fmt) != {"type", "json_schema"}
                    or fmt["type"] != "json_schema"):
                raise ValueError("Invalid response format.")
            schema = fmt["json_schema"]
            if (not isinstance(schema, dict) or schema.keys() - {"name", "strict", "schema"}
                    or not isinstance(schema.get("name"), str) or not schema["name"].strip()
                    or type(schema.get("strict", False)) is not bool or not isinstance(schema.get("schema"), dict)):
                raise ValueError("Invalid JSON schema.")
        structured["response_format"] = fmt
    return QWEN, maximum, messages, structured


def upstream_error(*, dispatched=False):
    return ApiError(502, "upstream_error", "The model backend returned an invalid or unsuccessful response.",
                    dispatched=dispatched)


def loading():
    return ApiError(503, "model_loading", "The selected model is loading. No generation was dispatched.",
                    headers={"Retry-After": str(LOAD_WAIT_SECONDS)})


def forbidden():
    return ApiError(403, "model_forbidden", "This model is unavailable to this caller on this route.")


def busy():
    return ApiError(429, "busy", "This backend is serving another request. No generation was dispatched.")


def unknown(*, dispatched=False):
    return ApiError(503 if not dispatched else 502, "upstream_outcome_unknown",
                    "An upstream operation could not be confirmed. Contact the service operator.",
                    dispatched=dispatched)


def transport_failure(error, *, generation=False):
    dispatched = generation and error.sent
    if error.timed_out:
        return ApiError(504, "upstream_timeout", "The upstream operation exceeded its response deadline.",
                        dispatched=dispatched)
    if dispatched:
        return unknown(dispatched=True)
    return ApiError(502, "upstream_unavailable", "The upstream operation could not be completed.")


def completion(raw, expected_model, public_model):
    if not raw or "error" in raw or raw.get("model") != expected_model:
        raise upstream_error(dispatched=True)
    choices = raw.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise upstream_error(dispatched=True)
    choice = choices[0]
    message = choice.get("message")
    finish = choice.get("finish_reason")
    if not isinstance(message, dict) or message.get("role") != "assistant" or finish not in ("stop", "length"):
        raise upstream_error(dispatched=True)
    if message.get("tool_calls"):
        raise upstream_error(dispatched=True)
    content = message.get("content")
    if isinstance(content, str) and content.lstrip().startswith("<think>"):
        content = content.partition("</think>")[2].lstrip()
    if not isinstance(content, str) or not content.strip():
        raise ApiError(502, "empty_answer", "The model returned no visible answer.", dispatched=True)
    try:
        content.encode("utf-8")
    except UnicodeError:
        raise upstream_error(dispatched=True) from None
    result = {
        "id": "chatcmpl-" + uuid.uuid4().hex,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": public_model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
    }
    usage = public_usage(raw)
    if usage is not None:
        result["usage"] = usage
    return result


def public_usage(raw):
    usage = raw.get("usage")
    counts = ("prompt_tokens", "completion_tokens", "total_tokens")
    if isinstance(usage, dict) and all(type(usage.get(key)) is int and usage[key] >= 0 for key in counts):
        return {key: usage[key] for key in counts}
    return None


def generation_timings(raw):
    # Compare inference at the engine, excluding loading, transport and queue time.
    times = raw.get("timings")
    if isinstance(times, dict):
        n, ms, speed = times.get("predicted_n"), times.get("predicted_ms"), times.get("predicted_per_second")
        if (type(n) is int and 0 < n <= STREAM_TOKEN_LIMIT
                and type(ms) in (int, float) and 0 < ms <= STREAM_TIMEOUT * 1000
                and type(speed) in (int, float) and 0 < speed < 1_000_000):
            result = {"predicted_n": n, "predicted_ms": ms, "predicted_per_second": speed}
            prompt_ms = times.get("prompt_ms")
            if type(prompt_ms) in (int, float) and 0 <= prompt_ms <= STREAM_TIMEOUT * 1000:
                result["prompt_ms"] = prompt_ms
            return result
    return None


class DemoLimits:
    def __init__(self):
        self.lock = threading.Lock()
        self.attempts = collections.deque()
        self.generations = collections.deque()

    def check(self, *, generation=False):
        with self.lock:
            now = time.monotonic()
            for events in (self.attempts, self.generations):
                while events and events[0] <= now - 60:
                    events.popleft()
            if len(self.generations) >= 6 or (not generation and len(self.attempts) >= 30):
                raise ApiError(429, "rate_limit", "The demo request limit has been reached.")
            (self.generations if generation else self.attempts).append(now)


class RequestKeys:
    def __init__(self):
        self.lock = threading.Lock()
        self.accepted = collections.OrderedDict()

    def check(self, key, *, record=False, reserve_demo=None):
        with self.lock:
            now = time.monotonic()
            while self.accepted and next(iter(self.accepted.values())) <= now - KEY_RETENTION_SECONDS:
                self.accepted.popitem(last=False)
            if key in self.accepted:
                raise ApiError(409, "duplicate_request", "This request key was already accepted for dispatch.",
                               dispatched=True)
            if len(self.accepted) >= MAX_REQUEST_KEYS:
                raise busy()
            if record:
                if reserve_demo is not None:
                    reserve_demo()
                self.accepted[key] = now

    def forget(self, key):
        with self.lock:
            self.accepted.pop(key, None)


def video_owner_key(path):
    parent = path.parent.stat()
    if parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ValueError("Video ownership requires a private state directory.")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        with tempfile.NamedTemporaryFile(dir=path.parent) as stage:
            stage.write(secrets.token_bytes(32))
            stage.flush()
            os.fsync(stage.fileno())
            try:
                os.link(stage.name, path)
            except FileExistsError:
                pass
        parent_fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Video ownership requires a private key file.")
        value = stream.read(33)
    if len(value) != 32:
        raise ValueError("The video ownership key is invalid.")
    return value


def video_unavailable():
    return ApiError(503, "video_unavailable", "H3 video generation is unavailable.")


def video_busy():
    return ApiError(503, "video_busy", "Spark is serving another job. No video job was submitted.",
                    headers={"Retry-After": VIDEO_RETRY_SECONDS})


def video_missing():
    return ApiError(404, "not_found", "This video or result is unavailable.")


def video_job(data, expected_id=None, *, dispatched=False):
    if not data or "error" in data:
        raise upstream_error(dispatched=dispatched)
    job_id = data.get("id")
    if (not isinstance(job_id, str) or not VIDEO_ID.fullmatch(job_id)
            or (expected_id is not None and job_id != expected_id)
            or data.get("model") != VIDEO_MODEL or data.get("status") not in VIDEO_STATUSES):
        raise upstream_error(dispatched=dispatched)
    result = {"id": job_id, "model": VIDEO_MODEL, "status": data["status"]}
    progress = data.get("progress")
    if result["status"] == "in_progress" and isinstance(progress, dict):
        done, total = progress.get("completed_segments"), progress.get("total_segments")
        if (type(done) is int and type(total) is int and 0 <= done <= total
                and 2 <= total <= len(segment_lengths(MAX_SECONDS))):
            result["progress"] = {"completed_segments": done, "total_segments": total}
    metrics = data.get("metrics")
    if result["status"] == "completed" and isinstance(metrics, dict):
        frames, elapsed = metrics.get("frames"), metrics.get("generation_ms")
        if (type(frames) is int and 48 <= frames <= MAX_SECONDS * 24 and metrics.get("fps") == 24
                and type(elapsed) is int and 0 < elapsed <= 22_000_000):
            result["metrics"] = {"frames": frames, "fps": 24, "generation_ms": elapsed}
    return result


class VideoBackend:
    def __init__(self, config):
        self.upstream = config.video
        self.key = video_owner_key(config.video_owner_file)
        self.control_timeout = config.control_timeout
        self.content_timeout = config.upstream_timeout
        self.content_slot = threading.Lock()

    def owner(self, caller):
        kind, name = caller if isinstance(caller, tuple) else ("api", caller)
        principal = json.dumps([kind, name], ensure_ascii=True).encode("ascii")
        value = b"selfhost-video-v1\0" + principal
        return hmac.digest(self.key, value, "sha256").hex()

    def submit(self, owner, data, spark, before_send, forget, disconnected):
        if not spark.lock.acquire(blocking=False):
            raise video_busy()
        try:
            if spark.generation_unknown or spark.uncertain_load is not None:
                raise unknown()
            if disconnected():
                return None
            try:
                with self.upstream.response("POST", "/videos", max(30, self.control_timeout), data,
                                            before_send=before_send, owner=owner) as response:
                    if response.status == 503:
                        forget()
                        if response.getheader("Retry-After") == VIDEO_RETRY_SECONDS:
                            raise video_busy()
                        raise video_unavailable()
                    if response.status != 202:
                        raise upstream_error(dispatched=True)
                    return video_job(json_response(response), dispatched=True)
            except TransportError as error:
                if error.sent:
                    # Spark starts the asynchronous job and owns its lifecycle.
                    # The worker's admission lock survives a lost gateway reply.
                    raise transport_failure(error, generation=True) from None
                raise video_unavailable() from None
        finally:
            spark.lock.release()

    def status(self, owner, job_id):
        try:
            with self.upstream.response("GET", f"/videos/{job_id}", self.control_timeout, owner=owner) as response:
                if response.status == 404:
                    raise video_missing()
                if response.status == 503:
                    raise video_unavailable()
                if response.status != 200:
                    raise upstream_error()
                return video_job(json_response(response), job_id)
        except TransportError:
            raise video_unavailable() from None

    @contextmanager
    def media(self, owner, job_id, byte_range):
        if not self.content_slot.acquire(blocking=False):
            raise busy()
        try:
            with self.upstream.response("GET", f"/videos/{job_id}/content", self.content_timeout,
                                        owner=owner, byte_range=byte_range) as response:
                if response.status == 404:
                    raise video_missing()
                if response.status == 503:
                    raise video_unavailable()
                if response.status == 416 and byte_range:
                    size = re.fullmatch(r"bytes \*/([0-9]{1,12})", response.getheader("Content-Range", ""))
                    if size and 0 < int(size[1]) <= MAX_VIDEO_BYTES:
                        raise ApiError(416, "range_not_satisfiable", "This byte range is unavailable.",
                                       headers={"Content-Range": size[0]})
                    raise upstream_error()
                length, headers = self.media_headers(response, byte_range)
                yield response, length, headers
        finally:
            self.content_slot.release()

    @staticmethod
    def media_headers(response, byte_range):
        lengths = response.headers.get_all("Content-Length", [])
        if (response.status not in (200, 206) or response.getheader("Content-Type") != "video/mp4"
                or response.getheader("Content-Encoding") not in (None, "identity") or response.chunked
                or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
            raise upstream_error()
        length = int(lengths[0])
        if not 0 < length <= MAX_VIDEO_BYTES:
            raise upstream_error()
        headers = {"Accept-Ranges": "bytes"}
        if response.status == 206:
            result = re.fullmatch(r"bytes ([0-9]{1,12})-([0-9]{1,12})/([0-9]{1,12})",
                                  response.getheader("Content-Range", ""))
            if not byte_range or not result:
                raise upstream_error()
            start, end, total = (int(part) for part in result.groups())
            first, last = VIDEO_RANGE.fullmatch(byte_range).groups()
            expected_start = int(first) if first else max(0, total - int(last))
            expected_end = min(total - 1, int(last)) if first and last else total - 1
            if (not 0 <= start <= end < total <= MAX_VIDEO_BYTES or end - start + 1 != length
                    or (start, end) != (expected_start, expected_end)):
                raise upstream_error()
            headers["Content-Range"] = result[0]
        return length, headers


class Backend:
    def __init__(self, upstream, config, *, spark=False):
        self.upstream = upstream
        self.config = config
        self.spark = spark
        self.lock = threading.Lock()
        self.waiter = threading.Lock()
        self.processing = threading.Event()
        self.generation_unknown = bool(spark and config.borrow_pending and os.path.lexists(config.borrow_pending))
        self.uncertain_load = None

    def spark_status(self, model):
        try:
            raw = self.upstream.request("GET", "/models", self.config.control_timeout)
        except TransportError as error:
            raise transport_failure(error) from None
        if not raw or "error" in raw or not isinstance(raw.get("data"), list):
            raise upstream_error()
        expected = {self.config.model_ids[DEEPSEEK]}
        states = {}
        for item in raw["data"]:
            if not isinstance(item, dict):
                raise upstream_error()
            name = item.get("id")
            state = item.get("status")
            if not isinstance(name, str) or not isinstance(state, dict):
                raise upstream_error()
            value = state.get("value")
            if name in states or value not in ("loading", "loaded", "sleeping", "unloaded"):
                raise upstream_error()
            states[name] = state
        if states.keys() != expected:
            raise upstream_error()
        if self.uncertain_load is not None:
            pending = states[self.uncertain_load]
            if pending["value"] == "unloaded" and pending.get("failed") is not True:
                raise unknown()
            self.uncertain_load = None
        active = [name for name, state in states.items() if state["value"] != "unloaded"]
        if len(active) > 1:
            raise upstream_error()
        target = states[model]
        if target.get("failed") is True:
            raise ApiError(502, "model_load_failed", "The selected model failed to load.")
        if target["value"] == "loading":
            raise loading()
        if any(name != model and states[name]["value"] == "loading" for name in active):
            raise busy()
        return target["value"] in ("loaded", "sleeping")

    def prepare_spark(self, model, disconnected):
        if self.spark_status(model):
            return
        if disconnected():
            return
        try:
            raw = self.upstream.request("POST", "/models/load", self.config.control_timeout, {"model": model})
        except TransportError as error:
            if error.sent:
                self.uncertain_load = model
            raise transport_failure(error) from None
        if not raw or "error" in raw or raw.get("success") is not True:
            raise upstream_error()
        raise loading()

    def borrow_marker(self, *, create):
        # A crash during dispatch or restoration fences both text and H3 after restart.
        path = self.config.borrow_pending
        if create:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        else:
            path.unlink()
        directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def borrow(self, path, data, reserve, forget, disconnected):
        if not self.lock.acquire(blocking=False):
            raise busy()
        sent = False
        try:
            if self.generation_unknown or self.uncertain_load is not None:
                raise unknown()
            if disconnected():
                return None
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                channel.settimeout(self.config.control_timeout)
                channel.connect(str(path))
                if reserve is not None:
                    reserve()
                try:
                    self.borrow_marker(create=True)
                except OSError:
                    self.generation_unknown = True
                    forget()
                    raise unknown() from None
                sent = True
                deadline = time.monotonic() + 375
                channel.sendall(data)
                channel.shutdown(socket.SHUT_WR)
                reply = bytearray()
                while len(reply) <= 128 * 1024:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    channel.settimeout(remaining)
                    part = channel.recv(8192)
                    if not part:
                        break
                    reply.extend(part)
                if len(reply) > 128 * 1024:
                    raise ValueError("Oversized worker response.")
                result = json_object(reply)
            status = result.get("status")
            if status in ("busy", "unavailable", "incomplete") or (
                    status == "complete" and result.get("model") == DEEPSEEK):
                self.borrow_marker(create=False)
            if status == "busy":
                forget()
                raise busy()
            if status in ("unavailable", "incomplete"):
                # The worker may already have changed profiles. Keep the key consumed.
                raise upstream_error(dispatched=True)
            model = DEEPSEEK
            if status != "complete" or result.get("model") != model:
                raise ValueError("Spark borrow or restoration was not confirmed.")
            return completion({"model": model, "choices": [{"finish_reason": "stop",
                              "message": {"role": "assistant", "content": result.get("text")}}]}, model, model)
        except (OSError, ValueError, RecursionError) as error:
            if sent:
                self.generation_unknown = True
            raise transport_failure(TransportError(sent, isinstance(error, TimeoutError)), generation=True) from None
        finally:
            self.lock.release()

    def chat(self, alias, maximum, messages, disconnected, before_send, stream_to=None, *,
             include_usage=False, structured=None):
        if not self.lock.acquire(blocking=False):
            # Let one desktop caller wait behind the other client of the same single-slot worker.
            if self.spark or not self.waiter.acquire(blocking=False):
                raise busy()
            try:
                if not self.lock.acquire(timeout=self.config.control_timeout):
                    raise busy()
            finally:
                self.waiter.release()
        try:
            if self.generation_unknown:
                raise unknown()
            model = self.config.model_ids[alias]
            if self.spark:
                self.prepare_spark(model, disconnected)
            if disconnected():
                return None
            path = UPSTREAM_CHAT + "?autoload=false" if self.spark else UPSTREAM_CHAT

            def mark_sending():
                if before_send is not None:
                    before_send()
                self.processing.set()

            try:
                payload = {
                    "model": model,
                    "messages": messages,
                    "max_tokens": maximum,
                    "stream": stream_to is not None,
                    "reasoning_format": "deepseek",
                    "chat_template_kwargs": {"enable_thinking": False},
                }
                if structured:
                    payload.update(structured)
                if stream_to is not None:
                    if include_usage:
                        payload["stream_options"] = {"include_usage": True}
                    with self.upstream.response("POST", path, STREAM_TIMEOUT, payload, before_send=mark_sending) as response:
                        if response.status != 200 or response.headers.get_content_type() != "text/event-stream":
                            raise upstream_error(dispatched=True)
                        stream_to(response, alias, include_usage)
                    return None
                raw = self.upstream.request("POST", path, self.config.upstream_timeout, payload, before_send=mark_sending)
            except TransportError as error:
                if error.sent:
                    # The backend may still be generating. Hold the backend out of service
                    # until the operator verifies that pending work has stopped or completed.
                    self.generation_unknown = True
                raise transport_failure(error, generation=True) from None
            return completion(raw, model, alias)
        finally:
            self.processing.clear()
            self.lock.release()


def interrupt_socket(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, port, handler):
        self.slots = threading.BoundedSemaphore(16)
        self.video_upload = threading.Lock()
        super().__init__((LOOPBACK, port), handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            body = json.dumps(busy().body).encode("utf-8")
            header = ("HTTP/1.1 429 Too Many Requests\r\nContent-Type: application/json\r\n"
                      f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n")
            try:
                request.setblocking(False)
                request.send(header.encode("ascii") + body)
            except OSError:
                pass
            finally:
                self.close_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Request data and upstream exceptions are deliberately omitted from logs.
        pass


class GatewayServer(BoundedServer):

    def __init__(self, config, *, port=None):
        self.clients = config.clients
        self.client_models = config.client_models
        self.demo = DemoLimits()
        self.request_keys = RequestKeys()
        self.qwen = Backend(config.qwen, config)
        self.spark = Backend(config.spark, config, spark=True)
        self.video = VideoBackend(config) if config.video is not None else None
        self.state_lock = threading.Lock()
        self.state_until = 0
        self.worker_states = {}
        super().__init__(config.listen_port if port is None else port, GatewayHandler)

    def observe_qwen(self):
        try:
            with self.qwen.upstream.response("GET", "/props", 3) as response:
                body = json_response(response)
                if response.status == 503 and body.get("error", {}).get("message") == "Loading model":
                    return "loading"
                if response.status == 200 and type(body.get("is_sleeping")) is bool:
                    return "sleeping" if body["is_sleeping"] else "ready"
        except (TransportError, ApiError, ValueError, AttributeError):
            pass
        return "unknown"

    def observe_spark(self):
        if self.video:
            try:
                body = self.video.upstream.request("GET", "/machine-state", 4)
                state = body.get("state") if isinstance(body, dict) else None
                if state in ("video", "video_idle", "ready", "loading", "unloaded", "sleeping", "load_failed"):
                    return state
            except (TransportError, ApiError, ValueError):
                pass
        return "unknown"

    def machine_states(self, allowed):
        # Coalesce probes across tabs. Dispatch activity comes from this process, even on cache hits.
        with self.state_lock:
            if time.monotonic() >= self.state_until:
                spark_model = DEEPSEEK if DEEPSEEK in self.spark.config.model_ids else VIDEO_MODEL
                self.worker_states = {QWEN: self.observe_qwen(), spark_model: self.observe_spark()}
                self.state_until = time.monotonic() + 5
            states = {name: state for name, state in self.worker_states.items() if name in allowed}
        for name, backend in ((QWEN, self.qwen), (DEEPSEEK, self.spark)):
            if name not in states:
                continue
            if backend.generation_unknown:
                states[name] = "unknown"
            elif backend.processing.is_set():
                states[name] = "processing"
            elif backend.spark and backend.config.borrow_pending and backend.config.borrow_pending.exists():
                states[name] = "reserved"
        return states

    def identify(self, values):
        if len(values) != 1:
            return None
        try:
            scheme, candidate = values[0].encode("ascii").split(b" ", 1)
        except (ValueError, UnicodeEncodeError):
            return None
        if scheme.lower() != b"bearer" or len(candidate) > 1024 or not TOKEN.fullmatch(candidate):
            return None
        matches = []
        for name, path in self.clients.items():
            try:
                credential = read_bearer(path)
            except (OSError, ValueError):
                continue
            if credential is not None and hmac.compare_digest(candidate, credential):
                matches.append(name)
        return matches[0] if len(matches) == 1 else None


class LocalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Selfhost"
    sys_version = ""
    timeout = 5

    def log_message(self, *_):
        pass

    def handle(self):
        # Bound the header and body read time even if the local proxy drips bytes.
        ingress = threading.Timer(self.timeout, interrupt_socket, (self.connection,))
        ingress.daemon = True
        self.ingress = ingress
        self.close_connection = True
        ingress.start()
        try:
            self.handle_one_request()
        finally:
            ingress.cancel()

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_HEAD(self):
        self.route("HEAD")

    def do_OPTIONS(self):
        self.route("OPTIONS")

    def disconnected(self):
        try:
            ready, _, _ = select.select([self.connection], [], [], 0)
            return bool(ready) and not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except BlockingIOError:
            return False
        except OSError:
            return True

    @contextmanager
    def video_submission(self):
        # Bound memory on HP and extend the body deadline only after authentication.
        if not self.server.video_upload.acquire(blocking=False):
            raise video_busy()
        try:
            self.ingress.cancel()
            self.connection.settimeout(30)
            self.ingress = threading.Timer(100, interrupt_socket, (self.connection,))
            self.ingress.daemon = True
            self.ingress.start()
            yield
        finally:
            self.ingress.cancel()
            self.server.video_upload.release()

    def read_body(self, limit=MAX_BODY):
        values = self.headers.get_all("Content-Length", [])
        encodings = self.headers.get_all("Transfer-Encoding", [])
        if self.headers.get_content_type() != "application/json" or "Content-Encoding" in self.headers:
            raise ApiError(415, "unsupported_media_type", "Send uncompressed UTF-8 application/json.")
        if encodings:
            if values or len(encodings) != 1 or encodings[0].strip().lower() != "chunked":
                raise ApiError(400, "invalid_request", "Send one unambiguous body framing.")
            return json_object(self.read_chunks(limit))
        if len(values) != 1 or not re.fullmatch(r"[0-9]{1,10}", values[0]):
            raise ApiError(400, "invalid_request", "Send one valid Content-Length header.")
        length = int(values[0])
        if length > limit:
            raise ApiError(413, "body_too_large", "The JSON body exceeds its limit.")
        body = self.rfile.read(length)
        if len(body) != length:
            raise ApiError(400, "invalid_request", "The JSON body was incomplete.")
        return json_object(body)

    def read_chunks(self, limit):
        # Caddy's HTTP/1.1 transport can preserve chunked framing. Bound decoded
        # data and framing separately, and require a simple terminator.
        body = bytearray()
        max_chunks = 8192 if limit == MAX_VIDEO_REQUEST else MAX_CHUNKS
        for chunks in range(max_chunks + 1):
            line = self.rfile.readline(11)
            if not re.fullmatch(rb"[0-9a-fA-F]{1,8}\r\n", line):
                raise ApiError(400, "invalid_request", "Invalid chunked body framing.")
            length = int(line, 16)
            if length == 0:
                if self.rfile.read(2) != b"\r\n":
                    raise ApiError(400, "invalid_request", "Chunked body trailers are unsupported.")
                return bytes(body)
            if len(body) + length > limit or chunks == max_chunks:
                raise ApiError(413, "body_too_large", "The chunked JSON body exceeds its limits.")
            chunk = self.rfile.read(length)
            if len(chunk) != length or self.rfile.read(2) != b"\r\n":
                raise ApiError(400, "invalid_request", "The JSON body was incomplete.")
            body.extend(chunk)

    def response_headers(self, status, content_type, length, headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def reply(self, status, data, headers=None):
        body = json.dumps(data).encode("utf-8")
        try:
            self.response_headers(status, "application/json; charset=utf-8", len(body), headers)
            if self.command != "HEAD":
                self.wfile.write(body)
        except OSError:
            # A proxy or client disconnect after dispatch does not cancel or repeat generation.
            pass


class GatewayHandler(LocalHandler):
    methods = METHODS | {"/selfhost" + path: method for path, method in METHODS.items()}
    methods[WORKBENCH_STATE] = "GET"
    video_pattern = re.compile(r"(?:/selfhost)?/v1/videos(?:/([0-9a-f]{32})(/content)?)?")

    def authenticate(self):
        caller = self.server.identify(self.headers.get_all("Authorization", []))
        if caller is None:
            raise ApiError(401, "unauthorized", "A valid bearer is required.",
                           headers={"WWW-Authenticate": 'Bearer realm="selfhost"'})
        members = self.headers.get_all(MEMBER_HEADER, [])
        if caller == PORTAL_CLIENT:
            if self.path.startswith("/v1/") and len(members) == 1 and len(members[0]) <= 960:
                try:
                    member = unquote(members[0], errors="strict")
                except UnicodeDecodeError:
                    member = ""
                if re.fullmatch(r"[\w.@-]{1,80}", member) and quote(member, safe="") == members[0]:
                    return ("web", member)
            raise ApiError(403, "invalid_member", "The portal must identify one member on its private route.")
        if members:
            raise ApiError(403, "invalid_member", "This credential cannot delegate a member.")
        return caller

    def route(self, method):
        try:
            video_path = self.video_pattern.fullmatch(self.path)
            expected = self.methods.get(self.path)
            if video_path:
                expected = "GET" if video_path[1] else "POST"
            if expected is None:
                raise ApiError(404, "not_found", "This route is not available.")
            if method != expected:
                raise ApiError(405, "method_not_allowed", "This method is not available here.",
                               headers={"Allow": expected})
            caller = self.authenticate()
            allowed = self.server.client_models[PORTAL_CLIENT if isinstance(caller, tuple) else caller]
            if self.path == WORKBENCH_STATE:
                if not isinstance(caller, tuple):
                    raise forbidden()
                self.ingress.cancel()
                self.reply(200, {"machines": self.server.machine_states(allowed)})
                return
            borrowing = caller == self.server.spark.config.borrow_client
            chapters = caller == "notes-chapters" and not borrowing
            if (borrowing or chapters) and not self.path.startswith("/v1/"):
                raise forbidden()
            private_stream = caller == KNOWLEDGE_CLIENT
            if private_stream and not self.path.startswith("/v1/"):
                raise forbidden()
            if video_path:
                if VIDEO_MODEL not in allowed:
                    raise forbidden()
                if method == "POST":
                    with self.video_submission():
                        self.video_request(caller, video_path)
                else:
                    self.video_request(caller, video_path)
                return
            if method == "GET":
                self.ingress.cancel()
                self.reply(200, {"object": "list", "data": [
                    {"id": name, "object": "model", "created": 0, "owned_by": "selfhost"}
                    for name in PUBLIC_MODELS if name in allowed
                ]})
                return
            demo = self.server.demo if caller == "demo" or isinstance(caller, tuple) else None
            if demo is not None:
                demo.check()
            try:
                native_qwen = self.server.qwen.config.model_ids[QWEN] if self.path == CHAT_PATH and isinstance(caller, str) else None
                # Only the authenticated Notes service on the private chat route gets the larger input budget.
                notes_chat = caller == "notes" and self.path == CHAT_PATH and not borrowing
                limit = 66 * 1024 if borrowing or chapters else MAX_BODY
                if private_stream:
                    limit = MAX_STREAM_REQUEST
                elif notes_chat:
                    limit = NOTES_CHAT_BODY
                raw = self.read_body(limit)
                if borrowing:
                    self.borrow_chat(raw, caller)
                    return
                structured = None
                if chapters:
                    if raw.get("model") != QWEN:
                        raise forbidden()
                    if (raw.keys() != {"model", "messages", "max_completion_tokens", "stream"}
                            or raw["stream"] is not False or type(raw["max_completion_tokens"]) is not int
                            or raw["max_completion_tokens"] != 1024):
                        raise ValueError("Invalid chapter request")
                    alias, maximum, messages = QWEN, 1024, text_messages(raw, 24, 65536)
                elif private_stream:
                    alias, maximum, messages, structured = knowledge_request(raw)
                else:
                    alias, maximum, messages = text_request(
                        raw, native_qwen=native_qwen, character_limit=NOTES_CHAT_TEXT if notes_chat else MAX_TEXT)
                if alias not in allowed:
                    raise forbidden()
            except (ValueError, RecursionError):
                raise ApiError(400, "invalid_request", "Use the documented text request fields and limits.") from None
            self.ingress.cancel()
            backend = self.server.qwen if alias == QWEN else self.server.spark
            reserve_demo = (lambda: demo.check(generation=True)) if demo is not None else None
            before_send, _ = self.dispatch_callbacks(caller, reserve_demo=reserve_demo)
            result = backend.chat(alias, maximum, messages, self.disconnected, before_send,
                                  self.stream_chat if raw.get("stream") else None,
                                  include_usage=raw.get("stream_options", {}).get("include_usage", False),
                                  structured=structured)
            if result is not None:
                self.reply(200, result)
        except ApiError as error:
            self.ingress.cancel()
            if not getattr(self, "stream_started", False):
                self.reply(error.status, error.body, error.headers)

    def stream_chat(self, response, alias, include_usage):
        # Drain a dispatched generation even if its browser disconnects. Only relay
        # visible text, never upstream control fields, reasoning or the private ID.
        self.stream_started = True
        self.close_connection = True
        connected = True
        try:
            self.response_headers(200, "text/event-stream", None, {})
        except OSError:
            connected = False
        chat_id = "chatcmpl-" + uuid.uuid4().hex
        created = int(time.time())
        finished = False
        usage = timings = None
        envelope = {"id": chat_id, "object": "chat.completion.chunk", "created": created, "model": alias}
        for line in response:
            if not connected or not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                if finished:
                    try:
                        if include_usage and (usage is not None or timings is not None):
                            summary = dict(envelope, choices=[], usage=usage)
                            if timings is not None:
                                summary["timings"] = timings
                            self.wfile.write(b"data: " + json.dumps(summary).encode() + b"\n\n")
                        self.wfile.write(b"data: [DONE]\n\n")
                    except OSError:
                        pass
                connected = False
                continue
            try:
                chunk = json_object(data)
                if include_usage:
                    usage = public_usage(chunk) or usage
                    timings = generation_timings(chunk) or timings
                if not chunk.get("choices"):
                    continue
                choice = chunk["choices"][0]
                content = choice.get("delta", {}).get("content") or ""
                reason = choice.get("finish_reason")
                if not isinstance(content, str) or reason not in (None, "length", "stop"):
                    connected = False
                    continue
                if not content and reason is None:
                    continue
                finished = reason is not None
                public = dict(envelope, choices=[{"index": 0, "delta": {"content": content}, "finish_reason": reason}])
                self.wfile.write(b"data: " + json.dumps(public, ensure_ascii=False).encode() + b"\n\n")
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                connected = False

    def borrow_chat(self, raw, caller):
        if raw.get("model") != DEEPSEEK:
            raise forbidden()
        if (raw.keys() != {"model", "messages", "max_completion_tokens", "stream"}
                or raw["stream"] is not False or type(raw["max_completion_tokens"]) is not int
                or raw["max_completion_tokens"] != 1024):
            raise ValueError("Invalid Spark borrow request.")
        messages = raw["messages"]
        if not isinstance(messages, list) or not 1 <= len(messages) <= 24:
            raise ValueError("Invalid messages.")
        for message in messages:
            if (not isinstance(message, dict) or message.keys() != {"role", "content"}
                    or message["role"] not in ("user", "assistant", "system")
                    or not isinstance(message["content"], str) or not message["content"].strip()):
                raise ValueError("Expected text messages.")
        data = json.dumps({"messages": messages}, ensure_ascii=False).encode()
        if len(data) > 64 * 1024:
            raise ValueError("Spark borrow request is too large.")
        self.ingress.cancel()
        reserve, forget = self.dispatch_callbacks(caller)
        spark = self.server.spark
        result = spark.borrow(spark.config.borrow_socket, data, reserve, forget, self.disconnected)
        if result is not None:
            self.reply(200, result)

    def dispatch_callbacks(self, caller, *, reserve_demo=None):
        keys = self.headers.get_all("Idempotency-Key", [])
        if not keys:
            return reserve_demo, lambda: None
        if len(keys) != 1 or not REQUEST_KEY.fullmatch(keys[0]):
            raise ApiError(400, "invalid_request", "Send a single valid Idempotency-Key.")
        ledger = self.server.request_keys
        key = (caller, keys[0])
        ledger.check(key)
        return (lambda: ledger.check(key, record=True, reserve_demo=reserve_demo), lambda: ledger.forget(key))

    def video_request(self, caller, video_path):
        video = self.server.video
        if video is None:
            raise video_unavailable()
        owner = video.owner(caller)
        job_id, content = video_path.groups()
        if job_id:
            self.ingress.cancel()
            if content:
                self.video_content(video, owner, job_id)
            else:
                self.reply(200, video.status(owner, job_id))
            return
        try:
            data = self.read_body(MAX_VIDEO_REQUEST)
            if data.get("accept_h3_license") is not True:
                raise ApiError(400, "license_required", "Set accept_h3_license to true after reviewing the H3 license.")
            prompt = data.get("prompt")
            seconds = data.get("duration_seconds", 10)
            if (data.keys() - {"duration_seconds", "guide"} != {"model", "prompt", "accept_h3_license"}
                    or type(seconds) is not int or not 2 <= seconds <= MAX_SECONDS or data["model"] != VIDEO_MODEL
                    or not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000):
                raise ValueError("invalid video request")
            if "guide" in data:
                decode_guide(data["guide"], seconds)
            prompt.encode("utf-8")
        except (ValueError, RecursionError):
            raise ApiError(400, "invalid_request", "Use the documented H3 fields and prompt length.") from None
        self.ingress.cancel()
        before_send, forget = self.dispatch_callbacks(("video", caller))
        result = video.submit(owner, data, self.server.spark, before_send, forget, self.disconnected)
        if result is not None:
            self.reply(202, result)

    def video_content(self, video, owner, job_id):
        ranges = self.headers.get_all("Range", [])
        byte_range = None
        if ranges:
            match = VIDEO_RANGE.fullmatch(ranges[0])
            if (len(ranges) != 1 or not match or not (match[1] or match[2])
                    or (not match[1] and int(match[2]) == 0)
                    or (match[1] and match[2] and int(match[1]) > int(match[2]))):
                raise ApiError(416, "range_not_satisfiable", "Provide a single valid byte range.")
            byte_range = match[0]
        started = False
        try:
            with video.media(owner, job_id, byte_range) as (response, length, headers):
                started = True
                self.response_headers(response.status, "video/mp4", length, headers)
                while length:
                    chunk = response.read(min(length, 65536))
                    if not chunk:
                        return
                    self.wfile.write(chunk)
                    length -= len(chunk)
        except TransportError:
            if not started:
                raise video_unavailable() from None


def serve(config_path):
    config = Config.load(config_path)
    with GatewayServer(config) as server:
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        serve(args.config)
    except (ValueError, OSError):
        parser.exit(2, "Gateway configuration, credential files or loopback listener could not be initialized.\n")


if __name__ == "__main__":
    main()
