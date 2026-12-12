"""Install the private Spark router after verifying the pinned local model snapshots."""

from pathlib import Path
import argparse
import json
import os
import platform
import secrets
import subprocess


MODELS = (
    ("ggml-org--DeepSeek-V4-Flash-GGUF", "88782195bf893ff2d6a28902ea36a96ba708e2fb", 2),
)


def install_file(path, data, mode=0o600):
    if path.exists():
        if path.read_bytes() != data:
            raise SystemExit(f"Existing installation differs: {path.name}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hub", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    if platform.machine() != "aarch64" or platform.node() != "spark-server":
        raise SystemExit("This installer targets spark-server (aarch64).")
    os.umask(0o077)
    hub = args.hub.resolve(strict=True)
    for name, revision, count in MODELS:
        model_dir = hub / f"models--{name}"
        files = list((model_dir / "snapshots" / revision).rglob("*.gguf"))
        if len(files) != count or any(f.resolve(strict=True).parent != model_dir / "blobs" for f in files):
            raise SystemExit(f"Verified snapshot required for {name}")
    runtime = Path.home() / ".local/share/momonong-selfhost/llama-b13099/build/bin/llama-server"
    subprocess.run([runtime, "--version"], check=True)
    settings = Path.home() / ".config/momonong-selfhost"
    settings.mkdir(parents=True, exist_ok=True, mode=0o700)
    unit_dir = Path.home() / ".config/systemd/user"
    cache = Path.home() / ".cache/momonong-selfhost-router"
    cache.mkdir(exist_ok=True, mode=0o700)
    preset = (args.source / "spark-models.ini.in").read_text().replace("@HF_HUB@", str(hub))
    install_file(settings / "spark-models.ini", preset.encode())
    command_path = Path.home() / ".local/share/momonong-selfhost/worker-connection.py"
    install_file(command_path, (args.source / "worker-connection.py").read_bytes())
    key = settings / "spark.key"
    if not key.exists():
        install_file(key, (secrets.token_urlsafe(48) + "\n").encode())
    install_file(unit_dir / "selfhost-spark.service", (args.source / "selfhost-spark.service").read_bytes())
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "selfhost-spark.service"], check=True)
    print(json.dumps({"unit": "selfhost-spark.service", "enabled": True}))


if __name__ == "__main__":
    main()
