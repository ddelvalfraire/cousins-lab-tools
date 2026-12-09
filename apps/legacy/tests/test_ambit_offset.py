"""Measuring the signal offset on the simulated Ambit (spec QA scenarios Q36 to Q42)."""

import csv
import json
import statistics
from pathlib import Path

import pytest
from ambit_bench import AMBIT_PORT, Bench

from Code.Module_Main_1_3.Application.mainUI import ambit_controller
from tools.ambit_sim import AmbitFaults

PROTOCOLS = (
    Path(__file__).resolve().parents[1] / "Code/Module_Main_1_3/Application/protocols"
)


def measure(bench):
    return ambit_controller.measure_offset(
        AMBIT_PORT,
        bench.paths["csv"],
        bench.stopped,
        clock=bench.clock,
        open_port=bench.ports.open_port,
    )


def blank_bench(tmp_path, faults=None):
    bench = Bench(tmp_path, faults)
    bench.ambit.sample = "blank"
    return bench


def test_offset_protocol_is_the_notebook_protocol_file():
    with open(PROTOCOLS / "signal_offset_protocol.json", encoding="utf-8") as file:
        assert ambit_controller.OFFSET_PROTOCOL == json.load(file)


def test_q36_offset_is_the_mean_s_the_ambit_printed(tmp_path):
    bench = blank_bench(tmp_path)
    outcome = measure(bench)

    printed = bench.ambit.signals
    assert len(printed) == 50
    assert not outcome.is_error, outcome.message
    assert outcome.offset == round(statistics.fmean(printed), 2)
    assert 780 < outcome.offset < 850, "a blank reads the dark signal"
    assert outcome.message.startswith(
        f"Offset {outcome.offset:.2f} from 50 readings (standard deviation "
    )
    assert bench.paths["csv"] in outcome.message
    assert [float(row["S"]) for row in bench.rows()] == printed

    metadata = bench.metadata()
    assert metadata["status"] == "completed"
    assert metadata["protocol"] == ambit_controller.OFFSET_PROTOCOL
    assert metadata["offset"] == 0.0
    assert metadata["offset_result"] == {
        "offset": outcome.offset,
        "readings": 50,
        "missed": 0,
        "std": statistics.stdev(printed),
        "min": min(printed),
        "max": max(printed),
    }
    assert outcome.source == {
        "type": "measured",
        "csv": bench.paths["csv"],
        "readings": 50,
        "std": statistics.stdev(printed),
    }
    assert bench.events("hello"), "the transcript records the session"


def test_q36_offset_run_never_opens_the_pulser(tmp_path):
    bench = Bench(tmp_path, with_pulser=True)
    bench.ambit.sample = "blank"
    outcome = measure(bench)
    assert outcome.offset is not None, outcome.message
    assert {handle.port for handle in bench.ports.handles} == {AMBIT_PORT}


def test_q38_device_error_leaves_no_offset_and_keeps_the_rows(tmp_path):
    bench = blank_bench(tmp_path, AmbitFaults(short_read_at=10))
    outcome = measure(bench)
    assert outcome.offset is None and outcome.source is None
    assert outcome.is_error
    assert outcome.message.startswith("No offset measured.")
    assert "Ambit" in outcome.message and AMBIT_PORT in outcome.message
    assert len(bench.rows()) == 9
    assert "offset_result" not in bench.metadata()


def test_q39_missed_and_flagged_readings(tmp_path):
    bench = blank_bench(tmp_path, AmbitFaults(drop_trigger={7}, extra_fifo={20: 4}))
    outcome = measure(bench)

    printed = bench.ambit.signals
    assert len(printed) == 49
    assert outcome.offset == round(statistics.fmean(printed), 2), outcome.message
    assert "from 49 readings" in outcome.message and ", 1 missed)" in outcome.message
    rows = bench.rows()
    assert len(rows) == 50 and rows[6]["flags"] == "missed" and rows[6]["S"] == ""
    # Faults count readings the Ambit made, so reading 20 follows the missed row 7.
    assert rows[20]["flags"] == "extra_fifo:4", "a flagged reading is still averaged"
    assert bench.metadata()["offset_result"]["missed"] == 1


def test_stopped_measurement_leaves_no_offset(tmp_path):
    bench = blank_bench(tmp_path)
    seen = []

    def stop_after_three(t, _fluorescence):
        seen.append(t)
        if len(seen) == 3:
            bench.stopped.set()

    outcome = ambit_controller.measure_offset(
        AMBIT_PORT,
        bench.paths["csv"],
        bench.stopped,
        on_measurement=stop_after_three,
        clock=bench.clock,
        open_port=bench.ports.open_port,
    )
    assert outcome.offset is None and not outcome.is_error
    assert outcome.message.startswith("No offset measured.\nStopped.")
    assert "offset_result" not in bench.metadata()


def test_q40_run_metadata_records_the_offset_source(tmp_path):
    bench = Bench(tmp_path)
    bench.run([["M", 2, 0.1, 0]])
    assert bench.metadata()["offset_source"] == {"type": "entered"}

    source = {"type": "measured", "csv": "offset.csv", "readings": 50, "std": 11.8}
    bench.run([["M", 2, 0.1, 0]], offset_source=source)
    assert bench.metadata()["offset_source"] == source


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["T_ms", "S", "flags"])
        writer.writeheader()
        writer.writerows(rows)


def test_q42_baseline_csv_skips_missed_rows(tmp_path):
    path = tmp_path / "baseline.csv"
    write_csv(
        path,
        [
            {"T_ms": "1", "S": "810", "flags": ""},
            {"T_ms": "", "S": "", "flags": "missed"},
            {"T_ms": "3", "S": "820", "flags": "late;extra_fifo:4"},
        ],
    )
    assert ambit_controller.baseline_mean(path) == (815.0, 2)


def test_q42_baseline_csv_with_a_blank_s_that_is_not_missed_is_rejected(tmp_path):
    path = tmp_path / "baseline.csv"
    write_csv(path, [{"T_ms": "1", "S": "810", "flags": ""}, {"T_ms": "2", "S": ""}])
    with pytest.raises(ValueError, match="line 3"):
        ambit_controller.baseline_mean(path)


def test_q42_app_csv_with_a_missed_reading_gives_a_baseline(tmp_path):
    bench = blank_bench(tmp_path, AmbitFaults(drop_trigger={4}))
    bench.run([["M", 10, 0.1, 0]])
    mean, count = ambit_controller.baseline_mean(bench.paths["csv"])
    assert count == 9
    assert mean == statistics.fmean(bench.ambit.signals)


def test_offset_kept_when_its_metadata_cannot_be_written(tmp_path, monkeypatch):
    write = ambit_controller._write_metadata

    def fail_on_offset_result(path, metadata):
        if "offset_result" in metadata:
            raise OSError("disk full")
        write(path, metadata)

    monkeypatch.setattr(ambit_controller, "_write_metadata", fail_on_offset_result)
    bench = blank_bench(tmp_path)
    outcome = measure(bench)
    assert outcome.offset == round(statistics.fmean(bench.ambit.signals), 2)
    assert outcome.is_error
    assert "The offset was not added to the metadata file (disk full)." in (
        outcome.message
    )
    assert bench.metadata()["status"] == "completed"
