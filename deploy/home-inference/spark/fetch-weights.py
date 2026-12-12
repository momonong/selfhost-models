"""Resume pinned GGUF downloads inside Spark's existing Hugging Face hub."""

import argparse
import fcntl
import hashlib
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import subprocess


FILES = {
    "deepseek": (
        "ggml-org/DeepSeek-V4-Flash-GGUF", "88782195bf893ff2d6a28902ea36a96ba708e2fb",
        [
            ("DeepSeek-V4-Flash-Q2_K_S-00001-of-00002.gguf", 5250016, "aa52d7c0ba08350780e05d74f98f2e67be03dd6862f5878545d754ed56557dae"),
            ("DeepSeek-V4-Flash-Q2_K_S-00002-of-00002.gguf", 98587260352, "87f4ce3f0c00d2c412cadd42af86d6c7558b20ae305a614efe76c08e4c224f8c"),
        ],
    ),
}


def download(hub, repo, revision, record):
    name, size, sha = record
    store = hub / ("models--" + repo.replace("/", "--"))
    blob = store / "blobs" / sha
    snapshot = store / "snapshots" / revision / PurePosixPath(name)
    lockfile = hub / ".locks" / store.name / (sha + ".lock")
    for parent in (blob.parent, snapshot.parent, lockfile.parent):
        parent.mkdir(parents=True, exist_ok=True)
    with lockfile.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = blob if blob.exists() else blob.with_suffix(".selfhost-part")
        if data != blob and (not data.exists() or data.stat().st_size != size):
            remaining = size - (data.stat().st_size if data.exists() else 0)
            if remaining <= 0 or shutil.disk_usage(store).free < remaining + 10 * 1024**3:
                raise SystemExit(f"Check disk space or the partial file for {name}")
            print("Fetching", name, flush=True)
            subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                            "--proto", "=https", "--proto-redir", "=https", "--continue-at", "-",
                            "--connect-timeout", "15", "--speed-limit", "16384", "--speed-time", "120",
                            "--max-time", "10800", "--retry", "2", "--output", data,
                            f"https://huggingface.co/{repo}/resolve/{revision}/{name}"], check=True)
        if data.stat().st_size != size:
            raise SystemExit(f"Partial file for {name}")
        with data.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise SystemExit(f"SHA-256 mismatch for {name}")
        if data != blob:
            data.rename(blob)
        if not snapshot.is_symlink() and not snapshot.exists():
            snapshot.symlink_to(os.path.relpath(blob, snapshot.parent))
        if snapshot.resolve(strict=True) != blob:
            raise SystemExit(f"Unexpected snapshot target for {name}")
        print("Verified", name, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=FILES)
    parser.add_argument("--hub", type=Path, required=True)
    args = parser.parse_args()
    if platform.node() != "spark-server" or platform.machine() != "aarch64":
        raise SystemExit("Run this command on spark-server.")
    os.umask(0o077)
    root = args.hub.resolve(strict=True)
    repo, revision, records = FILES[args.model]
    for item in records:
        download(root, repo, revision, item)
