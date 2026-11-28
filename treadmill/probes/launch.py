"""launch: a cartridge or program as the load, judged on nothing.

A companion that counts from the TeensyROM's side (dblsample) needs the C64
to be running the software a knob fails under, not a verdict on it. A game
is that software, but the game probe judges its picture, and a game's
picture is a weak witness: its attract sequence changes screens, and a mask
learned on one fails the next. This probe only runs the file. It never
fails a point, so it is given with a probe that judges.

A value past an edge can crash the program, and nothing here would notice,
so every point starts from a fresh launch: before a point's samples
(``prepare``) the defaults go back, the C64 is reset to the menu, the file
is launched, ``settle`` seconds pass and ``keys`` are typed through the
keyboard board if given; then the point's values are set again. That
happens before any companion begins its count, so a count covers the
program at the value and nothing of the relaunch. A sample is ``dwell``
seconds of the program running.

It resets the C64 to relaunch, so it is not for a knob that times DMA.
"""

from __future__ import annotations

import time

from treadmill.board import Board
from treadmill.probes.game import game_source
from treadmill.sweeps import Sample, Setting, SweepError, at_defaults


class LaunchProbe:
    name = "launch"
    resets = True                 # every point relaunches through a reset
    judges = False                # its samples are always clean: a sweep needs another probe for a verdict

    def __init__(self, board: Board, game: str, *, kbd=None, keys: str | None = None, settle: float = 8.0,
                 dwell: float = 2.0, log=print):
        self.board = board
        self.local, self.drive, self.remote = game_source(game)
        self.kbd = kbd
        self.keys = keys
        self.settle = settle
        self.dwell = dwell
        self.log = log
        self.launches = 0

    def _launch(self) -> None:
        self.board.ensure_menu()
        self.board.link.launch(self.remote, self.drive)
        time.sleep(self.settle)
        if self.keys:
            self.kbd.type(self.keys)
            time.sleep(1.0)
        self.launches += 1

    def setup(self) -> None:
        if self.local is not None and not self.local.is_file():
            raise SweepError(f"the file to launch, {self.local}, is not a file")
        if self.keys and self.kbd is None:
            raise SweepError("the launch probe types its keys through the keyboard board, which the station lacks")
        if self.local is not None:
            self.board.ensure_menu()
            self.board.link.push_file(self.local.read_bytes(), self.remote, self.drive)
        self._launch()

    def prepare(self, label: str, setting: Setting | None = None) -> None:
        """A fresh launch at the defaults, before the point's samples and any
        companion's count."""
        with at_defaults(setting, always=True):        # a CPU knob past its edge may not boot the menu
            self.board.reset()
            self.board.wait_for_menu()
            self._launch()

    def sample(self, label: str, setting: Setting | None = None) -> Sample:
        time.sleep(self.dwell)
        return Sample(0, 1)

    def teardown(self) -> None:
        self.board.reset()
        self.board.wait_for_menu()

    def info(self) -> dict:
        return {"file": self.remote if self.local is None else self.local.name, "launches": self.launches,
                "settle": self.settle, "keys": bool(self.keys)}
