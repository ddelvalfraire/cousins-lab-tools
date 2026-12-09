"""The Ambit protocols that ship inside the Module 2 executable."""

import glob
import os
import sys
from pathlib import Path

import pytest

from Code.Module_Main_1_3.Application.mainUI import ambit_protocols
from Code.Module_Main_1_3.Application.mainUI.ambit_controller import load_protocol

LEGACY = Path(__file__).resolve().parent.parent
SOURCE_FOLDER = LEGACY / ambit_protocols.BUNDLE_PATH


def test_source_folder_lists_every_protocol_sorted():
    listed = ambit_protocols.list_protocols()
    names = [name for name, _ in listed]
    assert names == sorted(
        (p.name for p in SOURCE_FOLDER.glob("*.json")), key=str.casefold
    )
    assert "signal_offset_protocol.json" in names
    assert all(Path(path).parent == SOURCE_FOLDER for _, path in listed)


@pytest.mark.parametrize(
    "path", [path for _, path in ambit_protocols.list_protocols()], ids=os.path.basename
)
def test_every_bundled_protocol_validates(path):
    assert load_protocol(path)


def test_frozen_app_reads_protocols_from_the_bundle_folder(tmp_path, monkeypatch):
    bundled = tmp_path.joinpath(*ambit_protocols.BUNDLE_PATH.split("/"))
    bundled.mkdir(parents=True)
    (bundled / "b.json").write_text('[["W", 1]]', encoding="utf-8")
    (bundled / "A.json").write_text('[["W", 1]]', encoding="utf-8")
    (bundled / "notes.txt").write_text("not a protocol", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

    assert ambit_protocols.protocols_folder() == str(bundled)
    assert ambit_protocols.list_protocols() == [
        ("A.json", str(bundled / "A.json")),
        ("b.json", str(bundled / "b.json")),
    ]


def test_missing_folder_lists_nothing(tmp_path):
    assert ambit_protocols.list_protocols(str(tmp_path / "absent")) == []


def spec_datas():
    # Run the spec with stand-ins for PyInstaller's build classes and record
    # the data files each executable gets.
    datas = {}

    def analysis(scripts, **options):
        datas[os.path.basename(scripts[0])] = options["datas"]
        return type(
            "Analysis", (), {"pure": [], "scripts": [], "binaries": [], "datas": []}
        )()

    namespace = {
        "Analysis": analysis,
        "PYZ": lambda *a, **k: None,
        "EXE": lambda *a, **k: None,
    }
    spec = LEGACY / "LabView_modules.spec"
    exec(compile(spec.read_text(encoding="utf-8"), str(spec), "exec"), namespace)  # noqa: S102 - runs our own build file
    return datas


def test_spec_bundles_every_protocol_into_module_2_only():
    datas = spec_datas()
    bundled = {}
    for source, destination in datas["mainModule2.py"]:
        for path in glob.glob(str(LEGACY / source)):
            bundled[os.path.basename(path)] = destination
    expected = {
        p.name: ambit_protocols.BUNDLE_PATH for p in SOURCE_FOLDER.glob("*.json")
    }
    assert {name: bundled.get(name) for name in expected} == expected
    assert not any("protocols" in source for source, _ in datas["mainModule1.py"])
