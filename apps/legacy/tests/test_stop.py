"""Tests for what Modules 1 and 2 keep and save when the user presses STOP."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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
