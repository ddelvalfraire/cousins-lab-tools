"""pyserial-shaped ports backed by the device models.

On a VirtualClock a read that finds nothing advances the clock to the model's
next output or to the read timeout, so a 60 s protocol runs in milliseconds.
On a RealClock reads poll in real time, for running the real dialog.
"""

import time
from types import SimpleNamespace

import serial


class SimSerial:
    def __init__(self, model, clock, name, real_time=False, lost_at=None, on_lost=None):
        self.model = model
        self.clock = clock
        self.port = name
        self.timeout = 0.05
        self.write_timeout = 1
        self.dtr = True
        self.rts = True
        self.is_open = True
        self.written = []  # (time, bytes), for assertions
        self._real_time = real_time
        self._lost_at = lost_at
        self._on_lost = on_lost
        self._lost = False
        self._buffer = bytearray()

    def _check(self):
        if not self.is_open:
            raise serial.PortNotOpenError()
        now = self.clock.now()
        if self._lost_at is not None and now >= self._lost_at:
            if not self._lost:
                self._lost = True
                if self._on_lost is not None:
                    self._on_lost(self._lost_at)
            raise serial.SerialException(
                "ClearCommError failed (PermissionError(13, 'The device does not recognize the command.'))"
                f" on {self.port}"
            )
        return now

    def _collect(self, now):
        self._buffer.extend(self.model.read_ready(now))

    def write(self, data):
        now = self._check()
        data = bytes(data)
        self.written.append((now, data))
        self.model.feed(data, now)
        return len(data)

    def flush(self):
        self._check()

    @property
    def in_waiting(self):
        self._collect(self._check())
        return len(self._buffer)

    def reset_input_buffer(self):
        self._collect(self._check())
        self._buffer.clear()

    def read(self, size=1):
        now = self._check()
        deadline = now + (self.timeout or 0.0)
        while True:
            self._collect(now)
            if self._buffer:
                data = bytes(self._buffer[:size])
                del self._buffer[:size]
                return data
            if now >= deadline:
                return b""
            if self._real_time:
                time.sleep(min(0.002, deadline - now))
            else:
                upcoming = self.model.next_event_time()
                target = deadline
                if upcoming is not None and now < upcoming < deadline:
                    target = upcoming
                if self._lost_at is not None and now < self._lost_at < target:
                    target = self._lost_at
                self.clock.advance_to(target)
            now = self._check()

    def close(self):
        self.is_open = False


class SimPorts:
    """A registry of simulated ports with the host's `open_port(name, role)` shape."""

    def __init__(self, clock, real_time=False):
        self.clock = clock
        self.real_time = real_time
        self.devices = {}
        self.opened = []  # (time, name, role)
        self.handles = []

    def add(
        self,
        name,
        model,
        vid=None,
        pid=None,
        serial_number=None,
        description="",
        open_errors=(),
        lost_at=None,
        reset_after_open_s=None,
    ):
        self.devices[name] = SimpleNamespace(
            model=model,
            vid=vid,
            pid=pid,
            serial_number=serial_number,
            description=description,
            open_errors=list(open_errors),
            lost_at=lost_at,
            reset_after_open_s=reset_after_open_s,
        )
        return model

    def open_port(self, name, role):
        now = self.clock.now()
        self.opened.append((now, name, role))
        device = self.devices.get(name)
        if device is None:
            raise serial.SerialException(
                f"could not open port '{name}': FileNotFoundError(2, 'The system cannot find the file specified.')"
            )
        if device.open_errors:
            raise device.open_errors.pop(0)
        lost_at, on_lost = device.lost_at, None
        if device.reset_after_open_s is not None:
            # The first handle dies when the device resets; later opens work.
            lost_at = now + device.reset_after_open_s
            device.reset_after_open_s = None
            on_lost = device.model.power_on
        handle = SimSerial(
            device.model, self.clock, name, self.real_time, lost_at, on_lost
        )
        self.handles.append(handle)
        return handle

    def lose(self, name, at):
        """Make every open handle to `name` fail from virtual time `at`, as an unplugged cable does."""
        for handle in self.handles:
            if handle.port == name and handle.is_open:
                handle._lost_at = at

    def comports(self):
        return [
            SimpleNamespace(
                device=name,
                vid=d.vid,
                pid=d.pid,
                serial_number=d.serial_number,
                description=d.description or name,
            )
            for name, d in self.devices.items()
        ]
