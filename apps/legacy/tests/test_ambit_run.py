"""Acquisition runs against the simulated Ambit and pulser (spec QA scenarios Q1-Q32)."""

import json
import os
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest
import serial
from ambit_bench import AMBIT_PORT, OFFSET, PULSER_PORT, Bench

from Code.Module_Main_1_3.Application.mainUI import ambit_controller, ambit_session
from tools.ambit_sim import AmbitFaults, PulserModel, SimPorts, Variant, VirtualClock
from tools.ambit_sim.pulser_model import PulserFaults

PROTOCOLS = (
    Path(__file__).resolve().parents[1] / "Code/Module_Main_1_3/Application/protocols"
)
LEGACY = Path(__file__).resolve().parents[1]


def readings(count, interval=0.1, actinic=0):
    return [["M", count, interval, actinic]]


def flags(row):
    return row["flags"].split(";") if row["flags"] else []


@pytest.mark.parametrize("variant", [Variant.HJC_005, Variant.HJC_004])
def test_q1_q17_extra_fifo_flags_the_reading_it_precedes(tmp_path, variant):
    bench = Bench(tmp_path, AmbitFaults(extra_fifo={9: 4}), variant=variant)
    outcome = bench.run(readings(15))
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 15
    assert [i for i, row in enumerate(rows, 1) if flags(row)] == [9]
    assert flags(rows[8]) == ["extra_fifo:4"]


def test_q17_jii_glued_extra_fifo(tmp_path):
    bench = Bench(tmp_path, AmbitFaults(extra_fifo={9: 4}), variant=Variant.JII_14)
    outcome = bench.run(readings(15))
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 15
    assert flags(rows[8]) == ["extra_fifo:4"]
    # The raw column keeps the line as the device printed it.
    assert rows[8]["raw_response"].startswith("Extra 4 byte in FIFOT:")
    assert rows[8]["T_ms"] == str(bench.ambit.measured[8][0])


def test_q2_q9_keepalive_holds_a_long_wait_and_never_becomes_a_row(tmp_path):
    bench = Bench(tmp_path)
    outcome = bench.run([["M", 3, 0.1, 0], ["W", 45], ["M", 3, 0.1, 0]])
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 6
    assert not any("o:" in row["raw_response"] for row in rows)
    assert bench.ambit.runs == 1, "the firmware watchdog ended the run during the wait"
    assert len(bench.events("keepalive")) >= 2


def test_q3_noise_lines_are_logged_not_recorded(tmp_path):
    noise = b"\x85\x85BAD COMMAND\r\nzq#garbage line\r\n"
    bench = Bench(tmp_path, AmbitFaults(line_before={3: noise}))
    outcome = bench.run(readings(5))
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 5 and not any(flags(row) for row in rows)
    unknown = [event["text"] for event in bench.events("unknown_line")]
    assert "zq#garbage line" in unknown
    assert "BAD COMMAND" in unknown


@pytest.mark.parametrize("variant", [Variant.HJC_005, Variant.HJC_004, Variant.JII_14])
def test_q4_short_read_ends_the_run_and_keeps_rows(tmp_path, variant):
    bench = Bench(tmp_path, AmbitFaults(short_read_at=5), variant=variant)
    outcome = bench.run(readings(10))
    assert (outcome.status, outcome.reason) == ("device_ended", "sensor_short_read")
    assert len(bench.rows()) == 4
    assert "Ambit" in outcome.message and AMBIT_PORT in outcome.message
    assert bench.metadata()["status"] == "device_ended"


def test_q5_reboot_mid_run(tmp_path):
    bench = Bench(tmp_path)

    def reboot_after_three(count):
        if count == 3:
            bench.ambit.faults.reboot_at = bench.clock.now() + 0.2

    outcome = bench.run(readings(20, 0.5), on_measurement=reboot_after_three)
    assert (outcome.status, outcome.reason) == ("device_ended", "device_restarted")
    assert 3 <= len(bench.rows()) < 20


@pytest.mark.parametrize("seed", range(6))
def test_q6_wake_from_sleep_answers_hello_on_the_first_attempt(tmp_path, seed):
    # A UART wake leaves the device awake for only 1 s (ambit-1.ino:138-139).
    # Write jitter can push `hello` past that unless the host wakes it first.
    bench = Bench(
        tmp_path, AmbitFaults(transit_jitter_s=0.03), start="asleep", seed=seed
    )
    outcome = bench.run(readings(2))
    assert outcome.status == "completed", outcome.message
    assert [event["attempt"] for event in bench.events("wake_attempt")] == [1]
    assert bench.events("hello")


def test_q6_phase_1_e_reaches_a_sleeping_device(tmp_path):
    # Unwoken, E's own edges wake the UART and E is lost, so phase 1 waits out
    # its full second instead of hearing BAD COMMAND.
    bench = Bench(tmp_path, start="asleep")
    outcome = bench.run(readings(1))
    assert outcome.status == "completed", outcome.message
    records = bench.transcript()
    hello = next(
        i
        for i, r in enumerate(records)
        if r.get("dir") == "tx" and b"hello" in bytes.fromhex(r["hex"])
    )
    replies = b"".join(
        bytes.fromhex(r["hex"]) for r in records[:hello] if r.get("dir") == "rx"
    )
    assert b"BAD COMMAND" in replies


def test_q7_device_booting_during_startup(tmp_path):
    bench = Bench(tmp_path, start="booting")
    outcome = bench.run(readings(3))
    assert outcome.status == "completed", outcome.message
    assert len(bench.rows()) == 3


def test_q7_device_asleep_again_after_booting_answers_the_first_hello(tmp_path):
    # hjc sleeps 100 ms after boot (ambit-1.ino:21); the boot also ate phase
    # 1's wake and E, so only the wake before hello saves `h` from being lost.
    bench = Bench(tmp_path, start="booting")
    outcome = bench.run(readings(1))
    assert outcome.status == "completed", outcome.message
    assert [event["attempt"] for event in bench.events("wake_attempt")] == [1]


def assert_rows_match_device(bench, rows):
    # The model records each reading's printed time and the actinic level it
    # was measured under: each row must carry exactly that pairing.
    measured = {str(t): actinic for t, actinic in bench.ambit.measured}
    for row in rows:
        if row["T_ms"]:
            assert int(row["ACT"]) == measured[row["T_ms"]], row


def test_q8_late_reply_keeps_its_own_trigger_and_lights(tmp_path):
    bench = Bench(tmp_path, AmbitFaults(reply_delay={3: 0.7}))
    outcome = bench.run([["M", 2, 1, 0], ["M", 1, 1, 50], ["M", 7, 1, 100]])
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 10
    assert "late" in flags(rows[2]) and rows[2]["ACT"] == "50"
    assert all(not flags(row) and row["ACT"] == "100" for row in rows[3:])
    assert [int(row["T_ms"]) for row in rows] == [t for t, _ in bench.ambit.measured]
    assert_rows_match_device(bench, rows)


def test_q35_reply_held_until_the_next_trigger_is_discarded(tmp_path):
    # Reading 5's line reaches the host 450 ms late, after its liveness check
    # gave up and trigger 6 went out; it must not become reading 6.
    bench = Bench(tmp_path, AmbitFaults(delay_trigger={5: 0.6}, deliver_late={5: 0.45}))
    outcome = bench.run([["M", 5, 1, 0], ["M", 5, 1, 100]])
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 10
    assert flags(rows[4]) == ["missed"]
    assert rows[5]["T_ms"] == str(bench.ambit.measured[5][0])
    assert bench.events("stale")
    assert_rows_match_device(bench, rows)


def test_q9_watchdog_would_end_a_40s_wait_without_keepalive(tmp_path):
    bench = Bench(tmp_path)
    outcome = bench.run([["M", 1, 0.1, 0], ["W", 40], ["M", 1, 0.1, 0]])
    assert outcome.status == "completed", outcome.message
    assert len(bench.rows()) == 2 and bench.ambit.runs == 1


def test_q10_pulser_reset_after_open_is_recovered_at_startup(tmp_path):
    bench = Bench(
        tmp_path,
        pulser_faults=PulserFaults(silent_after_power_s=1.5),
        pulser_port={"reset_after_open_s": 0.2},
    )
    protocol = ambit_controller.load_protocol(PROTOCOLS / "red_actinic_test.json")
    outcome = bench.run(protocol)
    assert outcome.status == "completed", outcome.message
    assert [name for _, name, role in bench.ports.opened if role == "pulser"] == [
        PULSER_PORT,
        PULSER_PORT,
    ]
    assert bench.pulser_accepted()[0] == "LED_OFF,0,"
    assert "LED_ON,4," in bench.pulser_accepted()
    assert not bench.pulser.lit(4)


def test_q10_late_ack_of_a_startup_try_never_confirms_the_light_test(tmp_path):
    # LED_OFF try 1 is answered after try 2 was; the light test sends DAC at
    # once, so that Done must be gone before DAC's own reply is overdue.
    clock = VirtualClock()
    ports = SimPorts(clock)
    ports.add(PULSER_PORT, PulserModel(PulserFaults(ack_delays={1: 1.2, 3: 1.5})))
    reports = []
    ok = ambit_session.run_light_test(
        ports.open_port,
        PULSER_PORT,
        clock,
        ambit_session.Transcript(None, clock),
        threading.Event(),
        reports.append,
    )
    assert not ok
    assert any("did not confirm `DAC,4,40`" in report for report in reports), reports


def test_q10_ack_left_waiting_after_startup_never_confirms_a_run_command(tmp_path):
    # LED_OFF try 1 is answered 1.7 s late, after startup stopped listening;
    # its Done waits in the port through the Ambit startup.
    bench = Bench(tmp_path, pulser_faults=PulserFaults(ack_delays={1: 1.7, 3: 1.5}))
    outcome = bench.run([["A", "R", 100], ["M", 2, 0.1, 0]])
    assert outcome.reason == "pulser_no_reply", outcome.message
    assert "DAC,4,100" in outcome.message


def test_q11_pulser_silent_mid_run_is_still_told_to_turn_off(tmp_path):
    bench = Bench(tmp_path, with_pulser=True)

    def silence_pulser(count):
        if count == 2:
            bench.pulser.faults.no_reply = True

    outcome = bench.run(
        [["A", "R", 100], ["M", 2, 0.1, 0], ["A", "B", 100], ["M", 1, 0.1, 0]],
        on_measurement=silence_pulser,
    )
    assert outcome.reason == "pulser_no_reply", outcome.message
    assert bench.pulser_accepted()[-1] == "LED_OFF,0,"
    assert not bench.pulser.lit(4)


def test_q11_lights_go_off_before_any_port_closes(tmp_path):
    # Closing a USB serial port can take seconds on Windows; an app that quits
    # meanwhile must not leave a light on.
    bench = Bench(tmp_path, with_pulser=True)
    lit_when_closed = []
    open_port = bench.ports.open_port

    def watching_close(name, role):
        handle = open_port(name, role)
        close = handle.close

        def recorded_close():
            lit_when_closed.append((name, bench.pulser.lit(4)))
            close()

        handle.close = recorded_close
        return handle

    bench.ports.open_port = watching_close

    def stop(count):
        if count == 2:
            bench.stopped.set()

    outcome = bench.run([["A", "R", 100], ["M", 5, 0.1, 0]], on_measurement=stop)
    assert outcome.status == "stopped_by_user", outcome.message
    assert lit_when_closed == [(AMBIT_PORT, False), (PULSER_PORT, False)]


def test_q11_silent_pulser_is_named_with_its_port(tmp_path):
    bench = Bench(tmp_path, pulser_faults=PulserFaults(no_reply=True))
    outcome = bench.run([["A", "R", 100], ["M", 2, 0.1, 0]])
    assert outcome.status == "failed" and outcome.is_error
    assert outcome.reason == "pulser_no_reply"
    assert "LED pulser" in outcome.message and PULSER_PORT in outcome.message
    assert bench.ambit.runs == 0, (
        "the Ambit run must not start without a working pulser"
    )


class ZeroStream:
    """Another device on the pulser's port: zero bytes, about 480 a second."""

    def __init__(self):
        self.sent_until = 0.0

    def feed(self, data, now):
        pass

    def read_ready(self, now):
        count = int((now - self.sent_until) * 480)
        if count <= 0:
            return b""
        self.sent_until += count / 480
        return bytes(count)

    def next_event_time(self):
        return self.sent_until + 0.01

    def power_on(self, now):
        pass


def test_q44_wrong_device_on_the_pulser_port_gets_a_short_message(tmp_path):
    bench = Bench(tmp_path)
    bench.ports.add(PULSER_PORT, ZeroStream(), vid=0x0403, pid=0x6001)
    outcome = bench.run([["A", "R", 100], ["M", 2, 0.1, 0]], pulser_port=PULSER_PORT)
    assert outcome.reason == "pulser_no_reply"
    assert "bytes, all 0x00" in outcome.message, outcome.message
    assert "\\x00" not in outcome.message
    assert f"Check that {PULSER_PORT} is the LED pulser" in outcome.message
    assert len(outcome.message) < 300, outcome.message
    received = bench.received("pulser")
    assert len(received) > 1000 and set(received) == {0}, (
        "the transcript keeps every byte the message leaves out"
    )


@pytest.mark.parametrize(
    ("data", "shown"),
    [
        (b"", "nothing"),
        (b"Done\r\n", "'Done\\x0d\\x0a'"),
        (bytes(480), "480 bytes, all 0x00"),
        (b"ab" * 30, "'" + "ab" * 20 + "' and 20 more bytes"),
    ],
)
def test_q44_received_bytes_are_shown_short_and_escaped_once(data, shown):
    assert ambit_session._printable(data) == shown


def test_q12_replacing_a_run_replaces_its_whole_file_family(tmp_path):
    bench = Bench(tmp_path)
    for key in ("csv", "metadata", "transcript", "notebook"):
        Path(bench.paths[key]).write_text("old run\n", encoding="utf-8")
    outcome = bench.run(readings(3), notebook_export=False)
    assert outcome.status == "completed", outcome.message
    assert len(bench.rows()) == 3
    assert bench.metadata()["status"] == "completed"
    assert "old run" not in Path(bench.paths["transcript"]).read_text(encoding="utf-8")
    assert not os.path.exists(bench.paths["notebook"])


def test_q14_transcript_has_every_byte_in_both_directions(tmp_path):
    bench = Bench(
        tmp_path, AmbitFaults(extra_fifo={2: 4}, reply_delay={4: 0.7}), with_pulser=True
    )
    outcome = bench.run([["A", "B", 30], ["M", 6, 0.2, 20], ["A", "B", 0]])
    assert outcome.status == "completed", outcome.message
    for device, port in (("ambit", AMBIT_PORT), ("pulser", PULSER_PORT)):
        written = b"".join(
            data
            for handle in bench.ports.handles
            if handle.port == port
            for _, data in handle.written
        )
        assert bench.sent(device) == written
    received = bench.received("ambit").decode("latin-1")
    for row in bench.rows():
        assert row["raw_response"] in received
    assert "[E] Extra 4 byte in FIFO" in received
    times = [record["t_ms"] for record in bench.transcript()]
    assert times == sorted(times)


@pytest.mark.parametrize(
    ("variant", "hello", "expected"),
    [
        (Variant.HJC_005, None, "hjc (0.0.x, build unknown)"),
        (Variant.JII_14, None, "1.4.0"),
        (Variant.HJC_005, b"NEW Other Board Ready\r\n", "unknown"),
    ],
)
def test_q16_firmware_version_in_metadata(tmp_path, variant, hello, expected):
    bench = Bench(tmp_path, AmbitFaults(hello_reply=hello), variant=variant)
    outcome = bench.run(readings(1))
    assert outcome.status == "completed", outcome.message
    assert bench.metadata()["firmware"] == expected


def test_device_that_answers_hello_but_never_starts_a_run(tmp_path):
    (tmp_path / "first").mkdir()
    first = Bench(tmp_path / "first")
    first.run(readings(1))
    hello_s = first.events("hello")[0]["t_ms"] / 1000
    bench = Bench(tmp_path, AmbitFaults(silent_from=hello_s + 0.01))
    outcome = bench.run(readings(1))
    assert (outcome.status, outcome.reason) == ("failed", "no_run_reply")
    metadata = bench.metadata()
    assert metadata["status"] == "failed", "no run started, so the device ended none"
    assert metadata["firmware"] == "hjc (0.0.x, build unknown)"
    assert metadata["hello_reply"] == "NEW Name Here Ready"


def test_q16_boot_banner_names_the_build(tmp_path):
    bench = Bench(tmp_path, start="booting")
    outcome = bench.run(readings(1))
    assert outcome.status == "completed", outcome.message
    assert bench.metadata()["firmware"] == "0.0.6"


def test_q16_boot_banner_during_a_hello_attempt_names_the_build(tmp_path):
    bench = Bench(tmp_path, AmbitFaults(reboot_at=0.5))
    outcome = bench.run(readings(1))
    assert outcome.status == "completed", outcome.message
    assert len(bench.events("wake_attempt")) == 2, "the reboot lands in hello attempt 1"
    assert bench.metadata()["firmware"] == "0.0.6"


def test_q18_dropped_trigger_is_missed_then_silence_ends_the_run(tmp_path):
    bench = Bench(tmp_path, AmbitFaults(drop_trigger={4}, silent_from_trigger=8))
    outcome = bench.run(readings(10, 0.5))
    rows = bench.rows()
    assert (outcome.status, outcome.reason) == ("device_ended", "no_response")
    assert len(rows) == 7
    assert flags(rows[3]) == ["missed"] and rows[3]["T_ms"] == ""
    assert all(row["T_ms"] for i, row in enumerate(rows) if i != 3)
    assert len(bench.events("liveness")) == 2
    assert bench.sent().endswith(b"A\x00E"), "a silent device may still be running"


def test_q22_run_left_behind_by_a_killed_host_is_ended_first(tmp_path):
    bench = Bench(tmp_path, start="mid_run")
    outcome = bench.run(readings(3))
    assert outcome.status == "completed", outcome.message
    assert bench.sent().split(b"hello")[0].count(b"E") == 1
    assert bench.ambit.runs == 2
    assert len(bench.rows()) == 3


def test_q23_ambit_unplugged_mid_run(tmp_path):
    bench = Bench(tmp_path, with_pulser=True)

    def unplug_after_four(count):
        if count == 4:
            bench.ports.lose(AMBIT_PORT, bench.clock.now() + 0.3)

    outcome = bench.run(
        [["A", "R", 100], ["M", 20, 0.5, 0]], on_measurement=unplug_after_four
    )
    assert (outcome.status, outcome.reason) == ("device_ended", "port_lost")
    assert 4 <= len(bench.rows()) < 20
    assert bench.pulser_accepted()[-1] == "LED_OFF,0,"
    assert not bench.pulser.lit(4)


def test_q24_port_in_use_is_explained(tmp_path):
    denied = serial.SerialException(
        "could not open port 'COM4': PermissionError(13, 'Access is denied.', None, 5)"
    )
    bench = Bench(tmp_path, ambit_port={"open_errors": [denied]})
    outcome = bench.run(readings(2))
    assert (outcome.status, outcome.reason) == ("failed", "port_unavailable")
    assert AMBIT_PORT in outcome.message and "in use" in outcome.message


def test_q46_listed_port_with_no_device_says_to_replug(tmp_path):
    gone = serial.SerialException(
        "could not open port 'COM4': FileNotFoundError(2, 'The system cannot find "
        "the file specified.', None, 2)"
    )
    bench = Bench(tmp_path, ambit_port={"open_errors": [gone]})
    outcome = bench.run(readings(2))
    assert (outcome.status, outcome.reason) == ("failed", "port_unavailable")
    assert "Unplug the Ambit, plug it back in" in outcome.message
    assert "in use" not in outcome.message


def test_q25_pulser_needing_a_blank_line_and_no_line_ending(tmp_path):
    faults = PulserFaults(framing=b"\n\n", done_ending=b"", silent_after_power_s=1.5)
    bench = Bench(tmp_path, pulser_faults=faults)
    protocol = ambit_controller.load_protocol(PROTOCOLS / "red_actinic_test.json")
    outcome = bench.run(protocol)
    assert outcome.status == "completed", outcome.message
    assert bench.pulser_accepted() == [
        "LED_OFF,0,",
        "DAC,4,250,",
        "LED_ON,4,",
        "LED_OFF,0,",
    ]
    assert not bench.pulser.lit(4)


def test_fluorescence_is_signal_minus_offset_over_reference(tmp_path):
    bench = Bench(tmp_path)
    outcome = bench.run(readings(3))
    assert outcome.status == "completed", outcome.message
    expected = [(float(row["S"]) - OFFSET) / float(row["R"]) for row in bench.rows()]
    assert [float(row["offset"]) for row in bench.rows()] == [OFFSET] * 3
    assert [float(row["fluorescence"]) for row in bench.rows()] == expected
    assert [fluorescence for _, fluorescence in bench.points] == expected


def test_q26_zero_reference_is_flagged_without_fluorescence(tmp_path):
    bench = Bench(tmp_path, AmbitFaults(r_zero_at={3}))
    outcome = bench.run(readings(5))
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert flags(rows[2]) == ["r_zero"] and rows[2]["fluorescence"] == ""
    assert len(bench.points) == 4


def test_q27_negative_f_survives_notebook_export(tmp_path):
    # hjc 0.0.4 prints F signed; J v1.4 clamps it at 0, so it never prints -12.
    bench = Bench(tmp_path, AmbitFaults(f_value={2: -12}), variant=Variant.HJC_004)
    outcome = bench.run(readings(3), notebook_export=True)
    assert outcome.status == "completed", outcome.message
    with open(bench.paths["notebook"], encoding="utf-8") as file:
        notebook = list(ambit_controller.csv.DictReader(file))
    assert notebook[1]["F"] == "-12"
    assert list(notebook[0]) == ["T", "S", "R", "F", "B", "ACT", "Blue", "Red"]


def test_q28_trigger_and_liveness_check_in_one_batch(tmp_path):
    bench = Bench(tmp_path, AmbitFaults(delay_trigger={5: 0.6}))
    outcome = bench.run([["M", 5, 1, 0], ["M", 5, 1, 100]])
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 10
    received = bench.received().decode("latin-1")
    fifth = rows[4]["raw_response"]
    assert received.index(",o:") < received.index(fifth), (
        "the temperature line must come first"
    )
    assert "late" in flags(rows[4]) and rows[4]["ACT"] == "0"
    assert not flags(rows[5]) and rows[5]["ACT"] == "100"
    assert_rows_match_device(bench, rows)


@pytest.mark.parametrize("interval", [0.05, 0.1, 0.5])
def test_q28_short_interval_keeps_the_reading_after_a_same_batch_reply(
    tmp_path, interval
):
    # The late reply takes longer than the interval, so trigger 6 goes out at
    # once and its reply is measured within 200 ms of the temperature line.
    bench = Bench(tmp_path, AmbitFaults(delay_trigger={5: 0.6}))
    outcome = bench.run(readings(10, interval))
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert [flags(row) for row in rows] == [[]] * 4 + [["late"]] + [[]] * 5
    assert [int(row["T_ms"]) for row in rows] == [t for t, _ in bench.ambit.measured]
    assert not bench.events("stale")


def test_q28_older_line_in_the_batch_is_not_taken_for_the_trigger(tmp_path):
    # A garbled or repeated line can parse as a measurement with an earlier
    # device time. After the temperature line it is inside the same-batch
    # window, so only its age keeps it from replacing reading 5.
    old = b"T:100,S:5690,R:369,F:930,B:1477\r\n"
    bench = Bench(tmp_path, AmbitFaults(delay_trigger={5: 0.6}, line_before={5: old}))
    outcome = bench.run([["M", 5, 1, 0], ["M", 5, 1, 100]])
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert rows[4]["T_ms"] == str(bench.ambit.measured[4][0])
    assert "late" in flags(rows[4])
    assert any("T:100," in event["text"] for event in bench.events("stale"))


def test_q29_slow_temperature_reply_still_proves_liveness(tmp_path):
    bench = Bench(tmp_path, AmbitFaults(drop_trigger={3}, temperature_s={1: 2.0}))
    outcome = bench.run(readings(6, 0.5))
    rows = bench.rows()
    assert outcome.status == "completed", outcome.message
    assert len(rows) == 6 and flags(rows[2]) == ["missed"]


@pytest.mark.parametrize(
    ("fault", "reason"),
    [("reboot_at", "device_restarted"), ("end_run_at", "device_stopped")],
)
def test_q30_device_ending_during_a_wait_stops_before_lights_go_on(
    tmp_path, fault, reason
):
    bench = Bench(tmp_path, with_pulser=True)

    def end_during_wait(count):
        if count == 2:
            setattr(bench.ambit.faults, fault, bench.clock.now() + 3)

    outcome = bench.run(
        [["M", 2, 0.1, 0], ["W", 10], ["A", "R", 100], ["M", 2, 0.1, 0]],
        on_measurement=end_during_wait,
    )
    assert (outcome.status, outcome.reason) == ("device_ended", reason)
    assert not any(text.startswith("LED_ON") for text in bench.pulser_accepted())


def test_q30_device_ending_right_after_a_slow_reading_stops_before_lights_go_on(
    tmp_path,
):
    # Reading 2 arrives after its interval, so no wait reads the Stop that
    # follows it; only the check before the next step does.
    bench = Bench(tmp_path, AmbitFaults(reply_delay={2: 0.2}), with_pulser=True)

    def end_now(count):
        if count == 2:
            bench.ambit.faults.end_run_at = bench.clock.now()

    outcome = bench.run(
        [["M", 2, 0.1, 0], ["A", "R", 100], ["M", 2, 0.1, 0]],
        on_measurement=end_now,
    )
    assert (outcome.status, outcome.reason) == ("device_ended", "device_stopped")
    assert not any(text.startswith("LED_ON") for text in bench.pulser_accepted())


def assert_devices_stopped(bench):
    assert bench.ambit.state != "run"
    sent = b"".join(
        data
        for handle in bench.ports.handles
        if handle.port == AMBIT_PORT
        for _, data in handle.written
    )
    assert sent.endswith(b"A\x00E")
    assert bench.pulser_accepted()[-1] == "LED_OFF,0,"


def test_q31_csv_write_failure_still_stops_devices(tmp_path, monkeypatch):
    original = ambit_controller._Rows._write

    def failing(self, row):
        if self.counts["rows"] == 2:
            raise PermissionError(13, "Permission denied", "run.csv")
        original(self, row)

    monkeypatch.setattr(ambit_controller._Rows, "_write", failing)
    bench = Bench(tmp_path, with_pulser=True)
    outcome = bench.run([["A", "R", 100], ["M", 5, 0.1, 0]])
    assert (outcome.status, outcome.reason) == ("failed", "file_write_failed")
    assert "run.csv" in outcome.message and "Excel" in outcome.message
    assert_devices_stopped(bench)


class _FailingFile:
    def __init__(self, file, after):
        self._file, self._after = file, after

    def write(self, text):
        self._after -= 1
        if self._after < 0:
            raise OSError(28, "No space left on device")
        return self._file.write(text)

    def __getattr__(self, name):
        return getattr(self._file, name)


def test_q31_locked_csv_keeps_the_previous_run_and_its_metadata(tmp_path, monkeypatch):
    bench = Bench(tmp_path)
    for key in ("csv", "metadata"):
        Path(bench.paths[key]).write_text("previous run\n", encoding="utf-8")

    def locked(path, *args, **kwargs):
        if path == bench.paths["csv"]:
            raise PermissionError(13, "Permission denied", path)
        return open(path, *args, **kwargs)

    monkeypatch.setattr(ambit_controller, "open", locked, raising=False)
    outcome = bench.run(readings(3))
    assert (outcome.status, outcome.reason) == ("failed", "file_write_failed")
    assert "Excel" in outcome.message
    for key in ("csv", "metadata"):
        assert Path(bench.paths[key]).read_text(encoding="utf-8") == "previous run\n"
    assert bench.ambit.runs == 0


def test_q31_transcript_failure_is_reported_and_the_run_continues(
    tmp_path, monkeypatch
):
    original = ambit_session.Transcript.__init__

    def init(self, path, clock):
        original(self, path, clock)
        self._file = _FailingFile(self._file, after=30)

    monkeypatch.setattr(ambit_session.Transcript, "__init__", init)
    bench = Bench(tmp_path, with_pulser=True)
    outcome = bench.run([["A", "R", 100], ["M", 5, 0.1, 0]])
    assert outcome.status == "completed" and outcome.is_error
    assert "transcript could not be written" in outcome.message
    assert len(bench.rows()) == 5
    assert_devices_stopped(bench)


def test_q31_metadata_replace_failure_keeps_the_earlier_record(tmp_path, monkeypatch):
    calls = []
    original = os.replace

    def failing(source, target):
        calls.append(target)
        if len(calls) == 2:
            raise PermissionError(13, "Permission denied", target)
        original(source, target)

    monkeypatch.setattr(ambit_controller.os, "replace", failing)
    bench = Bench(tmp_path, with_pulser=True)
    outcome = bench.run([["A", "R", 100], ["M", 3, 0.1, 0]])
    assert outcome.status == "completed" and outcome.is_error
    assert "metadata file could not be updated" in outcome.message
    assert bench.metadata()["status"] == "running"
    assert not os.path.exists(bench.paths["metadata"] + ".tmp")
    assert_devices_stopped(bench)


KILLED_RUN = textwrap.dedent("""
    import os, sys, threading
    from Code.Module_Main_1_3.Application.mainUI.ambit_controller import run_protocol
    from tools.ambit_sim import AmbitModel, SimPorts, VirtualClock

    clock = VirtualClock()
    ports = SimPorts(clock)
    ports.add("COM4", AmbitModel())
    count = 0

    def on_measurement(t, fluorescence):
        global count
        count += 1
        if count == 5:
            os._exit(9)

    run_protocol("COM4", [["M", 20, 0.1, 0]], 800.0, sys.argv[1], threading.Event(),
                 on_measurement, clock=clock, open_port=ports.open_port)
""")


def test_q32_killed_process_leaves_flushed_rows_and_the_next_run_recovers(tmp_path):
    output = tmp_path / "killed.csv"
    result = subprocess.run(
        [sys.executable, "-c", KILLED_RUN, str(output)],
        cwd=LEGACY,
        env={**os.environ, "PYTHONPATH": str(LEGACY)},
        timeout=60,
        check=False,
    )
    assert result.returncode == 9
    with open(output, encoding="utf-8") as file:
        assert len(file.read().strip().splitlines()) == 1 + 5
    metadata = json.loads(
        Path(str(output) + ".metadata.json").read_text(encoding="utf-8")
    )
    assert metadata["status"] == "running"
    transcript = ambit_controller.family_paths(output)["transcript"]
    with open(transcript, encoding="utf-8") as file:
        records = [json.loads(line) for line in file]
    received = b"".join(
        bytes.fromhex(r["hex"]) for r in records if "hex" in r and r["dir"] == "rx"
    )
    assert received.count(b",S:") == 5
    # The device is still in the run the dead process started.
    bench = Bench(tmp_path, start="mid_run")
    outcome = bench.run(readings(3))
    assert outcome.status == "completed", outcome.message
