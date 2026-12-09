"""Simulated Ambit and LED pulser for tests and manual runs of the Ambit dialog.

The Ambit model reproduces the serial behavior of the firmware source, and
each rule names the firmware line it comes from. The pulser model reproduces
only what the client notebook shows, because its firmware is unavailable.
"""

from tools.ambit_sim.ambit_model import AmbitFaults, AmbitModel, Variant
from tools.ambit_sim.clock import VirtualClock
from tools.ambit_sim.pulser_model import PulserModel
from tools.ambit_sim.sim_serial import SimPorts, SimSerial

__all__ = [
    "AmbitFaults",
    "AmbitModel",
    "PulserModel",
    "SimPorts",
    "SimSerial",
    "Variant",
    "VirtualClock",
]
