"""Contract tests through real loopback HTTP with controlled llama.cpp fixtures."""

import base64
import contextlib
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if sys.platform != "linux":
    raise unittest.SkipTest("Home inference uses Linux private credentials and loopback workers.")

from selfhost_models import home_api as gateway


MODELS = "/v1/models"
CHAT = "/v1/chat/completions"
SPARK_CHAT = "/v1/chat/completions?autoload=false"
VIDEOS = "/v1/videos"
VIDEO_BODY = {"model": "minimax-h3", "prompt": "A small test clip", "accept_h3_license": True}
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"x" * 20


class BearerPermissions(unittest.TestCase):
    uid = os.geteuid() or 63487

    def acl(self, path, access, *, group=0):
        # Linux POSIX ACL entries are exposed as a versioned xattr.
        unset = 0xffffffff
        entries = [(1, access, unset), (2, access, self.uid),
                   (4, group, unset), (16, access, unset), (32, 0, unset)]
        os.setxattr(path, "system.posix_acl_access",
                    struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries))

    def fixture(self, name="spark.key"):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        unit = base / "momonong-selfhost.service"
        unit.mkdir()
        credential = unit / name
        credential.write_bytes(b"fixture-only\n")
        self.acl(credential, 4)
        self.acl(unit, 5)
        self.addCleanup(unit.chmod, 0o700)
        return base, unit, credential

    @contextlib.contextmanager
    def service(self, unit, credential, *, env=None, file_uid=0):
        # Simulate a root-owned manager mount in an unprivileged test directory.
        managed = {unit.stat().st_ino: 0, credential.stat().st_ino: file_uid}
        original_fstat = os.fstat

        def manager_fstat(fd):
            info = original_fstat(fd)
            if info.st_ino not in managed:
                return info
            fields = list(info)
            fields[4:6] = [managed[info.st_ino], 0]
            return os.stat_result(fields)

        with (patch("selfhost_models.home_api.SYSTEMD_CREDENTIAL_DIRECTORY", unit, create=True),
              patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(unit if env is None else env)}),
              patch("selfhost_models.home_api.os.geteuid", return_value=self.uid),
              patch("selfhost_models.home_api.os.fstat", side_effect=manager_fstat)):
            yield

    def test_reads_only_unit_bound_group_masked_acl_credentials(self):
        for name in ("spark.key", "qwen.key", "integration.key", "notes-client.key", "web-portal.key"):
            with self.subTest(name=name):
                _, unit, credential = self.fixture(name)
                with self.service(unit, credential):
                    self.assertEqual(gateway.read_bearer(credential), b"fixture-only")

    def test_rejects_unconfigured_credential_in_unit_directory(self):
        _, unit, credential = self.fixture("unconfigured.key")
        with self.service(unit, credential):
            with self.assertRaises(ValueError):
                gateway.read_bearer(credential)

    def test_rejects_group_permissions_outside_pinned_unit(self):
        base, unit, credential = self.fixture()
        outside = base / "outside.key"
        outside.write_bytes(b"fixture-only\n")
        outside.chmod(0o440)
        with self.service(unit, credential):
            with self.assertRaises(ValueError):
                gateway.read_bearer(outside)
        with self.service(unit, credential, env=base):
            with self.assertRaises(ValueError):
                gateway.read_bearer(credential)

    def test_rejects_group_access_and_wrong_owner_in_systemd_credentials(self):
        _, unit, credential = self.fixture()
        with self.service(unit, credential, file_uid=self.uid):
            with self.assertRaises(ValueError):
                gateway.read_bearer(credential)
        self.acl(credential, 4, group=4)
        with self.service(unit, credential):
            with self.assertRaises(ValueError):
                gateway.read_bearer(credential)
        self.acl(credential, 4)
        self.acl(unit, 5, group=5)
        with self.service(unit, credential):
            with self.assertRaises(ValueError):
                gateway.read_bearer(credential)


class Backend(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, token, states=None):
        super().__init__(("127.0.0.1", 0), BackendHandler)
        self.token = token
        self.states = states or {}
        self.calls = []
        self.chat_started = threading.Event()
        self.release_chat = threading.Event()
        self.release_chat.set()
        self.release_load = threading.Event()
        self.release_load.set()
        self.load_accepted = threading.Event()
        self.completion = None
        self.load_status = 200
        self.other_port = None


class BackendHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, result, headers=None):
        body = json.dumps(result).encode()
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def authorized(self, payload):
        token = self.headers.get("Authorization")
        self.server.calls.append((self.command, self.path, payload, token))
        if token == f"Bearer {self.server.token}":
            return True
        self.reply(401, {"error": {"message": "Fixture rejected the upstream credential"}})
        return False

    def do_GET(self):
        if not self.authorized(None):
            return
        if self.path == "/props":
            return self.reply(200, {"is_sleeping": True, "private": "internal fixture"})
        if self.path == "/models":
            self.reply(200, {
                "object": "list",
                "data": [
                    {"id": model, "object": "model", "path": "/internal/model.gguf", "status": state}
                    for model, state in self.server.states.items()
                ],
            })
        else:
            self.reply(404, {})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.authorized(payload):
            return
        model = payload.get("model")
        if payload.get("stream") is True:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for content, reason in [("長文", None), ("", "length")]:
                choice = {"delta": {"content": content, "reasoning_content": "hidden"}, "finish_reason": reason}
                chunk = json.dumps({"model": "private-id", "choices": [choice]})
                self.wfile.write(f"data: {chunk}\n\n".encode())
            if payload.get("stream_options", {}).get("include_usage"):
                details = {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 8,
                           "total_tokens": 20, "prompt_tokens_details": {"cached_tokens": 3}},
                           "timings": {"prompt_ms": 125.5, "predicted_n": 8, "predicted_ms": 500.0,
                                       "predicted_per_second": 14.0, "private": True}}
                self.wfile.write(f"data: {json.dumps(details)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        if self.path == "/models/load":
            self.server.release_load.wait(10)
            if self.server.load_status == 200:
                self.server.states = {
                    name: {"value": "loading" if name == model else "unloaded"}
                    for name in self.server.states
                }
            self.server.load_accepted.set()
            self.reply(self.server.load_status, {"success": self.server.load_status == 200})
        elif self.path in ("/v1/chat/completions", SPARK_CHAT):
            self.server.chat_started.set()
            if not self.server.release_chat.wait(10):
                self.reply(500, {"error": {"message": "Fixture timed out"}})
            elif self.server.other_port is not None:
                self.reply(307, {}, {"Location": f"http://127.0.0.1:{self.server.other_port}/models"})
            else:
                status, value = self.server.completion or (200, self.chat_result(model))
                self.reply(status, value)
        else:
            self.reply(404, {})

    @staticmethod
    def chat_result(model, content="測試回答", finish_reason="stop"):
        return {
            "id": "chatcmpl-fixture",
            "object": "chat.completion",
            "created": 100,
            "model": model,
            "choices": [{
                "index": 0,
                "finish_reason": finish_reason,
                "message": {
                    "role": "assistant", "content": content, "reasoning_content": "private reasoning",
                },
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
        }


class VideoWorker(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), VideoWorkerHandler)
        self.calls = []
        self.jobs = {}
        self.busy = False
        self.status = "queued"


class VideoWorkerHandler(BackendHandler):
    def owner(self):
        owner = self.headers.get("X-Selfhost-Owner")
        token = self.headers.get("Authorization")
        self.server.calls.append((self.command, self.path, owner, token))
        if token != "Bearer fixture-upstream-spark" or not owner:
            self.reply(401, {})
            return None
        return owner

    def do_POST(self):
        owner = self.owner()
        if owner is None:
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.busy:
            self.reply(503, {}, {"Retry-After": "15"})
            return
        if self.path != "/videos" or request["model"] != "minimax-h3" or request["accept_h3_license"] is not True:
            self.reply(400, {})
            return
        job_id = uuid.uuid4().hex
        self.server.jobs[job_id] = owner
        self.reply(202, {"id": job_id, "model": "minimax-h3", "status": self.server.status,
                         "internal_path": "/mnt/private.mp4"})

    def do_GET(self):
        if self.path == "/machine-state":
            return self.reply(200, {"state": "video", "private": "fixture-job"})
        owner = self.owner()
        if owner is None:
            return
        parts = self.path.split("/")
        job_id = parts[2]
        if self.server.jobs.get(job_id) != owner:
            self.reply(404, {})
            return
        if len(parts) == 3:
            self.reply(200, {"id": job_id, "model": "minimax-h3", "status": self.server.status})
            return
        if self.server.status != "completed":
            self.reply(404, {})
            return
        requested = self.headers.get("Range")
        if requested == "bytes=0-7":
            data, status, content_range = MP4[:8], 206, f"bytes 0-7/{len(MP4)}"
        elif requested:
            self.reply(416, {}, {"Content-Range": f"bytes */{len(MP4)}"})
            return
        else:
            data, status, content_range = MP4, 200, None
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(data)))
        if content_range is not None:
            self.send_header("Content-Range", content_range)
        self.end_headers()
        self.wfile.write(data)


class GatewayContract(unittest.TestCase):
    def run_server(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)

        def key(name):
            path = directory / name
            path.write_text(f"fixture-{name}\n")
            path.chmod(0o600)
            return str(path)

        self.qwen = self.run_server(Backend("fixture-upstream-qwen"))
        self.spark = self.run_server(Backend("fixture-upstream-spark", {
            "pinned-v4": {"value": "unloaded"},
        }))
        self.video = self.run_server(VideoWorker())
        self.settings = {
            "video": {"port": self.video.server_port, "owner_key_file": str(directory / "video-owner.key")},
            "client_models": {
                "notes": [gateway.QWEN], "knowledge-hub": [gateway.QWEN], "kaching": ["deepseek-v4-flash"],
                "batch": [*gateway.PUBLIC_MODELS, gateway.VIDEO_MODEL],
            },
            "clients": {
                "knowledge-hub": key("restricted-hub"),
                "kaching": key("restricted-kaching"),
                "integration": key("client-integration"),
                "notes": key("restricted-notes"),
                "web-portal": key("web-portal"),
                "batch": key("client-batch"),
                "demo": key("client-demo"),
            },
            "qwen": {
                "port": self.qwen.server_port,
                "token_file": key("upstream-qwen"),
                "model": "Qwen/pinned",
            },
            "spark": {
                "port": self.spark.server_port,
                "token_file": key("upstream-spark"),
                "models": {"deepseek-v4-flash": "pinned-v4"},
            },
            "control_timeout_seconds": 1,
            "upstream_timeout_seconds": 2,
        }
        self.config_file = directory / "gateway.json"
        self.config_file.write_text(json.dumps(self.settings))
        self.api = self.run_server(gateway.GatewayServer(gateway.Config.load(self.config_file), port=0))

    def request(self, method, path, token="fixture-client-integration", data=None, headers=None):
        headers = dict(headers or {})
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if data is not None:
            headers.setdefault("Content-Type", "application/json")
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=True) if data is not None else None
        connection = http.client.HTTPConnection("127.0.0.1", self.api.server_port, timeout=5)
        try:
            connection.request(method, path, body, headers)
            with connection.getresponse() as response:
                data = response.read()
                if response.headers.get_content_type() == "application/json":
                    data = json.loads(data)
                return response.status, data, response.headers
        finally:
            connection.close()

    def chat(self, model="qwen4-35b-a3b", token="fixture-client-integration", *, key=None, **options):
        headers = {"Idempotency-Key": key} if key is not None else None
        return self.request("POST", CHAT, token, self.chat_body(model, **options), headers=headers)

    @staticmethod
    def chat_body(model="qwen4-35b-a3b", **options):
        return {
            "model": model,
            "max_tokens": 12,
            "messages": [{"role": "user", "content": "請回答"}],
        } | options

    def assert_error(self, response, status, code, dispatched=False):
        actual_status, body, _ = response
        self.assertEqual(actual_status, status, body)
        self.assertEqual(body["error"]["code"], code)
        self.assertIs(body["error"]["dispatched"], dispatched)



    def test_desktop_accepts_one_waiting_caller_and_bounds_the_queue(self):
        self.qwen.release_chat.clear()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.chat)
            try:
                self.assertTrue(self.qwen.chat_started.wait(1))
                second = pool.submit(self.chat, token="fixture-client-batch")
                deadline = time.monotonic() + 1
                while not self.api.qwen.waiter.locked() and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertTrue(self.api.qwen.waiter.locked())
                self.assert_error(self.chat(), 429, "busy")
                self.assert_error(self.chat(token="fixture-restricted-hub", stream=True), 429, "busy")
            finally:
                self.qwen.release_chat.set()
            self.assertEqual((first.result()[0], second.result()[0]), (200, 200))
        self.assertEqual(len(self.qwen.calls), 2)

    def test_workbench_observes_without_dispatch_or_job_metadata(self):
        path = gateway.WORKBENCH_STATE
        headers = {gateway.MEMBER_HEADER: "fixture"}
        self.assertEqual(self.request("GET", path, None)[0], 401)
        self.assertEqual(self.request("GET", path, "fixture-client-integration")[0], 403)
        self.assertEqual(self.request("GET", "/selfhost" + path, "fixture-web-portal", headers=headers)[0], 404)
        def read():
            status, result, _ = self.request("GET", path, "fixture-web-portal", headers=headers)
            self.assertEqual(status, 200)
            return result
        self.assertEqual(read(), {"machines": {gateway.QWEN: "sleeping", gateway.DEEPSEEK: "video"}})
        self.api.qwen.processing.set()
        self.assertEqual(read()["machines"][gateway.QWEN], "processing")
        self.api.qwen.generation_unknown = True
        self.assertEqual(read()["machines"][gateway.QWEN], "unknown")
        self.assertEqual([(c[0], c[1]) for c in self.qwen.calls], [("GET", "/props")])
        self.assertEqual(self.spark.calls, [])

    def test_delegation_is_private_and_requires_the_portal_bearer(self):
        member = {"X-Selfhost-Member": "alice"}
        self.assert_error(self.request("GET", MODELS, headers=member), 403, "invalid_member")
        self.assert_error(self.request("GET", MODELS, "fixture-web-portal"), 403, "invalid_member")
        self.assert_error(self.request("GET", "/selfhost/v1/models", "fixture-web-portal", headers=member),
                          403, "invalid_member")
        self.assert_error(self.request("GET", MODELS, "fixture-web-portal", headers={"X-Selfhost-Member": "%zz"}),
                          403, "invalid_member")
        self.assertEqual(self.request("GET", MODELS, "fixture-web-portal", headers=member)[0], 200)

    def test_notes_has_only_qwen_and_denials_never_reach_workers(self):
        for prefix in ("", "/selfhost"):
            path = prefix + MODELS
            status, body, _ = self.request("GET", path, "fixture-restricted-notes")
            self.assertEqual((status, [m["id"] for m in body["data"]]), (200, [gateway.QWEN]))
            self.assert_error(self.request("POST", prefix + CHAT, "fixture-restricted-notes",
                                           self.chat_body("deepseek-v4-flash")), 403, "model_forbidden")
            self.assert_error(self.request("POST", prefix + VIDEOS, "fixture-restricted-notes", VIDEO_BODY),
                              403, "model_forbidden")
        self.assertEqual(self.qwen.calls + self.spark.calls + self.video.calls, [])
        self.assertEqual(self.chat(token="fixture-restricted-notes", key="original~key")[0], 200)

    def test_expanded_notes_budget_is_private_and_counts_all_message_characters(self):
        notes = "fixture-restricted-notes"
        messages = [{"role": "system", "content": "整理"}, {"role": "user", "content": "卡" * 23998}]
        payload = {"model": "Qwen/pinned", "stream": False, "max_completion_tokens": 1024, "messages": messages}
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.assertGreater(len(body), 32 * 1024)
        self.assert_error(self.request("POST", "/selfhost" + CHAT, notes, body), 413, "body_too_large")
        self.assert_error(self.request("POST", CHAT, "fixture-client-integration", body), 413, "body_too_large")
        medium = self.chat_body(messages=[{"role": "user", "content": "x" * 8001}])
        self.assert_error(self.request("POST", "/selfhost" + CHAT, notes, medium), 400, "invalid_request")
        self.assert_error(self.request("POST", CHAT, notes, body.ljust(128 * 1024 + 1)), 413, "body_too_large")
        over = body.replace("整理".encode(), "再整理".encode())
        self.assert_error(self.request("POST", CHAT, notes, over), 400, "invalid_request")
        self.assertEqual(self.qwen.calls + self.spark.calls, [])

        self.assertEqual(self.request("POST", CHAT, notes, body.ljust(128 * 1024))[0], 200)
        sent = self.qwen.calls[-1][2]
        self.assertEqual(sent["messages"], messages)
        self.assertEqual(sent["max_tokens"], 1024)
        self.assertEqual(self.request("POST", CHAT, notes, medium)[0], 200)

    def test_chunked_notes_body_obeys_the_same_private_limit(self):
        body = json.dumps(self.chat_body(messages=[{"role": "user", "content": "x" * 24000}])).encode()
        token = "fixture-restricted-notes"
        for length, expected in ((128 * 1024, 200), (128 * 1024 + 1, 413)):
            data = body.ljust(length)
            chunks = b"".join(b"%x\r\n" % len(part) + part + b"\r\n" for part in (data[:8192], data[8192:]))
            response = self.request("POST", CHAT, token, chunks + b"0\r\n\r\n",
                                    headers={"Transfer-Encoding": "chunked"})
            self.assertEqual(response[0], expected)
        self.assertEqual(len(self.qwen.calls), 1)

    def test_private_stream_uses_shared_qwen_with_schema_and_usage(self):
        token = "fixture-restricted-hub"
        schema = {"type": "json_schema", "json_schema": {"name": "fixture", "strict": True,
                                                         "schema": {"type": "object"}}}
        payload = self.chat_body(stream=True, max_tokens=4096, temperature=0,
                                 stream_options={"include_usage": True}, reasoning_effort="none",
                                 response_format=schema)
        for other in ("fixture-restricted-notes", "fixture-client-integration"):
            self.assert_error(self.request("POST", CHAT, other, payload), 400, "invalid_request")
        self.assert_error(self.request("POST", "/selfhost" + CHAT, token, payload), 403, "model_forbidden")
        self.assert_error(self.request("GET", "/selfhost" + MODELS, token), 403, "model_forbidden")
        self.assertEqual([m["id"] for m in self.request("GET", MODELS, token)[1]["data"]], [gateway.QWEN])
        for model in ("gemma4:26b", gateway.DEEPSEEK):
            self.assert_error(self.chat(model, token, stream=True), 403, "model_forbidden")
        for extra in ({"temperature": True}, {"temperature": 3}, {"stream": False}, {"max_tokens": 4097},
                      {"stream_options": {"include_usage": 1}}, {"reasoning_effort": "high"}, {"tools": []},
                      {"response_format": {"type": "json_schema", "json_schema": {"name": "missing"}}}):
            self.assert_error(self.request("POST", CHAT, token, payload | extra), 400, "invalid_request")
        self.assertEqual(self.qwen.calls, [])
        payload["messages"][0]["content"] = "long " * 7000
        headers = {"Idempotency-Key": "hub-1"}
        first = self.request("POST", CHAT, token, payload, headers=headers)
        self.assertEqual(first[0], 200)
        self.assertEqual(first[2].get_content_type(), "text/event-stream")
        self.assertTrue(first[1].endswith(b"data: [DONE]\n\n"))
        self.assertIn(b'"completion_tokens": 8', first[1])
        self.assertNotIn(b"private-id", first[1])
        self.assert_error(self.request("POST", CHAT, token, payload, headers=headers),
                          409, "duplicate_request", dispatched=True)
        self.assertEqual(len(self.qwen.calls), 1)
        method, path, sent, authorization = self.qwen.calls[0]
        self.assertEqual((method, path, authorization), ("POST", CHAT, "Bearer fixture-upstream-qwen"))
        self.assertEqual(sent["model"], "Qwen/pinned")
        self.assertNotIn("reasoning_effort", sent)
        for field in ("max_tokens", "temperature", "response_format", "stream_options", "messages"):
            self.assertEqual(sent[field], payload[field])
        self.assert_error(self.chat(token="fixture-restricted-kaching"), 403, "model_forbidden")

    def test_private_borrow_preserves_worker_contract_and_blocks_double_dispatch(self):
        import socketserver

        received = []
        result = {"status": "complete", "model": "deepseek-v4-flash", "text": "合成章節"}

        class Worker(socketserver.BaseRequestHandler):
            def handle(self):
                with self.request.makefile("rb") as source:
                    received.append(json.load(source))
                self.request.sendall(json.dumps(result).encode())

        path = str(self.config_file.parent / "borrow.sock")
        self.run_server(socketserver.ThreadingUnixStreamServer(path, Worker))
        self.settings["clients"]["chapters"] = self.settings["clients"].pop("batch")
        self.settings["client_models"].pop("batch")
        self.settings["client_models"]["chapters"] = ["deepseek-v4-flash"]
        pending = self.config_file.parent / "borrow.pending"
        self.settings["spark_borrow"] = {"client": "chapters", "socket": path, "pending_file": str(pending)}
        self.api = self.run_server(gateway.GatewayServer(gateway.Config.from_dict(self.settings), port=0))
        token = "fixture-client-batch"
        body = self.chat_body("deepseek-v4-flash", max_completion_tokens=1024, stream=False)
        del body["max_tokens"]
        headers = {"Idempotency-Key": "chapter-original"}
        self.assert_error(self.request("POST", "/selfhost" + CHAT, token, body, headers), 403, "model_forbidden")
        status, answer, _ = self.request("POST", CHAT, token, body, headers)
        self.assertEqual((status, answer["choices"][0]["message"]["content"]), (200, "合成章節"))
        self.assert_error(self.request("POST", CHAT, token, body, headers), 409, "duplicate_request", dispatched=True)
        self.assertEqual(received, [{"messages": body["messages"]}])
        self.assertEqual(self.spark.calls, [])
        result["status"] = "restore_pending"
        self.assert_error(self.request("POST", CHAT, token, body), 502, "upstream_outcome_unknown", dispatched=True)
        self.assertTrue(self.api.spark.generation_unknown)
        self.assertTrue(pending.exists())
        self.api = self.run_server(gateway.GatewayServer(gateway.Config.from_dict(self.settings), port=0))
        self.assert_error(self.chat("deepseek-v4-flash"), 503, "upstream_outcome_unknown")
        self.assertEqual(self.spark.calls, [])

    def test_existing_local_openai_client_payload_uses_one_qwen_slot(self):
        payload = self.chat_body("Qwen/pinned", stream=False, max_completion_tokens=1024)
        del payload["max_tokens"]
        status, answer, _ = self.request("POST", CHAT, data=payload)
        self.assertEqual(status, 200, answer)
        self.assertTrue(answer["choices"][0]["message"]["content"])
        forwarded = self.qwen.calls[-1][2]
        self.assertEqual((forwarded["model"], forwarded["max_tokens"]), ("Qwen/pinned", 1024))
        self.assertEqual(self.request("POST", CHAT, data=dict(payload, max_tokens=10))[0], 400)
        self.assertEqual(self.request("POST", CHAT, data=dict(payload, max_completion_tokens=1025))[0], 400)

    def test_browser_cookie_and_owner_header_cannot_authenticate(self):
        self.assertEqual(self.request("GET", "/selfhost/web/session", None)[0], 404)
        self.assertEqual(self.request("GET", MODELS, None, headers={
            "Cookie": "session=fixture", "X-Selfhost-Owner": "notes",
        })[0], 401)

    def test_routes_require_bearer_and_catalog_lists_stable_aliases(self):
        self.assert_error(self.request("GET", MODELS, token=None), 401, "unauthorized")
        self.assert_error(self.chat(token=None), 401, "unauthorized")
        self.assert_error(self.chat(token="fixture-upstream-qwen"), 401, "unauthorized")
        for path in ("/models/load", "/v1/models/load", "/v1/models?reload=1"):
            self.assert_error(self.request("GET", path), 404, "not_found")
        status, body, headers = self.request("GET", MODELS, token="fixture-client-demo")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual([item["id"] for item in body["data"]],
                         ["qwen4-35b-a3b", "deepseek-v4-flash"])
        self.assertEqual(self.qwen.calls + self.spark.calls, [])

    def test_dedicated_spark_grants_and_chapter_model(self):
        self.settings["spark"]["models"] = {}
        self.settings["client_models"] = {name: [gateway.QWEN] for name in self.settings["client_models"]}
        self.settings["clients"]["notes-chapters"] = self.settings["clients"].pop("batch")
        del self.settings["client_models"]["batch"]
        self.settings["client_models"]["notes-chapters"] = [gateway.QWEN]
        self.api = self.run_server(gateway.GatewayServer(gateway.Config.from_dict(self.settings), port=0))
        self.assertEqual([m["id"] for m in self.request("GET", MODELS)[1]["data"]], [gateway.QWEN])
        payload = {"model": gateway.QWEN, "messages": [{"role": "user", "content": "x" * 10000}],
                   "max_completion_tokens": 1024, "stream": False}
        self.assertEqual(self.request("POST", "/v1/chat/completions", "fixture-client-batch", payload)[0], 200)
        self.assert_error(self.request("POST", "/selfhost/v1/chat/completions", "fixture-client-batch", payload),
                          403, "model_forbidden")
        self.assertEqual(self.spark.calls, [])

    def test_guided_video_reaches_worker_only_with_valid_bounded_media(self):
        data = base64.b64encode(bytes(512 * 288 * 3)).decode()
        image = {"kind": "image", "data": data}
        for guide in (None, {"kind": "image", "data": data[4:]}, {"kind": "file", "data": data},
                      image | {"mode": "pair"}, image | {"mode": "pair", "last_data": data[:-4]},
                      image | {"mode": "last", "last_data": data}, image | {"mode": ["first"]},
                      image | {"mode": "other"}, image | {"mode": None},
                      {"kind": "audio", "mode": "last", "data": "AAAA" * 16000},
                      {"kind": "audio", "data": "!" * 64000}):
            self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY | {"guide": guide}), 400, "invalid_request")
        self.assertEqual(self.video.calls, [])
        for fields in ({}, {"mode": "first"}, {"mode": "last"}, {"mode": "reference"},
                       {"mode": "pair", "last_data": data}):
            payload = VIDEO_BODY | {"guide": image | fields}
            self.assertEqual(self.request("POST", VIDEOS, data=payload)[0], 202)

    def test_video_requires_auth_and_explicit_license_before_dispatch(self):
        self.assert_error(self.request("POST", VIDEOS, None, VIDEO_BODY), 401, "unauthorized")
        self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY | {"accept_h3_license": False}),
                          400, "license_required")
        self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY | {"prompt": "x" * 2001}),
                          400, "invalid_request")
        self.assertEqual(self.video.calls, [])

    def test_video_job_and_result_are_readable_only_by_the_originating_api_client(self):
        status, job, headers = self.request("POST", VIDEOS, data=VIDEO_BODY,
                                            headers={"X-Selfhost-Owner": "supplied-by-client"})
        self.assertEqual(status, 202)
        self.assertEqual(set(job), {"id", "model", "status"})
        self.assertEqual((job["model"], job["status"]), ("minimax-h3", "queued"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        _, _, owner, bearer = self.video.calls[-1]
        self.assertRegex(owner, r"^[0-9a-f]{64}$")
        self.assertEqual(bearer, "Bearer fixture-upstream-spark")
        path = VIDEOS + "/" + job["id"]
        self.assertEqual(self.request("GET", path)[1], job)
        self.assert_error(self.request("GET", path, "fixture-client-batch"), 404, "not_found")
        self.video.status = "completed"
        content = path + "/content"
        self.assert_error(self.request("GET", content, "fixture-client-batch"), 404, "not_found")
        status, data, headers = self.request("GET", content)
        self.assertEqual((status, data, headers.get_content_type()), (200, MP4, "video/mp4"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        status, data, headers = self.request("GET", content, headers={"Range": "bytes=0-7"})
        self.assertEqual((status, data, headers["Content-Range"]), (206, MP4[:8], f"bytes 0-7/{len(MP4)}"))
        self.assertEqual(self.request("GET", content, headers={"Range": "bytes=9999-"})[0], 416)
        self.assert_error(self.request("GET", path + "/other"), 404, "not_found")


    def test_video_submission_waits_for_spark_text_and_reports_worker_busy_without_dispatch(self):
        self.spark.states["pinned-v4"] = {"value": "loaded"}
        self.spark.release_chat.clear()
        result = []
        thread = threading.Thread(target=lambda: result.append(self.chat("deepseek-v4-flash")), daemon=True)
        thread.start()
        try:
            self.assertTrue(self.spark.chat_started.wait(1))
            reply = self.request("POST", VIDEOS, data=VIDEO_BODY)
            self.assert_error(reply, 503, "video_busy")
            self.assertEqual(reply[2]["Retry-After"], "15")
            self.assertEqual(self.video.calls, [])
        finally:
            self.spark.release_chat.set()
            thread.join(3)
        self.assertEqual(result[0][0], 200)
        self.video.busy = True
        reply = self.request("POST", VIDEOS, data=VIDEO_BODY)
        self.assert_error(reply, 503, "video_busy")
        self.assertEqual(reply[2]["Retry-After"], "15")
        self.assertEqual(self.video.jobs, {})

    def test_video_job_remains_addressable_after_gateway_restart(self):
        status, job, _ = self.request("POST", VIDEOS, data=VIDEO_BODY)
        self.assertEqual(status, 202)
        self.api = self.run_server(gateway.GatewayServer(gateway.Config.load(self.config_file), port=0))
        self.assertEqual(self.request("GET", VIDEOS + "/" + job["id"])[1], job)

    def test_video_busy_leaves_key_reusable_but_accepted_job_cannot_repeat(self):
        headers = {"Idempotency-Key": "h3-logical-submission"}
        self.video.busy = True
        self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY, headers=headers), 503, "video_busy")
        self.video.busy = False
        self.assertEqual(self.request("POST", VIDEOS, data=VIDEO_BODY, headers=headers)[0], 202)
        self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY, headers=headers),
                          409, "duplicate_request", dispatched=True)
        self.assertEqual(len(self.video.jobs), 1)

    def test_missing_video_worker_fails_closed_while_qwen_remains_available(self):
        self.video.shutdown()
        self.video.server_close()
        reply = self.request("POST", VIDEOS, data=VIDEO_BODY)
        self.assert_error(reply, 503, "video_unavailable")
        self.assertEqual(self.chat()[0], 200)
        disabled = self.settings.copy()
        del disabled["video"]
        self.config_file.write_text(json.dumps(disabled))
        self.api = self.run_server(gateway.GatewayServer(gateway.Config.load(self.config_file), port=0))
        self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY), 503, "video_unavailable")
        self.assertEqual(self.chat()[0], 200)

    def test_removing_one_client_file_revokes_only_that_client(self):
        Path(self.settings["clients"]["integration"]).unlink()
        self.assert_error(self.chat(), 401, "unauthorized")
        status, _, _ = self.chat(token="fixture-client-batch")
        self.assertEqual(status, 200)

    def test_text_contract_rejects_unsupported_input_before_dispatch(self):
        for options in (
            {"model": "arbitrary"}, {"model": "minimax-m2.7"}, {"model": []}, {"stream": "true"}, {"stream": 0},
            {"max_tokens": False}, {"max_tokens": 0}, {"max_tokens": 513},
            {"messages": []}, {"messages": [{"role": "user", "content": "yo"}] * 9},
            {"messages": [{"role": "tool", "content": "yo"}]},
            {"messages": [{"role": "user", "content": [{"type": "text", "text": "yo"}]}]},
            {"messages": [{"role": "user", "content": " "}]},
            {"messages": [{"role": "user", "content": "x" * 8001}]},
            {"messages": [{"role": "user", "content": "\ud800"}]},
            {"tools": []},
        ):
            with self.subTest(fields=tuple(options)):
                self.assert_error(self.chat(**options), 400, "invalid_request")
        self.assert_error(self.request("POST", CHAT, data=b" " * 32769), 413, "body_too_large")
        self.assert_error(self.request("POST", CHAT, data=b'{"model":"duplicate","model":"duplicate"}'),
                          400, "invalid_request")
        self.assertEqual(self.qwen.calls + self.spark.calls, [])

    def test_accepts_bounded_chunked_json_through_http(self):
        body = json.dumps(self.chat_body()).encode()
        connection = http.client.HTTPConnection("127.0.0.1", self.api.server_port, timeout=3)
        self.addCleanup(connection.close)
        connection.request("POST", CHAT, (body[:20], body[20:]), {
            "Authorization": "Bearer fixture-client-integration",
            "Content-Type": "application/json",
        }, encode_chunked=True)
        with connection.getresponse() as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read())["choices"][0]["message"]["content"], "測試回答")

    def test_chunked_framing_and_decoded_size_are_bounded_before_dispatch(self):
        for headers, body, status, code in (
            ({"Transfer-Encoding": "chunked", "Content-Length": "5"}, b"0\r\n\r\n", 400, "invalid_request"),
            ({"Transfer-Encoding": "gzip"}, b"", 400, "invalid_request"),
            ({"Transfer-Encoding": "chunked"}, b"8001\r\n", 413, "body_too_large"),
            ({"Transfer-Encoding": "chunked"}, b"1\r\nx\r\n" * 1025 + b"0\r\n\r\n", 413, "body_too_large"),
            ({"Transfer-Encoding": "chunked"}, b"1;foo=anything\r\nx\r\n0\r\n\r\n", 400, "invalid_request"),
            ({"Transfer-Encoding": "chunked"}, b"0\r\nDigest: demo\r\n\r\n", 400, "invalid_request"),
        ):
            with self.subTest(headers=headers, length=len(body), status=status):
                self.assert_error(self.request("POST", CHAT, data=body, headers=headers), status, code)
        self.assertEqual(self.qwen.calls + self.spark.calls, [])

    def test_stream_long_answer_preserves_finish_and_filters_worker_metadata(self):
        body = self.chat_body(stream=True)
        del body["max_tokens"]
        status, data, headers = self.request("POST", CHAT, data=body)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/event-stream")
        self.assertNotIn(b"hidden", data)
        self.assertNotIn(b"private-id", data)
        self.assertTrue(data.endswith(b"data: [DONE]\n\n"))
        first, last = [json.loads(line[6:]) for line in data.splitlines() if line.startswith(b"data: {")]
        self.assertEqual(first["model"], body["model"])
        self.assertEqual(first["choices"][0]["delta"]["content"], "長文")
        self.assertEqual(last["choices"][0]["finish_reason"], "length")
        self.assertEqual(self.qwen.calls[-1][2]["max_tokens"], 8192)
        self.assert_error(self.chat(stream=True, max_tokens=8193), 400, "invalid_request")

    def test_prompt_time_preserves_zero_and_excludes_load_time_and_invalid_values(self):
        decode = {"predicted_n": 12, "predicted_ms": 550, "predicted_per_second": 20}
        measured = decode | {"prompt_ms": 0, "load_ms": 93000, "queue_ms": 2000}
        self.assertEqual(gateway.generation_timings({"timings": measured}), decode | {"prompt_ms": 0})
        for value in (None, True, "100", -1, float("nan"), float("inf"), 1_300_000):
            self.assertEqual(gateway.generation_timings({"timings": measured | {"prompt_ms": value}}), decode)

    def test_opt_in_stream_counts_and_native_speed(self):
        status, body, _ = self.chat(stream=True, stream_options={"include_usage": True})
        self.assertEqual(status, 200)
        self.assertTrue(body.endswith(b"data: [DONE]\n\n"))
        summary = [json.loads(line[6:]) for line in body.splitlines() if line.startswith(b"data: {")][-1]
        self.assertEqual(summary["choices"], [])
        self.assertEqual(summary["usage"], {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20})
        self.assertEqual(summary["timings"], {"prompt_ms": 125.5, "predicted_n": 8, "predicted_ms": 500.0,
                                               "predicted_per_second": 14.0})
        for invalid in [None, [], {"include_usage": 1}, {"include_usage": True, "extra": 0}]:
            self.assert_error(self.chat(stream=True, stream_options=invalid), 400, "invalid_request")
        self.assert_error(self.chat(stream_options={"include_usage": True}), 400, "invalid_request")

    def test_long_audio_and_progress(self):
        audio = {"kind": "audio", "data": "AAAA" * 16000}
        for extra in ({"usage": "other"}, {"usage": "reference", "encoding": "mp3"},
                      {"usage": "soundtrack", "encoding": "mp3"}, {"encoding": "wav"}):
            self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY | {"guide": audio | extra}),
                              400, "invalid_request")
        for usage in ("soundtrack", "reference"):
            data = VIDEO_BODY | {"duration_seconds": 300, "guide": audio | {"usage": usage}}
            status, job, _ = self.request("POST", VIDEOS, data=data)
            self.assertEqual(status, 202)
        progress = {"completed_segments": 12, "total_segments": 20}
        running = job | {"status": "in_progress", "progress": progress | {"private": "drop"}}
        self.assertEqual(gateway.video_job(running)["progress"], progress)
        self.assertNotIn("progress", gateway.video_job(running | {"progress": {"completed_segments": 21}}))
        metrics = {"fps": 24, "frames": 7200, "generation_ms": 6450000}
        self.assertEqual(gateway.video_job(job | {"status": "completed", "metrics": metrics})["metrics"], metrics)

    def test_video_duration_and_safe_metrics(self):
        for value in (True, None, 0, 1, 301, "5", 5.5):
            self.assert_error(self.request("POST", VIDEOS, data=VIDEO_BODY | {"duration_seconds": value}),
                              400, "invalid_request")
        self.assertFalse(self.video.calls)
        status, job, _ = self.request("POST", VIDEOS, data=VIDEO_BODY | {"duration_seconds": 10})
        self.assertEqual(status, 202)
        metrics = {"fps": 24, "frames": 240, "generation_ms": 115000}
        updated = job | {"status": "completed", "metrics": metrics | {"private": True}}
        self.assertEqual(gateway.video_job(updated)["metrics"], metrics)
        updated["metrics"]["frames"] = -1
        self.assertNotIn("metrics", gateway.video_job(updated))

    def test_generation_pins_upstream_model_and_does_not_forward_client_bearer(self):
        status, body, _ = self.chat(max_tokens=512, stream=False)
        self.assertEqual(status, 200)
        self.assertEqual(body["model"], "qwen4-35b-a3b")
        self.assertEqual(body["choices"][0]["finish_reason"], "stop")
        self.assertEqual(body["choices"][0]["message"], {"role": "assistant", "content": "測試回答"})
        method, path, payload, authorization = self.qwen.calls[0]
        self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
        self.assertEqual(authorization, "Bearer fixture-upstream-qwen")
        self.assertEqual(payload["model"], "Qwen/pinned")
        self.assertEqual(payload["max_tokens"], 512)
        self.assertIs(payload["stream"], False)
        self.assertEqual(self.spark.calls, [])

    def test_spark_cold_loading_has_no_generation_and_warm_generation_disables_autoload(self):
        first = self.chat("deepseek-v4-flash")
        self.assert_error(first, 503, "model_loading")
        self.assertEqual(first[2]["Retry-After"], "5")
        self.assert_error(self.chat("deepseek-v4-flash"), 503, "model_loading")
        self.assertEqual([(method, path) for method, path, _, _ in self.spark.calls],
                         [("GET", "/models"), ("POST", "/models/load"),
                          ("GET", "/models")])
        self.spark.states["pinned-v4"] = {"value": "loaded"}
        status, body, _ = self.chat("deepseek-v4-flash")
        self.assertEqual(status, 200)
        self.assertEqual(body["model"], "deepseek-v4-flash")
        self.assertEqual(self.spark.calls[-1][1:], (
            SPARK_CHAT,
            self.spark.calls[-1][2],
            "Bearer fixture-upstream-spark",
        ))
        self.assertEqual(self.spark.calls[-1][2]["model"], "pinned-v4")

    def test_spark_rejects_concurrent_generation(self):
        self.spark.states["pinned-v4"] = {"value": "loaded"}
        self.spark.release_chat.clear()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.chat("deepseek-v4-flash")), daemon=True)
        thread.start()
        try:
            self.assertTrue(self.spark.chat_started.wait(1))
            self.assert_error(self.chat("deepseek-v4-flash"), 429, "busy")
            self.assertEqual([call[1] for call in self.spark.calls], ["/models", SPARK_CHAT])
            self.assertEqual(self.chat()[0], 200)
        finally:
            self.spark.release_chat.set()
            thread.join(3)
        self.assertEqual(results[0][0], 200)

    def test_client_disconnect_after_dispatch_keeps_spark_switch_locked(self):
        self.spark.states["pinned-v4"] = {"value": "loaded"}
        self.spark.release_chat.clear()
        connection = http.client.HTTPConnection("127.0.0.1", self.api.server_port, timeout=3)
        try:
            connection.request("POST", CHAT, json.dumps(self.chat_body("deepseek-v4-flash")), {
                "Authorization": "Bearer fixture-client-integration",
                "Content-Type": "application/json",
            })
            self.assertTrue(self.spark.chat_started.wait(1))
            connection.close()
            self.assert_error(self.chat("deepseek-v4-flash"), 429, "busy")
            self.assertEqual([call[1] for call in self.spark.calls], ["/models", SPARK_CHAT])
        finally:
            connection.close()
            self.spark.release_chat.set()

    def test_spark_unknown_load_blocks_switch_until_target_state_confirms_it(self):
        self.spark.release_load.clear()
        try:
            first = self.chat("deepseek-v4-flash")
            self.assert_error(first, 504, "upstream_timeout")
            self.assert_error(self.chat("deepseek-v4-flash"), 503, "upstream_outcome_unknown")
            self.assertEqual([call[1] for call in self.spark.calls],
                             ["/models", "/models/load", "/models"])
        finally:
            self.spark.release_load.set()
        self.assertTrue(self.spark.load_accepted.wait(1))
        self.assert_error(self.chat("deepseek-v4-flash"), 503, "model_loading")

    def test_idempotency_key_survives_cold_retry_but_only_one_generation_is_accepted(self):
        self.assert_error(self.chat("deepseek-v4-flash", key="same-fixture-key"), 503, "model_loading")
        self.spark.states["pinned-v4"] = {"value": "loaded"}
        self.assertEqual(self.chat("deepseek-v4-flash", key="same-fixture-key")[0], 200)
        self.assert_error(self.chat("deepseek-v4-flash", key="same-fixture-key"), 409,
                          "duplicate_request", dispatched=True)
        self.assertEqual(self.chat("deepseek-v4-flash", token="fixture-client-batch", key="same-fixture-key")[0], 200)
        self.assert_error(self.chat("deepseek-v4-flash", key="not a valid key"), 400, "invalid_request")
        self.assertEqual([call[1] for call in self.spark.calls].count(SPARK_CHAT), 2)

    def test_duplicate_key_is_blocked_across_backends_while_the_first_request_runs(self):
        self.spark.states["pinned-v4"] = {"value": "loaded"}
        self.spark.release_chat.clear()
        results = []
        thread = threading.Thread(
            target=lambda: results.append(self.chat("deepseek-v4-flash", key="same-fixture-key")), daemon=True,
        )
        thread.start()
        try:
            self.assertTrue(self.spark.chat_started.wait(1))
            self.assert_error(self.chat(key="same-fixture-key"), 409, "duplicate_request", dispatched=True)
            self.assertEqual(self.qwen.calls, [])
        finally:
            self.spark.release_chat.set()
            thread.join(3)
        self.assertEqual(results[0][0], 200)

    def test_spark_transport_timeout_blocks_more_generation(self):
        self.spark.states["pinned-v4"] = {"value": "loaded"}
        self.spark.release_chat.clear()
        try:
            first = self.chat("deepseek-v4-flash")
            self.assert_error(first, 504, "upstream_timeout", dispatched=True)
            self.assertIsNone(first[2].get("Retry-After"))
            self.assert_error(self.chat("deepseek-v4-flash"), 503, "upstream_outcome_unknown")
            self.assertEqual([call[1] for call in self.spark.calls], ["/models", SPARK_CHAT])
            self.assertEqual(self.chat()[0], 200)
        finally:
            self.spark.release_chat.set()

    def test_upstream_responses_require_model_final_reason_and_a_visible_answer(self):
        fixtures = (
            (200, BackendHandler.chat_result("wrong"), "upstream_error"),
            (200, BackendHandler.chat_result("Qwen/pinned", finish_reason=None), "upstream_error"),
            (200, BackendHandler.chat_result("Qwen/pinned", content=None, finish_reason="length"),
             "empty_answer"),
            (200, {"error": {"message": "private path"}}, "upstream_error"),
            (500, {"error": {"message": "private path"}}, "upstream_error"),
        )
        for upstream_status, result, code in fixtures:
            with self.subTest(code=code, upstream_status=upstream_status):
                self.qwen.completion = (upstream_status, result)
                response = self.chat()
                self.assert_error(response, 502, code, dispatched=True)
                self.assertNotIn("private", json.dumps(response[1]))
        self.qwen.completion = (200, BackendHandler.chat_result("Qwen/pinned", finish_reason="length"))
        self.assertEqual(self.chat()[1]["choices"][0]["finish_reason"], "length")

    def test_upstream_redirect_does_not_dispatch_again_or_forward_authorization(self):
        self.qwen.other_port = self.spark.server_port
        self.assert_error(self.chat(), 502, "upstream_error", dispatched=True)
        self.assertEqual(len(self.qwen.calls), 1)
        self.assertEqual(self.spark.calls, [])

    def test_demo_has_a_generation_budget_and_service_clients_remain_independent(self):
        for _ in range(6):
            self.assertEqual(self.chat(token="fixture-client-demo")[0], 200)
        self.assert_error(self.chat(token="fixture-client-demo"), 429, "rate_limit")
        self.assertEqual(len(self.qwen.calls), 6)
        self.assertEqual(self.chat(token="fixture-client-batch")[0], 200)

    def test_config_disallows_duplicate_credentials_and_non_port_upstreams(self):
        original = self.settings["qwen"].copy()
        self.settings["qwen"]["token_file"] = self.settings["clients"]["integration"]
        self.config_file.write_text(json.dumps(self.settings))
        with self.assertRaises(ValueError):
            gateway.Config.load(self.config_file)
        self.settings["qwen"] = original | {"port": "http://192.0.2.1:8080"}
        self.config_file.write_text(json.dumps(self.settings))
        with self.assertRaises(ValueError):
            gateway.Config.load(self.config_file)


if __name__ == "__main__":
    unittest.main()
