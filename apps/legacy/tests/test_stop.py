"""Tests for what Modules 1 and 2 keep and save when the user presses STOP."""

import csv
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

from Code.Module_Main_1_3.Application.mainUI.module1 import LabViewModule1
from Code.Module_Main_1_3.Application.mainUI.module2 import LabViewModule2

MODULES = [LabViewModule1, LabViewModule2]

# Values the calculations read, from reference/instruments/mass-spec/calibrations.
CALIBRATIONS = {
    "o2Calibration": 8.2961,
    "co2BufferCalibration": 13.57,
    "co2HCLCalibration": 0.452,
    "biCarbCo2Ratio": 30.03,
}


def calibrated_window():
    """A stand-in window whose calibration values are set, as after loading a file."""
    window = mock.MagicMock()
    for name, value in CALIBRATIONS.items():
        setattr(window, name, value)
    return window


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__)
def test_stop_keeping_calibrations_keeps_the_values_calculations_use(module):
    window = calibrated_window()

    module.clearApplication(window, keepCals=True)

    assert {name: getattr(window, name) for name in CALIBRATIONS} == CALIBRATIONS


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__)
def test_stop_without_keeping_calibrations_resets_them(module):
    window = calibrated_window()

    module.clearApplication(window, keepCals=False)

    assert {name: getattr(window, name) for name in CALIBRATIONS} == dict.fromkeys(
        CALIBRATIONS, 0
    )


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__)
def test_stop_saves_every_plotted_point_to_the_raw_data_file(
    module, tmp_path, monkeypatch
):
    # The saved file lands in the Documents folder, or in the working
    # directory where a Windows path is only a file name.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    points = SimpleNamespace(
        dataPoints={
            0.5: [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0],
            1.0: [1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5],
        },
        lock=threading.Lock(),
    )
    window = mock.MagicMock(application_state="Running", user="dev")
    window.sharedData = window.rawDataPlotFrame.sharedData = points
    window.rawDataPlotFrame.folder_path = str(tmp_path / "Acquisition-4971")
    window.rawDataPlotFrame.clear.side_effect = lambda: setattr(
        points, "dataPoints", {}
    )
    window.exportRawData = lambda: module.exportRawData(window)

    with mock.patch.object(sys.modules[module.__module__], "Dialog"):
        module.stopDiaAccepted(window, mock.MagicMock())

    [saved] = tmp_path.rglob("*RawDataAcquisition-4971Data.csv")
    with open(saved, newline="") as file:
        rows = list(csv.reader(file))
    assert rows[1:] == [
        ["0", "500.0", "1.0", "2.0", "3.0", "4.0", "5.0", "6.0", "7.0", "8.0"],
        ["1", "1000.0", "1.5", "2.5", "3.5", "4.5", "5.5", "6.5", "7.5", "8.5"],
    ]
