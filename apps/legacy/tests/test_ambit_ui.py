"""The Ambit window on a real-time simulator: port list, closing during a run, light test."""

import json
import os
import statistics
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtCore, QtTest, QtWidgets

from Code.Module_Main_1_3.Application.mainUI import ambit_controller, ambit_ui
from Code.Module_Main_1_3.Application.mainUI.ambit_session import MonotonicClock
from tools.ambit_sim import AmbitFaults, AmbitModel, PulserModel, SimPorts, SimSerial
from tools.ambit_sim.pulser_model import PulserFaults

RUN = [["A", "R", 100], ["M", 400, 0.1, 0], ["A", "R", 0]]


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def no_popups(monkeypatch):
    errors = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "critical", lambda *args: errors.append(args[2])
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "warning", lambda *args: errors.append(args[2])
    )
    return errors


class Parent(QtWidgets.QWidget):
    folder_path = ""
    _closing = False


class SimBench:
    def __init__(self, tmp_path, parent, ambit_faults=None, pulser_faults=None):
        self.clock = MonotonicClock()
        self.ports = SimPorts(self.clock, real_time=True)
        self.ambit = AmbitModel(
            faults=ambit_faults, start="awake", now=self.clock.now()
        )
        self.pulser = PulserModel(pulser_faults, now=self.clock.now())
        self.ports.add(
            "COM4",
            self.ambit,
            vid=0x1A86,
            pid=0x55D4,
            serial_number="5A7B0123",
            description="USB-Enhanced-SERIAL CH9102 (COM4)",
        )
        self.ports.add(
            "COM3",
            self.pulser,
            vid=0x303A,
            pid=0x1001,
            serial_number="P-01",
            description="USB Serial Device (COM3)",
        )
        self.dialog = ambit_ui.AmbitDialog(
            parent,
            open_port=self.ports.open_port,
            clock=self.clock,
            comports=self.ports.comports,
        )
        self.csv = str(tmp_path / "run.csv")
        self.dialog.output_path = self.csv  # the folder the dialog offers for its files

    def start(self, protocol=RUN):
        self.dialog.set_protocol(protocol, "test protocol")
        self.dialog.offset.setText("800")
        with patch.object(
            QtWidgets.QFileDialog, "getSaveFileName", return_value=(self.csv, "")
        ):
            self.dialog.start()
        assert self.dialog.is_running()

    def metadata(self):
        with open(self.csv + ".metadata.json", encoding="utf-8") as file:
            return json.load(file)

    def ambit_sent(self):
        return b"".join(
            data
            for handle in self.ports.handles
            if handle.port == "COM4"
            for _, data in handle.written
        )

    def pulser_accepted(self):
        return [text for _, text, accepted in self.pulser.history if accepted]


def wait_until(app, condition, timeout):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        app.processEvents()
        time.sleep(0.01)


@pytest.fixture
def bench(app, tmp_path):
    parent = Parent()
    created = []

    def make(**faults):
        created.append(SimBench(tmp_path, parent, **faults))
        return created[-1]

    yield make
    for sim in created:
        sim.dialog.stop_and_wait()
    parent.deleteLater()
    app.processEvents()


def test_q13_ports_listed_once_with_role_and_serial(bench):
    sim = bench()
    duplicate = sim.ports.comports()[0]
    sim.dialog.comports = lambda: [duplicate, *sim.ports.comports()]
    sim.dialog.refresh_ports()
    labels = [sim.dialog.ports.itemText(i) for i in range(sim.dialog.ports.count())]
    assert labels == ["Ambit (SER 5A7B0123) - COM4", "LED pulser (SER P-01) - COM3"]
    assert ambit_ui.selected_port(sim.dialog.ports) == "COM4"
    assert ambit_ui.selected_port(sim.dialog.pulser_ports) == "COM3"


def test_q13_remembered_device_follows_a_renumbered_port(bench):
    sim = bench()
    sim.dialog.remembered_serials["ambit"] = "5A7B0123"
    moved = SimpleNamespace(
        device="COM9",
        vid=0x1A86,
        pid=0x55D4,
        serial_number="5A7B0123",
        description="USB-Enhanced-SERIAL CH9102 (COM9)",
    )
    other = SimpleNamespace(
        device="COM5",
        vid=0x1A86,
        pid=0x55D4,
        serial_number="OTHER",
        description="USB-Enhanced-SERIAL CH9102 (COM5)",
    )
    sim.dialog.ports.clear()
    sim.dialog.comports = lambda: [other, moved]
    sim.dialog.refresh_ports()
    assert ambit_ui.selected_port(sim.dialog.ports) == "COM9"


def test_q13_selected_port_that_disappeared_follows_the_device(bench):
    sim = bench()
    assert ambit_ui.selected_port(sim.dialog.ports) == "COM4"
    sim.dialog.remembered_serials["ambit"] = "5A7B0123"
    moved = SimpleNamespace(
        device="COM9",
        vid=0x1A86,
        pid=0x55D4,
        serial_number="5A7B0123",
        description="USB-Enhanced-SERIAL CH9102 (COM9)",
    )
    sim.dialog.comports = lambda: [moved]
    sim.dialog.refresh_ports()
    assert ambit_ui.selected_port(sim.dialog.ports) == "COM9"


def test_q13_typed_port_kept_when_nothing_matches(bench):
    sim = bench()
    sim.dialog.ports.setEditText("COM12")
    sim.dialog.comports = list
    sim.dialog.refresh_ports()
    assert ambit_ui.selected_port(sim.dialog.ports) == "COM12"


AMT = "Intel(R) Active Management Technology - SOL (COM1)"


def add_amt_port(sim):
    """The lab PC's built-in remote-management port: listed, opens, never answers."""
    sim.ports.add("COM1", PulserModel(PulserFaults(no_reply=True)), description=AMT)


def choose(combo, port):
    combo.setCurrentIndex(combo.findData(port))
    assert ambit_ui.selected_port(combo) == port


def test_q45_a_chosen_port_that_is_another_device_gives_way_to_the_pulser(bench):
    sim = bench()
    add_amt_port(sim)
    sim.dialog.refresh_ports()
    choose(sim.dialog.pulser_ports, "COM1")
    sim.dialog.refresh_ports()
    assert ambit_ui.selected_port(sim.dialog.pulser_ports) == "COM3"


@pytest.fixture
def questions(monkeypatch):
    asked = []

    def answer_with(reply):
        def question(parent, title, text, *args):
            asked.append(text)
            return reply

        monkeypatch.setattr(QtWidgets.QMessageBox, "question", question)
        return asked

    return answer_with


def test_q45_light_test_on_another_device_asks_and_names_the_pulser(bench, questions):
    sim = bench()
    add_amt_port(sim)
    sim.dialog.refresh_ports()
    choose(sim.dialog.pulser_ports, "COM1")
    asked = questions(QtWidgets.QMessageBox.No)
    sim.dialog.light_test_button.click()
    expected = (
        f'COM1 is "{AMT}", not the LED pulser. '
        'Choose "LED pulser (SER P-01) - COM3" instead.\n\nUse COM1 anyway?'
    )
    assert asked == [expected]
    assert not sim.dialog.is_running()
    assert sim.ports.opened == [], "No must not open any port"


def test_q45_run_with_no_pulser_connected_says_so(app, bench, questions, tmp_path):
    sim = bench()
    del sim.ports.devices["COM3"]
    add_amt_port(sim)
    sim.dialog.refresh_ports()
    choose(sim.dialog.pulser_ports, "COM1")
    asked = questions(QtWidgets.QMessageBox.No)
    sim.dialog.set_protocol(RUN, "test protocol")
    sim.dialog.offset.setText("800")
    with patch.object(QtWidgets.QFileDialog, "getSaveFileName") as save:
        sim.dialog.start()
    assert len(asked) == 1 and "No LED pulser is connected" in asked[0]
    assert "Check its USB cable, then click Refresh ports." in asked[0]
    assert not save.called and not sim.dialog.is_running()
    assert sim.ports.opened == [] and not list(tmp_path.iterdir())


def test_q45_yes_is_asked_once_per_port(app, bench, questions, no_popups):
    sim = bench()
    add_amt_port(sim)
    sim.dialog.refresh_ports()
    choose(sim.dialog.pulser_ports, "COM1")
    asked = questions(QtWidgets.QMessageBox.Yes)
    for _ in range(2):
        sim.dialog.light_test_button.click()
        assert sim.dialog.is_running()
        wait_until(app, lambda: not sim.dialog.is_running(), 30)
    assert len(asked) == 1
    assert [name for _, name, _ in sim.ports.opened].count("COM1") >= 2


def test_q45_recognized_ports_ask_nothing(app, bench, questions, no_popups):
    sim = bench()
    asked = questions(QtWidgets.QMessageBox.No)
    sim.dialog.light_test_button.click()
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    sim.start()
    assert asked == []


def test_q46_run_records_what_was_on_each_port(app, bench, no_popups):
    sim = bench()
    sim.dialog.show()
    sim.start()
    wait_until(app, lambda: len(sim.dialog.x_values) >= 2, 15)
    sim.dialog.stop()
    wait_until(app, lambda: not sim.dialog.is_running(), 10)
    devices = sim.metadata()["port_devices"]
    assert devices["ambit"] == {
        "port": "COM4",
        "listed": True,
        "usb_id": "1A86:55D4",
        "serial_number": "5A7B0123",
        "description": "USB-Enhanced-SERIAL CH9102 (COM4)",
    }
    assert devices["pulser"]["usb_id"] == "303A:1001"


def test_q46_port_identity_of_an_unlisted_port():
    assert ambit_ui.port_identity("COM9", {}) == {"port": "COM9", "listed": False}


def close_with_escape(dialog):
    QtTest.QTest.keyClick(dialog, QtCore.Qt.Key_Escape)


@pytest.mark.parametrize(
    "close",
    [QtWidgets.QDialog.close, close_with_escape],
    ids=["q19_close", "q21_escape"],
)
def test_q19_q21_closing_during_a_run_asks_first(app, bench, close):
    sim = bench()
    sim.dialog.show()
    sim.start()
    wait_until(app, lambda: len(sim.dialog.x_values) >= 3, 15)

    with patch.object(ambit_ui.AmbitDialog, "ask_stop", return_value=False):
        close(sim.dialog)
        app.processEvents()
    assert sim.dialog.isVisible() and sim.dialog.is_running()
    count = len(sim.dialog.x_values)
    wait_until(app, lambda: len(sim.dialog.x_values) > count + 2, 5)

    started = time.monotonic()
    with patch.object(ambit_ui.AmbitDialog, "ask_stop", return_value=True):
        close(sim.dialog)
    assert time.monotonic() - started < 5
    assert not sim.dialog.isVisible() and not sim.dialog.is_running()
    assert sim.metadata()["status"] == "stopped_by_user"
    assert sim.ambit_sent().endswith(b"A\x00E")
    assert sim.ambit.state != "run"
    assert sim.pulser_accepted()[-1] == "LED_OFF,0," and not sim.pulser.lit(4)


def test_q20_closing_module_2_with_unresponsive_devices(app, tmp_path):
    from Code.Module_Main_1_3.Application.mainUI.module2 import LabViewModule2

    with (
        patch("os.getlogin", return_value="test"),
        patch("serial.tools.list_ports.comports", return_value=[]),
    ):
        window = LabViewModule2(800, 600, app)
    sim = SimBench(tmp_path, window)
    window.ambitDialog = sim.dialog
    try:
        window.show()
        sim.dialog.show()
        sim.start()
        wait_until(app, lambda: len(sim.dialog.x_values) >= 3, 15)
        now = sim.clock.now()
        sim.ambit.faults.silent_from = now
        sim.pulser.faults.no_reply = True

        started = time.monotonic()
        with patch.object(ambit_ui.AmbitDialog, "ask_stop", return_value=True):
            assert window.close()
        assert time.monotonic() - started < 5
        assert not window.isVisible() and not sim.dialog.is_running()
        metadata = sim.metadata()
        assert metadata["status"] == "stopped_by_user"
        assert any(
            "did not confirm the stop" in problem for problem in metadata["problems"]
        )
        assert any("LED pulser" in problem for problem in metadata["problems"])
    finally:
        sim.dialog.stop_and_wait()
        window.deleteLater()
        app.processEvents()


def test_q20_declining_keeps_module_2_open(app, tmp_path):
    from Code.Module_Main_1_3.Application.mainUI.module2 import LabViewModule2

    with (
        patch("os.getlogin", return_value="test"),
        patch("serial.tools.list_ports.comports", return_value=[]),
    ):
        window = LabViewModule2(800, 600, app)
    sim = SimBench(tmp_path, window)
    window.ambitDialog = sim.dialog
    try:
        window.show()
        sim.start()
        wait_until(app, lambda: len(sim.dialog.x_values) >= 2, 15)
        with patch.object(ambit_ui.AmbitDialog, "ask_stop", return_value=False):
            assert not window.close()
        assert window.isVisible() and sim.dialog.is_running()
    finally:
        sim.dialog.stop_and_wait()
        window.deleteLater()
        app.processEvents()


def test_q20_dialog_unlocks_when_a_run_stuck_past_the_close_limit_ends(
    app, bench, monkeypatch
):
    release = threading.Event()

    def stuck_run(_port, _protocol, _offset, path, *_args, **_kwargs):
        assert release.wait(10)
        return ambit_controller.RunOutcome(
            "stopped_by_user", "user", f"Stopped. Saved to {path}.", False, {}
        )

    monkeypatch.setattr(ambit_ui, "run_protocol", stuck_run)
    sim = bench()
    sim.start()
    assert not sim.dialog.stop_and_wait(limit_ms=100)
    assert not sim.dialog.start_button.isEnabled(), "the stuck run still owns the ports"

    release.set()
    wait_until(app, sim.dialog.start_button.isEnabled, 5)
    assert all(widget.isEnabled() for widget in sim.dialog._config_widgets)
    assert not ambit_ui._unfinished


def test_q20_app_exit_lets_an_abandoned_run_turn_off_the_lights_and_record_its_end(
    app, bench, monkeypatch
):
    sim = bench()
    sim.start()
    wait_until(app, lambda: sim.pulser.lit(4), 10)
    original_close = SimSerial.close

    def slow_close(self):
        time.sleep(1.0)  # a USB serial port on Windows can take this long
        original_close(self)

    monkeypatch.setattr(SimSerial, "close", slow_close)
    assert not sim.dialog.stop_and_wait(limit_ms=100)
    assert sim.metadata()["status"] == "running"

    assert ambit_ui.finish_unfinished(limit_ms=10000)
    assert not sim.pulser.lit(4)
    assert sim.metadata()["status"] == "stopped_by_user"


def test_q20_app_exit_gives_up_on_a_run_that_never_ends(app, bench, monkeypatch):
    release = threading.Event()

    def stuck_run(_port, _protocol, _offset, path, *_args, **_kwargs):
        assert release.wait(10)
        return ambit_controller.RunOutcome(
            "stopped_by_user", "user", f"Stopped. Saved to {path}.", False, {}
        )

    monkeypatch.setattr(ambit_ui, "run_protocol", stuck_run)
    sim = bench()
    sim.start()
    assert not sim.dialog.stop_and_wait(limit_ms=100)
    started = time.monotonic()
    assert not ambit_ui.finish_unfinished(limit_ms=300)
    assert time.monotonic() - started < 2
    release.set()
    assert ambit_ui.finish_unfinished(limit_ms=5000)


def test_q25_light_test_reports_each_channel(app, bench, tmp_path, no_popups):
    sim = bench(
        pulser_faults=PulserFaults(
            framing=b"\n\n", done_ending=b"", silent_after_power_s=1.5
        )
    )
    sim.dialog.light_test_button.click()
    assert sim.dialog.is_running()
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    log = sim.dialog.light_log.toPlainText()
    assert (
        "The red light should be on now." in log
        and "The blue light should be on now." in log
    )
    assert "LED_ON,4: confirmed, received 'Done'" in log
    assert sim.pulser_accepted() == [
        "LED_OFF,0,",
        "DAC,4,40,",
        "LED_ON,4,",
        "LED_OFF,4,",
        "DAC,2,40,",
        "LED_ON,2,",
        "LED_OFF,2,",
        "LED_OFF,0,",
    ]
    assert "confirmed every command" in sim.dialog.status.text()
    assert not no_popups
    assert list(tmp_path.glob("ambit_light_test_*.serial.jsonl"))


def test_light_test_reports_a_silent_pulser(app, bench, no_popups):
    sim = bench(pulser_faults=PulserFaults(no_reply=True))
    sim.dialog.show()
    sim.dialog.light_test_button.click()
    wait_until(app, lambda: not sim.dialog.is_running(), 30)
    assert "did not confirm `LED_OFF,0`" in sim.dialog.light_log.toPlainText()
    assert no_popups and "did not complete" in no_popups[0]


def test_ambit_device_error_is_shown_and_cleaned_up(app, bench, no_popups):
    sim = bench(ambit_faults=AmbitFaults(short_read_at=4))
    sim.dialog.show()
    sim.start()
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    assert no_popups and "sensor returned too little data" in no_popups[0]
    assert sim.metadata()["end_reason"] == "sensor_short_read"
    assert sim.pulser_accepted()[-1] == "LED_OFF,0,"


def measure_offset(sim, blank_ready=True):
    with patch.object(ambit_ui.AmbitDialog, "ask_for_blank", return_value=blank_ready):
        sim.dialog.measure_offset_button.click()


def offset_files(tmp_path):
    return sorted(tmp_path.glob("ambit_offset_*.csv"))


def test_q36_measure_offset_fills_the_field(app, bench, tmp_path, no_popups):
    sim = bench()
    sim.ambit.sample = "blank"
    sim.dialog.show()
    measure_offset(sim)
    assert sim.dialog.is_running()
    assert not sim.dialog.start_button.isEnabled()
    assert "Measuring the offset on COM4" in sim.dialog.status.text()
    wait_until(app, lambda: not sim.dialog.is_running(), 20)

    printed = sim.ambit.signals
    assert len(printed) == 50
    assert sim.dialog.offset.text() == f"{statistics.fmean(printed):.2f}"
    assert sim.dialog.status.text().startswith(
        f"Offset {sim.dialog.offset.text()} from 50 readings"
    )
    assert not no_popups
    [path] = offset_files(tmp_path)
    with open(f"{path}.metadata.json", encoding="utf-8") as file:
        assert json.load(file)["offset_result"]["readings"] == 50
    assert sim.pulser_accepted() == [], "the offset run leaves the pulser alone"


@pytest.mark.parametrize("case", ["cancel", "no_port"])
def test_q37_measure_offset_opens_nothing_without_a_go_ahead(
    bench, tmp_path, no_popups, case
):
    sim = bench()
    sim.dialog.offset.setText("812")
    if case == "no_port":
        sim.dialog.ports.clear()
        sim.dialog.ports.setEditText("")
    with patch.object(ambit_ui.AmbitDialog, "ask_for_blank", return_value=False) as ask:
        sim.dialog.measure_offset_button.click()
    assert not sim.dialog.is_running()
    assert sim.ports.handles == [] and offset_files(tmp_path) == []
    assert sim.dialog.offset.text() == "812"
    if case == "no_port":
        assert not ask.called and no_popups == ["Select the Ambit port first."]
    else:
        assert ask.called and not no_popups


def test_q38_failed_measurement_keeps_the_field(app, bench, no_popups):
    sim = bench(ambit_faults=AmbitFaults(short_read_at=10))
    sim.ambit.sample = "blank"
    sim.dialog.show()
    sim.dialog.offset.setText("812")
    measure_offset(sim)
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    assert sim.dialog.offset.text() == "812"
    assert no_popups and no_popups[0].startswith("No offset measured.")
    assert "Ambit" in no_popups[0]


def test_q40_runs_record_where_their_offset_came_from(app, bench, tmp_path):
    sim = bench()
    sim.ambit.sample = "blank"
    measure_offset(sim)
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    measured = sim.dialog.offset.text()
    [offset_csv] = offset_files(tmp_path)

    sim.dialog.set_protocol([["M", 2, 0.1, 0]], "test protocol")
    with patch.object(
        QtWidgets.QFileDialog, "getSaveFileName", return_value=(sim.csv, "")
    ):
        sim.dialog.start()
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    metadata = sim.metadata()
    assert metadata["offset"] == float(measured)
    assert metadata["offset_source"]["type"] == "measured"
    assert metadata["offset_source"]["csv"] == str(offset_csv)
    assert metadata["offset_source"]["readings"] == 50

    QtTest.QTest.keyClick(sim.dialog.offset, QtCore.Qt.Key_Backspace)
    QtTest.QTest.keyClicks(sim.dialog.offset, "0")
    with patch.object(
        QtWidgets.QFileDialog, "getSaveFileName", return_value=(sim.csv, "")
    ):
        sim.dialog.start()
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    assert sim.metadata()["offset_source"] == {"type": "entered"}


def test_q41_closing_during_the_offset_measurement(app, bench, tmp_path):
    sim = bench()
    sim.ambit.sample = "blank"
    sim.dialog.show()
    sim.dialog.offset.setText("812")
    measure_offset(sim)
    wait_until(app, lambda: len(sim.dialog.x_values) >= 3, 15)

    started = time.monotonic()
    with patch.object(ambit_ui.AmbitDialog, "ask_stop", return_value=True):
        sim.dialog.close()
    assert time.monotonic() - started < 5
    assert not sim.dialog.isVisible() and not sim.dialog.is_running()
    assert sim.dialog.offset.text() == "812"
    [path] = offset_files(tmp_path)
    with open(f"{path}.metadata.json", encoding="utf-8") as file:
        assert json.load(file)["status"] == "stopped_by_user"
    assert sim.ambit_sent().endswith(b"A\x00E") and sim.ambit.state != "run"


def test_baseline_csv_offset_is_recorded_as_its_source(app, bench, tmp_path):
    sim = bench()
    baseline = tmp_path / "baseline.csv"
    baseline.write_text("S,flags\n810,\n,missed\n820,\n", encoding="utf-8")
    with (
        patch.object(
            QtWidgets.QFileDialog,
            "getOpenFileName",
            return_value=(str(baseline), ""),
        ),
        patch.object(
            QtWidgets.QMessageBox, "question", return_value=QtWidgets.QMessageBox.Yes
        ),
    ):
        sim.dialog.baseline_button.click()
    assert sim.dialog.offset.text() == "815.0"
    assert sim.dialog.offset_source == {
        "type": "baseline_csv",
        "csv": str(baseline),
        "readings": 2,
    }


def test_q41_stop_after_the_last_reading_keeps_the_field(app, bench, monkeypatch):
    # The measurement finishes after the researcher already chose to stop.
    def finishes_after_the_stop(_port, path, stopped, *_args, **_kwargs):
        assert stopped.wait(10)
        return ambit_controller.OffsetOutcome(
            815.52, f"Offset 815.52. Saved to {path}.", False, {"type": "measured"}
        )

    monkeypatch.setattr(ambit_ui, "measure_offset", finishes_after_the_stop)
    sim = bench()
    sim.dialog.show()
    sim.dialog.offset.setText("812")
    measure_offset(sim)
    with patch.object(ambit_ui.AmbitDialog, "ask_stop", return_value=True):
        sim.dialog.close()
    app.processEvents()
    assert not sim.dialog.is_running()
    assert sim.dialog.offset.text() == "812"
    assert sim.dialog.offset_source == {"type": "entered"}
    assert sim.dialog.status.text().startswith(
        "Stopped. The offset field was not changed."
    )


def test_q41_offset_queued_before_a_stop_is_not_applied(bench):
    sim = bench()
    sim.dialog.offset.setText("812")
    worker = ambit_ui.OffsetWorker("COM4", "unused.csv")
    worker.measured.connect(sim.dialog._apply_measured_offset)
    worker.stopped.set()
    worker.measured.emit("815.52", {"type": "measured"})
    assert sim.dialog.offset.text() == "812"
    assert sim.dialog.offset_source == {"type": "entered"}


def test_offset_measurement_is_plotted_with_plot_on_p_checked(app, bench):
    sim = bench()
    sim.ambit.sample = "blank"
    sim.dialog.plot_on_p.setChecked(True)
    measure_offset(sim)
    wait_until(app, lambda: not sim.dialog.is_running(), 20)
    app.processEvents()
    assert len(sim.dialog.curve.getData()[0]) == 50
