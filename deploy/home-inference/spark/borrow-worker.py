"""Spark-side forced command. Accept one text request from the Notes backend."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import shlex
import sys
import time


MODEL = "deepseek-v4-flash"
PROFILES = {MODEL}
PRIVATE = Path.home() / ".config" / "momonong-selfhost"
STATE = Path(__file__).resolve().with_name("restore.json")
MAX_REQUEST = 64 * 1024
MAX_REPLY = 128 * 1024
# A cold Spark profile can take over 90 seconds. Keep room for teardown
# inside the HP SSH relay's 370-second limit.
WAIT_FOR_MODEL = 110
ERRORS = (OSError, ValueError, RecursionError, http.client.HTTPException)


def read_messages(raw):
    if len(raw) > MAX_REQUEST:
        raise ValueError("request is too large")
    request = json.loads(raw)
    if not isinstance(request, dict) or set(request) != {"messages"}:
        raise ValueError("unexpected request")
    messages = request["messages"]
    if not isinstance(messages, list) or not 1 <= len(messages) <= 24:
        raise ValueError("invalid messages")
    for message in messages:
        if (
            not isinstance(message, dict)
            or set(message) != {"role", "content"}
            or message["role"] not in ("system", "user", "assistant")
            or not isinstance(message["content"], str)
            or not message["content"].strip()
        ):
            raise ValueError("invalid message")
        message["content"].encode("utf-8")
    return messages


def router(key, method, path, payload=None, *, timeout=5):
    connection = http.client.HTTPConnection("127.0.0.1", 18602, timeout=timeout)
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None
        connection.request(method, path, body, {
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
        })
        response = connection.getresponse()
        raw = response.read(MAX_REPLY + 1)
        if response.status != 200 or len(raw) > MAX_REPLY:
            raise ValueError("Spark rejected the request")
        result = json.loads(raw)
        if not isinstance(result, dict) or "error" in result:
            raise ValueError("invalid Spark response")
        return result
    finally:
        connection.close()


def text_states(key):
    rows = router(key, "GET", "/models").get("data")
    if not isinstance(rows, list) or len(rows) != len(PROFILES):
        raise ValueError("unexpected model catalog")
    states = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("status"), dict):
            raise ValueError("unexpected model catalog")
        profile = row.get("id")
        if not isinstance(profile, str) or profile not in PROFILES or profile in states:
            raise ValueError("unrecognized model")
        state = row["status"]
        value = state.get("value")
        if value not in ("unloaded", "loaded", "loading", "sleeping"):
            raise ValueError("unrecognized model state")
        states[profile] = value
    return states


def wait_for(key, condition, deadline):
    while time.monotonic() < deadline:
        states = text_states(key)
        if condition(states):
            return states
        time.sleep(0.5)
    raise TimeoutError("Spark model state did not settle")


def change_model(key, action, model):
    result = router(key, "POST", "/models/" + action, {"model": model})
    if result.get("success") is not True:
        raise ValueError("Spark rejected the model operation")


def move_to(key, current, target):
    deadline = time.monotonic() + WAIT_FOR_MODEL
    if current:
        change_model(key, "unload", current)
        wait_for(key, lambda states: all(v == "unloaded" for v in states.values()), deadline)
    if target:
        change_model(key, "load", target)
        wait_for(key, lambda states: states[target] == "loaded", deadline)


def save_baseline(state_file, original):
    temporary = state_file.with_suffix(".new")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(original, file)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(state_file)


def restore(key, state_file):
    original = json.loads(state_file.read_bytes())
    if (
        not isinstance(original, dict) or set(original) != PROFILES
        or any(v not in ("loaded", "unloaded") for v in original.values())
        or sum(v == "loaded" for v in original.values()) > 1
    ):
        raise ValueError("invalid Spark restore state")
    states = wait_for(key, lambda states: "loading" not in states.values(),
                      time.monotonic() + WAIT_FOR_MODEL)
    if states != original:
        active = [name for name, value in states.items() if value != "unloaded"]
        if len(active) > 1 or any(name != MODEL for name in active):
            raise ValueError("Spark state changed outside the Notes borrow")
        expected = next((name for name, value in original.items() if value == "loaded"), None)
        move_to(key, active[0] if active else None, expected)
    if text_states(key) != original:
        raise ValueError("Spark restoration was not confirmed")
    state_file.unlink()


def generate(key, messages):
    result = router(key, "POST", "/v1/chat/completions?autoload=false", {
        "model": MODEL, "stream": False, "max_tokens": 1024,
        "temperature": 0, "messages": messages,
    }, timeout=65)
    choices = result.get("choices")
    if result.get("model") != MODEL or not isinstance(choices, list) or len(choices) != 1:
        return {"status": "incomplete"}
    choice = choices[0]
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        return {"status": "incomplete"}
    message = choice.get("message")
    text = message.get("content") if isinstance(message, dict) else None
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_REPLY // 4:
        return {"status": "incomplete"}
    return {"status": "complete", "model": MODEL, "text": text}


def complete(key, messages, state_file=None):
    try:
        before = text_states(key)
    except ERRORS:
        return {"status": "unavailable"}
    if (
        any(v not in ("loaded", "unloaded") for v in before.values())
        or sum(v == "loaded" for v in before.values()) > 1
    ):
        return {"status": "unavailable"}

    needs_switch = before[MODEL] == "unloaded"
    if needs_switch:
        if state_file is None or state_file.exists():
            return {"status": "unavailable"}
        try:
            save_baseline(state_file, before)
        except OSError:
            return {"status": "unavailable"}

    outcome = {"status": "unavailable"}
    try:
        if needs_switch:
            current = next((name for name, state in before.items() if state == "loaded"), None)
            move_to(key, current, MODEL)
        outcome = {"status": "unconfirmed"}
        outcome = generate(key, messages)
    except ERRORS:
        pass
    finally:
        try:
            if needs_switch:
                restore(key, state_file)
            elif text_states(key) != before:
                outcome = {"status": "unconfirmed"}
        except ERRORS:
            outcome = {"status": "restore_pending"} if needs_switch else {"status": "unconfirmed"}
    return outcome


def run(*, recover=False):
    if recover and not STATE.exists():
        return 0
    try:
        with (PRIVATE / "accelerator.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            key = (PRIVATE / "spark.key").read_text(encoding="ascii").strip()
            if recover:
                restore(key, STATE)
                return 0
            if STATE.exists():
                result = {"status": "restore_pending"}
            else:
                messages = read_messages(sys.stdin.buffer.read(MAX_REQUEST + 1))
                result = complete(key, messages, STATE)
    except BlockingIOError:
        result = {"status": "busy"}
    except ERRORS:
        result = {"status": "unavailable"}
    if recover:
        print("Notes Spark restore remains pending", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


def main():
    if sys.argv[1:] == ["work"]:
        return run()
    if sys.argv[1:] == ["restore"]:
        return run(recover=True)
    if sys.argv[1:] or os.environ.get("SSH_ORIGINAL_COMMAND") != "notes-chapter-completion":
        return 1
    start = ["/usr/bin/python3", "-I", "-B", str(Path(__file__).resolve())]
    os.execv("/usr/bin/systemd-run", [
        "/usr/bin/systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect",
        "--unit=notes-chapter-borrow.service", "--service-type=exec",
        "--property=RuntimeMaxSec=250", "--property=TimeoutStopSec=115",
        "--property=ExecStopPost=" + shlex.join([*start, "restore"]),
        *start, "work",
    ])


if __name__ == "__main__":
    raise SystemExit(main())
