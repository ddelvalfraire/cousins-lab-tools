"""A clock that only moves when something waits on it, so long runs take milliseconds."""

import threading


class VirtualClock:
    def __init__(self, start=0.0):
        self._now = start
        self._lock = threading.Lock()

    def now(self):
        with self._lock:
            return self._now

    def advance_to(self, when):
        with self._lock:
            self._now = max(self._now, when)

    def sleep(self, seconds, stopped=None):
        # Returns True when `stopped` was already set, matching Event.wait.
        if stopped is not None and stopped.is_set():
            return True
        self.advance_to(self.now() + max(0.0, seconds))
        return stopped is not None and stopped.is_set()


class RealClock:
    """Seconds since construction, for the TCP server's real-time models."""

    def __init__(self):
        import time

        self._monotonic = time.monotonic
        self._start = time.monotonic()

    def now(self):
        return self._monotonic() - self._start
