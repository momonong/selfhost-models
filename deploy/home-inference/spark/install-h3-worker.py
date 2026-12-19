"""Install Selfhost H3 on the Spark under the existing service account."""

import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import platform
import shutil
import socket
import sqlite3
import subprocess
import tempfile

PRE_GUIDES = {
    "worker-connection.py": "35009a7978c75c1dcb588bb07ff7ca08e4e1d8e14ade7a539dbbbd67d4880592",
    "h3-render.py": "c9521076c539ab62e1057b16f082c6a9b22e64ae5d03887e8b84191ffccfe767",
    "selfhost-h3.service": "2ed5221c07b31d22ee65ec1c26a41025d854320cce5971f32f995e8c3fa87f5b",
}
PRE_KEYFRAMES = {
    "h3-render.py": "582c6dda65946fb7ce1c2f4e024766f4892c51ee534b60f9bdd7013bea90f49a",
    "h3_media.py": "0f6c306fb9c1c5aa5d4128569346e291e1a421050f50f3ed48841f6674e2a19f",
}
PRE_VIDEO_CONNECTION = "20a309ca4d3c684f98350b3f348ca58f03c005c45b335411d50dd11c639c458f"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--expected-service-sha")
    args = parser.parse_args()
    if platform.node() != "spark-server" or platform.machine() != "aarch64":
        raise SystemExit("Expected the DGX Spark service host")
    os.umask(0o077)
    config = Path.home() / ".config/momonong-selfhost"
    app = Path.home() / ".local/share/momonong-selfhost"
    units = Path.home() / ".config/systemd/user"
    if not (config / "spark.key").is_file() or not shutil.which("ffprobe"):
        raise SystemExit("Private Spark worker and ffprobe must be installed first")
    if subprocess.run(["systemctl", "--user", "is-active", "--quiet", "selfhost-spark.service"]).returncode == 0:
        raise SystemExit("Drain the text router and retire its callers before installing the dedicated H3 worker")
    targets = {app / "h3-render": "h3-render.py",
               app / "h3_media.py": "h3_media.py",
               app / "worker-connection.py": "worker-connection.py",
               app / "h3-service.py": "h3-service.py",
               units / "selfhost-h3.service": "selfhost-h3.service"}
    if not (units / "selfhost-h3.service").exists():
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 18605))
    # Admission and rendering hold this same file for the entire GPU job.
    with (config / "accelerator.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A Spark job is in progress") from None
        database = Path.home() / ".local/state/momonong-selfhost/h3/jobs.sqlite3"
        if database.is_file():
            with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
                if db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','in_progress') LIMIT 1").fetchone():
                    raise SystemExit("An H3 job is in progress")
        changed = {}
        for target, name in targets.items():
            new = (args.source / name).read_bytes()
            if target.is_symlink():
                raise SystemExit(f"Unexpected symlink: {name}")
            if target.exists():
                old = target.read_bytes()
                if old == new:
                    continue
                pins = {PRE_GUIDES.get(name), PRE_KEYFRAMES.get(name)}
                if name == "worker-connection.py":
                    pins.add(PRE_VIDEO_CONNECTION)
                if name == "h3-service.py":
                    pins.add(args.expected_service_sha)
                digest = hashlib.sha256(old).hexdigest()
                if digest not in pins:
                    raise SystemExit(f"Existing installation differs: {name}")
                backup = app / f"{target.name}.before-{digest[:12]}"
                if backup.exists() and backup.read_bytes() != old:
                    raise SystemExit(f"Previous backup differs: {name}")
                if not backup.exists():
                    shutil.copy2(target, backup)
            changed[target] = new
        for target, data in changed.items():
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
                tmp.write(data)
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o700 if target.name == "h3-render" else 0o600)
                os.fsync(tmp.fileno())
            os.replace(tmp.name, target)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "selfhost-h3.service"], check=True)
        action = "restart" if changed else "start"
        subprocess.run(["systemctl", "--user", action, "selfhost-h3.service"], check=True)
    subprocess.run(["systemctl", "--user", "is-active", "--quiet", "selfhost-h3.service"], check=True)


if __name__ == "__main__":
    main()
