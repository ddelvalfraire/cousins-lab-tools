"""A simulated Ambit and LED pulser wired to the real acquisition code on a virtual clock."""

import csv
import json
import threading

from Code.Module_Main_1_3.Application.mainUI.ambit_controller import (
    family_paths,
    run_protocol,
)
from tools.ambit_sim import (
    AmbitFaults,
    AmbitModel,
    PulserModel,
    SimPorts,
    Variant,
    VirtualClock,
)
from tools.ambit_sim.pulser_model import PulserFaults

AMBIT_PORT = "COM4"
PULSER_PORT = "COM3"
OFFSET = 800.0


class Bench:
    def __init__(
        self,
        tmp_path,
        faults=None,
        variant=Variant.HJC_005,
        start="asleep",
        pulser_faults=None,
        with_pulser=False,
        seed=1,
        **port_options,
    ):
        self.clock = VirtualClock()
        self.ports = SimPorts(self.clock)
        self.ambit = AmbitModel(
            variant, faults or AmbitFaults(), start=start, now=0.0, seed=seed
        )
        self.ports.add(
            AMBIT_PORT,
            self.ambit,
            vid=0x1A86,
            pid=0x55D4,
            serial_number="5A7B0123",
            **port_options.pop("ambit_port", {}),
        )
        self.pulser = None
        if with_pulser or pulser_faults is not None:
            self.pulser = PulserModel(pulser_faults or PulserFaults())
            self.ports.add(
                PULSER_PORT,
                self.pulser,
                vid=0x303A,
                pid=0x1001,
                serial_number="P-01",
                **port_options.pop("pulser_port", {}),
            )
        self.paths = family_paths(str(tmp_path / "run.csv"))
        self.points = []
        self.stopped = threading.Event()

    def run(self, protocol, on_measurement=None, **options):
        def record(t, fluorescence):
            self.points.append((t, fluorescence))
            if on_measurement is not None:
                on_measurement(len(self.points))

        options.setdefault(
            "pulser_port", PULSER_PORT if self.pulser is not None else None
        )
        return run_protocol(
            AMBIT_PORT,
            protocol,
            OFFSET,
            self.paths["csv"],
            self.stopped,
            record,
            clock=self.clock,
            open_port=self.ports.open_port,
            **options,
        )

    def rows(self):
        with open(self.paths["csv"], newline="", encoding="utf-8") as file:
            return list(csv.DictReader(file))

    def metadata(self):
        with open(self.paths["metadata"], encoding="utf-8") as file:
            return json.load(file)

    def transcript(self):
        with open(self.paths["transcript"], encoding="utf-8") as file:
            return [json.loads(line) for line in file]

    def events(self, name, device="ambit"):
        return [
            r
            for r in self.transcript()
            if r.get("event") == name and r.get("dev") == device
        ]

    def sent(self, device="ambit"):
        return b"".join(
            bytes.fromhex(r["hex"])
            for r in self.transcript()
            if r.get("dev") == device and r.get("dir") == "tx"
        )

    def received(self, device="ambit"):
        return b"".join(
            bytes.fromhex(r["hex"])
            for r in self.transcript()
            if r.get("dev") == device and r.get("dir") == "rx"
        )

    def pulser_accepted(self):
        return [text for _, text, accepted in self.pulser.history if accepted]
