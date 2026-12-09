"""The simulator reproduces the firmware behaviors the host design depends on."""

from tools.ambit_sim import AmbitFaults, AmbitModel, PulserModel, Variant
from tools.ambit_sim.pulser_model import PulserFaults


def drive(model, writes, until):
    """Feed (time, bytes) writes in order and collect all output up to `until`."""
    output = bytearray()
    for when, data in writes:
        output += model.read_ready(when)
        model.feed(data, when)
    output += model.read_ready(until)
    return bytes(output)


def test_uart_wake_loses_the_bytes_that_wake_it():
    model = AmbitModel(start="asleep")
    assert b"NEW" not in drive(model, [(1.0, b"hello\n")], 2.0)
    model = AmbitModel(start="asleep")
    assert b"NEW Name Here Ready" in drive(
        model, [(1.0, b"\xff" * 4), (1.05, b"hello\n")], 2.0
    )


def test_timer_wake_sleeps_again_after_200_ms():
    model = AmbitModel(start="asleep")
    model.advance(10.1)
    assert model.state == "idle"
    model.advance(10.35)
    assert model.state == "asleep"


def test_input_during_the_pre_sleep_flush_is_echoed_as_text():
    model = AmbitModel(start="asleep")
    # The timer wake at 10 s leaves 200 ms awake, then 1 ms of flush.
    output = drive(model, [(10.2005, b"\xff" * 4)], 11.0)
    assert output == b"\x85" + b"255" * 4
    assert model.state == "asleep"


def test_only_hjc_prints_the_idle_marker_at_boot():
    assert b"\x85" in drive(AmbitModel(Variant.HJC_005, start="booting"), [], 1.0)
    assert b"\x85" not in drive(AmbitModel(Variant.JII_14, start="booting"), [], 1.0)


def test_jii_never_sleeps_on_a_text_host():
    model = AmbitModel(Variant.JII_14, start="awake")
    output = drive(model, [(100.0, b"hello\n")], 101.0)
    assert b"NEW AmbitV003 Ready FW:1.4.0" in output


def start_run(model):
    return drive(model, [(0.0, b"\xff" * 4), (0.05, b"ww\n")], 0.5)


def test_trigger_and_temperature_in_one_batch_print_temperature_first():
    model = AmbitModel(start="asleep")
    start_run(model)
    output = drive(model, [(1.0, b"GT")], 1.5).decode()
    assert output.index(",o:") < output.index(",S:")


def test_watchdog_ends_a_run_30_s_after_the_last_trigger():
    model = AmbitModel(start="asleep")
    start_run(model)
    output = drive(model, [(1.0, b"G")], 30.9)
    assert b"Stop" not in output
    assert b"Stop\r\nExit" in drive(model, [], 31.1)


def test_temperature_request_resets_the_watchdog():
    model = AmbitModel(start="asleep")
    start_run(model)
    output = drive(model, [(1.0, b"G"), (25.0, b"T"), (50.0, b"T")], 60.0)
    assert b"Stop" not in output


def test_jii_clamps_f_at_zero():
    model = AmbitModel(Variant.JII_14, AmbitFaults(f_value={1: -12}), start="awake")
    start_run(model)
    assert b",F:0," in drive(model, [(1.0, b"G")], 2.0)


def test_dropped_trigger_produces_nothing():
    model = AmbitModel(faults=AmbitFaults(drop_trigger={1}), start="asleep")
    start_run(model)
    assert b"S:" not in drive(model, [(1.0, b"G")], 2.0)


def test_actinic_value_must_follow_a_within_1_ms():
    model = AmbitModel(start="asleep")
    start_run(model)
    drive(model, [(1.0, b"A\x80G")], 1.5)
    assert model.measured[-1][1] == 128
    drive(model, [(2.0, b"A"), (2.01, b"\x10G")], 2.5)
    assert model.measured[-1][1] == 128


def test_pulser_with_blank_line_framing_ignores_a_single_newline():
    pulser = PulserModel(PulserFaults(framing=b"\n\n", done_ending=b""))
    pulser.feed(b"LED_ON,4,\n", 0.0)
    assert pulser.read_ready(0.1) == b""
    pulser.feed(b"DAC,4,40,\n\n", 0.2)
    pulser.feed(b"LED_ON,4,\n\n", 0.3)
    assert pulser.read_ready(0.4) == b"DoneDone"
    assert pulser.lit(4)


def test_pulser_power_on_ignores_input_then_resets_levels():
    pulser = PulserModel(PulserFaults(silent_after_power_s=1.5))
    pulser.feed(b"LED_OFF,0,\n", 1.0)
    assert pulser.read_ready(1.2) == b""
    pulser.feed(b"LED_OFF,0,\n", 1.6)
    assert pulser.read_ready(1.7) == b"Done\r\n"
