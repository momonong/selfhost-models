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
    for name in ("build.py", "site.example.json", "admin.js", "admin.html", "overview.js",
                 "overview.html", "workstation.css", "guides.js", "health.js", "versions.js", "check.wav"):
        shutil.copyfile(STATION / name, tmp_path / name)
    cmd = [sys.executable, "-B", "build.py", str(ROOT / "selfhost_models/cball_ui.html")]
    subprocess.run(cmd, cwd=tmp_path, check=True)
    page = (tmp_path / "workspace.html").read_text(encoding="utf-8")
    assert "__CHECK_WAV__" not in page and 'id="checkFull"' in page
    assert "@@" not in page
    assert "example/ad-system" in page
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
    subprocess.run(cmd, cwd=tmp_path, check=True)
    assert "test-workstation" in (tmp_path / "workspace.html").read_text(encoding="utf-8")
    site["host"] = "invalid field with spaces"
    override.write_text(json.dumps(site), encoding="utf-8")
    result = subprocess.run(cmd, cwd=tmp_path, capture_output=True)
    assert result.returncode != 0 and b"Invalid station display field" in result.stderr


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
