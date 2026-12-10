import csv
import dataclasses
import json
import math
import os
import statistics
import sys
import traceback
from datetime import UTC, datetime

from Code.Module_Main_1_3.Application.mainUI.ambit_protocol import Measurement, classify
from Code.Module_Main_1_3.Application.mainUI.ambit_session import (
    AmbitSession,
    Cancelled,
    DeviceError,
    Missed,
    MonotonicClock,
    PulserSession,
    RunEnded,
    Transcript,
    open_or_explain,
    open_serial,
)

PULSER_CHANNELS = {"B": 2, "R": 4}
CSV_COLUMNS = [
    "timestamp_utc",
    "T_ms",
    "S",
    "R",
    "F",
    "B",
    "offset",
    "fluorescence",
    "raw_response",
    "ACT",
    "Blue",
    "Red",
    "flags",
]
NOTEBOOK_COLUMNS = ["T", "S", "R", "F", "B", "ACT", "Blue", "Red"]
# The notebook's offset protocol (cell 8, protocols/signal_offset_protocol.json):
# 50 readings 0.1 s apart with the Ambit light off, taken on a blank.
OFFSET_PROTOCOL = [["M", 50, 0.1, 0]]


# A protocol is data in a JSON file, not executable Python. Reject malformed or
# unsupported steps before returning it to the UI.
def load_protocol(path):
    with open(path, encoding="utf-8") as file:
        protocol = json.load(file)
    validate_protocol(protocol)
    return protocol


def _validate_intensity(channel, intensity):
    maximum = 255 if channel == "Ambit" else 4094
    if type(intensity) is not int or not 0 <= intensity <= maximum:
        raise ValueError(f"{channel} intensity must be an integer from 0 to {maximum}.")


# Validate every step before opening the device. Supported forms are:
#   ["M", count, interval_seconds, ambit_actinic]
#   ["W", seconds]
#   ["P"]  (accepted for notebook compatibility; the UI plots continuously)
#   ["A", channel, intensity]  (external LED control; "B"=blue, "R"=red)
def validate_protocol(protocol):
    if not isinstance(protocol, list) or not protocol:
        raise ValueError("The protocol must be a non-empty JSON list.")
    cumulative_time = 0
    for index, step in enumerate(protocol, 1):
        if not isinstance(step, list) or not step:
            raise ValueError(f"Protocol step {index} must be a non-empty list.")
        command = step[0]
        duration = 0
        if command == "M" and len(step) == 4:
            count, interval, actinic = step[1:]
            if type(count) is not int or count < 1:
                raise ValueError(
                    f"Step {index}: measurement count must be a positive integer."
                )
            if (
                type(interval) not in (int, float)
                or not math.isfinite(interval)
                or interval <= 0
            ):
                raise ValueError(
                    f"Step {index}: interval must be a positive finite number."
                )
            _validate_intensity("Ambit", actinic)
            duration = count * interval
        elif command == "W" and len(step) == 2:
            duration = step[1]
            if (
                type(duration) not in (int, float)
                or not math.isfinite(duration)
                or duration < 0
            ):
                raise ValueError(
                    f"Step {index}: wait must be a non-negative finite number."
                )
        elif command == "P" and len(step) == 1:
            pass
        elif command == "A" and len(step) == 3:
            channel, intensity = step[1], step[2]
            if not isinstance(channel, str) or channel not in PULSER_CHANNELS:
                raise ValueError(f"Step {index}: external LED channel must be B or R.")
            _validate_intensity(channel, intensity)
        else:
            raise ValueError(f"Step {index}: invalid or unsupported command.")
        cumulative_time += duration
        if not math.isfinite(cumulative_time):
            raise ValueError(f"Step {index}: protocol duration is too large.")


def describe_protocol(protocol):
    validate_protocol(protocol)
    elapsed = 0.0
    pulser_used = any(step[0] == "A" for step in protocol)
    ambit = 0
    blue = red = 0 if pulser_used else "unknown"
    lines = []
    for index, step in enumerate(protocol, 1):
        if step[0] == "M":
            ambit = step[3]
            duration = step[1] * step[2]
            action = f"Measure {step[1]} points at {step[2]} s intervals"
        elif step[0] == "W":
            duration = step[1]
            action = f"Wait {duration} s"
        elif step[0] == "A":
            duration = 0
            if step[1] == "B":
                blue = step[2]
            else:
                red = step[2]
            action = f"Set {step[1]} light to {step[2]}"
        else:
            duration = 0
            action = "Plot update (when P-step plotting is enabled)"
        lines.append(
            f"{index}. {elapsed:g} s: {action} [Ambit={ambit}, Blue={blue}, Red={red}]"
        )
        elapsed += duration
    lines.append(
        f"Estimated duration: at least {elapsed:g} s (excludes communication and other delays)."
    )
    lines.append(
        "Exposure warning: verify safe light intensities, durations, and cooldowns "
        "with the instrument owner. No exposure limits are enforced."
    )
    return "\n".join(lines)


def baseline_values(path):
    """The S of every recorded reading in a baseline CSV; missed triggers have none."""
    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None or "S" not in reader.fieldnames:
            raise ValueError("Baseline CSV must contain an S column.")
        values = []
        for line, row in enumerate(reader, 2):
            if "missed" in (row.get("flags") or "").split(";"):
                continue
            try:
                value = float(row["S"])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid S value on CSV line {line}.") from exc
            if not math.isfinite(value):
                raise ValueError(f"Non-finite S value on CSV line {line}.")
            values.append(value)
    return values


def baseline_mean(path):
    values = baseline_values(path)
    if not values:
        raise ValueError("Baseline CSV contains no measurements.")
    mean = statistics.fmean(values)
    if not math.isfinite(mean):
        raise ValueError("Baseline mean is not finite.")
    return mean, len(values)


def family_paths(output_path):
    """The CSV and its sidecar files. Replacing the CSV replaces all of them."""
    output_path = str(output_path)
    return {
        "csv": output_path,
        "metadata": output_path + ".metadata.json",
        "transcript": output_path + ".serial.jsonl",
        "notebook": output_path + ".notebook.csv",
    }


def _utc_now():
    return datetime.now(UTC).isoformat()


def _write_metadata(path, metadata):
    # Write a temporary file and swap it in, so a failed write leaves the
    # previous valid record in place.
    temporary = path + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(metadata, file, indent=2, allow_nan=False)
            file.write("\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def _describe_file_error(exc):
    name = exc.filename or "an output file"
    return (
        f"Could not write {name}: {exc.strerror or exc}. If it is open in another program "
        "such as Excel, close it and try again."
    )


@dataclasses.dataclass
class RunOutcome:
    status: str  # completed, stopped_by_user, device_ended or failed
    reason: str | None
    message: str
    is_error: bool
    metadata: dict


class _Rows:
    """Writes one CSV row per trigger and flushes it, so a crash keeps every row."""

    def __init__(self, file, offset):
        self.file = file
        self.offset = offset
        self.writer = csv.writer(file)
        self.counts = {"rows": 0, "flagged": 0, "missed": 0, "late": 0}
        self.writer.writerow(CSV_COLUMNS)
        file.flush()

    def _write(self, row):
        self.writer.writerow(row)
        self.file.flush()
        self.counts["rows"] += 1

    def reading(self, reading, lights):
        m = reading.measurement
        fluorescence = None if m.r == 0 else (m.s - self.offset) / m.r
        self._write(
            [
                _utc_now(),
                m.t_ms,
                m.s,
                m.r,
                "" if m.f is None else m.f,
                "" if m.b is None else m.b,
                self.offset,
                "" if fluorescence is None else fluorescence,
                m.raw,
                lights["ACT"],
                _cell(lights["B"]),
                _cell(lights["R"]),
                ";".join(reading.flags),
            ]
        )
        if reading.flags:
            self.counts["flagged"] += 1
        if "late" in reading.flags:
            self.counts["late"] += 1
        return fluorescence

    def missed(self, lights):
        self._write(
            [
                _utc_now(),
                "",
                "",
                "",
                "",
                "",
                self.offset,
                "",
                "",
                lights["ACT"],
                _cell(lights["B"]),
                _cell(lights["R"]),
                "missed",
            ]
        )
        self.counts["missed"] += 1


def _cell(value):
    return "" if value is None else value


def _export_notebook_csv(data_path, notebook_path):
    # The notebook's column layout. Missed triggers are left out, as the
    # notebook leaves out a failed trigger.
    records = []
    with open(data_path, newline="", encoding="utf-8") as data_file:
        for row in csv.DictReader(data_file):
            if "missed" in row.get("flags", "").split(";"):
                continue
            measurement = classify(row.get("raw_response") or "")
            if not isinstance(measurement, Measurement):
                continue
            values = measurement.as_notebook_values()
            for key in ("ACT", "Blue", "Red"):
                values[key] = int(row[key]) if row.get(key) else ""
            records.append(values)
    columns = [
        key for key in NOTEBOOK_COLUMNS if any(key in record for record in records)
    ]
    with open(notebook_path, "w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, columns or NOTEBOOK_COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(records)


def _execute(
    protocol,
    ambit,
    pulser,
    rows,
    clock,
    lights,
    on_measurement,
    on_uncorrected,
    on_plot_step,
):
    for step in protocol:
        # Notice a device that ended the run before acting on the next step.
        ended = ambit.check()
        if ended is not None:
            return ended
        if step[0] == "W":
            ended = ambit.wait(step[1])
            if ended is not None:
                return ended
        elif step[0] == "P":
            if on_plot_step is not None:
                on_plot_step()
        elif step[0] == "A":
            channel, intensity = step[1:]
            hardware_channel = PULSER_CHANNELS[channel]
            if intensity:
                pulser.command(f"DAC,{hardware_channel},{intensity},")
                pulser.command(f"LED_ON,{hardware_channel},")
            else:
                pulser.command(f"LED_OFF,{hardware_channel},")
            lights[channel] = intensity
        elif step[0] == "M":
            count, interval, actinic = step[1:]
            ambit.set_actinic(actinic)
            lights["ACT"] = actinic
            for _ in range(count):
                result = ambit.trigger()
                if isinstance(result, RunEnded):
                    return result
                if isinstance(result, Missed):
                    rows.missed(lights)
                else:
                    fluorescence = rows.reading(result, lights)
                    m = result.measurement
                    if fluorescence is not None:
                        on_measurement(m.t_ms / 1000, fluorescence)
                        if on_uncorrected is not None:
                            on_uncorrected(m.t_ms / 1000, m.s / m.r)
                # The schedule is a lower bound: a slow reply delays the next G.
                remaining = interval - (clock.now() - result.sent_at)
                if remaining > 0:
                    ended = ambit.wait(remaining)
                    if ended is not None:
                        return ended
    return ambit.check()


# Execute a validated protocol on a worker thread. `stopped` is the one
# cancellation event; every read checks it. `on_measurement` receives Ambit
# time in seconds and fluorescence after each row is written. `clock` and
# `open_port` are the test seams: production uses time.monotonic and pyserial.
def run_protocol(
    port,
    protocol,
    offset,
    output_path,
    stopped,
    on_measurement,
    pulser_port=None,
    on_uncorrected=None,
    notebook_export=False,
    on_plot_step=None,
    clock=None,
    open_port=None,
    offset_source=None,
    port_devices=None,
):
    if not math.isfinite(offset):
        raise ValueError("Offset must be a finite number.")
    validate_protocol(protocol)
    uses_pulser = any(step[0] == "A" for step in protocol)
    if uses_pulser and not pulser_port:
        raise ValueError("A pulser serial port is required for external LED commands.")
    if pulser_port and pulser_port.casefold() == port.casefold():
        raise ValueError("Ambit and pulser must use different serial ports.")
    clock = clock or MonotonicClock()
    open_port = open_port or open_serial
    paths = family_paths(output_path)
    metadata = {
        "run_started_utc": _utc_now(),
        "status": "running",
        "protocol": protocol,
        "offset": offset,
        "offset_source": offset_source or {"type": "entered"},
        "ambit_port": port,
        "pulser_port": pulser_port if uses_pulser else None,
        # What the computer listed on each port when the run started.
        "port_devices": port_devices,
        "notebook_csv": notebook_export,
        "plot_on_p": on_plot_step is not None,
        "transcript": os.path.basename(paths["transcript"]),
        "firmware": None,
    }
    status, reason, cause = "completed", None, None
    problems = []
    output = transcript = ambit = pulser = rows = None
    lights = {"ACT": 0, "B": None, "R": None}
    try:
        # The user confirmed replacing the CSV, so every sidecar of the old
        # run goes too; a notebook CSV this run does not write is deleted.
        output = open(paths["csv"], "w", newline="", encoding="utf-8")  # noqa: SIM115
        if not notebook_export and os.path.lexists(paths["notebook"]):
            os.remove(paths["notebook"])
        _write_metadata(paths["metadata"], metadata)
        transcript = Transcript(paths["transcript"], clock)
        rows = _Rows(output, offset)
        if stopped.is_set():
            raise Cancelled()
        # Every start assumes the last run died badly: LEDs off first, then
        # end any Ambit run still in progress (startup phase 1).
        if uses_pulser:
            pulser = PulserSession(open_port, pulser_port, clock, transcript, stopped)
            pulser.start()
            lights.update(B=0, R=0)
        ambit = AmbitSession(
            open_or_explain(open_port, port, "ambit", "Ambit"),
            clock,
            transcript,
            port,
            stopped,
        )
        ambit.start()
        ended = _execute(
            protocol,
            ambit,
            pulser,
            rows,
            clock,
            lights,
            on_measurement,
            on_uncorrected,
            on_plot_step,
        )
        if ended is not None:
            status, reason, cause = "device_ended", ended.reason, ended.message
    except Cancelled:
        status, reason = "stopped_by_user", "user"
    except DeviceError as exc:
        started = ambit is not None and ambit.run_started
        status, reason, cause = (
            ("device_ended" if started else "failed"),
            exc.reason,
            str(exc),
        )
    except OSError as exc:
        status, reason, cause = "failed", "file_write_failed", _describe_file_error(exc)
    except Exception as exc:  # noqa: BLE001 - the devices must still be stopped and the run recorded
        traceback.print_exc(file=sys.stderr)
        status, reason, cause = "failed", "internal_error", f"Unexpected error: {exc}"
    finally:
        # Each cleanup step runs even if an earlier one failed. The LEDs go
        # off before any port closes: closing a USB serial port can take
        # seconds, and an app that is quitting may not wait that long.
        if pulser is not None:
            problems += pulser.lights_off()
        if ambit is not None:
            # Recorded even when startup failed after hello, for diagnosis.
            if ambit.firmware is not None:
                metadata.update(
                    firmware=ambit.firmware.version, hello_reply=ambit.firmware.hello
                )
            problems += ambit.stop()
        if pulser is not None:
            problems += pulser.close_port()
        if output is not None:
            try:
                output.close()
            except OSError as exc:
                problems.append(_describe_file_error(exc))
        if transcript is not None:
            transcript.close()
            if transcript.error is not None:
                problems.append(
                    f"The serial transcript could not be written ({transcript.error})."
                )
        if notebook_export and rows is not None:
            try:
                _export_notebook_csv(paths["csv"], paths["notebook"])
            except (OSError, csv.Error, UnicodeError, ValueError) as exc:
                problems.append(f"The notebook CSV could not be written ({exc}).")
        counts = (
            rows.counts
            if rows is not None
            else {"rows": 0, "flagged": 0, "missed": 0, "late": 0}
        )
        metadata.update(counts)
        metadata.update(
            status=status,
            end_reason=reason,
            run_ended_utc=_utc_now(),
            problems=list(problems),
        )
        # A CSV that could not be opened (say, open in Excel) still holds the
        # previous run, so its metadata must keep describing that run.
        if output is not None:
            try:
                _write_metadata(paths["metadata"], metadata)
            except (OSError, ValueError) as exc:
                problems.append(
                    f"The metadata file could not be updated ({exc}); it may still say 'running'."
                )
    return RunOutcome(
        status,
        reason,
        _summary(status, cause, problems, counts, paths, notebook_export),
        status not in ("completed", "stopped_by_user") or bool(problems),
        metadata,
    )


def _summary(status, cause, problems, counts, paths, notebook_export):
    saved = f"{counts['rows']} readings saved to {paths['csv']}"
    details = [
        f"{counts[key]} {key}" for key in ("flagged", "late", "missed") if counts[key]
    ]
    if details:
        saved += f" ({', '.join(details)})"
    if status == "completed":
        parts = [f"Completed. {saved}."]
    elif status == "stopped_by_user":
        parts = [f"Stopped. {saved}."]
    else:
        parts = [cause, f"{saved}."]
    if notebook_export and status != "failed":
        parts.append(f"Notebook CSV: {paths['notebook']}")
    if problems:
        parts.append("Also: " + " ".join(problems))
    return "\n".join(part for part in parts if part)


@dataclasses.dataclass
class OffsetOutcome:
    offset: float | None  # the value the offset field gets, or None to leave it
    message: str
    is_error: bool
    source: dict | None = None  # what the next run records as `offset_source`


def measure_offset(
    port,
    output_path,
    stopped,
    on_measurement=None,
    clock=None,
    open_port=None,
    port_devices=None,
):
    """Run the offset protocol on a blank and average the S it recorded.

    It runs as a normal run with offset 0, so a device warning, a missed
    trigger, a stop or a closed window is handled as in any run.
    """
    outcome = run_protocol(
        port,
        OFFSET_PROTOCOL,
        0.0,
        output_path,
        stopped,
        on_measurement or (lambda _t, _f: None),
        clock=clock,
        open_port=open_port,
        offset_source={"type": "none", "reason": "offset measurement"},
        port_devices=port_devices,
    )
    if outcome.status != "completed":
        return OffsetOutcome(
            None, f"No offset measured.\n{outcome.message}", outcome.is_error
        )
    try:
        values = baseline_values(output_path)
    except (OSError, ValueError, csv.Error) as exc:
        return OffsetOutcome(
            None, f"No offset measured: could not read {output_path} ({exc}).", True
        )
    if not values:
        return OffsetOutcome(
            None, "No offset measured: the Ambit recorded no readings.", True
        )
    offset = round(statistics.fmean(values), 2)
    result = {
        "offset": offset,
        "readings": len(values),
        "missed": outcome.metadata.get("missed", 0),
        "std": statistics.stdev(values) if len(values) > 1 else 0.0,
        "min": min(values),
        "max": max(values),
    }
    missed = f", {result['missed']} missed" if result["missed"] else ""
    message = (
        f"Offset {offset:.2f} from {result['readings']} readings (standard deviation "
        f"{result['std']:.1f}, range {result['min']:g} to {result['max']:g}{missed}). "
        f"Saved to {output_path}."
    )
    is_error = outcome.is_error
    try:
        _write_metadata(
            family_paths(output_path)["metadata"],
            {**outcome.metadata, "offset_result": result},
        )
    except (OSError, ValueError) as exc:
        message += f"\nThe offset was not added to the metadata file ({exc})."
        is_error = True
    if outcome.is_error:
        message += f"\n{outcome.message}"
    source = {
        "type": "measured",
        "csv": output_path,
        "readings": result["readings"],
        "std": result["std"],
    }
    return OffsetOutcome(offset, message, is_error, source)
