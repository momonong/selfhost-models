from pathlib import Path
import base64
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
            for bad in (True, 1, 301, 2.5, None, "10"):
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
        for bad in (True, 1, 301, 2.5, None, "10"):
            with self.assertRaises(render["RenderError"]):
                request(duration_seconds=bad)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_keyframe_wiring_and_reference_model(self):
        render = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/home-inference/spark/h3-render.py"))
        first = base64.b64encode(bytes(512 * 288 * 3)).decode()
        last = base64.b64encode(bytes([255]) * (512 * 288 * 3)).decode()
        for fields, expected in [
            ({}, {"first_frame": ["15", 0]}),
            ({"mode": "first"}, {"first_frame": ["15", 0]}),
            ({"mode": "last"}, {"last_frame": ["15", 0]}),
            ({"mode": "pair", "last_data": last}, {"first_frame": ["15", 0], "last_frame": ["16", 0]}),
            ({"mode": "reference"}, {"ref_images.ref_image_0": ["15", 0]}),
        ]:
            with self.subTest(mode=fields.get("mode")), tempfile.TemporaryDirectory() as root:
                directory = Path(root)
                mode = render["write_guide"](directory, {"kind": "image", "data": first, **fields}, 10)
                graph = render["workflow"]("A paddle", 10, mode)
                inputs = graph["5"]["inputs"]
                self.assertEqual({k: inputs[k] for k in ("first_frame", "last_frame", "ref_images.ref_image_0")
                                  if k in inputs}, expected)
                if mode == "reference":
                    self.assertEqual(graph["5"]["class_type"], "MiniMaxH3ReferenceToVideo")
                    self.assertEqual(graph["1"]["inputs"]["unet_name"], render["REFERENCE_MODEL"])
                    self.assertEqual(inputs["prompt"].count("<Picture 1>"), 1)
                    structured = inputs["prompt"].replace("<Picture 1>", "the photo")
                    mapped = render["workflow"](structured, 10, mode)["5"]["inputs"]["prompt"]
                    self.assertTrue(mapped.startswith("integrated_multimodal_description:"))
                    self.assertEqual(mapped.count("<Picture 1>"), 1)
                    self.assertEqual(render["workflow"](mapped, 10, mode)["5"]["inputs"]["prompt"], mapped)
                if mode == "pair":
                    self.assertNotEqual((directory / "guide.png").read_bytes(), (directory / "last.png").read_bytes())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg tools")
    def test_export_keeps_first_and_last_sample_and_audio(self):
        render = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/home-inference/spark/h3-render.py"))
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "native.mp4"
            result = Path(root) / "result.mp4"
            # Only the first and last native frames have color. A tail cut would lose blue.
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=s=512x288:r=24,drawbox=c=red:t=fill:enable='eq(n,0)',"
                            "drawbox=c=blue:t=fill:enable='eq(n,55)'",
                            "-f", "lavfi", "-i", "sine=r=32000", "-t", str(56 / 24), "-threads", "1", source], check=True)
            render["trim_output"](source, result, 2, "pair")
            render["check_output"](result, 2)
            pixels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", result, "-vf", "scale=1:1",
                                              "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
            self.assertEqual(len(pixels), 48 * 3)
            self.assertGreater(pixels[0], 200)
            self.assertGreater(pixels[-1], 200)

    def test_long_clip_plans_and_continuations(self):
        render = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/home-inference/spark/h3-render.py"))
        for n in range(2, 301):
            plan = render["segment_lengths"](n)
            self.assertEqual(sum(plan), n)
            self.assertTrue(all(2 <= size <= 15 for size in plan))
            self.assertLessEqual(max(plan) - min(plan), 1)
        self.assertEqual(render["segment_lengths"](300), [15] * 20)
        graph = render["segment_graph"]
        for kind in ("first", "last", "pair", "reference", "audio", "video", None):
            first, middle, last = (graph("sunlight", 10, kind, i, 3,
                                         f"audio-{i}.wav" if kind == "audio" else None) for i in range(3))
            self.assertEqual("first_frame" in first["5"]["inputs"], kind in ("first", "pair"))
            self.assertNotIn("last_frame", first["5"]["inputs"])
            self.assertNotIn("last_frame", middle["5"]["inputs"])
            self.assertEqual("last_frame" in last["5"]["inputs"], kind in ("last", "pair"))
            self.assertEqual(last["18"]["inputs"]["image"], "continue-2.png")
            self.assertEqual(last["5"]["inputs"]["first_frame"], ["18", 0])
            if kind == "audio":
                self.assertEqual(last["15"]["inputs"]["audio"], "audio-2.wav")
            if kind == "pair":
                self.assertEqual(last["19"]["inputs"]["image"], "last.png")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg tools")
    def test_join_continues_from_last_frame_with_separate_soundtrack(self):
        render = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/home-inference/spark/h3-render.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("input", "output"):
                (root / name).mkdir()
            def generate(port, worker, graph):
                self.assertNotIn("17", graph)
                if graph["6"]["inputs"]["noise_seed"] == 2:
                    self.assertTrue((root / "input/continue-1.png").is_file())
                    self.assertEqual((root / "progress.txt").read_text(), "1 2")
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=512x288:r=24",
                                "-f", "lavfi", "-i", "anullsrc", "-t", "8", "-threads", "1",
                                root / "output/h3_part.mp4"], check=True)
            music = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=r=44100",
                                             "-t", "16", "-id3v2_version", "0", "-f", "mp3", "-"])
            guide = {"kind": "audio", "usage": "soundtrack", "encoding": "mp3",
                     "data": base64.b64encode(music).decode()}
            sequence = render["render_sequence"]
            with patch.dict(sequence.__globals__, generate=generate):
                clip = sequence(root, None, None, "sunlight", 16, guide, root / "progress.txt")
            render["check_output"](clip, 16)
            self.assertEqual((root / "progress.txt").read_text(), "2 2")
            sample = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", "12", "-i", clip, "-t", "1",
                                              "-f", "s16le", "-"])
            self.assertGreater(max(sample), 100)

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
