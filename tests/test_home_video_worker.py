from pathlib import Path
import io
import json
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

if sys.platform != "linux":
    raise unittest.SkipTest("The Spark worker requires Linux file locks.")

import fcntl

api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/home-inference/spark/h3-service.py"))
Jobs, Failure, byte_range = (api[name] for name in ("Jobs", "Failure", "byte_range"))


class H3Jobs(unittest.TestCase):
    def test_machine_state_reads_only_catalog_and_hides_job_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs = Jobs(root, root / "renderer", root / "lock", "test")
            router = Mock()
            with patch.dict(Jobs.machine_state.__globals__, router=router):
                for value, expected in (("loaded", "ready"), ("loading", "loading"),
                                        ("unloaded", "unloaded"), ("sleeping", "sleeping"),
                                        ("unexpected", "unknown")):
                    state = {"value": value}
                    router.return_value = {"data": [{"id": "deepseek-v4-flash", "status": state}]}
                    self.assertEqual(jobs.machine_state(), expected)
                    router.assert_called_with("test", "GET", "/models", timeout=2)
                state["failed"] = True
                self.assertEqual(jobs.machine_state(), "load_failed")
                with jobs.connect() as db:
                    db.execute("INSERT INTO jobs VALUES ('test-job','test-owner','queued',0)")
                router.reset_mock()
                self.assertEqual(jobs.machine_state(), "video")
                router.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg tools")
    def test_authentication_scope_rendering_and_shared_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = root / "runner"
            payload = {"model": "minimax-h3", "prompt": "一盞燈", "accept_h3_license": True}
            jobs = Jobs(root / "jobs", runner, root / "lock", "unused", lambda _: None, lambda _: None)
            with self.assertRaises(Failure) as missing:
                jobs.create("alice", payload)
            self.assertEqual(missing.exception.status, 503)
            runner.write_text("#!/bin/sh\ncat >/dev/null\ncp " + str(root / "fixture.mp4") + ' "$2"\n')
            runner.chmod(0o700)
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                            "color=s=32x32:r=24", "-f", "lavfi", "-i", "anullsrc", "-t", "10",
                            "-threads", "1", str(root / "fixture.mp4")], check=True)
            with self.assertRaises(Failure) as missing_accept:
                jobs.create("alice", dict(payload, accept_h3_license=False))
            self.assertEqual(missing_accept.exception.status, 400)
            with (root / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                with self.assertRaises(Failure) as busy:
                    jobs.create("alice", payload)
                self.assertEqual(busy.exception.code, "spark_busy")
            for bad in (True, 1, 16, 2.5, None, "10"):
                with self.assertRaises(Failure):
                    jobs.create("alice", dict(payload, duration_seconds=bad))
            job = jobs.create("alice", payload)
            for _ in range(150):
                if jobs.lookup("alice", job["id"]) == "completed":
                    break
                time.sleep(.05)
            self.assertEqual(jobs.lookup("alice", job["id"]), "completed")
            metrics = jobs.describe("alice", job["id"])["metrics"]
            self.assertEqual((metrics["frames"], metrics["fps"]), (240, 24))
            self.assertGreater(metrics["generation_ms"], 0)
            with self.assertRaises(Failure) as other:
                jobs.describe("bob", job["id"])
            self.assertEqual(other.exception.status, 404)
            with jobs.connect() as db:
                db.execute("UPDATE jobs SET created=0")
            jobs.prune()
            self.assertFalse(jobs.path(job["id"]).exists())
            with jobs.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM video_metrics").fetchone()[0], 0)

    def test_duration_input_and_h3_frame_grid(self):
        render = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/home-inference/spark/h3-render.py"))
        def request(**fields):
            return render["read_request"](io.BytesIO(json.dumps({"prompt": "clouds", **fields}).encode()))
        self.assertEqual(request(), ("clouds", 10, None))
        for duration in range(2, 16):
            prompt, seconds, _ = request(duration_seconds=duration)
            length = render["workflow"](prompt, seconds)["5"]["inputs"]["length"]
            self.assertEqual((length-5) % 17, 0)
            self.assertIn(length - duration * 24, range(17))
        for bad in (True, 1, 16, 2.5, None, "10"):
            with self.assertRaises(render["RenderError"]):
                request(duration_seconds=bad)

    def test_range(self):
        self.assertEqual(byte_range(None, 30), (0, 29))
        self.assertEqual(byte_range("bytes=10-", 30), (10, 29))
        self.assertEqual(byte_range("bytes=-5", 30), (25, 29))
        self.assertEqual(byte_range("bytes=2-99", 30), (2, 29))
        for bad in ("bytes=1-0", "bytes=30-", "bytes=-", "bytes=-0", "bytes=0-2,4-9"):
            with self.assertRaises(Failure):
                byte_range(bad, 30)


if __name__ == "__main__":
    unittest.main()
