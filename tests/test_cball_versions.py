"""Workstation version receipts, using synthetic containers and no Docker or network."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
PRIV = "neuroai"
PUB = "selfhost-models"
OLD, NEW = "a" * 40, "b" * 40
IMAGE, OTHER = "sha256:" + "1" * 64, "sha256:" + "2" * 64
PAGE = "/portal/workspace.html"


def load(path):
    spec = importlib.util.spec_from_file_location("version_module", ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def site(tmp_path, monkeypatch):
    m = load("deploy/cball/workstation/inventory.py")
    m.TARGET = tmp_path
    m.ROOT = tmp_path
    roles = ("backend", "frontend", "core")
    live = {}

    def container(name, revision=None):
        mounts = {PAGE: "3" * 64} if name == "cball-selfhost-portal-1" else {}
        live[name] = dict(image=IMAGE, revision=revision, health="", status="running",
                          mounts=[{"Destination": p, "RW": False} for p in mounts], files=dict(mounts))
        item = dict(name=name, image=IMAGE, files=mounts)
        if revision:
            item["revision"] = revision
        return item

    data = {
        PRIV: {"repo": "example/neuroai", "containers": [container(f"cball-live-175-{k}-1", OLD) for k in roles],
               "ref": dict(sha=NEW, time=int(time.time()), failed=False,
                           comparisons=dict(backend="update", frontend="same_files", core="unknown"))},
        PUB: {"revision": OLD, "containers": [
            container(f"cball-selfhost-{k}-1") for k in ("cball-gateway", "asr", "llm", "llama", "portal", "proxy")]},
    }

    def docker(*args):
        assert args[0] == "docker"
        if args[1] == "inspect":
            info = live[args[-1]]
            if info.get("missing"):
                raise subprocess.CalledProcessError(1, "docker")
            return "|".join([info["status"], info["image"], info["health"], info["revision"] or "",
                             json.dumps(info["mounts"])])
        assert args[1] == "exec" and args[3] == "sha256sum"
        return "\n".join(live[args[2]]["files"][p] + "  " + p for p in args[4:])

    monkeypatch.setattr(m, "run", docker)
    monkeypatch.setattr(m, "collect", lambda: {"time": int(time.time())})
    (tmp_path / "versions.json").write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    return m, data, live


def test_each_role_has_its_own_digest_and_drift_cannot_mask_offline(site):
    m, data, live = site
    live["cball-live-175-backend-1"].update(image=OTHER, revision=NEW)
    live["cball-live-175-frontend-1"]["health"] = "unhealthy"
    results = m.versions(data, {})[PRIV]["components"]
    assert results["backend"]["state"] == "changed"
    assert results["backend"]["deployed"] is None
    assert results["backend"]["expected"] == OLD and results["backend"]["observed"] == NEW
    assert results["frontend"]["state"] == "offline"
    assert results["core"]["state"] == "verified" and results["core"]["deployed"] == OLD
    assert data[PRIV]["containers"][0]["revision"] == OLD


def test_mounts_labels_and_missing_containers_fail_independently(site):
    m, data, live = site
    live["cball-live-175-frontend-1"]["mounts"].append({"Destination": "/usr/share/nginx/html", "RW": False})
    live["cball-live-175-backend-1"]["revision"] = "not-a-git-pin"
    live["cball-live-175-core-1"]["missing"] = True
    live["cball-selfhost-portal-1"]["files"][PAGE] = "4" * 64
    out = m.versions(data, {})
    assert [out[PRIV]["components"][k]["state"] for k in ("frontend", "backend", "core")] == [
        "changed", "changed", "unknown"]
    assert out[PUB]["state"] == "changed"
    assert "not-a-git-pin" not in json.dumps(out) and PAGE not in json.dumps(out)


def test_refresh_never_learns_deployment_and_expired_receipt_is_rejected(site):
    m, data, live = site
    live["cball-live-175-frontend-1"].update(image=OTHER, revision=NEW)
    req = dict(base=m.plan(data)["base"], private=data[PRIV]["ref"])
    m.update(req, release=False)
    assert json.loads((m.ROOT / "versions.json").read_bytes())[PRIV]["containers"] == data[PRIV]["containers"]
    req["private"]["time"] -= 3600
    with pytest.raises(ValueError):
        m.update(req, release=False)


def test_accept_only_declared_images_and_page_after_verification(site):
    m, data, live = site
    live["cball-live-175-backend-1"].update(image=OTHER, revision=NEW)
    live["cball-selfhost-portal-1"]["files"][PAGE] = "4" * 64
    req = dict(base=m.plan(data)["base"], private=data[PRIV]["ref"], images={"backend": OTHER},
               workspace={"sha": NEW, "page": "4" * 64, "time": int(time.time()),
                          "monitor": m.hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()})
    m.update(req, release=True)
    recorded = json.loads((m.ROOT / "versions.json").read_bytes())
    assert [row["revision"] for row in recorded[PRIV]["containers"]] == [NEW, OLD, OLD]
    assert recorded[PUB]["revision"] == NEW
    refresh = dict(base=m.plan(recorded)["base"], private=data[PRIV]["ref"])
    m.update(refresh, release=False)
    assert json.loads((m.TARGET / "inventory.json").read_bytes())["versions"][PUB]["remote"] == NEW
    assert m.versions(recorded, {})[PUB]["state"] == "verified"
    assert json.loads((m.TARGET / "inventory.json").read_bytes())["versions"][PRIV]["components"]["backend"]["deployed"] == NEW
    with pytest.raises(ValueError):
        m.update(req, release=True)


@pytest.mark.parametrize("bad", ["image", "label", "status", "mount", "other", "refresh", "stale", "write"])
def test_no_partial_registration_on_failure(site, monkeypatch, bad):
    m, data, live = site
    path = m.ROOT / "versions.json"
    before = path.read_bytes()
    req = dict(base=m.plan(data)["base"], private=copy.deepcopy(data[PRIV]["ref"]), images={"backend": OTHER})
    entry = live["cball-live-175-backend-1"]
    entry.update(image=OTHER, revision=NEW)
    if bad == "image":
        entry["image"] = IMAGE
    if bad == "label":
        entry["revision"] = OLD
    if bad == "status":
        entry["status"] = "exited"
    if bad == "mount":
        entry["mounts"].append({"Destination": "/app/shared", "RW": True})
    if bad == "other":
        req["images"] = {"db": OTHER}
    if bad == "stale":
        req["base"] = "f" * 64
    if bad == "write":
        save = m.save
        def fail_inventory(p, obj):
            if p.name == "inventory.json":
                raise OSError("fixture")
            save(p, obj)
        monkeypatch.setattr(m, "save", fail_inventory)
    with pytest.raises((ValueError, OSError)):
        m.update(req, release=bad != "refresh")
    assert path.read_bytes() == before


def test_failed_acceptance_command_does_not_contact_host(tmp_path):
    script = ROOT / "scripts/cball_versions.py"
    marker = tmp_path / "ran"
    result = subprocess.run([sys.executable, str(script), "--neuroai", str(tmp_path), "release",
                             "--backend", OTHER, "--", sys.executable, "-c",
                             "import pathlib,sys; pathlib.Path(sys.argv[1]).touch(); sys.exit(23)", str(marker)])
    assert marker.exists() and result.returncode == 23


def test_comparison_needs_proven_ancestry_and_component_changes(tmp_path):
    client = load("scripts/cball_versions.py")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), "-c", "user.name=Fixture",
                                        "-c", "user.email=fixture@example.invalid", *args], text=True).strip()

    git("init", "-q")
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend/index.html").write_text("old")
    git("add", "frontend")
    git("commit", "-qm", "test base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "frontend/index.html").write_text("new")
    git("commit", "-qam", "test frontend")
    head = git("rev-parse", "HEAD")
    assert client.compare(tmp_path, base, head, "frontend") == "update"
    assert client.compare(tmp_path, base, head, "backend") == "same_files"
    assert client.compare(tmp_path, head, base, "frontend") == "unknown"
    assert client.compare(tmp_path, OLD, head, "frontend") == "unknown"
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared/file_manager.py").write_text("new")
    git("add", "shared")
    git("commit", "-qm", "test shared")
    head = git("rev-parse", "HEAD")
    assert client.compare(tmp_path, base, head, "core") == "shared"
    assert client.compare(tmp_path, base, head, "backend") == "shared"


def test_public_lookup_failure_preserves_last_good_time_and_pin(site, monkeypatch):
    m, data, _ = site
    m.save(m.ROOT / "public.json", dict(against=OLD, time=100, sha=NEW, failed=False))

    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 7)

    monkeypatch.setattr(m.subprocess, "check_output", fail)
    ref = m.public_ref(OLD)
    assert ref == {"time": 100, "sha": NEW, "failed": True}
    assert m.versions(data, ref)[PUB]["failed"] is True


def test_monitor_and_private_repo_must_match_the_plan(site):
    m, data, _ = site
    plan = m.plan(data)
    assert plan["repo"] == "example/neuroai"
    req = dict(base=plan["base"], private=data[PRIV]["ref"],
               workspace={"sha": NEW, "page": "3" * 64, "monitor": "5" * 64, "time": int(time.time())})
    with pytest.raises(ValueError):
        m.update(req, release=True)
    assert json.loads((m.ROOT / "versions.json").read_bytes()) == data


def test_wrong_checkout_cannot_refresh_another_private_project(tmp_path):
    client = load("scripts/cball_versions.py")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin",
                    "git@github.com:example/neuroai.git"], check=True)
    client.check_origin(tmp_path, "example/neuroai")
    with pytest.raises(ValueError):
        client.check_origin(tmp_path, "example/other")
