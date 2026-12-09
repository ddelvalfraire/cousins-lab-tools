"""Classify the text the Ambit firmware prints. Pure functions, no I/O.

Line formats come from the firmware source: `hjc2023/ambit` (PAM.cpp,
do_command.h, ambit-1.ino, nvs1.cpp) and `Jan-IngenHousz-Institute/ambit`.
Everything read from the port is untrusted text: it is matched, never evaluated.
"""

import dataclasses
import re

WRAP_LIMIT = 2**31


@dataclasses.dataclass(frozen=True)
class Measurement:
    t_ms: int
    s: int
    r: int
    f: int | None
    b: int | None
    raw: str
    extra_fifo: int | None = (
        None  # set when an "Extra N byte in FIFO" prefix was glued on
    )

    def as_notebook_values(self):
        values = {"T": self.t_ms, "S": self.s, "R": self.r}
        if self.f is not None:
            values["F"] = self.f
        if self.b is not None:
            values["B"] = self.b
        return values


@dataclasses.dataclass(frozen=True)
class Temperature:
    t_ms: int
    raw: str


@dataclasses.dataclass(frozen=True)
class ExtraFifo:
    count: int
    raw: str


@dataclasses.dataclass(frozen=True)
class HelloReply:
    raw: str
    firmware: str | None  # the FW:<semver> token on JII firmware


@dataclasses.dataclass(frozen=True)
class FirmwareBanner:
    version: str
    raw: str


@dataclasses.dataclass(frozen=True)
class Simple:
    kind: str  # short_read, stopped, exited, started, run_ready, booted, bad_command, json_reply
    raw: str


@dataclasses.dataclass(frozen=True)
class Unknown:
    raw: str


_MEASUREMENT = re.compile(
    r"T:(-?\d+),S:(-?\d+),R:(-?\d+)(?:,F:(-?\d+))?(?:,B:(-?\d+))?"
)
_TEMPERATURE = re.compile(r"T:(-?\d+),o:")
_EXTRA = re.compile(r"Extra (\d+) byte in FIFO")
_FW_TOKEN = re.compile(r"FW:(\d+\.\d+\.\d+)")
_BANNER = re.compile(r"^FW: (\d+\.\d+\.\d+)$")
_EXACT = {
    "Stop": "stopped",  # PAM.cpp:735
    "Exit": "exited",  # do_command.h:81
    "Start": "started",  # do_command.h:80
    "Run": "run_ready",  # PAM.cpp:627
    "BOOT": "booted",  # ambit-1.ino:73
    "BAD COMMAND": "bad_command",  # do_command.h:438-439
}


def text_of(line):
    """ASCII text of a raw line; bytes outside 1-127 (such as the 0x85 idle marker) are dropped."""
    return "".join(chr(byte) for byte in line if 0 < byte < 128).strip()


def classify(line):
    text = text_of(line) if isinstance(line, (bytes, bytearray)) else line.strip()
    measurement = _MEASUREMENT.search(text)
    if measurement:
        extra = _EXTRA.search(text[: measurement.start()])
        t, s, r, f, b = measurement.groups()
        return Measurement(
            int(t),
            int(s),
            int(r),
            None if f is None else int(f),
            None if b is None else int(b),
            text,
            int(extra.group(1)) if extra else None,
        )
    temperature = _TEMPERATURE.search(text)
    if temperature:
        return Temperature(int(temperature.group(1)), text)
    if "NOT ENOUGH IN FIFO" in text:
        return Simple("short_read", text)
    extra = _EXTRA.search(text)
    if extra:
        return ExtraFifo(int(extra.group(1)), text)
    if text in _EXACT:
        return Simple(_EXACT[text], text)
    if "NEW " in text and "Ready" in text:
        token = _FW_TOKEN.search(text)
        return HelloReply(text, token.group(1) if token else None)
    banner = _BANNER.match(text)
    if banner:
        return FirmwareBanner(banner.group(1), text)
    if text.startswith("{"):
        return Simple("json_reply", text)
    return Unknown(text)


def measurement_flags(measurement):
    flags = []
    if measurement.extra_fifo is not None:
        flags.append(f"extra_fifo:{measurement.extra_fifo}")
    if measurement.r == 0:
        flags.append("r_zero")
    if any(
        value is not None and value >= WRAP_LIMIT
        for value in (measurement.f, measurement.b)
    ):
        flags.append("wrapped")
    return flags


class LineSplitter:
    """Splits a byte stream into lines on CR or LF, keeping a partial line until it ends."""

    def __init__(self):
        self._partial = bytearray()

    def feed(self, data):
        lines = []
        for byte in data:
            if byte in (10, 13):
                if self._partial:
                    lines.append(bytes(self._partial))
                    self._partial.clear()
            else:
                self._partial.append(byte)
        return [line for line in lines if text_of(line)]

    @property
    def partial(self):
        return bytes(self._partial)
