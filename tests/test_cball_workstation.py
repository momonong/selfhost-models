"""Offline checks for the workstation sources. No live credentials or services."""
import importlib.util
import json
import shutil
import subprocess
import sys
from email.message import Message
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
STATION = ROOT / "deploy/cball/workstation"


@pytest.fixture
def registry(tmp_path):
    spec = importlib.util.spec_from_file_location("station_registry", STATION / "registry.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.GATEWAY_CONFIG = tmp_path / "gateway.json"
    module.ROOT = tmp_path
    module.FILE = tmp_path / "state.json"
    return module


def test_per_project_keys_and_labels(registry):
    data = registry.initial(["asr", "llm"])
    assert data["tags"] == {}
    pairs = [["Project A", "Reviewer A"], ["Project B", "Reviewer B"]]
    registry.change(data, dict(action="tags", model="asr", pairs=pairs + pairs))
    assert registry.view(data)["tags"]["asr"] == pairs

    def auth(token):
        headers = Message()
        headers["Authorization"] = "Bearer " + token
        return registry.authorize(headers)

    token = registry.change(data, dict(action="create", name="fixture", models=["asr"]))
    registry.save(data)
    key_id = data["keys"][0]["id"]
    assert token not in registry.FILE.read_text(encoding="utf-8")
    assert "digest" not in registry.view(data)["keys"][0]
    assert auth(token) == {"asr"}
    registry.change(data, dict(action="scope", id=key_id, models=["llm"]))
    registry.save(data)
    assert auth(token) == {"llm"}
    rotated = registry.change(data, dict(action="rotate", id=key_id))
    registry.save(data)
    assert auth(token) is None
    assert auth(rotated) == {"llm"}
    registry.change(data, dict(action="revoke", id=key_id))
    registry.save(data)
    assert auth(rotated) is None


def test_workstation_build_with_only_tracked_files(tmp_path):
    for name in ("build.py", "site.example.json", "architecture.example.md", "admin.js", "admin.html", "overview.js",
                 "overview.html", "workstation.css", "guides.js", "health.js", "versions.js", "check.wav"):
        shutil.copyfile(STATION / name, tmp_path / name)
    cmd = [sys.executable, "-B", "build.py", str(ROOT / "selfhost_models/cball_ui.html")]
    subprocess.run(cmd, cwd=tmp_path, check=True)
    page = (tmp_path / "workspace.html").read_text(encoding="utf-8")
    assert "__CHECK_WAV__" not in page and 'id="checkFull"' in page
    assert "@@" not in page
    assert "example/ad-system" not in page and "cball-trial-175" not in page
    assert "/selfhost/management" in page and "/selfhost/studio" in page
    assert "模型 ID" in page and "專案" in page and "使用者" in page
    assert "已停用，保留回復" in page
    assert 'id="projectBase">https://cball.computing.ncku.edu.tw/selfhost/v1</code>' in page.replace("<wbr>", "")
    assert "const defaultBase=el('projectBase').textContent" in page
    assert page.count("function addDoc()") == 1
    assert "python client.py transcribe" in page and "CBALL_API_KEY_FILE" in page
    assert "5090 的 API base" not in page and "lab-whisper" not in page
    assert "模型標籤" in page and "標籤只記錄歸屬" in page
    assert "enableGuideCopy(el('copyOps')" in page and "複製給 AI" in page
    site = json.loads((tmp_path / "site.example.json").read_text(encoding="utf-8"))
    site["host"] = "test-workstation"
    override = tmp_path / "site.local.json"
    override.write_text(json.dumps(site), encoding="utf-8")
    doc = tmp_path / "architecture.local.md"
    assert not doc.exists()
    subprocess.run([*cmd, "--init-architecture"], cwd=tmp_path, check=True)
    assert "test-workstation" in doc.read_text(encoding="utf-8")
    assert "test-workstation" not in (tmp_path / "workspace.html").read_text(encoding="utf-8")
    subprocess.run([sys.executable, "-B", STATION / "inventory.py", "--check-architecture", doc], check=True)
    doc.write_text("keep existing record", encoding="utf-8")
    subprocess.run(cmd, cwd=tmp_path, check=True)
    assert subprocess.run([*cmd, "--init-architecture"], cwd=tmp_path, capture_output=True).returncode
    assert doc.read_text(encoding="utf-8") == "keep existing record"
    site["host"] = "invalid field with spaces"
    override.write_text(json.dumps(site), encoding="utf-8")
    result = subprocess.run(cmd, cwd=tmp_path, capture_output=True)
    assert result.returncode != 0 and b"Invalid station display field" in result.stderr


@pytest.fixture
def inventory(tmp_path):
    spec = importlib.util.spec_from_file_location("station_inventory", STATION / "inventory.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = tmp_path
    module.ARCHITECTURE = tmp_path / "architecture.local.md"
    module.INBOX = tmp_path / "inbox"
    return module


@pytest.fixture
def station_record(tmp_path):
    text = (STATION / "architecture.example.md").read_text(encoding="utf-8")
    for key, value in json.loads((STATION / "site.example.json").read_bytes()).items():
        text = text.replace("@@" + key + "@@", value)
    path = tmp_path / "architecture.local.md"
    path.write_text(text, encoding="utf-8")
    return path, text


def test_collector_rereads_record_without_exposing_other_projects(inventory, station_record, monkeypatch):
    path, text = station_record
    collect = inventory.collect

    def run(*args):
        if args[0] == "findmnt":
            return "/dev/nvme0n1p1"
        if args[0] == "nvidia-smi":
            return "20,100"
        if args[:2] == ("docker", "ps"):
            return ("cball-selfhost|portal|running|1\nlab-demo|data|running|2\n"
                    "lab-demo|web|exited|3\nother-private|db|running|4")
        assert args[:2] == ("docker", "inspect") and args[-1] == "1"
        return "sha256:" + "1" * 64 + "|healthy"

    monkeypatch.setattr(inventory, "run", run)
    usage = shutil.disk_usage(path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage)
    first = collect()
    assert first["architecture"]["state"] == "ok" and "lab-demo" not in first["projects"]
    second_text = text.replace("| AD Experiment | - |", "| New service | lab-demo |")
    path.write_text(second_text + "\n| 2026-12-21 | Lab | Added service | Checked |\n", encoding="utf-8")
    second = collect()
    assert second["architecture"]["revision"] != first["architecture"]["revision"]
    assert second["architecture"]["changes"][-1][2] == "Added service"
    assert second["projects"]["lab-demo"] == [1, 2]
    assert "other-private" not in json.dumps(second)
    path.write_text("broken PRIVATE_MARKER", encoding="utf-8")
    for _ in range(2):
        report = collect()
        assert report["architecture"] == {"state": "unavailable"}
        assert "PRIVATE_MARKER" not in json.dumps(report) and "lab-demo" not in report["projects"]
        assert report["images"]["cball-selfhost/portal"][1] == "healthy" and report["gpu"] == [20, 100]
        path.unlink(missing_ok=True)
    path.write_text(text, encoding="utf-8")
    assert collect()["architecture"] == first["architecture"]


@pytest.mark.parametrize("original,replacement", [
    ("可分享", "公開"), ("ad_system", "cball-selfhost"), ("ad_system", "../path"),
    ("RTX 5090", "位址為192.168.0.3的主機"), ("RTX 5090", "token=PRIVATE_MARKER"),
    ("RTX 5090", "@@host@@"), ("RTX 5090", "two | cells"),
    pytest.param("RTX 5090", "x" * 65537, id="oversized-record"),
    ("2026-12-20", "2026-02-30"), ("## 變更紀錄", "## Notes"),
    ("example/ad-system", "evil.example/../../path"),
])
def test_invalid_architecture_is_rejected(inventory, station_record, original, replacement):
    path, text = station_record
    assert original in text
    path.write_text(text.replace(original, replacement), encoding="utf-8")
    with pytest.raises(ValueError):
        inventory.architecture(path)


def test_publish_requires_current_revision_and_append_only_history(inventory, station_record, tmp_path):
    path, text = station_record
    draft = tmp_path / "draft.md"
    path.rename(draft)
    initial = inventory.publish_record("new", draft)
    base = initial["revision"]
    for content in ("bad", text.replace("RTX 5090", "GPU"), text.replace("2026-12-20", "2026-12-19")):
        draft.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            inventory.publish_record(base, draft)
        assert inventory.architecture(path) == initial
    draft.write_text(text + "\n| 2026-12-21 | Lab | New service | Verified |\n", encoding="utf-8")
    second = inventory.publish_record(base, draft)
    assert path.read_bytes() == draft.read_bytes() and second["revision"] != base
    for stale in (base, "new"):
        with pytest.raises(ValueError, match="已更新"):
            inventory.publish_record(stale, draft)
    assert inventory.architecture(path) == second


@pytest.mark.skipif(sys.platform != "linux", reason="host publication lock uses fcntl")
def test_publish_command_uses_host_lock_without_changing_versions(inventory, station_record, tmp_path, monkeypatch):
    path, text = station_record
    base = inventory.architecture(path)["revision"]
    draft = tmp_path / "change.md"
    draft.write_text(text + "\n| 2026-12-21 | Lab | Added service | Verified |\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["inventory.py", "--publish-architecture", base, str(draft)])
    inventory.main()
    assert (tmp_path / "monitor.lock").exists() and not (tmp_path / "versions.json").exists()
    assert path.read_bytes() == draft.read_bytes() and path.stat().st_mode & 0o077 == 0
    with pytest.raises(SystemExit, match="已更新"):
        inventory.main()


@pytest.fixture
def edit(inventory, station_record):
    path, text = station_record
    path.write_text(text.replace("2026-12-20", "2020-01-01"), encoding="utf-8")
    return dict(id="a"*16, revision=inventory.architecture(path)["revision"], table="services", action="add",
                index=None, values=["測試服務", "demo", "示例", "/demo", "站內"], share_confirmed=False,
                service="測試服務", location="/demo", version="demo-v1", owner="研究組", reason="測試",
                verification="合成驗證成功")


def test_edit_history_covers_add_move_version_and_remove(inventory, edit):
    path = inventory.ARCHITECTURE
    old = inventory.architecture(path)
    revision = inventory.apply_edit(edit)
    first = inventory.architecture(path)
    assert first["revision"] == revision and first["services"] == old["services"] + [edit["values"]]
    assert first["changes"][:-1] == old["changes"]
    assert first["changes"][-1][1] == "研究組" and "測試服務" in first["changes"][-1][2]
    assert "demo-v1" in first["changes"][-1][2] and "合成驗證成功" in first["changes"][-1][3]
    assert inventory.apply_edit(edit) == revision  # crash after publishing, before receipt
    with pytest.raises(ValueError, match="已更新"):
        inventory.apply_edit(dict(edit, id="1"*16))
    update = dict(edit, id="b"*16, revision=revision, action="update", index=len(old["services"]),
                  values=edit["values"][:3]+["/moved", "可分享"], location="/moved", share_confirmed=True)
    moved = inventory.apply_edit(update)
    change = inventory.architecture(path)["changes"][-1][2]
    assert "/demo → /moved" in change and "站內 → 可分享" in change
    version = inventory.apply_edit(dict(update, revision=moved, id="c"*16, version="demo-v2", share_confirmed=False))
    assert "架構欄位未變" in inventory.architecture(path)["changes"][-1][2]
    inventory.apply_edit(dict(update, revision=version, id="d"*16, action="remove", values=[]))
    final = inventory.architecture(path)
    assert final["services"] == old["services"] and final["changes"][:-3] == first["changes"]
    assert "/moved" in final["changes"][-1][2] and "移除" in final["changes"][-1][2]
    assert not (inventory.ROOT / "versions.json").exists()


@pytest.mark.parametrize("bad", [
    dict(table="changes"), dict(index=-1, action="remove", values=[]),
    dict(index=True, action="remove", values=[]), dict(table=[]), dict(owner="| 2026-12-30 |"),
    dict(reason="x\n## 變更紀錄"), dict(verification="password=bad"), dict(version="x"*400),
    dict(values=["x", "cball-selfhost", "x", "-", "站內"]),
    dict(values=["x", "demo", "x", "-", "可分享"]),
    dict(values=["x", "demo", "10.1.2.3", "-", "可分享"], share_confirmed=True),
    dict(table="repos", values=["x", "../", "main", "x", "-", "站內"]), dict(path="../anything"),
])
def test_untrusted_edit_cannot_replace_history_or_inject_fields(inventory, edit, bad):
    before = inventory.ARCHITECTURE.read_bytes()
    with pytest.raises(ValueError):
        inventory.apply_edit(dict(edit, **bad))
    assert before == inventory.ARCHITECTURE.read_bytes()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux host file types and permission checks")
def test_untrusted_inbox_and_recovery(inventory, edit):
    folder = inventory.INBOX
    pending = folder / "request.json"
    disabled = {"edit_ready": False}
    before = inventory.ARCHITECTURE.read_bytes()
    assert inventory.process_edit(consume=True) == disabled
    folder.mkdir(mode=0o700)
    folder.chmod(0o755)
    assert inventory.process_edit(consume=True) == disabled
    folder.chmod(0o700)
    assert inventory.process_edit(consume=True) == {"edit_ready": True}
    pending.symlink_to(inventory.ARCHITECTURE)
    assert inventory.process_edit(consume=True) == disabled
    pending.unlink()
    inventory.os.mkfifo(pending)
    assert inventory.process_edit(consume=True) == disabled
    pending.unlink()
    for invalid in (b"x"*16385, b"{", b"[]", b'{"id":2}'):
        pending.write_bytes(invalid)
        assert inventory.process_edit(consume=True) == disabled
    pending.write_text(json.dumps(dict(edit, owner="invalid|row")))
    assert inventory.process_edit(consume=True)["edit_receipt"]["state"] == "rejected"
    assert inventory.ARCHITECTURE.read_bytes() == before
    pending.write_text(json.dumps(dict(edit, id="b"*16)))
    assert inventory.process_edit(consume=False) == {"edit_ready": True}
    assert inventory.ARCHITECTURE.read_bytes() == before
    result = inventory.process_edit(consume=True)
    assert result["edit_receipt"]["state"] == "applied"
    assert inventory.process_edit(consume=False) == result == inventory.process_edit(consume=True)
    assert inventory.ARCHITECTURE.stat().st_mode & 0o077 == 0


def test_display_versions_are_optional_private_and_per_model_id(registry):
    q4, q8 = "gemma-3-12b-it-q4", "gemma-3-12b-it-q8"
    data = registry.initial([q4])
    registry.change(data, dict(action="create", name="fixture", models=[q4]))
    key = data["keys"][0].copy()
    request = dict(action="tags", model=q4, pairs=[["Demo", "A"]], notes=["fixture"])
    registry.change(data, request)
    assert not data.get("display_versions")  # No version inferred from q4.
    registry.change(data, dict(request, display_version="  v1.2-rc1  "))
    registry.change(data, dict(action="tags", model=q8, pairs=[], display_version="2.0"))
    registry.save(data)
    data = registry.read()
    # An old editor, or a change to project assignments, must not erase the label.
    registry.change(data, dict(request, pairs=[["Demo", "B"]]))
    assert registry.view(data)["display_versions"] == {q4: "v1.2-rc1", q8: "2.0"}
    assert data["models"] == [q4] and data["keys"] == [key]
    assert "model_version" not in data
    registry.change(data, dict(request, display_version=""))
    assert data["display_versions"] == {q8: "2.0"}
    assert data["tag_notes"][q4] == ["fixture"] and data["tags"][q4] == request["pairs"]


@pytest.mark.parametrize("version", [None, False, 123, [], "x"*33, "a\nb", "\u202eabc", "\ud800"])
def test_invalid_display_version_is_atomic(registry, version):
    data = registry.initial(["demo"])
    change = dict(action="tags", model="demo", pairs=[["A", "B"]], notes=["kept"])
    registry.change(data, dict(change, display_version="v"*32))
    with pytest.raises(ValueError):
        registry.change(data, dict(change, pairs=[], notes=[], display_version=version))
    assert data["display_versions"] == {"demo": "v"*32}
    assert data["tags"]["demo"] == [["A", "B"]] and data["tag_notes"]["demo"] == ["kept"]


@pytest.mark.parametrize("kind", ["llm", "asr", "tts", "vision", "vlm", "embedding", "image_generation", "other"])
def test_model_type_is_optional_per_exact_id_and_takes_no_grant(registry, kind):
    first, second = "demo-v1", "demo-v2"
    data = registry.initial([first])
    assert "model_types" not in data
    req = dict(action="tags", model=first, pairs=[["Demo", "Tester"]])
    registry.change(data, dict(req, notes=["memo"], display_version="v1", model_type=kind))
    registry.change(data, dict(req, model=second, pairs=[], model_type="other"))
    registry.save(data)
    data = registry.read()
    registry.change(data, req)  # An older client omits all newer display fields.
    assert registry.view(data)["model_types"] == {first: kind, second: "other"}
    assert data["models"] == [first] and not data["keys"]
    registry.change(data, dict(req, model=second, pairs=[], model_type="auto"))
    assert data["model_types"] == {first: kind}
    registry.change(data, dict(req, model_type="auto"))
    assert not data["model_types"]
    assert data["display_versions"] == {first: "v1"} and data["tag_notes"] == {first: ["memo"]}


@pytest.mark.parametrize("kind", ["", "LLM", "custom", "__proto__", None, True, {}, []])
def test_reject_unknown_model_type_before_any_change(registry, kind):
    data = registry.initial(["demo"])
    req = dict(action="tags", model="demo", pairs=[["A", "B"]])
    registry.change(data, dict(req, notes=["kept"], display_version="v2", model_type="vision"))
    before = json.dumps(data, sort_keys=True)
    with pytest.raises(ValueError):
        registry.change(data, dict(req, model_type=kind, display_version="", pairs=[], notes=[]))
    assert json.dumps(data, sort_keys=True) == before


def test_notes_follow_the_tag_and_keep_existing_keys_and_old_clients_working(registry):
    data = registry.initial(["asr"])
    data.pop("tag_notes", None)  # Pre-upgrade registry.
    token = registry.change(data, dict(action="create", name="fixture", models=["asr"]))
    key = data["keys"][0].copy()
    a, b = ["Research", "A"], ["Teaching", "B"]
    request = dict(action="tags", model="asr", pairs=[a, b])
    registry.change(data, dict(request, notes=["  第一行\n第二行  ", "<b>plain text</b>"]))
    registry.save(data)
    data = registry.read()
    assert registry.view(data)["tag_notes"]["asr"] == ["第一行\n第二行", "<b>plain text</b>"]
    assert data["tags"]["asr"] == [a, b] and data["keys"] == [key]
    assert token not in str(registry.view(data))
    registry.change(data, dict(request, pairs=[b, a, a]))  # Old editor, no note property.
    assert data["tag_notes"]["asr"] == ["<b>plain text</b>", "第一行\n第二行"]
    registry.change(data, dict(request, pairs=[a, b], notes=["", "教學用"]))
    assert data["tag_notes"]["asr"] == ["", "教學用"]
    registry.change(data, dict(request, pairs=[a]))
    assert "asr" not in data["tag_notes"]
    registry.change(data, dict(request, pairs=[a], notes=["memo"]))
    registry.change(data, dict(request, pairs=[], notes=[]))
    assert not data["tags"] and not data["tag_notes"] and data["keys"] == [key]


@pytest.mark.parametrize("notes", [None, "", [], [1], ["ok", "extra"], ["bad\0"], ["a"*301],
                                    ["private\u202e"], ["\ud800"]])
def test_invalid_notes_do_not_mutate_tags(registry, notes):
    data = registry.initial(["asr"])
    with pytest.raises(ValueError):
        registry.change(data, dict(action="tags", model="asr", pairs=[["old", ""]], notes=notes))
    assert not data["tags"] and not data.get("tag_notes")


def test_conflicting_notes_cannot_be_silently_deduplicated(registry):
    data = registry.initial(["asr"])
    with pytest.raises(ValueError):
        registry.change(data, dict(action="tags", model="asr", pairs=[["A", "B"], ["A ", "B"]],
                                   notes=["one", "two"]))
    assert not data["tags"] and not data.get("tag_notes")
