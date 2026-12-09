"""Behavioral model of the LED pulser's serial interface.

The pulser firmware is unavailable, so this follows the client notebook only
(cell 3): commands `DAC,<ch>,<0-4094>,`, `LED_ON,<ch>,` and `LED_OFF,<ch>,`,
channel 2 blue, 4 red, 0 all, answered with `Done`. Everything the notebook
does not show is a parameter, so tests can cover each possibility.
"""

import bisect
import dataclasses
import itertools

CHANNELS = {2: "blue", 4: "red"}
# How long a partial command may sit before the model gives up on it. Unknown
# for the real pulser; only matters when `framing` requires a blank line.
COMMAND_IDLE_S = 0.05


@dataclasses.dataclass
class PulserFaults:
    # b"\n\n": a command runs only once a blank line follows it, as the
    # notebook always sends. b"\n": one line ending is enough.
    framing: bytes = b"\n"
    done_ending: bytes = b"\r\n"
    silent_after_power_s: float = 0.0  # input ignored while starting up
    ack_delay_s: float = 0.002
    # Command number (1-based, every command run) -> seconds before its Done.
    ack_delays: dict = dataclasses.field(default_factory=dict)
    no_reply: bool = False


class PulserModel:
    def __init__(self, faults=None, now=0.0):
        self.faults = faults or PulserFaults()
        self._out = []
        self._sequence = itertools.count()
        self._buffer = bytearray()
        self._buffer_at = now
        self.history = []  # (time, command text, accepted)
        self.levels = {}
        self.on = {}
        self.power_on(now)

    def power_on(self, now):
        # A reset loses every channel's level and state (inference; unknown).
        self._ready_at = now + self.faults.silent_after_power_s
        self._buffer.clear()
        self.levels = {channel: 0 for channel in CHANNELS}
        self.on = {channel: False for channel in CHANNELS}

    def lit(self, channel):
        return self.on[channel] and self.levels[channel] > 0

    def feed(self, data, now):
        if now < self._ready_at:
            return
        if self._buffer and now - self._buffer_at > COMMAND_IDLE_S:
            self._buffer.clear()
        self._buffer.extend(data)
        self._buffer_at = now
        framing = self.faults.framing
        while framing in self._buffer:
            line, _, rest = bytes(self._buffer).partition(framing)
            self._buffer = bytearray(rest)
            if line.strip():
                self._run(line.strip(), now)

    def _run(self, line, now):
        text = "".join(chr(b) for b in line if 0 < b < 128)
        parts = [part for part in text.split(",") if part != ""]
        accepted = self._apply(parts)
        self.history.append((now, text, accepted))
        if accepted and not self.faults.no_reply:
            delay = self.faults.ack_delays.get(
                len(self.history), self.faults.ack_delay_s
            )
            when = now + delay
            bisect.insort(
                self._out,
                (when, next(self._sequence), b"Done" + self.faults.done_ending),
            )

    def _apply(self, parts):
        try:
            if parts[0] == "DAC" and len(parts) == 3:
                channel, level = int(parts[1]), int(parts[2])
                if channel in CHANNELS and 0 <= level <= 4094:
                    self.levels[channel] = level
                    return True
            elif parts[0] in ("LED_ON", "LED_OFF") and len(parts) == 2:
                channel = int(parts[1])
                targets = list(CHANNELS) if channel == 0 else [channel]
                if all(target in CHANNELS for target in targets):
                    for target in targets:
                        self.on[target] = parts[0] == "LED_ON"
                    return True
        except (IndexError, ValueError):
            pass
        return False

    def read_ready(self, now):
        due = bisect.bisect_right(self._out, (now, float("inf"), b""))
        data = b"".join(chunk for _, _, chunk in self._out[:due])
        del self._out[:due]
        return data

    def next_event_time(self):
        return self._out[0][0] if self._out else None
