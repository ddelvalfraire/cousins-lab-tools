import csv
import math
import os
import sys
import threading
from datetime import datetime

import pyqtgraph as pg
import serial.tools.list_ports
from PyQt5 import QtCore, QtWidgets

from Code.Module_Main_1_3.Application.mainUI.ambit_controller import (
    baseline_mean,
    describe_protocol,
    load_protocol,
    measure_offset,
    run_protocol,
)
from Code.Module_Main_1_3.Application.mainUI.ambit_protocols import list_protocols
from Code.Module_Main_1_3.Application.mainUI.ambit_session import (
    MonotonicClock,
    Transcript,
    open_serial,
    run_light_test,
)

AMBIT_USB_ID = (0x1A86, 0x55D4)  # CH9102F on the Ambit
PULSER_USB_ID = (0x303A, 0x1001)  # ESP32-S3 native USB on the LED pulser
ROLE_NAMES = {"ambit": "Ambit", "pulser": "LED pulser"}
CLOSE_LIMIT_MS = 5000
# Longer than any run's cleanup: each device exchange has a short timeout,
# but closing a USB serial port can take several seconds on Windows.
EXIT_LIMIT_MS = 30000

# A worker whose thread outlived the close limit stays referenced here until
# it finishes, so Qt never destroys a running thread.
_unfinished = []


def finish_unfinished(limit_ms=EXIT_LIMIT_MS):
    """Before the app exits, wait for runs a closed window stopped waiting for.

    Exiting would kill such a run before it turns the LEDs off and records how
    it ended. Returns True when none is left running.
    """
    timer = QtCore.QElapsedTimer()
    timer.start()
    while _unfinished and not timer.hasExpired(limit_ms):
        # Each thread leaves `_unfinished` through a queued signal.
        QtCore.QCoreApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)
        QtCore.QThread.msleep(20)
    return not _unfinished


def port_role(info):
    ids = (getattr(info, "vid", None), getattr(info, "pid", None))
    return {AMBIT_USB_ID: "ambit", PULSER_USB_ID: "pulser"}.get(ids)


def port_label(info):
    serial_number = getattr(info, "serial_number", None)
    role = port_role(info)
    if role is not None:
        name = "Ambit" if role == "ambit" else "LED pulser"
        if serial_number:
            name += f" (SER {serial_number})"
        return f"{name} - {info.device}"
    description = getattr(info, "description", "") or ""
    if not description or description == "n/a":
        return info.device
    return (
        description if info.device in description else f"{description} - {info.device}"
    )


def port_warning(port, role, infos):
    """Why `port` may not be the `role` device, or None when its USB ID says it is.

    `infos` maps each listed device path to its port info.
    """
    info = infos.get(port)
    if info is not None and port_role(info) == role:
        return None
    name = ROLE_NAMES[role]
    if info is None:
        found = f"{port} is not in the port list."
    else:
        found = f'{port} is "{port_label(info)}", not the {name}.'
    matches = [i for i in infos.values() if port_role(i) == role]
    if matches:
        choices = " or ".join(f'"{port_label(i)}"' for i in matches)
        return f"{found} Choose {choices} instead."
    return (
        f'{found} No {name} is connected: the port list names it "{name}" once '
        "the computer sees it. Check its USB cable, then click Refresh ports."
    )


def port_identity(port, infos):
    """What the computer lists on `port`, for a run's records."""
    info = infos.get(port)
    if info is None:
        return {"port": port, "listed": False}
    vid, pid = getattr(info, "vid", None), getattr(info, "pid", None)
    return {
        "port": port,
        "listed": True,
        "usb_id": None if vid is None or pid is None else f"{vid:04X}:{pid:04X}",
        "serial_number": getattr(info, "serial_number", None),
        "description": getattr(info, "description", None),
    }


def selected_port(combo):
    # Items carry the device path in their data; text the user typed is a path.
    index = combo.currentIndex()
    if index >= 0 and combo.itemText(index) == combo.currentText():
        return combo.itemData(index) or combo.itemText(index)
    return combo.currentText().strip()


class AmbitWorker(QtCore.QObject):
    # measurement: Ambit time in seconds and fluorescence.
    # result: status text and whether it represents an error.
    measurement = QtCore.pyqtSignal(float, float)
    uncorrected = QtCore.pyqtSignal(float, float)
    plot_step = QtCore.pyqtSignal()
    result = QtCore.pyqtSignal(str, bool)
    finished = QtCore.pyqtSignal()

    def __init__(
        self,
        port,
        protocol,
        offset,
        output_path,
        pulser_port=None,
        notebook_export=False,
        plot_on_p=False,
        open_port=None,
        clock=None,
        offset_source=None,
        port_devices=None,
    ):
        super().__init__()
        self.port = port
        self.port_devices = port_devices
        self.protocol = protocol
        self.offset_source = offset_source
        self.offset = offset
        self.output_path = output_path
        self.pulser_port = pulser_port
        self.notebook_export = notebook_export
        self.plot_on_p = plot_on_p
        self.open_port = open_port
        self.clock = clock
        # The one cancellation event: every serial read and wait checks it.
        self.stopped = threading.Event()

    def run(self):
        try:
            outcome = run_protocol(
                self.port,
                self.protocol,
                self.offset,
                self.output_path,
                self.stopped,
                self.measurement.emit,
                self.pulser_port,
                self.uncorrected.emit,
                self.notebook_export,
                self.plot_step.emit if self.plot_on_p else None,
                clock=self.clock,
                open_port=self.open_port,
                offset_source=self.offset_source,
                port_devices=self.port_devices,
            )
            if outcome.is_error:
                print(f"Ambit: {outcome.message}", file=sys.stderr)
            self.result.emit(outcome.message, outcome.is_error)
        except Exception as exc:  # noqa: BLE001 - reported to the user instead of killing the thread
            print(f"Ambit error: {exc}", file=sys.stderr)
            self.result.emit(f"Ambit error: {exc}", True)
        finally:
            self.finished.emit()


class OffsetWorker(QtCore.QObject):
    measurement = QtCore.pyqtSignal(float, float)
    # The offset text for the field and its `offset_source`; only on success.
    measured = QtCore.pyqtSignal(str, dict)
    result = QtCore.pyqtSignal(str, bool)
    finished = QtCore.pyqtSignal()

    def __init__(
        self, port, output_path, open_port=None, clock=None, port_devices=None
    ):
        super().__init__()
        self.port = port
        self.port_devices = port_devices
        self.output_path = output_path
        self.open_port = open_port
        self.clock = clock
        self.stopped = threading.Event()

    def run(self):
        try:
            outcome = measure_offset(
                self.port,
                self.output_path,
                self.stopped,
                self.measurement.emit,
                clock=self.clock,
                open_port=self.open_port,
                port_devices=self.port_devices,
            )
            message = outcome.message
            # A stop can arrive after the last reading, while the run is ending;
            # the researcher asked to stop, so the field keeps its value.
            if outcome.offset is not None and self.stopped.is_set():
                message = f"Stopped. The offset field was not changed.\n{message}"
            elif outcome.offset is not None:
                self.measured.emit(f"{outcome.offset:.2f}", outcome.source)
            self.result.emit(message, outcome.is_error)
        except Exception as exc:  # noqa: BLE001 - reported to the user instead of killing the thread
            self.result.emit(f"Offset measurement error: {exc}", True)
        finally:
            self.finished.emit()


class LightTestWorker(QtCore.QObject):
    line = QtCore.pyqtSignal(str)
    result = QtCore.pyqtSignal(str, bool)
    finished = QtCore.pyqtSignal()

    def __init__(
        self, pulser_port, transcript_path, open_port=None, clock=None, port_device=None
    ):
        super().__init__()
        self.pulser_port = pulser_port
        self.port_device = port_device
        self.transcript_path = transcript_path
        self.open_port = open_port or open_serial
        self.clock = clock or MonotonicClock()
        self.stopped = threading.Event()

    def run(self):
        transcript = None
        try:
            transcript = Transcript(self.transcript_path, self.clock)
            if self.port_device is not None:
                transcript.event("pulser", "port_device", **self.port_device)
            ok = run_light_test(
                self.open_port,
                self.pulser_port,
                self.clock,
                transcript,
                self.stopped,
                self.line.emit,
            )
            message = (
                "The pulser confirmed every command. Check that red and blue lit up "
                "and went dark."
                if ok
                else "The light test did not complete."
            )
            self.result.emit(f"{message} Transcript: {self.transcript_path}", not ok)
        except Exception as exc:  # noqa: BLE001 - reported to the user instead of killing the thread
            self.result.emit(f"Light test error: {exc}", True)
        finally:
            if transcript is not None:
                transcript.close()
            self.finished.emit()


# Separate acquisition window: it configures the controller and plots Ambit
# data without replacing the mass-spectrometer plots or calculations.
class AmbitDialog(QtWidgets.QDialog):
    # `open_port`, `clock` and `comports` default to the real hardware; the
    # simulator passes its own for tests and demos.
    def __init__(self, parent, open_port=None, clock=None, comports=None):
        super().__init__(parent)
        self.setWindowTitle("Ambit acquisition")
        self.resize(800, 640)
        self.open_port = open_port
        self.clock = clock
        self.comports = comports or serial.tools.list_ports.comports
        self.protocol = None
        self.worker = None
        self.thread = None
        self.output_path = None
        self.remembered_serials = {}  # role -> USB serial number of the last port used
        self.confirmed_ports = set()  # (role, port) the user chose to use anyway
        self.offset_source = {"type": "entered"}  # recorded in the next run's metadata
        self.x_values = []
        self.y_values = []
        self.raw_x_values = []
        self.raw_y_values = []

        # The port is editable for cases where USB identification is unavailable.
        self.ports = QtWidgets.QComboBox()
        self.ports.setEditable(True)
        self.pulser_ports = QtWidgets.QComboBox()
        self.pulser_ports.setEditable(True)
        self.refresh_button = QtWidgets.QPushButton("Refresh ports")
        self.light_test_button = QtWidgets.QPushButton("Test external lights")
        self.light_test_button.setToolTip(
            "Turns red, then blue, on at a low level for 1 s each and shows what the pulser answers."
        )
        self.protocol_label = QtWidgets.QLabel("No protocol selected")
        # Protocols shipped with the app. "Load protocol" opens any other file.
        self.builtin_protocols = QtWidgets.QComboBox()
        self.builtin_protocols.addItem("Choose a built-in protocol", None)
        for name, path in list_protocols():
            self.builtin_protocols.addItem(name, path)
        self.builtin_index = 0  # the built-in protocol in use; 0 for none
        self.load_button = QtWidgets.QPushButton("Load protocol")
        self.protocol_folder = ""  # where the last protocol file was loaded from
        self.offset = QtWidgets.QLineEdit()
        self.offset.setPlaceholderText("Required baseline offset")
        self.measure_offset_button = QtWidgets.QPushButton("Measure offset")
        self.measure_offset_button.setToolTip(
            "Takes 50 readings of a blank (no chlorophyll) with the Ambit light off "
            "and fills in their mean S."
        )
        self.baseline_button = QtWidgets.QPushButton(
            "Calculate offset from baseline CSV"
        )
        self.protocol_preview = QtWidgets.QPlainTextEdit()
        self.protocol_preview.setReadOnly(True)
        self.protocol_preview.setMaximumHeight(150)
        self.protocol_preview.setPlaceholderText(
            "Load a protocol to preview its steps and duration."
        )
        self.light_log = QtWidgets.QPlainTextEdit()
        self.light_log.setReadOnly(True)
        self.light_log.setMaximumHeight(110)
        self.light_log.setVisible(False)
        self.show_uncorrected = QtWidgets.QCheckBox("Show uncorrected S / R")
        self.notebook_export = QtWidgets.QCheckBox("Save notebook-compatible CSV")
        self.notebook_export.setToolTip(
            "Save an additional <CSV filename>.notebook.csv after the run."
        )
        self.plot_on_p = QtWidgets.QCheckBox("Update graph only at P steps")
        self.plot_on_p.setToolTip(
            "The graph stays empty until a P step; protocols without P do not update it."
        )
        self.start_button = QtWidgets.QPushButton("Connect and start")
        self.stop_button = QtWidgets.QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.status = QtWidgets.QLabel(
            "External LED exposure is not automatically limited; verify safe settings for your hardware."
        )
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.plot = pg.PlotWidget()
        self.plot.setLabel("left", "Signal / reference")
        self.plot.setLabel("bottom", "Ambit time (s)")
        self.plot.addLegend()
        self.curve = self.plot.plot(pen=pg.mkPen("y"), name="(S - offset) / R")
        self.raw_curve = self.plot.plot(pen=pg.mkPen("c"), name="S / R")
        self.raw_curve.setVisible(False)

        form = QtWidgets.QFormLayout()
        port_row = QtWidgets.QHBoxLayout()
        port_row.addWidget(self.ports, 1)
        port_row.addWidget(self.refresh_button)
        form.addRow("Ambit serial port", port_row)
        pulser_row = QtWidgets.QHBoxLayout()
        pulser_row.addWidget(self.pulser_ports, 1)
        pulser_row.addWidget(self.light_test_button)
        form.addRow("External pulser port", pulser_row)
        form.addRow("Protocol", self.protocol_label)
        form.addRow("Built-in protocol", self.builtin_protocols)
        form.addRow("", self.load_button)
        offset_row = QtWidgets.QHBoxLayout()
        offset_row.addWidget(self.offset, 1)
        offset_row.addWidget(self.measure_offset_button)
        form.addRow("Signal offset", offset_row)
        form.addRow("", self.baseline_button)
        form.addRow("", self.notebook_export)
        form.addRow("", self.plot_on_p)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.protocol_preview)
        layout.addWidget(self.light_log)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        layout.addWidget(self.show_uncorrected)
        layout.addWidget(self.plot)
        self.refresh_button.clicked.connect(self.refresh_ports)
        self.light_test_button.clicked.connect(self.test_lights)
        self.builtin_protocols.activated.connect(self.load_builtin)
        self.load_button.clicked.connect(self.load)
        self.baseline_button.clicked.connect(self.calculate_baseline)
        self.measure_offset_button.clicked.connect(self.measure_offset)
        self.offset.textEdited.connect(self._offset_typed)
        self.show_uncorrected.toggled.connect(self.raw_curve.setVisible)
        self.start_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.stop)
        self.refresh_ports()

    @property
    def _config_widgets(self):
        return (
            self.ports,
            self.pulser_ports,
            self.refresh_button,
            self.light_test_button,
            self.builtin_protocols,
            self.load_button,
            self.offset,
            self.measure_offset_button,
            self.baseline_button,
            self.notebook_export,
            self.plot_on_p,
            self.start_button,
        )

    def refresh_ports(self):
        # List each device once, labeled with its role and USB serial number.
        # Preselect, in order: the current choice if still listed, the device last used (found
        # by serial number, so a renumbered COM port still matches), or the
        # only device with the expected USB ID. A current choice that is some
        # other device gives way to one of the last two.
        infos = {}
        for info in self.comports():
            infos.setdefault(info.device, info)
        serials = {
            getattr(info, "serial_number", None): path for path, info in infos.items()
        }
        for combo, role in ((self.ports, "ambit"), (self.pulser_ports, "pulser")):
            current = selected_port(combo)
            combo.clear()
            for path, info in infos.items():
                combo.addItem(port_label(info), path)
            remembered = (
                serials.get(self.remembered_serials.get(role))
                if self.remembered_serials.get(role)
                else None
            )
            matches = [path for path, info in infos.items() if port_role(info) == role]
            # A typed port that is not listed is kept only when nothing else fits.
            listed = current if current in infos else None
            if (
                listed
                and port_role(infos[listed]) != role
                and (remembered or len(matches) == 1)
            ):
                listed = None
            choice = (
                listed
                or remembered
                or (matches[0] if len(matches) == 1 else None)
                or current
            )
            index = combo.findData(choice) if choice else -1
            if index >= 0:
                combo.setCurrentIndex(index)
            elif choice:
                combo.setEditText(choice)
            else:
                combo.setCurrentIndex(-1)

    def _listed_ports(self):
        infos = {}
        for info in self.comports():
            infos.setdefault(info.device, info)
        return infos

    def _confirm_port(self, port, role):
        """Ask before using a port whose USB ID is not the expected device's.

        Each answer holds until the dialog closes, so a device the app does
        not recognize asks once, not before every run.
        """
        warning = port_warning(port, role, self._listed_ports())
        if warning is None or (role, port) in self.confirmed_ports:
            return True
        answer = QtWidgets.QMessageBox.question(
            self,
            f"Not the {ROLE_NAMES[role]}?",
            f"{warning}\n\nUse {port} anyway?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return False
        self.confirmed_ports.add((role, port))
        return True

    def _remember(self, role, path):
        for info in self.comports():
            if info.device == path and getattr(info, "serial_number", None):
                self.remembered_serials[role] = info.serial_number

    def load(self):
        # Keep the previous protocol if the dialog is cancelled or the new file
        # fails validation; show the user the reason for a failed load.
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load Ambit protocol", self.protocol_folder, "JSON files (*.json)"
        )
        if not path:
            return
        self.protocol_folder = os.path.dirname(os.path.abspath(path))
        try:
            protocol = load_protocol(path)
            self.set_protocol(protocol, os.path.abspath(path))
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Invalid protocol", str(exc))
            return
        self.builtin_index = 0
        self.builtin_protocols.setCurrentIndex(0)

    def load_builtin(self, index):
        # On a failed load the combo goes back to the protocol still in use.
        path = self.builtin_protocols.itemData(index)
        if not path:
            self.builtin_protocols.setCurrentIndex(self.builtin_index)
            return
        name = self.builtin_protocols.itemText(index)
        try:
            protocol = load_protocol(path)
            self.set_protocol(protocol, f"{name} (built-in)")
        except (OSError, ValueError) as exc:
            self.builtin_protocols.setCurrentIndex(self.builtin_index)
            QtWidgets.QMessageBox.critical(
                self, "Invalid protocol", f"Built-in protocol {name}: {exc}"
            )
            return
        self.builtin_index = index

    def set_protocol(self, protocol, label):
        preview = describe_protocol(protocol)
        self.protocol = protocol
        self.protocol_label.setText(label)
        self.protocol_preview.setPlainText(preview)

    def calculate_baseline(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Select a baseline CSV", "", "CSV files (*.csv)"
        )
        if not path:
            return
        try:
            mean, count = baseline_mean(path)
        except (OSError, ValueError, OverflowError, csv.Error) as exc:
            QtWidgets.QMessageBox.critical(self, "Invalid baseline", str(exc))
            return
        answer = QtWidgets.QMessageBox.question(
            self,
            "Apply baseline offset",
            f"Mean S: {mean:.12g} from {count} measurements.\n"
            "Confirm this file follows your lab's baseline procedure. Apply this offset?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer == QtWidgets.QMessageBox.Yes:
            self.offset.setText(repr(mean))
            self.offset_source = {
                "type": "baseline_csv",
                "csv": path,
                "readings": count,
            }

    def _offset_typed(self, _text):
        self.offset_source = {"type": "entered"}

    def ask_for_blank(self):
        answer = QtWidgets.QMessageBox.question(
            self,
            "Measure offset",
            "Put the blank (no chlorophyll) in front of the Ambit, then click OK.\n\n"
            "The Ambit takes 50 readings over about 5 s with its light off.",
            QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel,
            QtWidgets.QMessageBox.Ok,
        )
        return answer == QtWidgets.QMessageBox.Ok

    def measure_offset(self):
        if self.thread is not None:
            return
        port = selected_port(self.ports)
        if not port:
            QtWidgets.QMessageBox.warning(self, "Ambit", "Select the Ambit port first.")
            return
        if not self._confirm_port(port, "ambit"):
            return
        if not self.ask_for_blank():
            return
        self._remember("ambit", port)
        path = os.path.join(
            self._default_folder(), f"ambit_offset_{datetime.now():%Y%m%d-%H%M%S}.csv"
        )
        self._clear_plot()
        worker = OffsetWorker(
            port,
            path,
            self.open_port,
            self.clock,
            port_devices={"ambit": port_identity(port, self._listed_ports())},
        )
        worker.measurement.connect(self.add_measurement)
        worker.measured.connect(self._apply_measured_offset)
        # "Update graph only at P steps" would otherwise leave the plot empty.
        worker.finished.connect(self.refresh_plot)
        worker.result.connect(self.show_result)
        self._run_in_thread(worker)
        self.status.setText(
            f"Measuring the offset on {port} (50 readings, about 5 s)..."
        )

    def _apply_measured_offset(self, text, source):
        # The signal is queued, so a stop can land between its emit and here.
        worker = self.sender()
        if worker is not None and worker.stopped.is_set():
            return
        self.offset.setText(text)
        self.offset_source = source

    def _default_folder(self):
        if self.output_path:
            return os.path.dirname(self.output_path)
        return os.path.expanduser("~")

    def start(self):
        # Do not start a second worker while one is already running. A port,
        # validated protocol, finite baseline offset, and output path are needed.
        if self.thread is not None:
            return
        port = selected_port(self.ports)
        if not port or self.protocol is None:
            QtWidgets.QMessageBox.warning(
                self, "Ambit", "Select a port and load a protocol."
            )
            return
        pulser_port = selected_port(self.pulser_ports)
        if any(step[0] == "A" for step in self.protocol) and not pulser_port:
            QtWidgets.QMessageBox.warning(
                self, "Ambit", "Select an external pulser port for LED commands."
            )
            return
        if pulser_port and pulser_port.casefold() == port.casefold():
            QtWidgets.QMessageBox.warning(
                self, "Ambit", "Ambit and pulser must use different ports."
            )
            return
        try:
            offset = float(self.offset.text())
        except ValueError:
            QtWidgets.QMessageBox.warning(
                self, "Ambit", "Enter a numerical signal offset."
            )
            return
        if not math.isfinite(offset):
            QtWidgets.QMessageBox.warning(
                self, "Ambit", "The signal offset must be finite."
            )
            return
        if not self._confirm_port(port, "ambit"):
            return
        uses_pulser = any(step[0] == "A" for step in self.protocol)
        if uses_pulser and not self._confirm_port(pulser_port, "pulser"):
            return
        default = os.path.join(
            self._default_folder(), f"ambit_{datetime.now():%Y%m%d-%H%M%S}.csv"
        )
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Ambit CSV", default, "CSV files (*.csv)"
        )
        if not path:
            return
        path = os.path.abspath(path)
        # Module 2 watches its acquisition folder for mass-spec files; placing
        # the differently formatted Ambit CSV there would confuse that reader.
        folder = self.parent().folder_path
        if folder and os.path.normcase(
            os.path.realpath(os.path.dirname(path))
        ) == os.path.normcase(os.path.realpath(folder)):
            QtWidgets.QMessageBox.warning(
                self, "Ambit", "Save outside the mass-spectrometer acquisition folder."
            )
            return
        self._remember("ambit", port)
        if pulser_port:
            self._remember("pulser", pulser_port)
        self.output_path = path
        self._clear_plot()
        infos = self._listed_ports()
        port_devices = {
            "ambit": port_identity(port, infos),
            "pulser": port_identity(pulser_port, infos) if uses_pulser else None,
        }
        worker = AmbitWorker(
            port,
            self.protocol,
            offset,
            path,
            pulser_port or None,
            self.notebook_export.isChecked(),
            self.plot_on_p.isChecked(),
            open_port=self.open_port,
            clock=self.clock,
            offset_source=self.offset_source,
            port_devices=port_devices,
        )
        worker.measurement.connect(self.add_measurement)
        worker.uncorrected.connect(self.add_uncorrected)
        worker.plot_step.connect(self.refresh_plot)
        worker.result.connect(self.show_result)
        self._run_in_thread(worker)
        self.status.setText("Connecting and running protocol...")

    def _clear_plot(self):
        self.x_values.clear()
        self.y_values.clear()
        self.raw_x_values.clear()
        self.raw_y_values.clear()
        self.curve.setData([], [])
        self.raw_curve.setData([], [])

    def _run_in_thread(self, worker):
        # The thread has no Qt parent: it is owned by this dialog, or by
        # `_unfinished` if the dialog gives up waiting for it.
        thread = QtCore.QThread()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda: self._thread_finished(thread, worker))
        self.thread = thread
        self.worker = worker
        for widget in self._config_widgets:
            widget.setEnabled(False)
        self.stop_button.setEnabled(True)
        thread.start()

    def test_lights(self):
        if self.thread is not None:
            return
        pulser_port = selected_port(self.pulser_ports)
        if not pulser_port:
            QtWidgets.QMessageBox.warning(
                self, "Ambit", "Select the external pulser port first."
            )
            return
        if not self._confirm_port(pulser_port, "pulser"):
            return
        self._remember("pulser", pulser_port)
        transcript = os.path.join(
            self._default_folder(),
            f"ambit_light_test_{datetime.now():%Y%m%d-%H%M%S}.serial.jsonl",
        )
        self.light_log.clear()
        self.light_log.setVisible(True)
        worker = LightTestWorker(
            pulser_port,
            transcript,
            self.open_port,
            self.clock,
            port_device=port_identity(pulser_port, self._listed_ports()),
        )
        worker.line.connect(self.light_log.appendPlainText)
        worker.result.connect(self.show_result)
        self._run_in_thread(worker)
        self.status.setText(f"Testing the external lights on {pulser_port}...")

    def add_measurement(self, x, y):
        # x is instrument time in seconds; y is (S - offset) / R.
        self.x_values.append(x)
        self.y_values.append(y)
        if not self.plot_on_p.isChecked():
            self.curve.setData(self.x_values, self.y_values)

    def add_uncorrected(self, x, y):
        self.raw_x_values.append(x)
        self.raw_y_values.append(y)
        if not self.plot_on_p.isChecked():
            self.raw_curve.setData(self.raw_x_values, self.raw_y_values)

    def refresh_plot(self):
        self.curve.setData(self.x_values, self.y_values)
        self.raw_curve.setData(self.raw_x_values, self.raw_y_values)

    def uses_output_folder(self, folder):
        # The main window also uses this check when selecting an acquisition
        # folder after an Ambit output path has already been chosen.
        return self.output_path is not None and os.path.normcase(
            os.path.realpath(os.path.dirname(self.output_path))
        ) == os.path.normcase(os.path.realpath(folder))

    def show_result(self, message, is_error):
        # Avoid opening an error dialog while the main window is closing.
        self.status.setText(message)
        if (
            is_error
            and not getattr(self.parent(), "_closing", False)
            and self.isVisible()
        ):
            QtWidgets.QMessageBox.critical(self, "Ambit error", message)

    def is_running(self):
        return self.thread is not None

    def stop(self):
        if self.worker is not None:
            self.worker.stopped.set()
            self.status.setText("Stopping...")
            self.stop_button.setEnabled(False)

    def ask_stop(self):
        answer = QtWidgets.QMessageBox.question(
            self,
            "Ambit run in progress",
            "Stop the run and save?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        return answer == QtWidgets.QMessageBox.Yes

    def stop_and_wait(self, limit_ms=CLOSE_LIMIT_MS):
        """Stop and wait for the worker in a local event loop, so the window stays responsive."""
        thread, worker = self.thread, self.worker
        if thread is None:
            return True
        self.stop()
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        thread.finished.connect(loop.quit)
        timer.start(limit_ms)
        if thread.isRunning():
            loop.exec_()
        timer.stop()
        if thread.isRunning():
            _unfinished.append((thread, worker))
            self.thread = self.worker = None
            return False
        return True

    def confirm_stop_for_close(self):
        """True when the window may close: nothing is running, or the user chose to stop it."""
        if not self.is_running():
            return True
        if not self.ask_stop():
            return False
        self.stop_and_wait()
        return True

    def _thread_finished(self, thread, worker):
        if (thread, worker) in _unfinished:
            _unfinished.remove((thread, worker))
        thread.deleteLater()
        worker.deleteLater()
        # After a close timeout let go of a stuck thread, the dialog stays
        # locked until that thread ends, then returns to idle.
        if self.thread is not None and self.thread is not thread:
            return
        self.worker = None
        self.thread = None
        for widget in self._config_widgets:
            widget.setEnabled(True)
        self.stop_button.setEnabled(False)

    def reject(self):
        # Esc ends here without a closeEvent; it must not hide a running dialog.
        if self.confirm_stop_for_close():
            super().reject()

    def closeEvent(self, event):
        if self.confirm_stop_for_close():
            super().closeEvent(event)
        else:
            event.ignore()
