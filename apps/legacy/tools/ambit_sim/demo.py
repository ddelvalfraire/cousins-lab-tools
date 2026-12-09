"""Open the real Ambit window on simulated lab devices, with a bench panel.

    python -m tools.ambit_sim.demo               # use the window yourself
    python -m tools.ambit_sim.demo --scripted    # a guided walkthrough

The simulated Ambit runs hjc firmware 0.0.5 behavior and starts asleep. The
simulated pulser needs the notebook's blank-line framing, answers `Done` with
no line ending and ignores input for 1.5 s after the port opens. Red light
from the pulser raises the simulated fluorescence signal. Lab faults are
injected on a schedule, counted from power-on: an `[E] Extra 4 byte in FIFO`
warning before reading 9, a lost trigger at trigger 60 and a 700 ms late reply
at reading 120. The bench panel switches the sample between a leaf and a blank
(no chlorophyll), which reads only the dark signal, for measuring the offset.
Simulated values are not scientific data.
"""

import argparse
import csv
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from PyQt5 import QtCore, QtWidgets

from Code.Module_Main_1_3.Application.mainUI.ambit_controller import load_protocol
from Code.Module_Main_1_3.Application.mainUI.ambit_session import MonotonicClock
from Code.Module_Main_1_3.Application.mainUI.ambit_ui import AmbitDialog
from tools.ambit_sim.ambit_model import AmbitFaults, AmbitModel, Variant
from tools.ambit_sim.pulser_model import PulserFaults, PulserModel
from tools.ambit_sim.sim_serial import SimPorts

PROTOCOLS = (
    Path(__file__).resolve().parents[2] / "Code/Module_Main_1_3/Application/protocols"
)
LAB_FAULTS = AmbitFaults(extra_fifo={9: 4}, drop_trigger={60}, reply_delay={120: 0.7})


def lab_bench(clock):
    ports = SimPorts(clock, real_time=True)
    pulser = PulserModel(
        PulserFaults(framing=b"\n\n", done_ending=b"", silent_after_power_s=1.5),
        now=clock.now(),
    )

    def red_light(_now):
        return pulser.levels[4] / 4094 if pulser.lit(4) else 0.0

    ambit = AmbitModel(
        Variant.HJC_005,
        LAB_FAULTS,
        start="asleep",
        now=clock.now(),
        external_light=red_light,
    )
    ports.add(
        "COM4",
        ambit,
        vid=0x1A86,
        pid=0x55D4,
        serial_number="5A7B0123",
        description="USB-Enhanced-SERIAL CH9102 (COM4)",
    )
    ports.add(
        "COM3",
        pulser,
        vid=0x303A,
        pid=0x1001,
        serial_number="P-01",
        description="USB Serial Device (COM3)",
    )
    return ports, ambit, pulser


class BenchPanel(QtWidgets.QWidget):
    """What a person at the bench would see: the Ambit's state and the LEDs."""

    def __init__(self, ambit, pulser):
        super().__init__()
        self.setWindowTitle("Simulated bench")
        self.ambit = ambit
        self.pulser = pulser
        self.folder_path = ""  # read by AmbitDialog as its parent
        self._closing = False
        self.caption = QtWidgets.QLabel()
        self.caption.setWordWrap(True)
        self.caption.setStyleSheet(
            "font-size: 17px; font-weight: bold; padding: 8px; background: #fff6d5;"
        )
        self.caption.setMinimumHeight(90)
        self.ambit_state = QtWidgets.QLabel()
        self.sample = QtWidgets.QComboBox()
        self.sample.addItem("Leaf", "leaf")
        self.sample.addItem("Blank (no chlorophyll)", "blank")
        self.sample.currentIndexChanged.connect(
            lambda: setattr(self.ambit, "sample", self.sample.currentData())
        )
        self.actinic = QtWidgets.QProgressBar()
        self.actinic.setRange(0, 255)
        self.actinic.setFormat("Ambit actinic %v / 255")
        self.lights = {}
        for channel, color in ((4, "red"), (2, "blue")):
            label = QtWidgets.QLabel()
            label.setMinimumHeight(44)
            self.lights[channel] = (label, color)
        self.counters = QtWidgets.QLabel()
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.caption)
        layout.addWidget(self.ambit_state)
        sample_row = QtWidgets.QHBoxLayout()
        sample_row.addWidget(QtWidgets.QLabel("Sample in front of the Ambit:"))
        sample_row.addWidget(self.sample, 1)
        layout.addLayout(sample_row)
        layout.addWidget(self.actinic)
        for label, _ in self.lights.values():
            layout.addWidget(label)
        layout.addWidget(self.counters)
        layout.addWidget(QtWidgets.QLabel("Bench notes"))
        layout.addWidget(self.log, 1)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(50)
        self.refresh()

    def say(self, text):
        self.caption.setText(text)
        self.log.appendPlainText(text)

    def refresh(self):
        state = {"run": "running a protocol", "asleep": "asleep (light sleep)"}.get(
            self.ambit.state, self.ambit.state
        )
        self.ambit_state.setText(f"Ambit: {state}")
        self.actinic.setValue(self.ambit.actinic)
        for channel, (label, color) in self.lights.items():
            level = self.pulser.levels[channel]
            on = self.pulser.lit(channel)
            background = color if on else "#444"
            label.setText(
                f"{color.title()} LED: {'ON at ' + str(level) if on else 'off'}"
            )
            label.setStyleSheet(
                f"color: white; font-weight: bold; padding: 8px; background: {background};"
            )
        self.counters.setText(
            f"Ambit readings {self.ambit.readings}, triggers received {self.ambit.triggers}, runs {self.ambit.runs}"
        )


class Walkthrough:
    """Drives the real dialog step by step, waiting on its state instead of on fixed times."""

    def __init__(self, app, dialog, bench, folder):
        self.app = app
        self.dialog = dialog
        self.bench = bench
        self.folder = folder
        self.steps = iter(self.script())
        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self.tick)
        self._waiting = None

    def start(self):
        self.timer.start(100)

    def tick(self):
        if self._waiting is not None and not self._waiting():
            return
        self._waiting = None
        # A step can open a modal prompt, whose event loop would tick again.
        self.timer.stop()
        try:
            self._waiting = next(self.steps)
        except StopIteration:
            return
        self.timer.start(100)

    def pause(self, seconds):
        deadline = QtCore.QDeadlineTimer(int(seconds * 1000))
        return lambda: deadline.hasExpired()

    def idle(self):
        return lambda: not self.dialog.is_running()

    def run(self, name, output):
        protocol = load_protocol(PROTOCOLS / name)
        self.dialog.set_protocol(protocol, str(PROTOCOLS / name))
        with patch.object(
            QtWidgets.QFileDialog, "getSaveFileName", return_value=(str(output), "")
        ):
            self.dialog.start()

    def answer_prompt(self, button, after_ms):
        def click():
            box = QtWidgets.QApplication.activeModalWidget()
            if isinstance(box, QtWidgets.QMessageBox):
                box.button(button).click()

        QtCore.QTimer.singleShot(after_ms, click)

    def use_sample(self, sample):
        self.bench.sample.setCurrentIndex(self.bench.sample.findData(sample))

    def flagged_rows(self, path):
        with open(path, newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        return rows, "; ".join(
            f"row {number}: {row['flags']}"
            for number, row in enumerate(rows, 1)
            if row["flags"]
        )

    def script(self):
        say = self.bench.say
        say(
            "The Ambit window lists each device once, by role and USB serial number. "
            "The simulated Ambit is asleep; the simulated pulser ignores input for 1.5 s after opening."
        )
        yield self.pause(6)
        say(
            "Test external lights: red, then blue, on at a low level for 1 s each, "
            "with every pulser reply shown."
        )
        self.dialog.light_test_button.click()
        yield self.idle()
        yield self.pause(4)
        say(
            "Measure offset: the dialog asks for the blank (no chlorophyll), takes 50 "
            "readings with the light off and fills in their mean. The scheduled [E] Extra "
            "FIFO warning lands on reading 9 of this measurement."
        )
        self.use_sample("blank")
        yield self.pause(3)
        self.answer_prompt(QtWidgets.QMessageBox.Ok, 3500)
        self.dialog.measure_offset_button.click()
        yield self.idle()
        [offset_csv] = sorted(self.folder.glob("ambit_offset_*.csv"))
        _, flagged = self.flagged_rows(offset_csv)
        say(
            f"Signal offset is now {self.dialog.offset.text()}. "
            f"{self.dialog.status.text().splitlines()[0]}\n"
            f"Flagged and still averaged: {flagged or 'none'}"
        )
        yield self.pause(9)
        first = self.folder / "protocol_5_run.csv"
        self.use_sample("leaf")
        say(
            f"Back to the leaf. Running the lab's protocol_5.json (saturating red flashes) "
            f"with the measured offset {self.dialog.offset.text()}. Still scheduled: "
            "a lost trigger at trigger 60 and a 700 ms late reply at reading 120."
        )
        yield self.pause(3)
        self.run("protocol_5.json", first)
        yield self.idle()
        rows, flagged = self.flagged_rows(first)
        say(
            f"Run complete: {len(rows)} rows. {self.dialog.status.text().splitlines()[0]}\n"
            f"Flagged rows: {flagged}"
        )
        yield self.pause(9)
        second = self.folder / "close_during_run.csv"
        say(
            "Closing the window during a run asks first. Answering Yes stops the Ambit, "
            "turns the LEDs off and saves what was measured."
        )
        self.run("external_light_example.json", second)
        yield self.pause(14)
        self.answer_prompt(QtWidgets.QMessageBox.Yes, 2500)
        self.dialog.close()
        yield self.pause(2)
        say(
            f"Stopped and saved. Files are in {self.folder}. LEDs off, Ambit out of its run."
        )
        yield self.pause(6)
        self.app.quit()
        yield None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--scripted", action="store_true", help="run the guided walkthrough"
    )
    parser.add_argument(
        "--folder", type=Path, help="where the walkthrough saves its files"
    )
    args = parser.parse_args(argv)

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    clock = MonotonicClock()
    ports, ambit, pulser = lab_bench(clock)
    bench = BenchPanel(ambit, pulser)
    bench.setGeometry(1010, 40, 560, 820)
    bench.show()
    dialog = AmbitDialog(
        bench, open_port=ports.open_port, clock=clock, comports=ports.comports
    )
    dialog.setGeometry(30, 40, 960, 820)
    dialog.show()
    if args.scripted:
        folder = args.folder or Path(tempfile.mkdtemp(prefix="ambit_demo_"))
        folder.mkdir(parents=True, exist_ok=True)
        dialog.output_path = str(
            folder / "ambit.csv"
        )  # the folder the light test saves into
        walkthrough = Walkthrough(app, dialog, bench, folder)
        walkthrough.start()
    else:
        bench.say(
            "Simulated lab devices are on COM4 (Ambit) and COM3 (LED pulser). "
            "Load a protocol, put the blank in front of the Ambit and click Measure "
            "offset, then switch back to the leaf and click Connect and start."
        )
    code = app.exec_()
    dialog.stop_and_wait()
    return code


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
