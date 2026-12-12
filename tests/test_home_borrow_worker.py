import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


worker_spec = importlib.util.spec_from_file_location(
    "spark_notes_worker", Path(__file__).resolve().parents[1] / "deploy/home-inference/spark/borrow-worker.py"
)
worker = importlib.util.module_from_spec(worker_spec)
worker_spec.loader.exec_module(worker)

MESSAGES = [{"role": "user", "content": "整理合成日誌"}]
STATES = {"deepseek-v4-flash": "loaded"}


class SparkWorkerTests(unittest.TestCase):
    @patch.object(worker, "router")
    @patch.object(worker, "text_states", return_value=STATES)
    def test_borrows_resident_model_without_switching(self, states, router):
        router.return_value = {
            "model": worker.MODEL,
            "choices": [{"finish_reason": "stop", "message": {"content": "合成日誌"}}],
        }
        self.assertEqual(worker.complete("fixture", MESSAGES), {
            "status": "complete", "model": worker.MODEL, "text": "合成日誌",
        })
        self.assertEqual(states.call_count, 2)
        self.assertEqual(router.call_count, 1)
        self.assertEqual(router.call_args.args[2], "/v1/chat/completions?autoload=false")
        self.assertEqual(router.call_args.args[3]["messages"], MESSAGES)

    @patch.object(worker, "router")
    @patch.object(worker, "text_states")
    def test_different_or_loading_model_does_not_dispatch(self, states, router):
        for initial in (
            {"deepseek-v4-flash": "unloaded", "unexpected": "loaded"},
            STATES | {"deepseek-v4-flash": "loading"},
        ):
            states.return_value = initial
            self.assertEqual(worker.complete("fixture", MESSAGES), {"status": "unavailable"})
        router.assert_not_called()

    @patch.object(worker, "router", side_effect=TimeoutError)
    @patch.object(worker, "text_states", return_value=STATES)
    def test_transport_failure_keeps_original_models_and_does_not_repeat(self, states, router):
        self.assertEqual(worker.complete("fixture", MESSAGES), {"status": "unconfirmed"})
        self.assertEqual(router.call_count, 1)
        self.assertEqual(states.call_count, 2)

    @patch.object(worker, "router")
    @patch.object(worker, "text_states")
    def test_model_state_change_after_dispatch_is_unconfirmed(self, states, router):
        states.side_effect = [STATES, STATES | {"deepseek-v4-flash": "unloaded"}]
        router.return_value = {
            "model": worker.MODEL,
            "choices": [{"finish_reason": "stop", "message": {"content": "合成日誌"}}],
        }
        self.assertEqual(worker.complete("fixture", MESSAGES), {"status": "unconfirmed"})

    def test_cold_borrow_restores_previous_model_on_success_and_timeout(self):
        for original, generation_fails in (
            (None, True), (None, False),
        ):
            with self.subTest(original=original, generation_fails=generation_fails):
                states = dict.fromkeys(worker.PROFILES, "unloaded")
                if original:
                    states[original] = "loaded"
                baseline = dict(states)
                transitions = []

                def route(_key, method, path, data=None, **_):
                    if method == "GET":
                        return {"data": [
                            {"id": model, "status": {"value": value}}
                            for model, value in states.items()
                        ]}
                    if path == "/v1/chat/completions?autoload=false":
                        self.assertEqual(states[worker.MODEL], "loaded")
                        transitions.append(("generate", worker.MODEL))
                        if generation_fails:
                            raise TimeoutError()
                        return {
                            "model": worker.MODEL, "choices": [{
                                "finish_reason": "stop", "message": {"content": "完成"},
                            }],
                        }
                    action = path.rsplit("/", 1)[1]
                    model = data["model"]
                    self.assertEqual(states[model], "unloaded" if action == "load" else "loaded")
                    states[model] = "loaded" if action == "load" else "unloaded"
                    transitions.append((action, model))
                    return {"success": True}

                with tempfile.TemporaryDirectory() as tmp, patch.object(worker, "router", side_effect=route):
                    receipt = Path(tmp, "restore.json")
                    result = worker.complete("fixture", MESSAGES, receipt)
                    self.assertFalse(receipt.exists())
                    self.assertEqual(states, baseline)
                    self.assertEqual(result["status"], "unconfirmed" if generation_fails else "complete")
                expected = [
                    ("load", worker.MODEL), ("generate", worker.MODEL), ("unload", worker.MODEL),
                ]
                if original:
                    expected = [("unload", original), *expected, ("load", original)]
                self.assertEqual(transitions, expected)

    @patch.object(worker, "router")
    @patch.object(worker, "text_states")
    def test_restore_does_not_replace_an_unexpected_active_model(self, states, router):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp, "restore.json")
            worker.save_baseline(receipt, dict.fromkeys(worker.PROFILES, "unloaded"))
            states.return_value = {"deepseek-v4-flash": "unloaded", "unexpected": "loaded"}
            with self.assertRaises(ValueError):
                worker.restore("fixture", receipt)
            self.assertTrue(receipt.exists())
        router.assert_not_called()

    def test_cold_profile_can_take_ninety_five_seconds_to_load(self):
        elapsed = 0.0

        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds

        def states(_key):
            return {worker.MODEL: "loaded" if elapsed >= 95 else "loading"}

        with (
            patch.object(worker, "change_model") as change,
            patch.object(worker, "text_states", side_effect=states),
            patch.object(worker.time, "monotonic", side_effect=lambda: elapsed),
            patch.object(worker.time, "sleep", side_effect=sleep),
        ):
            worker.move_to("fixture", None, worker.MODEL)
        change.assert_called_once_with("fixture", "load", worker.MODEL)
        self.assertEqual(elapsed, 95)

    def test_worker_rejects_non_text_or_extra_fields(self):
        for request in (
            b'{"messages":[], "model":"minimax-m2.7"}',
            b'{"messages":[{"role":"tool","content":"notes"}]}',
            b'{"messages":[{"role":"user","content":["notes"]}]}',
        ):
            with self.assertRaises(ValueError):
                worker.read_messages(request)


if __name__ == "__main__":
    unittest.main()
