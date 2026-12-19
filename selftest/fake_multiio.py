"""The Multi IO Special IO's set as the fake board keeps it: the firmware's
``IOServices.h`` in miniature, as a TR+ build has it (no TDrive agent). A
set fits when no two of its services hold the same resource or answer the
same register; a set is offered when it fits and is tested (one service, or
TDrive KERNAL with SwiftLink, the REU or both), or with untested sets
allowed; a row key steps its row to the next setting that leaves an offered
set; a row that is Off and has no such setting shows ``--``."""

from __future__ import annotations

from treadmill.c64.settings import MULTI_IO_ROWS, NONE_FITS, SERVICES, SPECIAL_IO_ROW, TDRIVE_ROW, UNTESTED_ROW

NMI, IRQ, CYCLE_HOOK, SNOOP_OWNER, SNOOP_BORROW, RAM_BANKS, DRIVE = (
    "nmi", "irq", "cycle hook", "snoop owner", "snoop borrow", "RAM banks", "drive")
RESOURCES = {"MIDI": {IRQ}, "SwiftLink": {CYCLE_HOOK, NMI}, "REU": {SNOOP_BORROW, IRQ, RAM_BANKS},
             "GeoRAM": {RAM_BANKS}, "USB Mouse": set(), TDRIVE_ROW: {SNOOP_OWNER, DRIVE},
             "Kernal Replace": {SNOOP_OWNER}, "Debug": set()}
TESTED = ({TDRIVE_ROW, "SwiftLink"}, {TDRIVE_ROW, "SwiftLink", "REU"}, {TDRIVE_ROW, "REU"})
UNAVAILABLE = {(TDRIVE_ROW, "Agent")}     # the agent is the plain TR's TDrive


def _registers(name: str, setting: str, running: dict[str, str]) -> set[tuple[int, int]]:
    """(page, offset) each register ``name`` answers at ``setting`` beside ``running`` (IOS_Map)."""
    def span(page: int, lo: int, hi: int) -> set[tuple[int, int]]:
        return {(page, a) for a in range(lo, hi + 1)}
    if name == "MIDI":
        return {"Datel/Siel": span(1, 4, 7), "Passport/Sent": span(1, 8, 9)}.get(setting, span(1, 0, 3))
    if name == "SwiftLink":
        return span(1, 0, 3) | span(1, 7, 7)
    if name == "REU":
        return span(2, 0, 0x0A)
    if name == "GeoRAM":
        return span(1, 0, 0xFF) | span(2, 0x80, 0xFF)
    if name == "USB Mouse":
        return span(1, 0, 5) if "REU" in running else span(2, 0, 5) | span(2, 0x10, 0x12)
    if name == TDRIVE_ROW:
        return span(1, 0x10, 0x1A) | span(2, 0x80, 0xFF)
    return set()


class FakeMultiIO:
    def __init__(self, **rows: str):
        self.rows = {name: f.settings[0] for name, f in MULTI_IO_ROWS.items()}
        self.rows.update({name.replace("_", " "): s for name, s in rows.items()})

    @staticmethod
    def running(rows: dict[str, str]) -> dict[str, str]:
        return {n: rows[n] for n in SERVICES if rows[n] != "Off"}

    @classmethod
    def fits(cls, rows: dict[str, str]) -> bool:
        running = cls.running(rows)
        held: set[str] = set()
        answered: set[tuple[int, int]] = set()
        for name, setting in running.items():
            if (name, setting) in UNAVAILABLE or held & RESOURCES[name]:
                return False
            held |= RESOURCES[name]
            regs = _registers(name, setting, running)
            if answered & regs:
                return False
            answered |= regs
        return True

    @classmethod
    def offered(cls, rows: dict[str, str]) -> bool:
        if not cls.fits(rows):
            return False
        services = set(cls.running(rows)) - {"Debug"}
        return len(services) <= 1 or services in TESTED or rows[UNTESTED_ROW] == "Allow"

    def key(self, name: str) -> None:
        """``a`` turns Special IO On or Off; a row key, only while it is On,
        steps the row on to its next setting that leaves an offered set
        (IOS_StepRow): hiding untested sets while the set is one clears it."""
        settings = MULTI_IO_ROWS[name].settings
        if name == SPECIAL_IO_ROW:
            self.rows[name] = "Off" if self.rows[name] == "On" else "On"
            return
        if self.rows[SPECIAL_IO_ROW] != "On":
            return
        current = settings.index(self.rows[name])
        for k in range(1, len(settings) + 1):
            n = (current + k) % len(settings)
            trial = {**self.rows, name: settings[n]}
            if self.offered(trial):
                self.rows = trial
                return
            if name == UNTESTED_ROW and n == 0:
                self.rows = {**trial, **{s: "Off" for s in SERVICES}}
                return

    def can_run(self, name: str) -> bool:
        return any(self.offered({**self.rows, name: s}) for s in MULTI_IO_ROWS[name].settings[1:])

    def fields(self) -> dict[str, str]:
        """rsstMultiIO as the page shows it: each row's setting, ``--`` for
        a service that is Off with nothing it could switch on to."""
        return {name: NONE_FITS if name in SERVICES and setting == "Off" and not self.can_run(name) else setting
                for name, setting in self.rows.items()}

    def serves(self, name: str) -> bool:
        """What a launched PRG runs beside: the set, while Special IO is On."""
        return self.rows[SPECIAL_IO_ROW] == "On" and self.rows[name] != "Off"
