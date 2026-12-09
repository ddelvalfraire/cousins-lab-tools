"""Tests for where Modules 1 and 2 save files outside Windows."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

from Code.Module_Main_1_3.Application.mainUI.module1 import LabViewModule1
from Code.Module_Main_1_3.Application.mainUI.module2 import LabViewModule2
from Code.Module_Main_1_3.Application.read_data.documents import documents_folder

not_windows = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows keeps its own C:\\Users path"
)


@pytest.fixture
def acquisition(tmp_path, monkeypatch):
    """The acquisition folder, which plotting makes the working directory."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "Acquisition-4971"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


@not_windows
def test_autosave_goes_to_the_documents_folder(acquisition, tmp_path):
    window = mock.MagicMock(user="dev")

    LabViewModule1.autosaveData(window)

    window.saveAllData.assert_called_once_with(
        autosave_path=os.path.join(
            tmp_path, "home", "Documents", "ApplicationData", "autosave.json"
        ),
        properly_closed=False,
    )
    assert os.listdir(acquisition) == []


@not_windows
@pytest.mark.parametrize(
    "module", [LabViewModule1, LabViewModule2], ids=lambda m: m.__name__
)
def test_raw_data_export_goes_to_the_documents_folder(module, acquisition, tmp_path):
    points = SimpleNamespace(dataPoints={}, lock=threading.Lock())
    window = mock.MagicMock(user="dev")
    window.sharedData = window.rawDataPlotFrame.sharedData = points
    window.rawDataPlotFrame.folder_path = str(acquisition)

    module.exportRawData(window)

    documents = tmp_path / "home" / "Documents"
    assert (documents / "RawDataAcquisition-4971Data.csv").is_file()
    assert os.listdir(acquisition) == []


def test_windows_keeps_its_documents_path(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    assert documents_folder("dev") == "C:\\Users\\dev\\Documents"
