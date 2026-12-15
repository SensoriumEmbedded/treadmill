"""game: a game cartridge judged by its picture against itself at the defaults.

A game is what the timing knobs are finally for, but it is not a test
program: its picture moves by itself, so the probe never compares it with a
stored reference. Every sample starts from a fresh launch at the defaults
(``prepare`` for the first of a point, a relaunch for each one after): the
C64 is reset to the menu, the game is launched, and once it is ready
``ref_crops`` crops of its view are taken ``ref_every`` seconds apart as the
sample's reference. Only then is the point's value set, so the value
changes what the game draws and nothing of its launch, and ``crops`` crops
are taken ``every`` seconds apart.

The judge: the pixels whose level spans more than ``LEVELS`` across the
reference's own crops move by themselves; they are masked, grown by
``MARGIN`` pixels. "Changed" counts the pixels outside the mask whose median
over the sample's crops is more than ``LEVELS`` from their median over the
reference's; the noise is the same count between the reference's two
halves. A sample is wrong when changed passes max(``WRONG_MIN``,
``WRONG_X`` x noise) and at least half its crops pass it on their own: a
torn capture frame or two cannot make a sample wrong, and a real failure is
in every frame.

The default game is the TeensyROM's own Jupiter Lander (``/Games`` in
Teensy memory, an 8K Ultimax image), viewed as the ship on its blue
instructions page: the ship, its three red thrusters (animated) and their
key labels. It is ready once that page is up. The page goes about 15 s
later, so the reference (five crops half a second apart) and the sample
(ten 0.8 s apart) fit inside it, only crops that show the page are judged,
and a sample with fewer than half its crops on the page is taken again from
a fresh launch; a second one fails the point, since at the defaults the
page holds that long. The judge was proved on 18 saved runs of these
stills from five machines: on the TeensyROM release values
(``nS_RWnReady`` 135, ``nS_PLAprop`` 178) a C64 in NTSC garbles the ship at
``nS_RWnReady`` 63, which scores 1,563, and every value a person called
clean scores 0, with the reference from another launch than the value, so
in another phase of the animation. That known-bad value is what the
probe's trust rests on: a sweep of ``nS_RWnReady`` on that machine has to
fail at 63, and a sweep that does not is a broken probe, not a margin.

Another game (``--game``) is viewed over the whole text area, is ready
``settle`` seconds after its launch, and has every crop judged. Its picture
has to hold one screen for the reference and the sample, or it fails at
the defaults, which the sweep reports.

The judge sees only the picture: a C64 that hangs on a picture that is
still right passes the point. Motion is no witness of a hang here, since
Jupiter Lander's page is nearly still a few seconds after it comes up. It
resets the C64 to relaunch, so it is not for a knob that times DMA.

Given the board's debug commands (``dbg``), it also asks for the knob
listing after every crop of a sample, and a listing that does not come
fails the point as a hang: the board went silent (a VIC-cycle hold past
its edge has silenced a TR+, BACKLOG 39 and 59), and the station's
recovery ladder brings it back, through the mains relay where that is the
only way. That makes it the probe that may walk ``nS_VICDHold`` past its
cap (``Sweep(past_cap=True)``).

A reset back to the menu from the game can leave the TeensyROM at "Boot: in
progress" for good, with the C64 at a BASIC warm start: a C128 in 64 mode
(#29) does it now and then, at the defaults, and a second reset brings the
menu back. The probe takes that one more reset, logs it and
counts it in ``boot_resets``; a menu still not up after it stops the sweep.
"""

from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np

from treadmill.board import Board
from treadmill.knobs import parse_listing
from treadmill.link import LinkError, TransportError
from treadmill.link.state import MENU_BOOTING
from treadmill.observe.calibrate import Calibration
from treadmill.observe.capture import FrameSource
from treadmill.errors import TreadmillError
from treadmill.sweeps import Sample, Setting, SweepError, at_defaults

LANDER = "teensy:/Games/Jupiter Lander"     # the default game, in the TeensyROM's own menu
# The ship's part of the instructions page, in C64 character cells: columns, then rows, as (from, to). The
# stills the judge was proved on took (380, 150)-(900, 380) of a 1280x720 frame, which on the C64 that
# failed in NTSC is these cells.
SHIP_CELLS = (9.5, 4.9, 30.6, 14.0)
PAGE_WAIT_S = 25.0                # from the launch to the instructions page
# The page goes about 15 s after it comes up: the reference, the value's setting and the sample fit inside.
CROPS, EVERY = 10, 0.8            # the sample
REF_EVERY = 0.5                   # the reference: half as many crops
LEVELS, MARGIN, WRONG_MIN, WRONG_X = 60, 7, 100, 4
FRAME_WAIT_S = 10.0


def game_source(spec: str) -> tuple[Path | None, str, str]:
    """``--game``: a file on the host (pushed to the card), or a file already
    on the board as ``sd:/path``, ``usb:/path`` or ``teensy:/path`` (its own
    menu). Returns (local file or None, drive, path on the drive)."""
    drive, sep, rest = spec.partition(":")
    if sep and drive.lower() in ("sd", "usb", "teensy") and rest.startswith("/"):
        return None, drive.lower(), rest
    return Path(spec), "sd", "/treadmill/game.crt"


def is_page(image: np.ndarray) -> bool:
    """Jupiter Lander's instructions page: the frame's middle is blue."""
    h, w = image.shape[:2]
    blue, green, red = (float(c) for c in np.median(image[h // 3:2 * h // 3, w // 4:3 * w // 4].reshape(-1, 3),
                                                    axis=0))
    return blue > red + 60 and blue > green + 60


# -- the judge --------------------------------------------------------------------------

def gray(crops) -> np.ndarray:
    return np.stack([cv2.cvtColor(c, cv2.COLOR_BGR2GRAY).astype(np.int16) if c.ndim == 3 else c.astype(np.int16)
                     for c in crops])


def moving_mask(reference) -> np.ndarray:
    """The pixels whose level spans more than LEVELS across the reference's crops, grown by MARGIN."""
    g = gray(reference)
    mask = ((g.max(axis=0) - g.min(axis=0)) > LEVELS).astype(np.uint8)
    return cv2.dilate(mask, np.ones((2 * MARGIN + 1, 2 * MARGIN + 1), np.uint8)) > 0


def changed(reference, crops, mask) -> int:
    """Pixels outside ``mask`` whose median over ``crops`` is more than LEVELS from their median over ``reference``."""
    diff = np.abs(np.median(gray(crops), axis=0) - np.median(gray(reference), axis=0)) > LEVELS
    return int(np.count_nonzero(diff & ~mask))


def judge(reference, crops) -> dict:
    mask = moving_mask(reference)
    half = len(reference) // 2
    noise = changed(reference[:half], reference[half:], mask)
    got = changed(reference, crops, mask)
    limit = max(WRONG_MIN, WRONG_X * noise)
    per_crop = [changed(reference, [c], mask) for c in crops]
    bad = sum(1 for v in per_crop if v > limit)
    return {"moving": int(np.count_nonzero(mask)), "noise": noise, "changed": got, "limit": limit,
            "per_crop": per_crop, "bad_crops": bad, "wrong": got > limit and 2 * bad >= len(crops)}


class GameProbe:
    name = "game"
    resets = True                 # every sample relaunches through a reset

    def __init__(self, board: Board, video: FrameSource | None, calibration: Calibration | None,
                 game: str | None = None, *, kbd=None, keys: str | None = None, settle: float = 8.0,
                 crops: int = CROPS, every: float | None = None, ref_crops: int | None = None,
                 ref_every: float | None = None, artifacts: Path | None = None, dbg=None, log=print):
        self.board = board
        self.video = video
        self.calibration = calibration
        self.lander = game is None
        self.local, self.drive, self.remote = game_source(LANDER if game is None else game)
        self.kbd = kbd
        self.keys = keys
        self.settle = settle
        self.crops = crops
        self.every = EVERY if every is None else every
        self.ref_crops = max(2, crops // 2) if ref_crops is None else ref_crops
        self.ref_every = REF_EVERY if ref_every is None else ref_every
        self.artifacts = Path(artifacts) if artifacts is not None else None
        self.dbg = dbg
        self.log = log
        self.reference: list[np.ndarray] | None = None
        self.fresh = False            # a launch whose reference no sample has used yet
        self.pending: str | None = None   # the board went silent as a relaunch set the value
        self.ready_after: float | None = None
        self.launches = 0
        self.sheets: list[str] = []
        self.silenced = 0             # samples in which the board stopped answering
        self.retaken = 0              # samples taken again for too few crops on the page
        self.boot_resets = 0          # second resets for a menu stuck at "Boot: in progress"

    @property
    def listens(self) -> bool:
        """It hears the board go silent: the listing is asked for after every crop."""
        return self.dbg is not None

    @property
    def min_judged(self) -> int:
        """Crops on the page a verdict needs: half the sample's, at least two."""
        return max(2, (self.crops + 1) // 2)

    # -- the picture --------------------------------------------------------------------

    def _view(self, frame) -> np.ndarray:
        x, y, w, h = self.calibration.text_area
        if self.lander:
            cw, ch = self.calibration.cell_w, self.calibration.cell_h
            c0, r0, c1, r1 = SHIP_CELLS
            return frame.image[int(y + r0 * ch):int(y + r1 * ch), int(x + c0 * cw):int(x + c1 * cw)].copy()
        return frame.image[int(y):int(y + h), int(x):int(x + w)].copy()

    def _take(self, count: int, every: float, listen: bool = False) -> tuple[list[np.ndarray], list[bool],
                                                                             str | None]:
        """``count`` crops ``every`` seconds apart, kept to that pace whatever
        a listing costs; for each, whether it shows the page (always, for
        another game); and, ``listen``ing, why the board stopped answering its
        listing after one, which ends the crops there."""
        crops, on_page, last = [], [], None
        t0 = time.monotonic()
        while len(crops) < count:
            last = self.video.next_frame(after=last, timeout=FRAME_WAIT_S)
            crops.append(self._view(last))
            on_page.append(is_page(last.image) if self.lander else True)
            if listen:
                try:
                    listed = parse_listing(self.dbg.listing())
                except TreadmillError as e:
                    listed, why = {}, f"{type(e).__name__}: {e}"
                else:
                    why = "no knob listing came"
                if not listed:
                    return crops, on_page, f"after crop {len(crops)} of {count}: {why}"
            if len(crops) < count:
                time.sleep(max(0.0, t0 + len(crops) * every - time.monotonic()))
        return crops, on_page, None

    # -- the C64 ------------------------------------------------------------------------

    def _ready(self) -> float | None:
        """Seconds from the launch until the game is ready; None when its page never came up."""
        t0 = time.monotonic()
        if not self.lander:
            time.sleep(self.settle)
            return round(time.monotonic() - t0, 1)
        last = None
        while time.monotonic() - t0 < PAGE_WAIT_S:
            last = self.video.next_frame(after=last, timeout=FRAME_WAIT_S)
            if is_page(last.image):
                return round(time.monotonic() - t0, 1)
            time.sleep(0.25)
        return None

    def _to_menu(self) -> None:
        """The C64 reset to the menu, with one more reset for a menu stuck booting."""
        self.board.reset()
        try:
            self.board.wait_for_menu()
        except LinkError:
            if not self._booting():
                raise
            self.boot_resets += 1
            self.log('[sweep] game: the menu stuck at "Boot: in progress" after the reset; resetting once more')
            self.board.reset()
            self.board.wait_for_menu()

    def _booting(self) -> bool:
        try:
            return self.board.state().kind == MENU_BOOTING
        except (LinkError, TransportError):
            return False

    def _launch(self) -> None:
        """A fresh launch, ready, and the reference taken on the page: all at the defaults."""
        for attempt in (1, 2):
            self._to_menu()
            self.board.link.launch(self.remote, self.drive)
            self.launches += 1
            self.ready_after = self._ready()
            if self.ready_after is not None:
                if self.keys:
                    self.kbd.type(self.keys)
                    time.sleep(1.0)
                crops, on_page, _ = self._take(self.ref_crops, self.ref_every)
                reference = [c for c, ok in zip(crops, on_page) if ok]
                if len(reference) >= 2:
                    self.reference, self.fresh = reference, True
                    return
            self.log(f"[sweep] game: no page to take a reference from at the defaults (launch {attempt})")
        raise SweepError(f"game: {self.remote} never held its instructions page at the defaults for a reference")

    def _answers(self) -> bool:
        try:
            return bool(parse_listing(self.dbg.listing()))
        except TreadmillError:
            return False

    def _relaunch(self, setting: Setting | None) -> str | None:
        """A fresh launch at the defaults, the value set again once the reference
        is taken; listening, why the board went silent as the value went in
        under the game, else None."""
        try:
            with at_defaults(setting, always=True):    # a CPU knob past its edge may not boot the menu
                self._launch()
        except SweepError as e:
            if not self.listens or self._answers():
                raise
            return f"as the value went in under the game ({e})"
        return None

    def _park(self, setting: Setting | None) -> None:
        """Listening: the C64 back at the menu, the value set there, so the
        sweep's next value never goes in under the game, where it could
        silence the board before a listing hears it."""
        if self.listens:
            with at_defaults(setting, always=True):
                self._to_menu()

    def setup(self) -> None:
        if self.video is None or self.calibration is None:
            raise SweepError("the game probe reads the picture: it needs the station's video and its calibration")
        if self.local is not None and not self.local.is_file():
            raise SweepError(f"the game {self.local} is not a file")
        if self.keys and self.kbd is None:
            raise SweepError("the game probe types its keys through the keyboard board, which the station lacks")
        if self.crops < 2 or self.ref_crops < 2:
            raise SweepError("the game probe needs at least two crops a sample and two for its reference")
        if self.local is not None:
            self.board.ensure_menu()
            self.board.link.push_file(self.local.read_bytes(), self.remote, self.drive)

    def prepare(self, label: str, setting: Setting | None = None) -> None:
        """A fresh launch and its reference at the defaults, before the point's first sample."""
        self.pending = self._relaunch(setting)

    def sample(self, label: str, setting: Setting | None = None) -> Sample:
        for attempt in (1, 2):
            if self.pending is None and not self.fresh:     # each sample its own launch: the page does not last
                self.pending = self._relaunch(setting)
            if self.pending is not None:
                why, self.pending = self.pending, None
                return self._silent(label, why, [], [])
            self.fresh = False
            crops, on_page, silent = self._take(self.crops, self.every, listen=self.listens)
            if silent is not None:
                return self._silent(label, silent, crops, on_page)
            judged = [c for c, ok in zip(crops, on_page) if ok]
            if len(judged) >= self.min_judged:
                break
            self.retaken += 1
            self.log(f"[sweep] game: {len(judged)} of {len(crops)} crops on the page at {label}; taking it again")
        else:
            self._park(setting)
            return Sample(1, 1, f"the instructions page was gone in {len(crops) - len(judged)} of {len(crops)} "
                                f"crops, twice", measure={"page_crops": len(judged), "crops": len(crops)})
        self._park(setting)
        got = judge(self.reference, judged)
        got.update(page_crops=len(judged), crops=len(crops))
        note = None
        if got["wrong"]:
            note = (f"{got['changed']} still pixels changed against the defaults, over the limit {got['limit']} "
                    f"(noise {got['noise']}), and in {got['bad_crops']} of {len(judged)} crops on their own")
            self._sheet(label, judged, got)
        elif not self.sheets:
            self._sheet(label, judged, got)              # one clean sheet, to see what the probe compared
        return Sample(int(got["wrong"]), 1, note, measure=got)

    def _silent(self, label: str, silent: str, crops: list, on_page: list[bool]) -> Sample:
        """The board stopped answering: back through the station's ladder, the mains relay if nothing else."""
        self.silenced += 1
        self.fresh = False
        self.log(f"[sweep] game: the board stopped answering at {label} ({silent}); bringing it back")
        self.board.ensure_menu()
        return Sample(1, 1, f"the board stopped answering {silent}", hung=True,
                      measure={"silent": silent, "crops": len(crops), "page_crops": sum(on_page)})

    def _sheet(self, label: str, crops: list[np.ndarray], got: dict) -> None:
        """The reference on top, the sample's crops below, for a person to look at."""
        if self.artifacts is None:
            return
        width = max(len(self.reference), 5)
        rows = [self.reference] + [crops[i:i + width] for i in range(0, len(crops), width)]
        blank = np.zeros_like(self.reference[0])
        sheet = np.vstack([np.hstack([c.copy() for c in r] + [blank] * (width - len(r))) for r in rows])
        band = np.zeros((40, sheet.shape[1], 3), dtype=sheet.dtype)
        cv2.putText(band, f"{label}: changed {got['changed']} px (limit {got['limit']}, noise {got['noise']}), "
                          f"{'WRONG' if got['wrong'] else 'right'}; top row at the defaults",
                    (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        self.artifacts.mkdir(parents=True, exist_ok=True)
        out = self.artifacts / f"game-{label}-{len(self.sheets) + 1:02d}.png"
        cv2.imwrite(str(out), np.vstack([band, sheet]))
        self.sheets.append(out.name)

    def teardown(self) -> None:
        self.reference, self.fresh, self.pending = None, False, None
        self._to_menu()

    def info(self) -> dict:
        return {"game": self.remote if self.local is None else self.local.name, "view": "ship" if self.lander
                else "text area", "crops": self.crops, "every": self.every, "ref_crops": self.ref_crops,
                "ref_every": self.ref_every, "launches": self.launches, "ready_after": self.ready_after,
                "levels": LEVELS, "margin": MARGIN, "wrong_min": WRONG_MIN, "wrong_x": WRONG_X,
                "sheets": self.sheets, "listens": self.listens, "silenced": self.silenced, "retaken": self.retaken,
                "boot_resets": self.boot_resets}
