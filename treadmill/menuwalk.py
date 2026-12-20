"""Test 12's menu walk: a seeded random walk over the main menu's moves, each
one checked on the screen against a model of where the menu must be.

The moves are the menu's own keys (``MainMenu.asm``): F1, F3 or F5 for a
source's root, RETURN on a directory of the page (its page 1), the up arrow
for the parent (page 1 again; Teensy Mem has one level, so its root), CRSR
RIGHT and LEFT for the next and previous page (wrapping, a single page
staying put), HOME for page 1, and F6 for the SID info page with SPACE back
to the same listing. RETURN never lands on a file, so nothing launches.

The model knows the source, the directory and the page after every move.
The first time it sees a page of a directory it learns the page's entries
and the directory's page count, after checking what any listing must hold
(a full page before the last, the up-dir entry on page 1 off the root and
never at it); every later sight of that page must show the same. So a wrong
directory, a wrong page, a page count that moves or a listing drawn wrong
all stop the walk at the step that showed them. The one exception is a
directory whose page count the menu prints as no number (``PRINTS_BELOW``):
no page of it could be checked, so the walk logs it, goes back up, and never
enters it again.

Before the first move the walk asks the board over serial for each card's
root. It stops if the board finds no SD card: the card's root would be one
"<Empty>" page, and a walk of Teensy Mem alone would pass. A USB drive need
not be there; the record says whether it was.

Every read is ``exact``: by DMA where the board allows it, so a TR+ walk
compares screen RAM and never a misread row; by video on a plain TR. By
video the walk never enters a page's top entry. Every listing is read with
the selection there, drawn reversed, and a reversed "_" read as a space
until backlog 9 was fixed; no walk by video has entered one since, to show
that a name learned from that row matches the path row the move lands on.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable

from treadmill.board import Board
from treadmill.c64.keys import CRSR_DOWN, CRSR_LEFT, CRSR_RIGHT, F6, HOME, RETURN, SPACE, UP_ARROW
from treadmill.c64.menu import (
    EMPTY, ITEMS_PER_PAGE, MARK_DIR, PRINTS_BELOW, SOURCE_KEYS, SOURCES, UP_DIR, Entry, Listing, MenuDriver,
    MenuError, path_row,
)
from treadmill.errors import TreadmillError
from treadmill.link import LinkError, Refused
from treadmill.observe.channels import ScreenError

# How often a move is drawn, among those the page allows: into a directory most, since it is what
# finds new pages; out often enough that the walk does not only go deeper.
WEIGHTS = {"source": 1, "into": 3, "out": 2, "next": 2, "prev": 1, "home": 1, "sid": 1}
CHECK_EVERY = 20                 # moves between the board checks: main image, not Busy, no crash report
SID_TITLE = "SID Info Page:"     # MsgSIDInfo1
MOVE_S = 30.0                    # a move's listing: a card directory of many files loads first
# A second read this long after the first, before a page is learned or a mismatch called: two reads
# in a row can agree on a page the menu is still drawing, as a find() on a C128 once did.
REDRAW_S = 0.5
SETTLE_S = 5.0


class WalkMismatch(TreadmillError):
    """The screen and the model disagree; ``step`` is the move that showed it."""

    def __init__(self, step: "Step", why: str, screen: str = ""):
        super().__init__(f"step {step.n} ({step.describe()}): {why}")
        self.step, self.why, self.screen = step, why, screen


class NoCard(TreadmillError):
    """The board finds no SD card, so the walk does not start."""


@dataclass(frozen=True)
class Place:
    drive: str           # a SOURCES key
    path: str            # "/" or the directory's path from its root: "/Games", "/treadmill/sub"
    page: int

    def describe(self) -> str:
        return f"{SOURCES[self.drive]} {self.path} p{self.page}"


@dataclass
class Step:
    n: int
    move: str
    detail: str
    expect: Place
    seconds: float = 0.0

    def describe(self) -> str:
        return f"{self.move}{' ' + self.detail if self.detail else ''} -> {self.expect.describe()}"


@dataclass
class WalkModel:
    """What the walk has learned: each directory's page count and each page's entries."""
    pages: dict[tuple[str, str], int] = field(default_factory=dict)
    seen: dict[tuple[str, str, int], tuple[Entry, ...]] = field(default_factory=dict)

    def knows(self, place: Place) -> bool:
        return (place.drive, place.path, place.page) in self.seen

    def at(self, place: Place, listing: Listing) -> bool:
        """Whether ``listing`` is the page ``place`` names, whatever it lists."""
        return (listing.source == SOURCES[place.drive] and listing.path == path_row(place.path)
                and listing.page[0] == place.page)

    def check(self, place: Place, listing: Listing) -> str | None:
        """Why ``listing`` is not what ``place`` must show, or None; a page
        seen for the first time is checked for what any listing holds and learned."""
        if not self.at(place, listing):
            return (f"the screen shows {listing.source} {listing.path} page {listing.page[0]}, "
                    f"not {SOURCES[place.drive]} {path_row(place.path)} page {place.page}")
        count = listing.page[1]
        known = self.pages.get((place.drive, place.path))
        if known is not None and count != known:
            return f"{place.path} has {count} page(s) now, {known} before"
        entries = listing.entries
        before = self.seen.get((place.drive, place.path, place.page))
        if before is not None:
            if entries != before:
                return f"page {place.page} of {place.path} lists {_names(entries)}, before {_names(before)}"
            return None
        why = _malformed(place, listing)
        if why:
            return why
        self.pages[(place.drive, place.path)] = count
        self.seen[(place.drive, place.path, place.page)] = entries
        return None


def _names(entries) -> list[str]:
    return [e.name for e in entries]


def _malformed(place: Place, listing: Listing) -> str | None:
    """What no listing of ``place`` may show: a page past the count, a short
    page before the last, the up-dir entry missing off the root or shown at
    it. The firmware sorts the up-dir entry with the rest (``LoadDirectory``),
    so a name such as "!readme" comes before it."""
    page, count = listing.page
    entries = listing.entries
    if count < 1 or page > count:
        return f"page {page} of {count}"
    if not entries or len(entries) > ITEMS_PER_PAGE:
        return f"{len(entries)} entries on page {page}"
    if page < count and len(entries) < ITEMS_PER_PAGE:
        return f"page {page} of {count} lists {len(entries)} entries, not {ITEMS_PER_PAGE}"
    up = any(e.name == UP_DIR for e in entries)
    if place.path == "/" and up:
        return "the root lists the up-dir entry"
    if place.path != "/" and page == 1 and not up:
        return f"page 1 of {place.path} has no up-dir entry"
    return None


class MenuWalk:
    """The walk on one station: ``run()`` until a deadline or a number of moves."""

    def __init__(self, menu: MenuDriver, board: Board, seed: int, *, log: Callable[[str], None] = print):
        self.menu, self.board, self.seed, self.log = menu, board, seed, log
        self.rng = random.Random(seed)
        self.model = WalkModel()
        self.steps: list[Step] = []
        self.place = Place("teensy", "/", 1)
        self.listing: Listing | None = None
        self.checks = 0
        self.unprinted: set[tuple[str, str]] = set()     # (drive, path) of directories left unchecked
        self.usb: bool | None = None                     # whether the board found a USB drive (check_drives)

    # -- the walk ----------------------------------------------------------------

    def run(self, *, until: float | None = None, moves: int | None = None) -> None:
        """From the Teensy Mem root, moves until ``until`` (time.monotonic())
        passes or ``moves`` are made; a WalkMismatch or a failed board check
        stops it. Its link sends a command at once when nothing is waiting
        (``drain_when_pending``), as every opened board's does."""
        t0 = time.monotonic()
        self.board.link.drain_when_pending = True
        self.check_drives()
        self._go(Step(0, "source", "teensy", Place("teensy", "/", 1)), SOURCE_KEYS["teensy"])
        checked = len(self.steps)
        while (until is None or time.monotonic() < until) and (moves is None or len(self.steps) <= moves):
            self.move()
            if len(self.steps) - checked >= CHECK_EVERY:
                self.check_board(t0)
                checked = len(self.steps)
        self.check_board(t0)

    def check_drives(self) -> None:
        """The card roots the board lists over serial: NoCard when it finds no
        SD card (GetStorageDevice in FileTransfer.ino refuses), and ``usb``
        set to whether a USB drive's root opened."""
        link = self.board.link
        try:
            link.list_directory("/", "sd", take=1)
        except Refused as e:
            raise NoCard(f"the board finds no SD card ({e.text or e})") from None
        try:
            link.list_directory("/", "usb", take=1)
            self.usb = True
        except Refused:
            self.usb = False

    def move(self) -> Step:
        """One move, drawn from those the current page allows, made and checked."""
        place, entries = self.place, self.listing.entries if self.listing else ()
        dirs = self._enterable(place, entries)
        allowed = {m: w for m, w in WEIGHTS.items()
                   if not (m == "into" and not dirs) and not (m == "out" and place.path == "/")}
        move = self.rng.choices(list(allowed), weights=list(allowed.values()))[0]
        n = len(self.steps)
        count = self.model.pages.get((place.drive, place.path), 1)
        if move == "source":
            drive = self.rng.choice(list(SOURCES))
            return self._go(Step(n, move, drive, Place(drive, "/", 1)), SOURCE_KEYS[drive])
        if move == "into":
            i = self.rng.choice(dirs)
            name = entries[i].name
            keys = [HOME, *([CRSR_RIGHT] * (place.page - 1)), *([CRSR_DOWN] * i), RETURN]
            return self._go(Step(n, move, name, Place(place.drive, _child(place, name), 1)), *keys)
        if move == "out":
            return self._go(Step(n, move, "", Place(place.drive, _parent(place), 1)), UP_ARROW)
        if move == "next":
            return self._go(Step(n, move, "", Place(place.drive, place.path, place.page % count + 1)), CRSR_RIGHT)
        if move == "prev":
            page = count if place.page == 1 else place.page - 1
            return self._go(Step(n, move, "", Place(place.drive, place.path, page)), CRSR_LEFT)
        if move == "home":
            return self._go(Step(n, move, "", Place(place.drive, place.path, 1)), HOME)
        return self._sid(Step(n, move, "", place))

    def _enterable(self, place: Place, entries: tuple[Entry, ...]) -> list[int]:
        """The indexes of the page's directories a move may enter: not the
        up-dir entry, not one left for its page count, and by video not the
        top entry, the selected one, which the menu draws reversed."""
        skip_top = self._by_video()
        return [i for i, e in enumerate(entries) if e.mark == MARK_DIR and e.name not in (UP_DIR, EMPTY)
                and (place.drive, _child(place, e.name)) not in self.unprinted and not (i == 0 and skip_top)]

    def _by_video(self) -> bool:
        screen = self.menu.screen
        return not (screen.link is not None and screen.dma_allowed())

    def _go(self, step: Step, *keys: int) -> Step:
        t0 = time.monotonic()
        self.steps.append(step)
        self.menu.press(*keys)
        self._arrive(step)
        step.seconds = time.monotonic() - t0
        return step

    def _sid(self, step: Step) -> Step:
        """F6, the SID info page, and SPACE back to the listing it left."""
        t0 = time.monotonic()
        self.steps.append(step)
        self.menu.press(F6)
        try:
            self.menu.screen.wait_text(SID_TITLE, timeout=MOVE_S, exact=True)
        except ScreenError as e:
            raise WalkMismatch(step, f"no SID info page after F6: {e}", _screen(self.menu)) from None
        self.menu.press(SPACE)
        self._arrive(step)
        step.seconds = time.monotonic() - t0
        return step

    def _arrive(self, step: Step) -> None:
        """The listing the step must reach, waited for, then checked against
        the model: settled first when the page is new, and again before a
        disagreement counts. A read may wait MOVE_S for its reply, since the
        board answers nothing while it loads a large directory."""
        try:
            with self.board.link.patient(MOVE_S):
                self._arrive_patiently(step)
        except LinkError as e:
            raise WalkMismatch(step, f"the board did not answer for {MOVE_S:g} s: {e}",
                               _screen(self.menu)) from None

    def _arrive_patiently(self, step: Step) -> None:
        try:
            try:
                listing = self.menu.wait(lambda l: self.model.at(step.expect, l), timeout=MOVE_S,
                                         what=step.expect.describe(), exact=True)
            except ScreenError:
                listing = self.menu.read(exact=True)
            if not self.model.knows(step.expect):
                listing = self._settled(listing)
            if listing.page[1] == 0 and step.expect.path != "/" and self.model.at(step.expect, listing):
                self._leave_unprinted(step)
                return
            why = self.model.check(step.expect, listing)
            if why:
                listing = self._settled(listing)
                why = self.model.check(step.expect, listing)
        except MenuError as e:
            raise WalkMismatch(step, str(e).splitlines()[0], _screen(self.menu)) from None
        if why:
            raise WalkMismatch(step, why, _screen(self.menu))
        self.place, self.listing = step.expect, listing

    def _leave_unprinted(self, step: Step) -> None:
        """The directory ``step`` reached shows no page count: logged, left by
        the up arrow as a step of its own, and kept out of every later move."""
        place = step.expect
        self.unprinted.add((place.drive, place.path))
        self.log(f"[walk] step {step.n}: {place.describe()} shows no page count "
                 f"({PRINTS_BELOW} pages or more); back up, not entered again")
        self.place = place
        self._go(Step(len(self.steps), "out", "(no page count)", Place(place.drive, _parent(place), 1)), UP_ARROW)

    def _settled(self, listing: Listing) -> Listing:
        """The listing once two reads REDRAW_S apart agree, or the last after SETTLE_S."""
        deadline = time.monotonic() + SETTLE_S
        while True:
            time.sleep(REDRAW_S)
            again = self.menu.read(exact=True)
            if again == listing or time.monotonic() >= deadline:
                return again
            listing = again

    # -- the board -----------------------------------------------------------------

    def check_board(self, since: float) -> None:
        """The board still at its main image, its menu answering (not Busy),
        and no crash report or boot banner since the walk began: a reboot
        comes back to the main image, so only its banner shows it."""
        self.checks += 1
        link = self.board.link
        link.drain_when_pending = True
        step = self.steps[-1]
        image = link.fw_check()
        if image != "main":
            raise WalkMismatch(step, f"the board answers as {image or 'nothing'}, not its main image")
        try:
            link.ping()
        except Refused as e:
            raise WalkMismatch(step, f"the menu is not answering: {e}") from None
        except LinkError as e:
            raise WalkMismatch(step, f"no ping reply: {e}") from None
        broken = [e for e in self.board.events.since(since) if e.kind in ("crash_report", "boot_banner")]
        if broken:
            raise WalkMismatch(step, f"a {broken[0].kind.replace('_', ' ')}: {broken[0].text}")

    def record(self) -> str:
        """The seed and every step, for the artifacts."""
        lines = [f"seed {self.seed}", f"{len(self.steps)} moves, {self.checks} board checks",
                 f"{len(self.model.seen)} pages of {len(self.model.pages)} directories seen"]
        if self.usb is not None:
            lines.append(f"drives: SD card, {'a USB drive' if self.usb else 'no USB drive'}")
        lines += [f"no page count shown (not checked): {SOURCES[d]} {p}" for d, p in sorted(self.unprinted)]
        lines += [f"{s.n:5d} {s.seconds:6.2f}s {s.describe()}" for s in self.steps]
        return "\n".join(lines) + "\n"


def _child(place: Place, name: str) -> str:
    """The path of directory entry ``name`` of ``place``: Teensy Mem's are
    whole paths ("/Games"), a card's are joined to its path."""
    return name if place.drive == "teensy" else f"{place.path.rstrip('/')}/{name[1:]}"


def _parent(place: Place) -> str:
    return "/" if place.drive == "teensy" else (place.path.rsplit("/", 1)[0] or "/")


def _screen(menu: MenuDriver) -> str:
    try:
        return menu.screen.read(exact=True).text()
    except (ScreenError, LinkError) as e:
        return f"(the screen could not be read: {e})"
