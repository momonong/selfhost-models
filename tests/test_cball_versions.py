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
    m.INBOX = tmp_path / "inbox"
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


def test_portal_digest_requires_explicit_tracked_readonly_binding(site):
    m, data, live = site
    portal = "/portal/portal.py"
    name = "cball-selfhost-portal-1"
    req = dict(base=m.plan(data)["base"], private=data[PRIV]["ref"],
               workspace={"sha": NEW, "page": "3"*64, "time": int(time.time()), "portal": "5"*64,
                          "monitor": m.hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()})
    with pytest.raises(ValueError, match="portal binding"):
        m.update(req, release=True)
    m.units(data, PUB)[name]["files"][portal] = "4"*64
    path = m.ROOT / "versions.json"
    m.save(path, data)
    req["base"] = m.plan(data)["base"]
    live[name]["mounts"].extend([{"Destination": portal, "RW": False},
                                 {"Destination": "/station-edits", "RW": True}])
    live[name]["files"][portal] = "4"*64
    with pytest.raises(ValueError, match="differ"):
        m.update(req, release=True)
    live[name]["files"][portal] = "5"*64
    live[name]["mounts"][1]["RW"] = True
    with pytest.raises(ValueError, match="differ"):
        m.update(req, release=True)
    assert m.read(path) == data
    live[name]["mounts"][1]["RW"] = False
    m.update(req, release=True)
    assert m.units(m.read(path), PUB)[name]["files"][portal] == "5"*64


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


def test_portal_release_only_sends_pinned_git_digest_after_acceptance(tmp_path, monkeypatch):
    client = load("scripts/cball_versions.py")
    page = tmp_path / "workspace.html"
    page.write_bytes(b"fixture")
    receipt = {}
    pins = dict.fromkeys(client.PATHS, OLD)

    def host(target, operation, payload=None):
        if operation == "plan":
            return dict(base=OLD, repo="example/neuroai", pins=pins)
        assert operation == "accept"
        receipt.update(payload)
        return dict(pins=pins)

    def blob(command):
        assert command[:4] == ["git", "-C", str(client.ROOT), "show"]
        assert command[4].startswith(NEW + ":deploy/cball/workstation/")
        return command[4].split("/")[-1].encode()

    monkeypatch.setattr(client, "host", host)
    monkeypatch.setattr(client, "check_origin", lambda *args: None)
    monkeypatch.setattr(client, "git", lambda *args: NEW)
    monkeypatch.setattr(client, "reference", lambda *args: dict(sha=NEW, time=int(time.time())))
    monkeypatch.setattr(client, "compare", lambda *args: "shared")
    monkeypatch.setattr(client.subprocess, "check_output", blob)
    args = ["--neuroai", str(tmp_path), "release"]
    check = ["--", sys.executable, "-c", "pass"]
    with pytest.raises(SystemExit):
        client.main(args + ["--portal"] + check)
    assert not receipt
    for extra in [[], ["--portal"]]:
        assert client.main(args + ["--workspace", str(page)] + extra + check) == 0
        assert receipt["images"] == {}
        assert receipt["workspace"]["monitor"] == client.hashlib.sha256(b"inventory.py").hexdigest()
        assert receipt["workspace"].get("portal") == (client.hashlib.sha256(b"portal.py").hexdigest() if extra else None)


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


def test_auto_refresh_updates_only_metadata_and_reuses_a_matching_comparison(site, monkeypatch):
    m, data, _ = site
    data[PRIV]["auto"] = True
    ref = data[PRIV]["ref"]
    ref["time"] -= 90000
    before = copy.deepcopy(data)
    clock = int(time.time())
    monkeypatch.setattr(m.time, "time", lambda: clock)
    calls = []

    def remote(repo, pins, last):
        calls.append(repo)
        assert repo == "example/neuroai" and pins["core"] == OLD
        return NEW, last["comparisons"]

    monkeypatch.setattr(m, "lookup_main", remote, raising=False)
    assert m.private_ref(data)["time"] == clock
    clock += 599
    assert m.private_ref(data)["time"] == clock - 599
    assert calls == ["example/neuroai"]
    clock += 1
    assert m.private_ref(data)["comparisons"]["backend"] == "update"
    assert calls == ["example/neuroai"] * 2
    assert before == data
    data[PRIV]["containers"][0]["revision"] = NEW
    m.private_ref(data)
    assert len(calls) == 3


def test_failed_auto_check_keeps_last_success_but_never_extends_it(site, monkeypatch):
    m, data, _ = site
    original = data[PRIV]["ref"]
    original["time"] -= 4000

    def offline(*args):
        raise subprocess.TimeoutExpired("git", 9)

    monkeypatch.setattr(m, "lookup_main", offline, raising=False)
    assert m.private_ref(data) == original
    data[PRIV]["auto"] = True
    latest = m.private_ref(data)
    assert latest["failed"] is True and latest["time"] == original["time"]
    assert latest["sha"] == NEW and original["failed"] is False
    out = m.versions(data, {}, latest)[PRIV]
    assert out["auto"] and out["failed"] and out["checked"] == original["time"]


def test_readonly_key_checks_permissions_and_only_uses_the_selected_repo(site, monkeypatch):
    m, data, _ = site
    with pytest.raises(ValueError):
        m.lookup_main("../other", {}, {})
    with pytest.raises(OSError):
        m.lookup_main("example/neuroai", {}, {})
    key = m.ROOT / "neuroai-readonly"
    key.write_text("fixture only")
    if sys.platform == "linux":
        key.chmod(0o644)
        with pytest.raises(ValueError):
            m.lookup_main("example/neuroai", {}, {})
        key.chmod(0o600)
    else:
        pytest.skip("POSIX key owner and mode")

    def probe(cmd, **options):
        assert cmd[-2:] == ["git@github.com:example/neuroai.git", "refs/heads/main"]
        ssh = options["env"]["GIT_SSH_COMMAND"]
        assert "StrictHostKeyChecking=yes" in ssh and "IdentitiesOnly=yes" in ssh
        assert "IdentityAgent=none" in ssh and "fixture only" not in ssh
        return NEW + "\trefs/heads/main\n"

    monkeypatch.setattr(m.subprocess, "check_output", probe)
    assert m.lookup_main("example/neuroai", m.plan(data)["pins"], data[PRIV]["ref"]) == (
        NEW, data[PRIV]["ref"]["comparisons"])


def test_auto_compare_tracks_only_changed_directories_and_never_checks_out_blob_data(site, tmp_path):
    m, _, _ = site
    origin, scratch = tmp_path / "testrepo", tmp_path / "scratch"
    origin.mkdir()
    scratch.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(origin), "-c", "user.name=Fixture",
                                        "-c", "user.email=fixture@example.invalid", *args], text=True).strip()

    git("init", "-q", "-b", "main")
    git("config", "uploadpack.allowFilter", "true")
    for folder in ["backend", "core", "shared", "frontend", "configs"]:
        (origin / folder).mkdir()
        (origin / folder / "test.txt").write_text("example")
    git("add", ".")
    git("commit", "-qm", "first")
    first = git("rev-parse", "HEAD")
    (origin / "shared/test.txt").write_text("different")
    git("commit", "-qam", "second")
    second = git("rev-parse", "HEAD")
    (origin / "frontend/test.txt").write_text("different")
    git("commit", "-qam", "third")
    third = git("rev-parse", "HEAD")
    changes = m.compare_trees(scratch, origin.as_uri(), third,
                              dict(backend=first, frontend=second, core=second), None)
    assert changes == {"backend": "shared", "frontend": "update", "core": "same_files"}
    types = subprocess.check_output(["git", "-C", str(scratch), "cat-file", "--batch-all-objects",
                                     "--batch-check=%(objecttype)"], text=True).splitlines()
    assert "commit" in types and "tree" in types and "blob" not in types
    with pytest.raises(ValueError):
        m.compare_trees(scratch, origin.as_uri(), first, dict(core=third), None)


@pytest.mark.skipif(sys.platform != "linux", reason="workstation cron uses fcntl")
def test_collector_checks_new_head_recovers_and_never_accepts_deployment(site, monkeypatch):
    m, data, _ = site
    data[PRIV]['auto'] = True
    m.save(m.ROOT / 'versions.json', data)
    before = (m.ROOT / 'versions.json').read_bytes()
    clock = int(time.time())
    monkeypatch.setattr(m.time, 'time', lambda: clock)
    monkeypatch.setattr(m.os, 'umask', lambda mask: None)
    monkeypatch.setattr(m.sys, 'argv', ['inventory.py'])
    monkeypatch.setattr(m, 'public_ref', lambda deployed: {})
    calls = []

    def lookup(repo, pins, last):
        calls.append(last['sha'])
        if len(calls) == 2:
            raise OSError('fixture only')
        return 'd' * 40, dict(backend='shared', frontend='same_files', core='shared')

    monkeypatch.setattr(m, 'lookup_main', lookup)

    def cycle():
        m.main()
        assert (m.ROOT / 'versions.json').read_bytes() == before
        output = (m.TARGET / 'inventory.json').read_text()
        assert all(word not in output for word in ('example/', 'against', 'fixture only', 'readonly'))
        return json.loads(output)['versions'][PRIV]

    first = cycle()
    assert first['auto'] and first['remote'] == 'd' * 40 and not first['failed']
    assert first['components']['backend']['deployed'] == OLD
    assert first['components']['frontend']['comparison'] == 'same_files'
    clock += 600
    failed = cycle()
    assert failed['failed'] and failed['checked'] == first['checked']
    clock += 60
    latest = cycle()
    assert not latest['failed'] and latest['checked'] == clock
    assert calls == [NEW, 'd' * 40, 'd' * 40]


@pytest.mark.skipif(sys.platform != "linux", reason="workstation host lock uses fcntl")
def test_switch_auto_only_after_live_probe_without_overwriting_accepted_values(site, monkeypatch):
    m, data, _ = site
    monkeypatch.setattr(m.os, 'umask', lambda mask: None)
    monkeypatch.setattr(m.sys, 'argv', ['inventory.py', '--neuroai-auto', 'on'])
    path = m.ROOT / 'versions.json'
    before = path.read_bytes()
    # Simulate a leftover successful cache and a revoked key. Activation requires a fresh read.
    seen = []

    def lookup(repo, pins, last):
        seen.append(repo)
        if len(seen) == 2:
            raise OSError('fixture only')
        return NEW, last['comparisons']

    monkeypatch.setattr(m, 'lookup_main', lookup)
    m.private_ref({**data, PRIV: {**data[PRIV], 'auto': True}})
    with pytest.raises(SystemExit, match='not enabled'):
        m.main()
    assert path.read_bytes() == before
    m.main()
    assert seen == ['example/neuroai'] * 3
    enabled = m.read(path)
    assert enabled[PRIV].pop('auto') is True
    assert enabled == data
    monkeypatch.setattr(m.sys, 'argv', ['inventory.py', '--neuroai-auto', 'off'])
    m.main()
    assert m.read(path) == data
    assert len(seen) == 3
