"""Behavioral model of the Ambit firmware's serial interface.

Each rule cites the firmware line it reproduces: `hjc2023/ambit` at 64b3bf7
by default, and `Jan-IngenHousz-Institute/ambit` at 18ebf07 where marked J.
Times are in seconds on whatever clock the caller passes as `now`.
"""

import bisect
import dataclasses
import enum
import itertools
import math
import random

IDLE_MARKER = b"\x85"  # config.h:6 AMBIT_BOOT_IDLE
SLEEP_TIMER_WAKE_S = 10.0  # ambit-1.ino:106
UART_WAKE_EDGES = 3  # ambit-1.ino:91
COMMAND_IDLE_S = 0.200  # ambit-1.ino:185, Serial_Input_Chars(..., 200, ...)
# flush_serial(20) waits delay(1), then echoes only what is already waiting and
# returns as soon as the buffer is empty (data_utils.cpp:42-63).
FLUSH_S = 0.001
WATCHDOG_S = 30.0  # PAM.cpp:632
FIFO_POLL_LIMIT_S = 0.101  # PAM.cpp:686-691: delay(1), then up to 100 ms
# Not in the source: how long one ADPD conversion and one MLX read take. The
# notebook transcript shows replies at the 100 ms trigger spacing, and the MLX
# runs at 16 Hz (u_mlx.cpp:123), so both fit well inside these values.
MEASURE_S = 0.009
TEMPERATURE_S = 0.035
DARK_SIGNAL = 815  # S with no chlorophyll; the notebook uses OFFSET = 815.52 (cell 13)


class Variant(enum.Enum):
    HJC_004 = "hjc-0.0.4"  # before 2626fad: glued Extra, signed F and B
    HJC_005 = "hjc-0.0.5"  # 2626fad to 64b3bf7: [E] lines, unsigned F and B
    JII_14 = "jii-1.4"  # J v1.4.0: never sleeps on a text host, FW: in hello


@dataclasses.dataclass
class AmbitFaults:
    """Faults keyed by reading number (1-based, in the order the firmware measures)."""

    extra_fifo: dict = dataclasses.field(default_factory=dict)  # reading -> extra bytes
    short_read_at: int | None = None
    r_zero_at: set = dataclasses.field(default_factory=set)
    f_value: dict = dataclasses.field(default_factory=dict)  # reading -> F reading
    reply_delay: dict = dataclasses.field(
        default_factory=dict
    )  # reading -> extra seconds
    # Trigger number (1-based count of G bytes reaching the UART) -> lost.
    drop_trigger: set = dataclasses.field(default_factory=set)
    # Trigger number -> seconds the G spends in transit. Later bytes cannot
    # overtake it, so a long delay lands it in one batch with the next byte.
    delay_trigger: dict = dataclasses.field(default_factory=dict)
    # Temperature request number (1-based count of T bytes in runs) -> seconds
    # the read takes; the MLX driver retries for up to 2 s (mlx_dev.cpp:48-59).
    temperature_s: dict = dataclasses.field(default_factory=dict)
    line_before: dict = dataclasses.field(default_factory=dict)  # reading -> raw bytes
    reboot_at: float | None = None
    silent_from: float | None = None
    silent_from_trigger: int | None = None  # hangs when this G arrives
    end_run_at: float | None = None  # the run ends on its own, as the watchdog would
    # Bytes arriving this long after a UART wake are also lost.
    wake_loss_s: float = 0.0
    # Up to this many seconds of extra delay per host write, as USB frames and
    # OS scheduling add. Bytes stay in order.
    transit_jitter_s: float = 0.0
    # Reading -> seconds its line is held between the UART and the host (USB or
    # OS scheduling). Output cannot reorder, so later lines wait behind it.
    deliver_late: dict = dataclasses.field(default_factory=dict)
    hello_reply: bytes | None = None


class _State(enum.Enum):
    BOOTING = "booting"
    IDLE = "idle"
    FLUSHING = "flushing"  # flush_serial(20) before sleep, hjc only
    ASLEEP = "asleep"
    WAKING = "waking"
    COMMAND = "command"
    RUN = "run"


def rising_edges(byte):
    # One 8N1 frame on an idle-high line: start bit 0, data LSB first, stop bit 1.
    level, edges = 0, 0
    for bit in [(byte >> i) & 1 for i in range(8)] + [1]:
        if bit and not level:
            edges += 1
        level = bit
    return edges


class AmbitModel:
    def __init__(
        self,
        variant=Variant.HJC_005,
        faults=None,
        start="asleep",
        now=0.0,
        seed=1,
        external_light=None,
    ):
        self.variant = variant
        self.faults = faults or AmbitFaults()
        self.external_light = external_light or (lambda now: 0.0)
        self._random = random.Random(seed)
        self._transit_random = random.Random(seed + 1)
        self._rx = []  # (arrival, byte), arrival order
        self._last_arrival = now
        self._g_sent = 0
        self._temperatures = 0
        self._out = []  # (due, sequence, bytes)
        self._delivered_by = (
            now  # output is a byte stream: nothing overtakes an earlier line
        )
        self._sequence = itertools.count()
        self._t = now
        self.actinic = 0
        self.readings = 0
        self.triggers = 0
        self.unknown_inputs = 0
        self.runs = 0
        self.measured = []  # (T ms printed, actinic level while measuring), one per reading
        self.signals = []  # S printed, one per reading
        # "blank" has no chlorophyll: the Ambit reads only its dark signal.
        self.sample = "leaf"
        self._rebooted = False
        self._ended_early = False
        self._sleep_threshold = 0.1  # ambit-1.ino:21
        self._sleep_timer = now
        if start == "asleep":
            self._enter_sleep(now)
        elif start == "awake":
            self._state = _State.IDLE
            self._sleep_threshold = 30.0 if variant is not Variant.JII_14 else math.inf
        elif start == "booting":
            self._boot(now)
        elif start == "mid_run":
            # Left in a run by a host that died 5 s ago.
            self._start_run(now - 12.0, announce=False)
            self._watchdog = now - 5.0
        else:
            raise ValueError(f"Unknown start state {start!r}.")

    # --- host-facing interface -------------------------------------------

    def feed(self, data, now):
        self.advance(now)
        transit = self._transit_random.uniform(0.0, self.faults.transit_jitter_s)
        for byte in data:
            arrival = max(now + transit, self._last_arrival)
            if byte == ord("G"):
                self._g_sent += 1
                arrival += self.faults.delay_trigger.get(self._g_sent, 0.0)
            self._last_arrival = arrival
            self._rx.append((arrival, byte))
        self.advance(now)

    def advance(self, now):
        while True:
            when = self._next_internal_event()
            if when is None or when > now:
                break
            self._t = max(self._t, when)
            self._step()
        self._t = max(self._t, now)

    def read_ready(self, now):
        self.advance(now)
        due = bisect.bisect_right(self._out, (now, math.inf, b""))
        data = b"".join(chunk for _, _, chunk in self._out[:due])
        del self._out[:due]
        return data

    def next_event_time(self):
        times = [self._out[0][0]] if self._out else []
        internal = self._next_internal_event()
        if internal is not None:
            times.append(internal)
        return min(times) if times else None

    @property
    def state(self):
        return self._state.value

    # --- firmware ----------------------------------------------------------

    def _emit(self, when, data):
        when = max(when, self._delivered_by)
        self._delivered_by = when
        bisect.insort(self._out, (when, next(self._sequence), data))

    def _silent(self, when):
        return self.faults.silent_from is not None and when >= self.faults.silent_from

    def _next_internal_event(self):
        candidates = []
        if self.faults.reboot_at is not None and not self._rebooted:
            candidates.append(self.faults.reboot_at)
        if (
            self._state is _State.RUN
            and self.faults.end_run_at is not None
            and not self._ended_early
        ):
            candidates.append(self.faults.end_run_at)
        if self._rx:
            arrival = self._rx[0][0]
            if self._state is _State.RUN:
                arrival = max(arrival, self._free_at)
            elif self._state is _State.FLUSHING:
                arrival = max(arrival, self._flush_until)
            candidates.append(max(arrival, self._t))
        state = self._state
        if state is _State.BOOTING:
            candidates.append(self._boot_ready)
        elif state is _State.IDLE and math.isfinite(self._sleep_threshold):
            candidates.append(self._sleep_timer + self._sleep_threshold)
        elif state is _State.FLUSHING:
            candidates.append(self._flush_until)
        elif state is _State.ASLEEP:
            candidates.append(self._asleep_since + SLEEP_TIMER_WAKE_S)
        elif state is _State.WAKING:
            candidates.append(self._wake_done)
        elif state is _State.COMMAND:
            candidates.append(self._command_last + COMMAND_IDLE_S)
        elif state is _State.RUN and not self._rx:
            # The watchdog is only checked while no input is waiting (PAM.cpp:631-635).
            candidates.append(max(self._free_at, self._watchdog + WATCHDOG_S))
        return min(candidates) if candidates else None

    def _step(self):
        now = self._t
        if (
            self.faults.reboot_at is not None
            and not self._rebooted
            and now >= self.faults.reboot_at
        ):
            self._rebooted = True
            self._boot(now)
            return
        if (
            self._state is _State.RUN
            and self.faults.end_run_at is not None
            and not self._ended_early
            and now >= self.faults.end_run_at
        ):
            self._ended_early = True
            self._end_run(now)
            return
        if self._silent(now):
            self._rx.clear()
            self._out = [
                entry for entry in self._out if entry[0] < self.faults.silent_from
            ]
            self._state = _State.IDLE
            self._sleep_threshold = math.inf
            return
        handler = {
            _State.BOOTING: self._step_booting,
            _State.IDLE: self._step_idle,
            _State.FLUSHING: self._step_flushing,
            _State.ASLEEP: self._step_asleep,
            _State.WAKING: self._step_waking,
            _State.COMMAND: self._step_command,
            _State.RUN: self._step_run,
        }[self._state]
        handler(now)

    def _arrived(self, now):
        return bool(self._rx) and self._rx[0][0] <= now

    def _boot(self, now):
        # A reset prints the ROM log, then setup() prints BOOT and a timestamp
        # after delay(250) (ambit-1.ino:72-74), then the FW banner
        # (nvs1.cpp:112-113), then the idle marker on hjc (ambit-1.ino:103).
        self._state = _State.BOOTING
        self.actinic = 0
        self._emit(
            now,
            b"ESP-ROM:esp32c3-api1-20210207\r\nrst:0x1 (POWERON),boot:0xc (SPI_FAST_FLASH_BOOT)\r\n",
        )
        ready = now + 0.30
        self._emit(
            now + 0.25, b"BOOT\r\n" + f"{int((now + 0.25) * 1e6) % 10**7}\r\n".encode()
        )
        if self.variant is not Variant.HJC_004:
            version = "1.4.0" if self.variant is Variant.JII_14 else "0.0.6"
            self._emit(ready, b"FW: MAC:3485188e88fc\tSize:1048576\tDate:Mar 14 2026\n")
            self._emit(ready, f"FW: {version}\n".encode())
        if self.variant is not Variant.JII_14:
            self._emit(ready, IDLE_MARKER)  # J 9732b2f removed it from setup()
        self._boot_ready = ready

    def _step_booting(self, now):
        while self._arrived(now):
            self._rx.pop(0)  # The UART is not running yet.
        if now >= self._boot_ready:
            self._state = _State.IDLE
            self._sleep_threshold = (
                0.1 if self.variant is not Variant.JII_14 else math.inf
            )
            self._sleep_timer = now

    def _step_idle(self, now):
        if self._arrived(now):
            arrival, byte = self._rx[0]
            self._sleep_timer = arrival
            if byte > 127:
                # 0xFF is discarded (ambit-1.ino:127). Other high bytes go to the
                # binary protocol, which a text host never uses.
                self._rx.pop(0)
                return
            self._state = _State.COMMAND
            self._command = bytearray()
            self._command_last = arrival
            return
        if now >= self._sleep_timer + self._sleep_threshold:
            # ambit-1.ino:131-133: flush_serial(20), then light sleep.
            self._state = _State.FLUSHING
            self._flush_until = now + FLUSH_S

    def _step_flushing(self, now):
        if now < self._flush_until:
            return
        # The echo has no line ending, so it glues onto the next line printed.
        # Bytes above 126 are printed as decimal text: 0xFF comes back as "255".
        echo = bytearray()
        while self._arrived(now):
            _, byte = self._rx.pop(0)
            echo += bytes([byte]) if byte < 127 else str(byte).encode()
        if echo:
            self._emit(now, bytes(echo))
        self._enter_sleep(now)

    def _enter_sleep(self, now):
        self._state = _State.ASLEEP
        self._asleep_since = now
        self._edges = 0

    def _step_asleep(self, now):
        while self._arrived(now):
            arrival, byte = self._rx.pop(0)
            # ESP-IDF: the character that completes the wake threshold, and all
            # before it, are lost.
            self._edges += rising_edges(byte)
            if self._edges >= UART_WAKE_EDGES:
                self._state = _State.WAKING
                self._wake_done = arrival + 0.002 + self.faults.wake_loss_s
                self._wake_threshold = 1.0  # ambit-1.ino:138-139, UART wake
                return
        if now >= self._asleep_since + SLEEP_TIMER_WAKE_S:
            self._state = _State.WAKING
            self._wake_done = now
            self._wake_threshold = 0.2  # ambit-1.ino:140-141, timer wake

    def _step_waking(self, now):
        while self._arrived(now) and self._rx[0][0] < self._wake_done:
            self._rx.pop(0)
        if now >= self._wake_done:
            self._emit(now, IDLE_MARKER)  # ambit-1.ino:144
            self._state = _State.IDLE
            self._sleep_timer = now
            self._sleep_threshold = self._wake_threshold

    def _step_command(self, now):
        # Serial_Input_Chars(choose, ":,", 200, 49) in serial.cpp: ends on ':' or
        # ',', after 200 ms without a character, or before a byte above 127.
        # CR and LF are dropped without restarting the 200 ms timer.
        while self._arrived(now):
            arrival, byte = self._rx[0]
            if arrival > self._command_last + COMMAND_IDLE_S:
                break
            if byte > 127:
                self._finish_command(arrival)
                return
            self._rx.pop(0)
            if byte in b":,":
                self._finish_command(arrival)
                return
            if byte in b"\r\n":
                continue
            self._command.append(byte)
            self._command_last = arrival
            if len(self._command) >= 49:
                self._finish_command(arrival)
                return
        if now >= self._command_last + COMMAND_IDLE_S:
            self._finish_command(self._command_last + COMMAND_IDLE_S)

    def _finish_command(self, when):
        command = bytes(self._command)
        self._state = _State.IDLE
        self._sleep_timer = when
        # ambit-1.ino:184. JII stays awake for a text host (J ambit-1.ino:140-249).
        self._sleep_threshold = 30.0 if self.variant is not Variant.JII_14 else math.inf
        if command == b"hello":
            self._emit(when, self._hello_reply())
        elif command == b"ww":
            self._emit(when, b"Start\r\n")  # do_command.h:80
            self._start_run(when + 0.006, announce=True)
        else:
            self._emit(when, b"BAD COMMAND\r\n")  # do_command.h:438-439

    def _hello_reply(self):
        if self.faults.hello_reply is not None:
            return self.faults.hello_reply
        if self.variant is Variant.JII_14:
            return b"NEW AmbitV003 Ready FW:1.4.0\r\n"  # J do_command.h:101-111
        return b"NEW Name Here Ready\r\n"  # do_command.h:70-75

    def _start_run(self, when, announce):
        self.runs += 1
        self._state = _State.RUN
        self._run_start = when
        self._watchdog = when
        self._free_at = when
        self._unknown_in_run = 0
        if announce:
            self._emit(when, b"Run\r\n")  # PAM.cpp:627

    def _step_run(self, now):
        if now < self._free_at:
            return
        if not self._arrived(now):
            if now >= self._watchdog + WATCHDOG_S:
                self._end_run(now)
            return
        t = now
        measure = False
        keep_running = True
        change_actinic = None
        # PAM.cpp:640-667: read every byte that is waiting.
        while self._arrived(t):
            _, byte = self._rx.pop(0)
            if byte == ord("G"):
                self.triggers += 1
                if self.triggers == self.faults.silent_from_trigger:
                    self.faults.silent_from = t
                    return
                if self.triggers in self.faults.drop_trigger:
                    continue
                measure = True
                self._watchdog = t
            elif byte == ord("E"):
                measure = False
                keep_running = False
            elif byte == ord("A"):
                t += 0.001
                if self._arrived(t):
                    change_actinic = self._rx.pop(0)[1]
            elif byte == ord("T"):
                # PAM.cpp:655-661 print inside this loop, before any measurement.
                self._temperatures += 1
                duration = self.faults.temperature_s.get(
                    self._temperatures, TEMPERATURE_S
                )
                t += duration
                elapsed = int((t - self._run_start) * 1000)
                self._emit(
                    t,
                    f"T:{elapsed},o:{21.5:.3f},a:{22.25:.3f},d:{int(duration * 1000)}\n".encode(),
                )
                self._watchdog = t
            else:
                self._unknown_in_run += 1
                self.unknown_inputs += 1
                if self._unknown_in_run > 200:
                    keep_running = False
        if not keep_running:
            self._end_run(t)
            return
        if change_actinic is not None:
            self.actinic = (
                change_actinic if change_actinic > 3 else 0
            )  # PAM.cpp:670-678
        if measure:
            self._measure(t)
        else:
            self._free_at = t

    def _measure(self, t):
        self.readings += 1
        k = self.readings
        faults = self.faults
        if k in faults.line_before:
            self._emit(t, faults.line_before[k])
        if faults.short_read_at == k:
            # PAM.cpp:692-695. hjc 0.0.4 and J print it without "[E] ".
            done = t + FIFO_POLL_LIMIT_S
            prefix = b"[E] " if self.variant is Variant.HJC_005 else b""
            self._emit(done, prefix + b"NOT ENOUGH IN FIFO\r\n")
            self._end_run(done)
            return
        done = t + MEASURE_S + faults.reply_delay.get(k, 0.0)
        line = b""
        if k in faults.extra_fifo:
            count = faults.extra_fifo[k]
            if self.variant is Variant.HJC_005:
                line += f"[E] Extra {count} byte in FIFO\n".encode()  # PAM.cpp:699
            else:
                line += f"Extra {count} byte in FIFO".encode()  # J PAM.cpp:2312-2315
        line += self._measurement_line(done, k)
        self._emit(done + faults.deliver_late.get(k, 0.0), line)
        self._free_at = done

    def _measurement_line(self, done, k):
        light = self.actinic / 255 + self.external_light(done)
        noise = self._random.gauss
        if self.sample == "blank":
            signal = round(DARK_SIGNAL + noise(0, 12))
        else:
            signal = round(5690 * (1 + 0.55 * light) + noise(0, 12))
        self.signals.append(signal)
        reference = 0 if k in self.faults.r_zero_at else round(369 + noise(0, 3))
        sun = self.faults.f_value.get(k, round(930 + noise(0, 3)))
        leaf = round(1477 + noise(0, 2))
        if self.variant is Variant.HJC_005:
            # PAM.cpp:714-716 print a uint32_t minus 65000 as unsigned.
            sun, leaf = sun % 2**32, leaf % 2**32
        elif self.variant is Variant.JII_14:
            # J calibration_math.h:179-184 clamps calibrated counts at 0.
            sun, leaf = max(sun, 0), max(leaf, 0)
        elapsed = int((done - self._run_start) * 1000)
        self.measured.append((elapsed, self.actinic))
        return f"T:{elapsed},S:{signal},R:{reference},F:{sun},B:{leaf}\r\n".encode()

    def _end_run(self, when):
        # PAM.cpp:732-735 turn the light off and print Stop; ww prints Exit
        # (do_command.h:81). Then loop() starts over with a 30 s sleep timer.
        self.actinic = 0
        self._emit(when, b"Stop\r\n")
        self._emit(when, b"Exit\r\n")
        self._state = _State.IDLE
        self._sleep_timer = when
        self._sleep_threshold = 30.0 if self.variant is not Variant.JII_14 else math.inf
