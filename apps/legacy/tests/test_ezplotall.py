"""Tests for reading an EZView data file while EZView is still writing it."""

import io
import itertools
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt

from Code.Module_Main_1_3.Application.Workers.EzPlotAll import EzPlotAll
from tools import EZviewTest

TIMEOUT = 10


def recorded_lines(count):
    with zipfile.ZipFile(EZviewTest.DEFAULT_SOURCE) as archive:
        [name] = archive.namelist()
        with archive.open(name) as raw:
            text = io.TextIOWrapper(raw, newline="")
            return list(itertools.islice(text, count))


class Reader:
    """Runs EzPlotAll on a file in a background thread and keeps what it plots."""

    def __init__(self, path):
        self.points = []
        self.finished = threading.Event()
        self.worker = EzPlotAll(
            SimpleNamespace(application_state="Running"),
            SimpleNamespace(EZViewPath=str(path)),
        )
        # Direct connections deliver signals without a Qt event loop.
        self.worker.newDataPointSignal.connect(self.points.extend, Qt.DirectConnection)
        self.worker.finished.connect(self.finished.set, Qt.DirectConnection)
        self.thread = threading.Thread(target=self.worker.run, daemon=True)
        self.thread.start()

    def wait_for(self, count):
        deadline = time.monotonic() + TIMEOUT
        while len(self.points) < count and not self.finished.is_set():
            assert time.monotonic() < deadline, "the reader stopped making progress"
            time.sleep(0.01)

    def wait_until_quiet(self, quiet=0.5):
        """Waits until no new point has arrived for `quiet` seconds."""
        deadline = time.monotonic() + TIMEOUT
        seen = -1
        while seen != len(self.points):
            assert time.monotonic() < deadline, "the reader kept plotting"
            seen = len(self.points)
            time.sleep(quiet)

    def stop(self):
        self.worker.stop()
        self.thread.join(TIMEOUT)
        return self.points


@pytest.mark.parametrize(
    ("newline", "cut"),
    [
        # After the timestamp, before the data field.
        ("\n", 25),
        # Between the two characters of a Windows line ending.
        ("\r\n", -1),
    ],
    ids=["mid-line", "mid-line-ending"],
)
def test_a_line_cut_off_mid_write_is_read_once_it_is_finished(tmp_path, newline, cut):
    lines = [line.replace("\n", newline) for line in recorded_lines(700)]
    complete = tmp_path / "complete.txt"
    complete.write_text("".join(lines), newline="")
    reference = Reader(complete)
    reference.wait_until_quiet()
    expected = reference.stop()
    assert len(expected) > 1

    # Line 80 is inside the second record, so the reader is mid-record when it
    # reaches the cut.
    cut_line = 80
    head, tail = lines[cut_line][:cut], lines[cut_line][cut:]
    live = tmp_path / "live.txt"
    live.write_text("".join(lines[:cut_line]) + head, newline="")

    reader = Reader(live)
    reader.wait_for(1)
    with open(live, "a", newline="") as file:
        file.write(tail + "".join(lines[cut_line + 1 :]))
    reader.wait_for(len(expected))

    assert not reader.finished.is_set(), "the reader stopped before the end"
    assert reader.stop() == expected
