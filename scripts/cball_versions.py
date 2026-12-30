"""Run a deployment acceptance command, then register only the verified components.

Run from the maintainer's machine. No GitHub credentials or SSH keys leave it.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
PATHS = {
    "backend": ("backend", "shared", "core"),
    "frontend": ("frontend",),
    "core": ("core", "shared", "configs"),
}
PIN = re.compile("[0-9a-f]{40}")


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "http.followRedirects=false", *args],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"},
        text=True, timeout=25, stderr=subprocess.DEVNULL).strip()


def check_origin(repo, project):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", project) or ".." in project:
        raise ValueError("Invalid project")
    url = git(repo, "remote", "get-url", "origin").removesuffix(".git")
    if url not in ("https://github.com/" + project, "git@github.com:" + project,
                   "ssh://git@github.com/" + project):
        raise ValueError("Checkout and workstation projects differ")


def reference(repo, project, branch):
    ref = "refs/heads/" + branch
    out = git(repo, "ls-remote", "--exit-code", "--refs",
              f"https://github.com/{project}.git", ref)
    sha, target = out.split()
    if target != ref or not PIN.fullmatch(sha):
        raise ValueError("Unexpected GitHub response")
    return {"sha": sha, "time": int(time.time())}


def compare(repo, base, head, role):
    if not PIN.fullmatch(base) or not PIN.fullmatch(head):
        raise ValueError("Invalid Git revision")
    if base == head:
        return "same_files"
    try:
        git(repo, "merge-base", "--is-ancestor", base, head)
    except subprocess.CalledProcessError:
        return "unknown"
    try:
        git(repo, "diff", "--quiet", "--no-ext-diff", "--no-textconv", base, head, "--", *PATHS[role])
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            return "unknown"
        if "shared" in PATHS[role]:
            try:
                git(repo, "diff", "--quiet", "--no-ext-diff", "--no-textconv", base, head,
                    "--", *[p for p in PATHS[role] if p != "shared"])
            except subprocess.CalledProcessError as other:
                return "update" if other.returncode == 1 else "unknown"
            return "shared"
        return "update"
    return "same_files"


def host(target, op, payload=None):
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes",
           "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=8",
           "-T", target, "python3 -B /data/infrastructure/selfhost/inventory.py --" + op]
    reply = subprocess.run(cmd, input=json.dumps(payload), capture_output=True, check=True,
                           text=True, timeout=60)
    return json.loads(reply.stdout)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="cball-175", help="Known SSH alias or user@host")
    parser.add_argument("--neuroai", type=Path, required=True, help="Local NeuroAI repository for ancestry")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("refresh", help="Check private main without accepting any new deployment")
    release = commands.add_parser("release", help="Run acceptance and record checked artifacts only")
    for role in PATHS:
        release.add_argument("--" + role, help="Expected Docker image ID, sha256:... from the build")
    release.add_argument("--workspace", type=Path, help="Exact Selfhost workspace.html deployed from cball")
    release.add_argument("--portal", action="store_true", help="Also check portal.py from the same cball commit")
    release.add_argument("check", nargs=argparse.REMAINDER, help="-- COMMAND [ARGS...]")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", args.target):
        parser.error("Expected SSH alias or user@host")
    images = {}
    page = None
    if args.action == "release":
        if args.portal and not args.workspace:
            parser.error("--portal requires --workspace")
        images = {role: getattr(args, role) for role in PATHS if getattr(args, role)}
        if not images and not args.workspace:
            parser.error("Choose at least one release artifact")
        if not all(re.fullmatch("sha256:[0-9a-f]{64}", v) for v in images.values()):
            parser.error("Expected immutable image IDs")
        if args.check[:1] != ["--"] or len(args.check) < 2:
            parser.error("An acceptance command after -- is required")
        if args.workspace:
            page = hashlib.sha256(args.workspace.read_bytes()).hexdigest()
            revision = git(ROOT, "rev-parse", "HEAD")
        code = subprocess.run(args.check[1:]).returncode
        if code:
            return code
    info = host(args.target, "plan")
    check_origin(args.neuroai, info["repo"])
    private = reference(args.neuroai, info["repo"], "main")
    expected = {role: private["sha"] if role in images else info["pins"][role] for role in PATHS}
    private["comparisons"] = {k: compare(args.neuroai, v, private["sha"], k) for k, v in expected.items()}
    request = dict(base=info["base"], private=private, images=images)
    if page:
        public = reference(ROOT, "momonong/selfhost-models", "cball")
        if revision != public["sha"] or hashlib.sha256(args.workspace.read_bytes()).hexdigest() != page:
            raise ValueError("Local Selfhost revision or artifact differs from the release")
        monitor = subprocess.check_output(["git", "-C", str(ROOT), "show",
                                           revision + ":deploy/cball/workstation/inventory.py"])
        request["workspace"] = dict(public, page=page, monitor=hashlib.sha256(monitor).hexdigest())
        if args.portal:
            portal = subprocess.check_output(["git", "-C", str(ROOT), "show",
                                              revision + ":deploy/cball/workstation/portal.py"])
            request["workspace"]["portal"] = hashlib.sha256(portal).hexdigest()
    result = host(args.target, "accept" if args.action == "release" else "refresh", request)
    if result["pins"] != expected:
        raise ValueError("Version receipt not confirmed")
    print("Confirmed", args.action, "NeuroAI main", private["sha"], "components", expected)
    if page:
        print("Confirmed Selfhost cball", public["sha"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Version receipt not confirmed ({type(exc).__name__}). Check Git, SSH and deployment identity.")
