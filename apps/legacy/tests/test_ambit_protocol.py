"""The host's reading of Ambit output lines, checked against real captured output."""

from pathlib import Path

import pytest

from Code.Module_Main_1_3.Application.mainUI.ambit_protocol import (
    ExtraFifo,
    FirmwareBanner,
    HelloReply,
    LineSplitter,
    Measurement,
    Simple,
    Temperature,
    Unknown,
    classify,
    measurement_flags,
)

CELL_13 = Path(__file__).parent / "data" / "ambit_notebook_cell13.txt"


def parse(data):
    splitter = LineSplitter()
    return [classify(line) for line in splitter.feed(data)]


def test_q33_notebook_cell_13_output():
    events = parse(CELL_13.read_bytes())
    measurements = [event for event in events if isinstance(event, Measurement)]
    assert len(measurements) == 15
    extras = [i for i, event in enumerate(events) if isinstance(event, ExtraFifo)]
    assert len(extras) == 1 and events[extras[0]].count == 4
    assert events[extras[0] + 1].t_ms == 40558
    assert [event.kind for event in events if isinstance(event, Simple)] == ["stopped"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            b"T:809,S:5693,R:372,F:930,B:1477\r\n",
            Measurement(809, 5693, 372, 930, 1477, "T:809,S:5693,R:372,F:930,B:1477"),
        ),
        (
            b"T:10,S:5705,R:373\r\n",
            Measurement(10, 5705, 373, None, None, "T:10,S:5705,R:373"),
        ),
        (
            b"T:5,S:1,R:2,F:-12,B:4294967284\n",
            Measurement(5, 1, 2, -12, 4294967284, "T:5,S:1,R:2,F:-12,B:4294967284"),
        ),
        (
            b"T:20512,o:21.500,a:22.250,d:35\n",
            Temperature(20512, "T:20512,o:21.500,a:22.250,d:35"),
        ),
        (b"[E] Extra 4 byte in FIFO\n", ExtraFifo(4, "[E] Extra 4 byte in FIFO")),
        (b"[E] NOT ENOUGH IN FIFO\r\n", Simple("short_read", "[E] NOT ENOUGH IN FIFO")),
        (b"NOT ENOUGH IN FIFO\r\n", Simple("short_read", "NOT ENOUGH IN FIFO")),
        (b"\x85Stop\r\n", Simple("stopped", "Stop")),
        (b"BOOT\r\n", Simple("booted", "BOOT")),
        (b"NEW Name Here Ready\r\n", HelloReply("NEW Name Here Ready", None)),
        (
            b"NEW AmbitV003 Ready FW:1.4.0\r\n",
            HelloReply("NEW AmbitV003 Ready FW:1.4.0", "1.4.0"),
        ),
        (b"FW: 0.0.6\n", FirmwareBanner("0.0.6", "FW: 0.0.6")),
        (b'{"ok":true}\n', Simple("json_reply", '{"ok":true}')),
        (b"zq#garbage\n", Unknown("zq#garbage")),
    ],
)
def test_classify(line, expected):
    assert classify(line) == expected


def test_glued_extra_fifo_marks_the_measurement():
    event = classify(b"Extra 4 byte in FIFOT:809,S:5693,R:372,F:930,B:1477\r\n")
    assert isinstance(event, Measurement)
    assert (event.t_ms, event.extra_fifo) == (809, 4)
    assert measurement_flags(event) == ["extra_fifo:4"]


def test_flags():
    assert measurement_flags(classify(b"T:1,S:2,R:0,F:3,B:4")) == ["r_zero"]
    assert measurement_flags(classify(b"T:1,S:2,R:3,F:4294967284,B:4")) == ["wrapped"]
    assert measurement_flags(classify(b"T:1,S:2,R:3,F:4,B:5")) == []


def test_splitter_keeps_partial_lines_and_drops_idle_markers():
    splitter = LineSplitter()
    assert splitter.feed(b"\x85\x85T:1,S:2,") == []
    assert splitter.partial == b"\x85\x85T:1,S:2,"
    lines = splitter.feed(b"R:3\r\n\x85\r\nStop\r")
    assert [classify(line) for line in lines] == [
        Measurement(1, 2, 3, None, None, "T:1,S:2,R:3"),
        Simple("stopped", "Stop"),
    ]
