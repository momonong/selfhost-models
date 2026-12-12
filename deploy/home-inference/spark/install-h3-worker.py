"""Install Selfhost H3 on the Spark under the existing service account."""

import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import socket
import sqlite3
import subprocess
import tempfile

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
    targets = {app / "worker-connection.py": "worker-connection.py",
               app / "h3-service.py": "h3-service.py",
               units / "selfhost-h3.service": "selfhost-h3.service"}
    if not (units / "selfhost-h3.service").exists():
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 18605))
    changed = {}
    for target, name in targets.items():
        new = (args.source / name).read_bytes()
        if target.is_symlink():
            raise SystemExit(f"Unexpected symlink: {name}")
        if target.exists():
            old = target.read_bytes()
            if old == new:
                continue
            if name == "h3-service.py" and hashlib.sha256(old).hexdigest() == args.expected_service_sha:
                database = Path.home() / ".local/state/momonong-selfhost/h3/jobs.sqlite3"
                if database.is_file():
                    with sqlite3.connect(database) as db:
                        if db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','in_progress')").fetchone()[0]:
                            raise SystemExit("An H3 job is in progress")
                changed[target] = new
                continue
            if name != "worker-connection.py" or hashlib.sha256(old).hexdigest() != PRE_VIDEO_CONNECTION:
                raise SystemExit(f"Existing installation differs: {name}")
            backup = app / "worker-connection.pre-video.py"
            if backup.exists() and backup.read_bytes() != old:
                raise SystemExit("Previous backup differs")
            if not backup.exists():
                with backup.open("xb") as output:
                    output.write(old)
        changed[target] = new
    for target, data in changed.items():
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, target)
    (config / "accelerator.lock").touch(mode=0o600, exist_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "selfhost-h3.service"], check=True)
    if args.expected_service_sha and app / "h3-service.py" in changed:
        subprocess.run(["systemctl", "--user", "restart", "selfhost-h3.service"], check=True)
    subprocess.run(["systemctl", "--user", "is-active", "--quiet", "selfhost-h3.service"], check=True)


if __name__ == "__main__":
    main()
