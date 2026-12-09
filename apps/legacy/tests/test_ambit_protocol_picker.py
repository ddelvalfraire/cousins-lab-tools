"""Choosing a built-in protocol or a protocol file in the Ambit window."""

import os
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtWidgets

from Code.Module_Main_1_3.Application.mainUI import ambit_protocols, ambit_ui
from Code.Module_Main_1_3.Application.mainUI.ambit_controller import load_protocol


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def errors(monkeypatch):
    shown = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "critical", lambda *args: shown.append(args[2])
    )
    return shown


@pytest.fixture
def dialog(app):
    parent = QtWidgets.QWidget()
    dialog = ambit_ui.AmbitDialog(parent, comports=list)
    yield dialog
    dialog.deleteLater()
    parent.deleteLater()


def choose(combo, name):
    index = combo.findText(name)
    assert index > 0, f"{name} is not listed"
    combo.setCurrentIndex(index)
    combo.activated.emit(index)
    return index


def test_combo_lists_the_bundled_protocols(dialog):
    combo = dialog.builtin_protocols
    listed = [combo.itemText(i) for i in range(1, combo.count())]
    assert listed == [name for name, _ in ambit_protocols.list_protocols()]
    assert "signal_offset_protocol.json" in listed
    assert combo.currentIndex() == 0
    assert dialog.protocol is None


def test_choosing_a_built_in_protocol_applies_it(dialog, errors):
    path = dict(ambit_protocols.list_protocols())["protocol_5.json"]
    choose(dialog.builtin_protocols, "protocol_5.json")
    assert dialog.protocol == load_protocol(path)
    assert dialog.protocol_label.text() == "protocol_5.json (built-in)"
    assert dialog.protocol_preview.toPlainText()
    assert errors == []


def test_broken_built_in_protocol_is_reported_and_keeps_the_current_one(
    app, tmp_path, monkeypatch, errors
):
    (tmp_path / "good.json").write_text('[["W", 1]]', encoding="utf-8")
    (tmp_path / "broken.json").write_text('[["W", 1]', encoding="utf-8")
    monkeypatch.setattr(
        ambit_ui, "list_protocols", lambda: ambit_protocols.list_protocols(tmp_path)
    )
    parent = QtWidgets.QWidget()
    dialog = ambit_ui.AmbitDialog(parent, comports=list)
    good = choose(dialog.builtin_protocols, "good.json")

    choose(dialog.builtin_protocols, "broken.json")

    assert len(errors) == 1
    assert errors[0].startswith("Built-in protocol broken.json:")
    assert dialog.protocol == [["W", 1]]
    assert dialog.protocol_label.text() == "good.json (built-in)"
    assert dialog.builtin_protocols.currentIndex() == good
    parent.deleteLater()


def test_loading_a_file_clears_the_built_in_choice(dialog, tmp_path, errors):
    own = tmp_path / "mine.json"
    own.write_text('[["W", 2]]', encoding="utf-8")
    choose(dialog.builtin_protocols, "protocol_5.json")
    with patch.object(
        QtWidgets.QFileDialog, "getOpenFileName", return_value=(str(own), "")
    ):
        dialog.load()
    assert dialog.protocol == [["W", 2]]
    assert dialog.protocol_label.text() == str(own)
    assert dialog.builtin_protocols.currentIndex() == 0
    assert errors == []


def test_load_starts_in_the_folder_of_the_last_protocol_file(dialog, tmp_path):
    own = tmp_path / "mine.json"
    own.write_text('[["W", 2]]', encoding="utf-8")
    with patch.object(
        QtWidgets.QFileDialog, "getOpenFileName", return_value=(str(own), "")
    ) as ask:
        dialog.load()
        choose(dialog.builtin_protocols, "protocol_5.json")
        dialog.load()
    first, second = (call.args[2] for call in ask.call_args_list)
    assert first == ""
    assert second == str(tmp_path)
