"""Private DGX Spark job runner for MiniMax H3. HTTP is loopback and bearer-only."""

import contextlib
import fcntl
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h3_media import MAX_SECONDS, MAX_VIDEO_REQUEST, decode_guide, segment_lengths

APP = Path.home() / ".local/share/momonong-selfhost"
CONFIG = Path.home() / ".config/momonong-selfhost"
STATE = Path.home() / ".local/state/momonong-selfhost/h3"
MAX_VIDEO = 64 * 1024 * 1024
MAX_PROMPT = 2000
RETENTION = 24 * 3600
MODEL = "minimax-h3"
TEXT_MODELS = {"deepseek-v4-flash"}
JOB_PATH = re.compile(r"/videos/([a-f0-9]{32})(/content)?")
OWNER = re.compile(r"[a-f0-9]{64}")


class Failure(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


def public(job_id, status):
    return {"id": job_id, "model": MODEL, "status": status}


def router(key, method, path, body=None, *, timeout=10):
    connection = http.client.HTTPConnection("127.0.0.1", 18602, timeout=timeout)
    try:
        headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
        connection.request(method, path, json.dumps(body) if body else None, headers)
        response = connection.getresponse()
        data = response.read(262145)
        if response.status != 200 or len(data) > 262144:
            raise Failure(503, "router_unavailable")
        return json.loads(data)
    finally:
        connection.close()


def text_states(key):
    try:
        rows = router(key, "GET", "/models")["data"]
        states = {row["id"]: row["status"]["value"] for row in rows}
        if set(states) != TEXT_MODELS:
            raise Failure(503, "router_unavailable")
        return states
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        raise Failure(503, "router_unavailable") from None


def check_idle(key):
    if any(s not in ("loaded", "sleeping", "unloaded") for s in text_states(key).values()):
        raise Failure(503, "spark_busy")


def release_text_memory(key):
    # The router acknowledges unload before its GPU child has exited. Keep the
    # exclusive accelerator lock until the router reports DeepSeek is unloaded.
    for model, state in text_states(key).items():
        if state in ("sleeping", "loaded"):
            if router(key, "POST", "/models/unload", {"model": model}).get("success") is not True:
                raise Failure(503, "router_unavailable")
        elif state != "unloaded":
            raise Failure(503, "spark_busy")
    deadline = time.monotonic() + 90
    while any(s != "unloaded" for s in text_states(key).values()):
        if time.monotonic() >= deadline:
            raise Failure(503, "router_unavailable")
        time.sleep(.25)


class Jobs:
    def __init__(self, state, renderer, lock, key, prepare=release_text_memory, admit=check_idle):
        self.state, self.renderer, self.lock, self.key, self.prepare = state, renderer, lock, key, prepare
        self.admit = admit
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = state / "jobs.sqlite3"
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, owner TEXT NOT NULL, "
                       "status TEXT NOT NULL, created INTEGER NOT NULL)")
            # Keep jobs compatible with earlier workers and their four-column INSERTs.
            db.execute("CREATE TABLE IF NOT EXISTS video_metrics (job_id TEXT PRIMARY KEY, "
                       "frames INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL)")
            # systemd kills the renderer's entire control group when the service stops.
            db.execute("UPDATE jobs SET status='failed' WHERE status IN ('queued','in_progress')")
        self.prune()

    @contextlib.contextmanager
    def connect(self):
        with contextlib.closing(sqlite3.connect(self.db)) as db, db:
            yield db

    def machine_state(self):
        with self.connect() as db:
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','in_progress') LIMIT 1").fetchone():
                return "video"
        if self.admit is None:
            return "video_idle"
        # The router's catalog is passive even with no model resident. Never load a model to inspect it.
        try:
            rows = router(self.key, "GET", "/models", timeout=2)["data"]
            model, = (row for row in rows if row["id"] == "deepseek-v4-flash")
            state = model["status"]
            if state.get("failed") is True:
                return "load_failed"
            return {"loaded": "ready", "loading": "loading", "unloaded": "unloaded",
                    "sleeping": "sleeping"}.get(state["value"], "unknown")
        except (Failure, OSError, ValueError, TypeError, KeyError, AttributeError, http.client.HTTPException):
            return "unknown"

    def prune(self):
        cutoff = int(time.time()) - RETENTION
        with self.connect() as db:
            expired = db.execute("SELECT id FROM jobs WHERE created < ? AND status IN ('completed','failed')",
                                 (cutoff,)).fetchall()
            for (job_id,) in expired:
                self.path(job_id).unlink(missing_ok=True)
                self.path(job_id, partial=True).unlink(missing_ok=True)
                self.path(job_id, partial=True).with_suffix(".progress").unlink(missing_ok=True)
                db.execute("DELETE FROM video_metrics WHERE job_id=?", (job_id,))
                db.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def path(self, job_id, partial=False):
        return self.state / (job_id + (".partial.mp4" if partial else ".mp4"))

    def lookup(self, owner, job_id):
        with self.connect() as db:
            row = db.execute("SELECT status FROM jobs WHERE owner=? AND id=? AND created>=?",
                             (owner, job_id, int(time.time()) - RETENTION)).fetchone()
        if row is None:
            raise Failure(404, "video_not_found")
        return row[0]

    def describe(self, owner, job_id):
        status = self.lookup(owner, job_id)
        result = public(job_id, status)
        if status == "in_progress":
            path = self.path(job_id, partial=True).with_suffix(".progress")
            try:
                done, total = map(int, path.read_text().split())
            except FileNotFoundError:
                pass
            else:
                result["progress"] = {"completed_segments": done, "total_segments": total}
        if status == "completed":
            with self.connect() as db:
                data = db.execute("SELECT frames, elapsed_ms FROM video_metrics WHERE job_id=?", (job_id,)).fetchone()
            if data:
                result["metrics"] = {"frames": data[0], "fps": 24, "generation_ms": data[1]}
        return result

    def create(self, owner, payload):
        if (not isinstance(payload, dict) or set(payload) - {"duration_seconds", "guide"} != {"model", "prompt", "accept_h3_license"}
                or payload["model"] != MODEL or payload["accept_h3_license"] is not True
                or not isinstance(payload["prompt"], str) or not 1 <= len(payload["prompt"].strip()) <= MAX_PROMPT
                or len(payload["prompt"]) > MAX_PROMPT):
            raise Failure(400, "invalid_video_request")
        seconds = payload.get("duration_seconds", 10)
        if type(seconds) is not int or not 2 <= seconds <= MAX_SECONDS:
            raise Failure(400, "invalid_video_request")
        if "guide" in payload:
            try:
                decode_guide(payload["guide"], seconds)
            except ValueError:
                raise Failure(400, "invalid_video_request") from None
        if not self.renderer.is_file() or not os.access(self.renderer, os.X_OK):
            raise Failure(503, "video_unavailable")
        lock = self.lock.open("a")
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Failure(503, "spark_busy") from None
            self.prune()
            with self.connect() as db:
                count = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
                if count >= 64 or shutil.disk_usage(self.state).free < MAX_VIDEO * (8 if seconds > 15 else 2):
                    raise Failure(503, "video_storage_full")
            if self.admit:
                self.admit(self.key)
            job_id = uuid.uuid4().hex
            with self.connect() as db:
                db.execute("INSERT INTO jobs VALUES (?,?,?,?)", (job_id, owner, "queued", int(time.time())))
            try:
                threading.Thread(target=self.render, args=(job_id, payload, seconds, lock), daemon=True).start()
            except RuntimeError:
                self.update(job_id, "failed")
                raise
        except BaseException:
            lock.close()
            raise
        return public(job_id, "queued")

    def update(self, job_id, status):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))

    def render(self, job_id, payload, seconds, lock):
        start = time.monotonic()
        partial = self.path(job_id, partial=True)
        try:
            self.update(job_id, "in_progress")
            if self.prepare:
                self.prepare(self.key)
            request = {"prompt": payload["prompt"], "duration_seconds": seconds}
            if "guide" in payload:
                request["guide"] = payload["guide"]
            with subprocess.Popen([self.renderer, "--output", partial], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as process:
                try:
                    timeout = min(21600, 3600 + (len(segment_lengths(seconds)) - 1) * 900)
                    process.communicate(json.dumps(request).encode(), timeout=timeout)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    raise
                if process.returncode:
                    raise ValueError("Renderer failed")
            if not 8 < partial.stat().st_size <= MAX_VIDEO:
                raise ValueError("Invalid video size")
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,nb_frames,r_frame_rate,duration",
                                    "-of", "json", partial], capture_output=True, check=True, timeout=15)
            tracks = {track["codec_type"]: track for track in json.loads(probe.stdout)["streams"]}
            frames = int(tracks["video"]["nb_frames"])
            if (tracks["video"]["r_frame_rate"] != "24/1" or frames != seconds * 24
                    or not abs(float(tracks["audio"]["duration"]) - seconds) < 0.05):
                raise ValueError("Invalid video or audio duration")
            partial.replace(self.path(job_id))
            elapsed = max(1, round((time.monotonic() - start) * 1000))
            with self.connect() as db:
                db.execute("INSERT INTO video_metrics VALUES (?,?,?)", (job_id, frames, elapsed))
                db.execute("UPDATE jobs SET status='completed' WHERE id=?", (job_id,))
        except (Failure, OSError, ValueError, KeyError, TypeError, http.client.HTTPException, subprocess.SubprocessError, sqlite3.Error):
            self.update(job_id, "failed")
        finally:
            try:
                partial.unlink(missing_ok=True)
                partial.with_suffix(".progress").unlink(missing_ok=True)
            finally:
                lock.close()


def byte_range(header, size):
    if header is None:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", header)
    if not match or not any(match.groups()):
        raise Failure(416, "invalid_range")
    left, right = match.groups()
    if left:
        start, end = int(left), min(int(right), size - 1) if right else size - 1
    else:
        start, end = max(0, size - int(right)), size - 1
    if not 0 <= start <= end:
        raise Failure(416, "invalid_range")
    return start, end


class Handler(BaseHTTPRequestHandler):
    server_version = "Selfhost"
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *args):
        pass

    def reply(self, status, content, *, range_size=None):
        data = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if content.get("error", {}).get("code") == "spark_busy":
            self.send_header("Retry-After", "15")
        if range_size is not None:
            self.send_header("Content-Range", f"bytes */{range_size}")
        self.end_headers()
        self.wfile.write(data)

    def serve(self):
        jobs = self.server.jobs
        try:
            auth = self.headers.get_all("Authorization", [])
            if len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin1"), ("Bearer " + jobs.key).encode()):
                raise Failure(401, "unauthorized")
            if self.path == "/health" and self.command == "GET":
                return self.reply(200, {"status": "ok"})
            if self.path == "/machine-state" and self.command == "GET":
                return self.reply(200, {"state": jobs.machine_state()})
            owners = self.headers.get_all("X-Selfhost-Owner", [])
            if len(owners) != 1 or not OWNER.fullmatch(owners[0]):
                raise Failure(403, "invalid_owner")
            owner = owners[0]
            if self.path == "/videos" and self.command == "POST":
                lengths = self.headers.get_all("Content-Length", [])
                if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0])
                        or self.headers.get("Transfer-Encoding") or int(lengths[0]) > MAX_VIDEO_REQUEST):
                    raise Failure(400, "invalid_body")
                try:
                    raw = json.loads(self.rfile.read(int(lengths[0])))
                except (ValueError, RecursionError):
                    raise Failure(400, "invalid_body") from None
                return self.reply(202, jobs.create(owner, raw))
            match = JOB_PATH.fullmatch(self.path)
            if not match or self.command != "GET":
                raise Failure(404, "not_found")
            job_id, content = match.groups()
            if not content:
                return self.reply(200, jobs.describe(owner, job_id))
            if jobs.lookup(owner, job_id) != "completed":
                raise Failure(409, "video_not_ready")
            try:
                stream = jobs.path(job_id).open("rb")
            except FileNotFoundError:
                raise Failure(404, "video_not_found") from None
            with stream:
                size = os.fstat(stream.fileno()).st_size
                header = self.headers.get("Range")
                try:
                    start, end = byte_range(header, size)
                except Failure as error:
                    return self.reply(416, {"error": {"code": error.code}}, range_size=size)
                self.send_response(206 if header is not None else 200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                if header is not None:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    chunk = stream.read(min(remaining, 65536))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except Failure as error:
            self.reply(error.status, {"error": {"code": error.code}})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    do_POST = do_GET = serve


def main():
    os.umask(0o077)
    key = (CONFIG / "spark.key").read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key):
        raise SystemExit("Invalid worker credential")
    jobs = Jobs(STATE, APP / "h3-render", CONFIG / "accelerator.lock", key, prepare=None, admit=None)
    with ThreadingHTTPServer(("127.0.0.1", 18605), Handler) as server:
        server.jobs = jobs
        def housekeeping():
            while True:
                time.sleep(900)
                jobs.prune()
        threading.Thread(target=housekeeping, daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
