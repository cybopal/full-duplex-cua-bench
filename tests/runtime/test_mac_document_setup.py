"""Offline setup and initial-state checks for document and inventory tasks."""

import importlib
import json
from pathlib import Path
import runpy

import pytest

from duplexcua.envs.macos.initial import initial_checks


ROOT = Path(__file__).resolve().parents[2] / "env-images/macos"


def test_office_initial_document_matches_the_url_and_the_saved_value():
    path = "/tmp/new file.ods"
    specs = [
        dict(type="calc_doc_open", path=path),
        dict(type="calc_cell_equals", path=path, sheet="Example", row=0, col=0, expected=2),
        dict(type="calc_print_area_exists", path=path, sheet="Example"),
    ]
    cell = dict(type="VALUE", value=2.0000001)
    doc = dict(
        url="file:///tmp/new%20file.ods", sheets=[dict(name="Example", rows=[[cell]], print_areas=[{}])]
    )
    state = dict(uno=dict(documents=[doc]))
    assert initial_checks(state, specs)["passed"]
    cell["type"] = "TEXT"
    assert not initial_checks(state, specs)["passed"]
    assert not initial_checks({}, specs)["passed"]


@pytest.mark.parametrize("app", ["writer", "impress", "calc"])
def test_inventory_requires_a_matching_document_snapshot(app):
    path = "/tmp/example"
    request = dict(type="inventory", section="batch3", spec=dict(app=app, hashes={}, document=path))
    doc = dict(url="file://" + path, live={"title": "abc"}, disk={"title": "abc"}, modified=False)
    state = dict(
        collect_ok=True, collect_errors=[], batch3=dict(running=True, windows=["x"], documents=[doc])
    )
    assert initial_checks(state, [request])["passed"]
    doc["live"]["title"] = "edited"
    assert not initial_checks(state, [request])["passed"]
    del doc["live"], doc["disk"]
    assert not initial_checks(state, [request])["passed"]


@pytest.mark.parametrize(
    "kind,section", [("inventory", "batch3"), ("music_inventory", "batch5"), ("vault_inventory", "batch6")]
)
def test_incomplete_inventory_is_never_a_success(kind, section):
    request = dict(type=kind, section=section, spec={"app": "music", "hashes": {}})
    assert not initial_checks({}, [request])["passed"]


def test_extended_setup_rejects_redirected_documents(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    extended = importlib.import_module("guest.extended")
    workspace = tmp_path.resolve() / "QA" / "x"
    workspace.mkdir(parents=True)
    link = workspace / "redirect.odt"
    link.symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="canonical path"):
        extended.action("writer", {"workspace": str(workspace)}, {"type": "office", "path": str(link)})
    with pytest.raises(ValueError, match="outside"):
        extended.roots("impress", {"workspace": str(workspace), "pdf_paths": [str(tmp_path / "elsewhere")]})


@pytest.mark.parametrize("app", ["calc", "impress"])
def test_office_distinguishes_missing_export_from_pdf_probe_failure(tmp_path, monkeypatch, app):
    import sys
    from duplexcua.matching import text_tiers

    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setitem(sys.modules, "guest.text_tiers", text_tiers)
    office = importlib.import_module("guest.office")
    monkeypatch.setattr(office, "running", lambda: False)
    monkeypatch.setattr(office.office_files, "list_lo_presenting_windows", lambda: ([], None))
    missing = str(tmp_path / "pending.pdf")
    state = office.collect(app, {"pdf_paths": [missing]})
    assert state["collect_ok"] and not state["collect_errors"]
    assert state["pdfs"] == {missing: None}

    broken = str(tmp_path / "broken.pdf")
    inspect_pdf = office.office_files.inspect_pdf
    monkeypatch.setattr(
        office.office_files, "inspect_pdf",
        lambda p: {"pdf_probe_error": "read failed"} if str(p) == broken else inspect_pdf(p),
    )
    state = office.collect(app, {"pdf_paths": [missing, broken]})
    assert not state["collect_ok"]
    assert state["collect_errors"] == ["read failed"]


def test_macro_uses_only_packaged_code_and_temporary_settings(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    office = importlib.import_module("guest.office")
    directory = office.profile() / "user/Scripts/python"
    document = str(tmp_path / "A 'quoted' file.ods")

    def emulate(command, **kwargs):
        (macro,) = directory.glob("*.py")
        assert command[0] == office.SOFFICE and macro.name in command[1]
        assert document not in macro.read_text()
        config = runpy.run_path(str(macro))
        assert config["DOCUMENT"] == document
        Path(config["OUT_PATH"]).write_text(json.dumps({"documents": []}))

    monkeypatch.setattr(office.subprocess, "run", emulate)
    assert office.query("calc", document=document) == {"documents": []}
    assert not list(directory.glob("*.py"))
    with pytest.raises(ValueError):
        office.query("calc", measure_range="=INVALID")


def test_no_unknown_action_or_unsafe_playlist_is_interpreted(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    extended = importlib.import_module("guest.extended")
    music = importlib.import_module("guest.music")
    monkeypatch.setattr(music, "automation_preflight", lambda app: None)
    with pytest.raises(ValueError):
        music.playlists(tmp_path, {"lists": {"example": ["../other"]}})
    with pytest.raises(ValueError):
        extended.action(
            "calc", {"workspace": str(tmp_path.resolve() / "QA" / "example")}, {"type": "unknown"}
        )
