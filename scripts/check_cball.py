"""Run CBALL's CPU tests and, by default, an offline browser and the isolated proxy."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import sys
import uuid


ROOT = Path(__file__).resolve().parents[1]
STATION = ROOT / "deploy/cball/workstation"
# Pinned, locally cached fixtures. The second image supplies Python and the portal dependencies.
NGINX = "nginx@sha256:ef8676b33d681f272ba429b27658bdd7e640963279714c96bddf1dc76307f7b6"
PYTHON = "momonong/neuroai-backend@sha256:ec852a530991738c74ce16060c4089e3e1303a34448569040b6d1a15b443ab37"


def docker(*args, capture=False, timeout=20):
    result = subprocess.run(["docker", *args], check=True, timeout=timeout, text=True,
                            stdout=subprocess.PIPE if capture else None)
    if capture:
        return result.stdout.strip()


def mount(source, target):
    return ["--mount", f"type=bind,source={source},target={target},readonly"]


def check_proxy():
    context = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}", capture=True)
    hosts = (context, os.getenv("DOCKER_HOST") or context)
    if not all(host.startswith(("unix:///", "npipe:////./pipe/")) for host in hosts):
        raise SystemExit("CBALL checks require a local Docker daemon.")
    nginx = os.getenv("CBALL_TEST_NGINX_IMAGE", NGINX)
    python = os.getenv("CBALL_TEST_PYTHON_IMAGE", PYTHON)
    for key, image in (("CBALL_TEST_NGINX_IMAGE", nginx), ("CBALL_TEST_PYTHON_IMAGE", python)):
        if not image or image.startswith("-"):
            raise SystemExit(f"Expected a local Docker image reference in {key}.")
        try:
            docker("image", "inspect", "--format", "{{.Id}}", image, capture=True)
        except subprocess.CalledProcessError:
            raise SystemExit(f"Cannot inspect local image. Check Docker and {key}. No images were pulled.") from None

    # No published ports, host credentials, GPU, persistent state or external network.
    label = "cball.check=" + uuid.uuid4().hex
    common = ["run", "--rm", "--pull=never", "--label", label, "--read-only", "--no-healthcheck",
              "--security-opt", "no-new-privileges", "--pids-limit", "64", "--cpus", "1",
              "--log-driver", "none"]
    try:
        proxy = docker(*common, "--detach", "--network", "none", "--memory", "96m",
                       "--tmpfs", "/var/cache/nginx:rw,size=16m", "--tmpfs", "/var/run:rw,size=1m",
                       *mount(STATION / "private.conf", "/etc/nginx/nginx.conf"),
                       "--entrypoint", "nginx", nginx, "-g", "daemon off;", capture=True)
        docker("exec", proxy, "nginx", "-t")
        args = [*common, "--network", "container:" + proxy, "--cap-drop", "ALL", "--memory", "512m",
                "--env", "PYTHONPATH=/test", "--env", "PYTHONDONTWRITEBYTECODE=1",
                "--env", "PYTHONOPTIMIZE=0", "--workdir", "/test"]
        for directory in ("/auth", "/registry", "/run/cball", "/tmp", "/status", "/station-edits"):
            args += ["--tmpfs", directory + ":rw,noexec,nosuid,size=8m,mode=0700"]

        # Mount only test inputs. The checkout can also contain private, untracked site files.
        for name in ("verify_admin.py", "set_account.py", "registry.py", "portal.py", "managed_gateway.py",
                     "inventory.py", "architecture.example.md", "site.example.json"):
            args += mount(STATION / name, "/test/" + name)
        for name in ("__init__.py", "cball.py", "cball_audio.py", "home_api.py"):
            args += mount(ROOT / "selfhost_models" / name, "/test/selfhost_models/" + name)
        args += mount(ROOT / "worker/cball_worker.py", "/test/worker/cball_worker.py")
        docker(*args, "--entrypoint", "python", python, "-B", "verify_admin.py", timeout=60)
    finally:
        # A client timeout can leave either container running. Stop only this invocation's pair.
        ids = docker("ps", "-q", "--no-trunc", "--filter", "label=" + label, capture=True)
        if ids:
            docker("stop", "--time", "3", *ids.splitlines(), capture=True)


def check_browser():
    # Do not read workstation overrides, private account state or the operator's browser profile.
    with tempfile.TemporaryDirectory(prefix="cball-browser-") as test:
        folder = Path(test)
        for name in ("build.py", "site.example.json", "architecture.example.md", "admin.html", "admin.js", "overview.html",
                     "overview.js", "guides.js", "workstation.css", "health.js", "versions.js", "check.wav"):
            shutil.copyfile(STATION / name, folder / name)
        subprocess.run([sys.executable, "-B", folder / "build.py", ROOT / "selfhost_models/cball_ui.html",
                        "--init-architecture"],
                       cwd=folder, check=True, timeout=15)
        record = runpy.run_path(str(STATION / "inventory.py"))["architecture"](folder / "architecture.local.md")
        (folder / "architecture.json").write_text(json.dumps(record), encoding="utf-8")
        subprocess.run(["node", ROOT / "scripts/check_cball_browser.cjs", folder / "workspace.html",
                        folder / "architecture.json"],
                       cwd=ROOT, check=True, timeout=90)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast", action="store_true", help="Run only CPU pytest cases without Docker.")
    args = parser.parse_args()
    tests = sorted((ROOT / "tests").glob("test_cball_*.py"))
    if not tests:
        raise SystemExit("No CBALL tests found.")
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", *tests], cwd=ROOT)
    if result.returncode:
        return result.returncode
    if args.fast:
        print("Fast checks only. Browser and Nginx were not tested.")
        return 0
    print("Checking offline Chromium with a synthetic microphone...", flush=True)
    try:
        check_browser()
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"CBALL browser check failed ({type(exc).__name__}). See deploy/cball/workstation/README.md.",
              file=sys.stderr)
        return 1
    print("Checking the workstation proxy in local Docker...", flush=True)
    try:
        check_proxy()
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"CBALL proxy check failed ({type(exc).__name__}). See deploy/cball/workstation/README.md.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
