"""Serial sessions for the Ambit and the LED pulser.

Each session owns one port: its bytes, its state and its error messages.
The design and the firmware facts behind every timeout are in
documentation/specs/ambit-reliable-acquisition.md.
"""

import collections
import dataclasses
import json
import threading
import time

import serial

from Code.Module_Main_1_3.Application.mainUI.ambit_protocol import (
    ExtraFifo,
    FirmwareBanner,
    HelloReply,
    LineSplitter,
    Measurement,
    Simple,
    Temperature,
    classify,
    measurement_flags,
)

IDLE_MARKER = 0x85
WAKE_BYTES = b"\xff" * 4  # 0xFF has one rising edge; the firmware wakes on 3
TRIGGER_REPLY_S = 0.5
LIVENESS_S = 2.5  # the MLX driver can take about 2 s (mlx_dev.cpp:48-59)
SAME_BATCH_WINDOW_S = 0.25
SAME_BATCH_DEVICE_MS = 200
KEEPALIVE_S = 20.0  # the firmware watchdog ends a run after 30 s (PAM.cpp:631-635)
STOP_WAIT_S = 1.0
HELLO_ATTEMPTS = 3
PULSER_ATTEMPTS = 5
PULSER_REPLY_S = 1.0
READ_CHUNK_S = 0.05  # the port timeout; cancellation is checked between chunks
_NEVER = threading.Event()


class Cancelled(Exception):
    """The user asked to stop."""


class DeviceError(Exception):
    def __init__(self, device, port, reason, message):
        super().__init__(message)
        self.device = device
        self.port = port
        self.reason = reason


class _PortLost(Exception):
    pass


@dataclasses.dataclass
class Reading:
    measurement: Measurement
    flags: list
    sent_at: float


@dataclasses.dataclass
class Missed:
    sent_at: float


@dataclasses.dataclass
class RunEnded:
    reason: str
    message: str


@dataclasses.dataclass
class FirmwareInfo:
    version: str
    hello: str


class MonotonicClock:
    def now(self):
        return time.monotonic()

    def sleep(self, seconds, cancel):
        return cancel.wait(seconds)


class Transcript:
    """Every byte in both directions plus session events, one JSON record per line.

    A failed write disables the transcript and is reported at the end; it never
    stops the serial write it describes.
    """

    def __init__(self, path, clock):
        self.clock = clock
        self.path = path
        self.error = None
        self._start = clock.now()
        self._file = open(path, "w", encoding="utf-8") if path else None  # noqa: SIM115

    def _write(self, record):
        if self._file is None:
            return
        record = {"t_ms": round((self.clock.now() - self._start) * 1000, 1), **record}
        try:
            self._file.write(json.dumps(record) + "\n")
            self._file.flush()
        except (OSError, ValueError) as exc:
            self.error = exc
            self.close()

    def rx(self, device, data):
        self._write({"dev": device, "dir": "rx", "hex": data.hex()})

    def tx(self, device, data):
        self._write({"dev": device, "dir": "tx", "hex": data.hex()})

    def event(self, device, name, **fields):
        self._write({"dev": device, "event": name, **fields})

    def close(self):
        if self._file is not None:
            file, self._file = self._file, None
            try:
                file.close()
            except OSError as exc:
                self.error = self.error or exc


def open_serial(name, role):
    """Production `open_port`: pyserial, configured per device."""
    port = serial.Serial()
    port.port = name
    port.baudrate = 115200
    port.timeout = 0.05
    port.write_timeout = 1
    port.rtscts = False
    if role == "pulser":
        port.dsrdtr = True  # the notebook's settings (cell 3)
    else:
        # Both lines deasserted: the CH9102F auto-reset circuit holds EN high.
        port.dtr = False
        port.rts = False
    port.open()
    return port


def open_or_explain(open_port, name, role, device):
    try:
        return open_port(name, role)
    except (serial.SerialException, OSError) as exc:
        if isinstance(exc, FileNotFoundError) or "FileNotFoundError" in str(exc):
            # Windows still lists the port, but no device answers behind it:
            # typical after its COM number is changed or it resets.
            advice = (
                f"Windows lists {name}, but the {device} is not there. Unplug the "
                f"{device}, plug it back in, click Refresh ports and choose it again."
            )
        else:
            advice = (
                "It may be in use by another program, such as the notebook, or not "
                "accessible. Close other serial tools and try again."
            )
        raise DeviceError(
            device,
            name,
            "port_unavailable",
            f"Could not open {name} for the {device}. {advice} ({exc})",
        ) from exc


SHOWN_BYTES = 40


def _printable(data):
    """Bytes for a message: short enough to read. The transcript keeps all of them."""
    if not data:
        return "nothing"
    if len(data) > SHOWN_BYTES and len(set(data)) == 1:
        return f"{len(data)} bytes, all 0x{data[0]:02x}"
    text = "".join(
        chr(b) if 32 <= b < 127 else f"\\x{b:02x}" for b in data[:SHOWN_BYTES]
    )
    if len(data) > SHOWN_BYTES:
        return f"'{text}' and {len(data) - SHOWN_BYTES} more bytes"
    return f"'{text}'"


class _Device:
    name = ""
    log_name = ""

    def __init__(self, port, clock, log, port_name, cancel):
        self.port = port
        self.clock = clock
        self.log = log
        self.port_name = port_name
        self.cancel = cancel

    def _read_chunk(self, honor_cancel=True, deadline=None):
        """Read what is waiting, or block for at most one chunk, never past `deadline`."""
        if honor_cancel and self.cancel.is_set():
            raise Cancelled()
        try:
            waiting = self.port.in_waiting
            remaining = None if deadline is None else deadline - self.clock.now()
            if waiting:
                data = self.port.read(waiting)
            elif remaining is not None and remaining < READ_CHUNK_S:
                # A blocking read could overshoot a short protocol interval by a whole chunk.
                if remaining > 0 and self.clock.sleep(
                    remaining, self.cancel if honor_cancel else _NEVER
                ):
                    raise Cancelled()
                data = b""
            else:
                data = self.port.read(1)
        except (serial.SerialException, OSError) as exc:
            raise _PortLost(str(exc)) from exc
        if data:
            self.log.rx(self.log_name, data)
        return data

    def _send(self, data):
        self.log.tx(self.log_name, data)
        try:
            self.port.write(data)
            self.port.flush()
        except (serial.SerialException, OSError) as exc:
            raise _PortLost(str(exc)) from exc

    def close_port(self):
        """Close the port without talking to the device. Never raises; returns failure messages."""
        return self._close_port()

    def _close_port(self):
        if self.port is None:
            return []
        port, self.port = self.port, None
        try:
            port.close()
        except (serial.SerialException, OSError) as exc:
            return [f"Could not close the {self.name} port {self.port_name}: {exc}"]
        return []


class AmbitSession(_Device):
    name = "Ambit"
    log_name = "ambit"

    def __init__(self, port, clock, log, port_name, cancel):
        super().__init__(port, clock, log, port_name, cancel)
        self.ended = None
        self.firmware = None
        self.run_started = False  # the device printed Run after ww
        self._splitter = LineSplitter()
        self._events = collections.deque()
        self._saw_idle = False
        self._banner = None
        self._running = False
        self._host_sent_e = False
        self._last_poke = clock.now()
        self._last_t_ms = None
        self._miss_temp_ms = None
        self._pending_extra = None

    # --- reading -----------------------------------------------------------

    def _pump(self, honor_cancel=True, deadline=None):
        data = self._read_chunk(honor_cancel, deadline)
        if IDLE_MARKER in data:
            self._saw_idle = True
        for line in self._splitter.feed(data):
            self._events.append(classify(line))
        return data

    def _next_event(self, deadline, honor_cancel=True):
        while not self._events:
            if self.clock.now() >= deadline:
                return None
            self._pump(honor_cancel, deadline)
        return self._events.popleft()

    def _end(self, reason, detail=""):
        if self.ended is None:
            port = self.port_name
            message = {
                "device_stopped": f"The Ambit on {port} ended the run on its own (it printed {detail}).",
                "sensor_short_read": f"The Ambit on {port} ended the run: its sensor returned too little data ({detail}).",
                "device_restarted": f"The Ambit on {port} restarted during the run.",
                "no_response": f"The Ambit on {port} stopped answering: no reply to a trigger, and no reply to a temperature check within {LIVENESS_S:g} s.",
                "port_lost": f"The connection to the Ambit on {port} was lost ({detail}).",
            }[reason]
            self.ended = RunEnded(reason, message)
            self.log.event(self.log_name, "run_ended", reason=reason, detail=detail)
        return self.ended

    def _observe(self, event):
        """Apply a run-time event's side effects. Returns measurements and temperatures."""
        if isinstance(event, (Measurement, Temperature)):
            return event
        if isinstance(event, ExtraFifo):
            self._pending_extra = event.count
            self.log.event(self.log_name, "extra_fifo", bytes=event.count)
        elif isinstance(event, Simple) and event.kind == "short_read":
            self._end("sensor_short_read", event.raw)
        elif isinstance(event, Simple) and event.kind in ("stopped", "exited"):
            if not self._host_sent_e:
                self._end("device_stopped", f"'{event.raw}'")
        elif isinstance(event, Simple) and event.kind == "booted":
            self._end("device_restarted")
        elif isinstance(event, FirmwareBanner):
            self.log.event(
                self.log_name, "firmware", version=event.version, source="boot banner"
            )
        else:
            self.log.event(self.log_name, "unknown_line", text=event.raw)
        return None

    def _take_flags(self, measurement):
        flags = measurement_flags(measurement)
        if self._pending_extra is not None and measurement.extra_fifo is None:
            flags.insert(0, f"extra_fifo:{self._pending_extra}")
        self._pending_extra = None
        if measurement.extra_fifo is not None:
            self.log.event(self.log_name, "extra_fifo", bytes=measurement.extra_fifo)
        return flags

    def _is_stale(self, measurement):
        if self._last_t_ms is not None and measurement.t_ms <= self._last_t_ms:
            return True
        return (
            self._miss_temp_ms is not None
            and measurement.t_ms <= self._miss_temp_ms + SAME_BATCH_DEVICE_MS
        )

    def _stale(self, measurement):
        self._take_flags(measurement)
        self.log.event(self.log_name, "stale", text=measurement.raw)

    def _accept(self, measurement, sent_at, late=False):
        flags = self._take_flags(measurement)
        if late:
            flags.insert(0, "late")
            self.log.event(self.log_name, "late", text=measurement.raw)
        self._last_t_ms = measurement.t_ms
        return Reading(measurement, flags, sent_at)

    def _drain(self):
        while True:
            try:
                waiting = self.port.in_waiting
            except (serial.SerialException, OSError) as exc:
                raise _PortLost(str(exc)) from exc
            if not waiting:
                break
            self._pump()
        while self._events and self.ended is None:
            event = self._observe(self._events.popleft())
            if isinstance(event, Measurement):
                self._stale(event)

    # --- startup -----------------------------------------------------------

    def _wake(self):
        self._send(WAKE_BYTES)
        self._settle(0.05)

    def _settle(self, seconds):
        deadline = self.clock.now() + seconds
        while self.clock.now() < deadline:
            self._pump(deadline=deadline)

    def _wait_for_kind(self, kinds, seconds):
        deadline = self.clock.now() + seconds
        while (event := self._next_event(deadline)) is not None:
            if isinstance(event, FirmwareBanner):
                self._banner = event.version
            if isinstance(event, HelloReply) and "hello" in kinds:
                return event
            if isinstance(event, Simple) and event.kind in kinds:
                return event
            if isinstance(event, Simple) and event.kind == "json_reply":
                raise DeviceError(
                    "Ambit",
                    self.port_name,
                    "unsupported_firmware",
                    f"The device on {self.port_name} answered with JSON. Its firmware has no text "
                    "run mode ('ww'), so this app cannot use it.",
                )
            self.log.event(self.log_name, "startup_line", text=event.raw)
        return None

    def _wait_for_idle(self):
        # After a reboot: wait for the idle marker or 1 s of silence, at most 3 s.
        self._saw_idle = False
        start = quiet_since = self.clock.now()
        while not self._saw_idle and self.clock.now() - start < 3.0:
            if self._pump():
                quiet_since = self.clock.now()
            elif self.clock.now() - quiet_since >= 1.0:
                break
        for event in self._events:
            if isinstance(event, FirmwareBanner):
                self._banner = event.version
        self._events.clear()

    def start(self):
        """Phases 1-3 of the startup sequence. Raises DeviceError or Cancelled."""
        try:
            self._settle(0.1)
            self._events.clear()
            # Phase 1: end a run a previous host left behind.
            self._wake()
            self._send(b"E")
            self._wait_for_kind({"exited", "bad_command"}, 1.0)
            # Phase 2: hello.
            hello = None
            for attempt in range(1, HELLO_ATTEMPTS + 1):
                self.log.event(self.log_name, "wake_attempt", attempt=attempt)
                self._wake()
                self._send(b"hello\n")
                event = self._wait_for_kind(
                    {"hello", "booted", "stopped", "exited"}, 1.0
                )
                if isinstance(event, HelloReply):
                    hello = event
                    break
                if isinstance(event, Simple) and event.kind == "booted":
                    self._wait_for_idle()
            if hello is None:
                raise DeviceError(
                    "Ambit",
                    self.port_name,
                    "no_hello_reply",
                    f"The Ambit on {self.port_name} did not answer. Unplug it, plug it back in, and try again.",
                )
            self.log.event(self.log_name, "hello", text=hello.raw)
            self.firmware = FirmwareInfo(self._firmware_version(hello), hello.raw)
            self.log.event(self.log_name, "firmware", version=self.firmware.version)
            # Phase 3: start the run.
            self._running = True
            self._send(b"ww\n")
            if self._wait_for_kind({"run_ready"}, 1.0) is None:
                raise DeviceError(
                    "Ambit",
                    self.port_name,
                    "no_run_reply",
                    f"The Ambit on {self.port_name} answered hello but did not start a run (no 'Run' within 1 s).",
                )
            self.run_started = True
            self._send(b"A\x00")
            self._last_poke = self.clock.now()
            return self.firmware
        except _PortLost as exc:
            raise DeviceError(
                "Ambit",
                self.port_name,
                "port_lost",
                f"The connection to the Ambit on {self.port_name} was lost during startup ({exc}).",
            ) from exc

    def _firmware_version(self, hello):
        if hello.firmware:
            return hello.firmware
        if self._banner:
            return self._banner
        if "NEW Name Here Ready" in hello.raw:
            return "hjc (0.0.x, build unknown)"
        return "unknown"

    # --- run ---------------------------------------------------------------

    def set_actinic(self, level):
        if self.ended is not None:
            return
        try:
            # The value byte must arrive within 1 ms of the A (PAM.cpp:648-651).
            self._send(bytes([65, level]))
        except _PortLost as exc:
            self._end("port_lost", str(exc))

    def check(self):
        """Read what is buffered; returns RunEnded if the device ended the run."""
        if self.ended is None:
            try:
                self._drain()
            except _PortLost as exc:
                self._end("port_lost", str(exc))
        return self.ended

    def trigger(self):
        """Send one G and resolve it: Reading, Missed or RunEnded."""
        if self.ended is not None:
            return self.ended
        try:
            self._drain()
            if self.ended is not None:
                return self.ended
            sent_at = self.clock.now()
            self._send(b"G")
            self._last_poke = sent_at
            deadline = sent_at + TRIGGER_REPLY_S
            while (event := self._next_event(deadline)) is not None:
                event = self._observe(event)
                if self.ended is not None:
                    return self.ended
                if isinstance(event, Measurement):
                    if self._is_stale(event):
                        self._stale(event)
                        continue
                    return self._accept(event, sent_at)
            return self._resolve_miss(sent_at)
        except _PortLost as exc:
            return self._end("port_lost", str(exc))

    def _resolve_miss(self, sent_at):
        # The firmware answers every G it receives (PAM.cpp:682-716), so ask
        # whether the device is alive with T, then use batch order and device
        # time to decide whether a reply that follows belongs to this trigger.
        self._send(b"T")
        self._last_poke = self.clock.now()
        self.log.event(self.log_name, "liveness")
        deadline = self.clock.now() + LIVENESS_S
        temperature = None
        while temperature is None:
            event = self._next_event(deadline)
            if event is None:
                return self._end("no_response")
            event = self._observe(event)
            if self.ended is not None:
                return self.ended
            if isinstance(event, Measurement):
                if self._is_stale(event):
                    self._stale(event)
                    continue
                return self._accept(event, sent_at, late=True)  # case 1: earlier batch
            if isinstance(event, Temperature):
                temperature = event
        window_end = self.clock.now() + SAME_BATCH_WINDOW_S
        while (event := self._next_event(window_end)) is not None:
            event = self._observe(event)
            if self.ended is not None:
                return self.ended
            if isinstance(event, Measurement):
                fresh = self._last_t_ms is None or event.t_ms > self._last_t_ms
                if fresh and event.t_ms <= temperature.t_ms + SAME_BATCH_DEVICE_MS:
                    return self._accept(event, sent_at, late=True)  # case 2: same batch
                self._stale(event)
        # Only a miss leaves a reply that may still arrive. After a case 2
        # reading the next G can go out at once, and its reply would land
        # within 200 ms of this temperature line.
        self._miss_temp_ms = temperature.t_ms
        self.log.event(self.log_name, "missed")
        return Missed(sent_at)  # case 3: the G was lost

    def wait(self, seconds):
        """Wait while reading the Ambit, sending a T keep-alive every 20 s."""
        if self.ended is not None:
            return self.ended
        deadline = self.clock.now() + seconds
        try:
            while self.clock.now() < deadline:
                # Compare against the same sum the read waits for: `now - last`
                # can round below KEEPALIVE_S when `now == last + KEEPALIVE_S`.
                poke_at = self._last_poke + KEEPALIVE_S
                if self.clock.now() >= poke_at:
                    self._send(b"T")
                    self._last_poke = self.clock.now()
                    self.log.event(self.log_name, "keepalive")
                    poke_at = self._last_poke + KEEPALIVE_S
                event = self._next_event(min(deadline, poke_at))
                if event is None:
                    continue
                event = self._observe(event)
                if self.ended is not None:
                    return self.ended
                if isinstance(event, Measurement):
                    self._stale(event)
        except _PortLost as exc:
            return self._end("port_lost", str(exc))
        return None

    def stop(self):
        """End the run and close the port. Never raises; returns failure messages."""
        failures = []
        if self.port is None:
            return failures
        device_still_running = self._running and (
            self.ended is None or self.ended.reason == "no_response"
        )
        if device_still_running:
            try:
                self._host_sent_e = True
                self._send(b"A\x00")
                self._send(b"E")
                deadline = self.clock.now() + STOP_WAIT_S
                confirmed = False
                while (
                    not confirmed
                    and (event := self._next_event(deadline, honor_cancel=False))
                    is not None
                ):
                    confirmed = isinstance(event, Simple) and event.kind in (
                        "stopped",
                        "exited",
                    )
                if not confirmed:
                    failures.append(
                        f"The Ambit on {self.port_name} did not confirm the stop within {STOP_WAIT_S:g} s."
                    )
            except _PortLost as exc:
                failures.append(
                    f"Could not stop the Ambit on {self.port_name} ({exc})."
                )
        return failures + self._close_port()


class PulserSession(_Device):
    name = "LED pulser"
    log_name = "pulser"

    def __init__(self, open_port, port_name, clock, log, cancel):
        super().__init__(None, clock, log, port_name, cancel)
        self._open = open_port
        self._failed = False
        self.exchanges = []  # (command, confirmed, bytes received), for the light test

    def _reopen(self):
        self._close_port()
        if self.clock.sleep(1.0, self.cancel):
            raise Cancelled()
        try:
            self.port = self._open(self.port_name, "pulser")
        except (serial.SerialException, OSError) as exc:
            self.log.event(self.log_name, "reopen_failed", error=str(exc))

    def _read_for(self, seconds, honor_cancel=True):
        received = bytearray()
        deadline = self.clock.now() + seconds
        while self.clock.now() < deadline:
            received += self._read_chunk(honor_cancel, deadline)
        return bytes(received)

    def _drain(self, honor_cancel=True):
        try:
            waiting = self.port.in_waiting
        except (serial.SerialException, OSError) as exc:
            raise _PortLost(str(exc)) from exc
        if waiting:
            self._read_chunk(honor_cancel)

    def _exchange(self, text, honor_cancel=True):
        """Send one command the way the notebook does and wait for Done. One try."""
        self._drain(honor_cancel)
        self._send(text.encode("ascii") + b"\n\n")
        received = bytearray()
        deadline = self.clock.now() + PULSER_REPLY_S
        while self.clock.now() < deadline:
            received += self._read_chunk(honor_cancel, deadline)
            if b"Done" in bytes(b for b in received if 0 < b < 128):
                self.log.event(self.log_name, "pulser_ack", command=text)
                self.exchanges.append((text, True, bytes(received)))
                return True, bytes(received)
        self.exchanges.append((text, False, bytes(received)))
        return False, bytes(received)

    def start(self):
        """Open, let the pulser settle, then LED_OFF,0 with up to 5 tries."""
        self.port = open_or_explain(self._open, self.port_name, "pulser", "LED pulser")
        settled = False
        received = b""
        for attempt in range(1, PULSER_ATTEMPTS + 1):
            if self.port is None:
                self._reopen()
                if self.port is None:
                    continue
            try:
                if not settled:
                    self._read_for(1.0)
                    settled = True
                self.log.event(self.log_name, "startup_attempt", attempt=attempt)
                confirmed, received = self._exchange("LED_OFF,0,")
                if confirmed:
                    # Discard late acknowledgments of earlier attempts.
                    self._read_for(0.5)
                    return
            except _PortLost as exc:
                self.log.event(self.log_name, "port_lost", error=str(exc))
                self._close_port()
        self._failed = True
        raise DeviceError(
            "LED pulser",
            self.port_name,
            "pulser_no_reply",
            f"The LED pulser on {self.port_name} did not confirm `LED_OFF,0` after {PULSER_ATTEMPTS} tries "
            f"(last received: {_printable(received)}). Check that {self.port_name} is the LED pulser: "
            'the port list names it "LED pulser".',
        )

    def command(self, text):
        if self._failed or self.port is None:
            raise DeviceError(
                "LED pulser",
                self.port_name,
                "pulser_lost",
                f"The LED pulser on {self.port_name} is not available.",
            )
        try:
            confirmed, received = self._exchange(text)
        except _PortLost as exc:
            self._failed = True
            raise DeviceError(
                "LED pulser",
                self.port_name,
                "pulser_lost",
                f"The connection to the LED pulser on {self.port_name} was lost while sending `{text.rstrip(',')}` ({exc}).",
            ) from exc
        if not confirmed:
            # Never retried during a run: one Done cannot be told from another.
            self._failed = True
            raise DeviceError(
                "LED pulser",
                self.port_name,
                "pulser_no_reply",
                f"The LED pulser on {self.port_name} did not confirm `{text.rstrip(',')}` within "
                f"{PULSER_REPLY_S:g} s (received: {_printable(received)}).",
            )
        return received

    def hold(self, seconds):
        self._read_for(seconds)

    def close(self):
        """Turn every LED off and close the port. Never raises; returns failure messages."""
        return self.lights_off() + self.close_port()

    def lights_off(self):
        """Turn every LED off and leave the port open. Never raises; returns failure messages."""
        failures = []
        if self.port is None:
            return failures
        try:
            if self._failed:
                # The pulser may have reset; ask once, without waiting for proof.
                self._send(b"LED_OFF,0,\n\n")
                self.log.event(self.log_name, "led_off_requested")
            else:
                confirmed, received = self._exchange("LED_OFF,0,", honor_cancel=False)
                if not confirmed:
                    failures.append(
                        f"The LED pulser on {self.port_name} did not confirm `LED_OFF,0` within "
                        f"{PULSER_REPLY_S:g} s (received: {_printable(received)}). Check that the lights are off."
                    )
        except _PortLost as exc:
            failures.append(
                f"Could not turn off the LED pulser on {self.port_name} ({exc}). Check that the lights are off."
            )
        return failures


def run_light_test(open_port, port_name, clock, log, cancel, report):
    """Turn each channel on at a low level for 1 s and off again, reporting every reply."""
    pulser = PulserSession(open_port, port_name, clock, log, cancel)
    ok = False
    try:
        pulser.start()
        report(f"The LED pulser on {port_name} answered `LED_OFF,0`.")
        for channel, color in ((4, "red"), (2, "blue")):
            for text in (f"DAC,{channel},40,", f"LED_ON,{channel},"):
                received = pulser.command(text)
                report(
                    f"{text.rstrip(',')}: confirmed, received {_printable(received)}"
                )
            report(f"The {color} light should be on now.")
            pulser.hold(1.0)
            received = pulser.command(f"LED_OFF,{channel},")
            report(f"LED_OFF,{channel}: confirmed, received {_printable(received)}")
        ok = True
    except DeviceError as exc:
        report(str(exc))
    except Cancelled:
        report("Light test stopped.")
    finally:
        for failure in pulser.close():
            report(failure)
            ok = False
    return ok
