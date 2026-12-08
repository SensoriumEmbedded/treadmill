"""Key codes as the KERNAL hands them to GETIN, and the ways a key reaches
a program.

The TeensyROM menu reads keys through GETIN, so a code written into the
KERNAL keyboard buffer by DMA is a key press to it; a program that scans
the keyboard matrix itself never sees one. Real keys on the matrix reach
any program: the keyboard board presses them (``HwKeys``), and so does a
C64 Ultimate's REST ``machine:input`` (``U64Keys``). Both hold keys by
matrix position (``Matrix``) and tap RESTORE.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Iterable, Protocol

from treadmill.errors import TreadmillError
from treadmill.station.u64 import INPUT_EVENTS, MATRIX_KEYS, RESTORE

if TYPE_CHECKING:
    from treadmill.station.kbd import KeyboardBoard
    from treadmill.station.u64 import U64

F1, F2, F3, F4, F5, F6, F7, F8 = 0x85, 0x89, 0x86, 0x8A, 0x87, 0x8B, 0x88, 0x8C
RETURN, SHIFT_RETURN = 0x0D, 0x8D
SPACE = 0x20
CRSR_UP, CRSR_DOWN, CRSR_LEFT, CRSR_RIGHT = 0x91, 0x11, 0x9D, 0x1D
HOME, CLEAR = 0x13, 0x93
UP_ARROW, LEFT_ARROW = 0x5E, 0x5F
DELETE, INSERT = 0x14, 0x94
STOP = 0x03

DMA_WAIT_S = 2.0        # longer than the C128's post-reset hold-off, the only wait a key should see
# A queued REST tap, key down and up: 2+1 ticks of the Ultimate's 20 ms input timer, 60.7 ms a key on Ultimate
# firmware 3.15 (its tests/e2e/doc/key-injection-rate.md) and about 60 ms on a C64 Ultimate with 1.2.1 (30 taps,
# first key down to last key up in 1.78 s). 100 ms leaves room for the request's own time.
TAP_S = 0.1
TAP_SETTLE_S = 0.1      # after the last tap's time, for the KERNAL's next scan
KEYS_PER_EVENT = 8      # machine:input's limit

# What the KERNAL's decode tables give GETIN for each matrix position (port A bit x 8 + port B bit):
# $EB81 plain, $EBC2 with SHIFT, as in the 901227-03 ROM. 01, 02 and 04 are the SHIFT, C= and CTRL keys.
KERNAL_PLAIN = bytes.fromhex(
    "14 0d 1d 88 85 86 87 11  33 57 41 34 5a 53 45 01  35 52 44 36 43 46 54 58  37 59 47 38 42 48 55 56"
    "39 49 4a 30 4d 4b 4f 4e  2b 50 4c 2d 2e 3a 40 2c  5c 2a 3b 13 01 3d 5e 2f  31 5f 04 32 20 02 51 03")
KERNAL_SHIFTED = bytes.fromhex(
    "94 8d 9d 8c 89 8a 8b 91  23 d7 c1 24 da d3 c5 01  25 d2 c4 26 c3 c6 d4 d8  27 d9 c7 28 c2 c8 d5 d6"
    "29 c9 ca 30 cd cb cf ce  db d0 cc dd 3e 5b ba 3c  a9 c0 5d 93 01 3d de 3f  21 5f 04 22 a0 02 d1 83")
MODIFIERS = (0x01, 0x02, 0x04)      # what the tables hold for SHIFT, C= and CTRL: no GETIN code


class Matrix:
    """Keys by matrix position, for holds (``hold``, ``kbd.hold``): the
    CIA1 port A bit, then the port B bit. RESTORE is not in the matrix; it
    is ``restore()``."""
    RETURN = "01"
    LSHIFT = "17"
    RSHIFT = "64"
    CTRL = "72"
    SPACE = "74"
    CBM = "75"
    RUN_STOP = "77"


# The keyboard board's typed text for the GETIN codes that are not their
# own character; see typed_text().
_NAMED = {
    F1: "{f1}", F2: "{f2}", F3: "{f3}", F4: "{f4}", F5: "{f5}", F6: "{f6}", F7: "{f7}", F8: "{f8}",
    RETURN: "{return}", SHIFT_RETURN: "{shift-return}",
    CRSR_UP: "{up}", CRSR_DOWN: "{down}", CRSR_LEFT: "{left}", CRSR_RIGHT: "{right}",
    HOME: "{home}", CLEAR: "{clr}", DELETE: "{del}", INSERT: "{inst}", STOP: "{stop}",
    UP_ARROW: "^", LEFT_ARROW: "_", 0x5C: "\\",      # ↑, ← and £ as the protocol spells them
}


class KeysUnavailable(TreadmillError):
    pass


class Keys(Protocol):
    def press(self, codes: bytes | list[int]) -> None: ...


class KernalKeys:
    """Keys through the KERNAL buffer by DMA: a TR+ main image, outside the
    board's DMA hold-off (a C128 just reset)."""

    def __init__(self, board):
        self.board = board

    def press(self, codes: bytes | list[int]) -> None:
        deadline = time.monotonic() + DMA_WAIT_S
        while not self.board.dma_allowed():
            if time.monotonic() > deadline:
                raise KeysUnavailable("DMA is not allowed now, so no key can be written")
            time.sleep(0.05)
        self.board.link.keys(bytes(codes))


def typed_text(codes: bytes | list[int]) -> str:
    """GETIN codes as the keyboard board's ``S`` text: each one the key, or
    SHIFT and the key, that gives that code in the C64's default character
    set. A letter is ``$41-$5A`` plain and ``$C1-$DA`` with SHIFT, which the
    protocol writes in lower and upper case."""
    out = []
    for c in codes:
        if c in _NAMED:
            out.append(_NAMED[c])
        elif 0x41 <= c <= 0x5A:
            out.append(chr(c).lower())
        elif 0xC1 <= c <= 0xDA:
            out.append(chr(c - 0x80))
        elif 0x20 <= c <= 0x40 or c in (0x5B, 0x5D):     # space, digits, symbols and their SHIFT forms
            out.append(chr(c))
        else:
            raise KeysUnavailable(f"GETIN code ${c:02X} has no key in the keyboard board's typed text")
    return "".join(out)


def matrix_keys(code: int) -> tuple[str, ...]:
    """The matrix positions that give GETIN ``code`` in the C64's default
    character set: its key, or SHIFT and its key, from the KERNAL's tables."""
    for table, shift in ((KERNAL_PLAIN, ()), (KERNAL_SHIFTED, (Matrix.LSHIFT,))):
        if code not in MODIFIERS and code in table:
            i = table.index(code)
            return (*shift, f"{i >> 3}{i & 7}")
    raise KeysUnavailable(f"GETIN code ${code:02X} has no key or SHIFT and key on the C64's matrix")


def positions(keys: str | Iterable[str]) -> list[str]:
    """Matrix positions from ``"17+12"`` or a list of them."""
    out = keys.split("+") if isinstance(keys, str) else list(keys)
    for p in out:
        if len(p) != 2 or not p.isdigit() or p[0] > "7" or p[1] > "7":
            raise ValueError(f"{p!r} is not a matrix position (port A bit, then port B bit, each 0-7)")
    return out


class HwKeys:
    """Keys pressed on the C64's matrix by the keyboard board: any program,
    any TR, about 10 keys a second (7 with SHIFT). One ``S`` per ``press()``,
    which returns once the last key is up."""

    def __init__(self, kbd: KeyboardBoard):
        self.kbd = kbd

    def press(self, codes: bytes | list[int]) -> None:
        self.kbd.type(typed_text(codes))

    def hold(self, keys: str | Iterable[str]) -> None:
        """Hold matrix positions down until ``release``."""
        self.kbd.hold(positions(keys))

    def release(self, keys: str | Iterable[str]) -> None:
        self.kbd.release(positions(keys))

    def release_all(self) -> None:
        self.kbd.abort()

    def restore(self, with_keys: str | Iterable[str] = ()) -> None:
        """Tap RESTORE, with ``with_keys`` held across it (``Matrix.RUN_STOP``)."""
        held = positions(with_keys)
        if held:
            self.kbd.hold(held)
        try:
            self.kbd.restore()
        finally:
            if held:
                self.kbd.release(held)


class U64Keys:
    """Keys pressed on the matrix by a C64 Ultimate's REST ``machine:input``
    (C64 Ultimate firmware 1.2.0 on, Ultimate 64 3.15 on): any program, any
    TR. ``press()`` queues one tap a key, SHIFT in the same tap where the
    code needs it, and returns once the last one's time is up. A hold stays
    until released, ``release_all`` or a reset of the machine. An Ultimate
    can take C= held at a RESTORE as its menu button (the Ultimate
    firmware's own tests expect it to open the menu), so a RESTORE with C=
    is for opening that menu, not for a program."""

    def __init__(self, client: U64, tap_s: float = TAP_S):
        self.client = client
        self.tap_s = tap_s

    def press(self, codes: bytes | list[int]) -> None:
        events = [_event("tap", matrix_keys(c)) for c in codes]
        t0 = time.monotonic()
        for i in range(0, len(events), INPUT_EVENTS):
            self.client.input(events[i:i + INPUT_EVENTS])
        if events:
            _sleep_until(t0 + len(events) * self.tap_s + TAP_SETTLE_S)

    def hold(self, keys: str | Iterable[str]) -> None:
        """Hold matrix positions down until ``release``."""
        self._send("press", positions(keys))

    def release(self, keys: str | Iterable[str]) -> None:
        self._send("release", positions(keys))

    def _send(self, transition: str, keys: list[str]) -> None:
        events = [_event(transition, keys[i:i + KEYS_PER_EVENT]) for i in range(0, len(keys), KEYS_PER_EVENT)]
        if events:
            self.client.input(events)

    def release_all(self) -> None:
        self.client.input([{"kind": "release_all"}])

    def restore(self, with_keys: str | Iterable[str] = ()) -> None:
        """Tap RESTORE, the keys of ``with_keys`` down in the same tap before
        the NMI line goes (``Matrix.RUN_STOP``)."""
        t0 = time.monotonic()
        event = _event("tap", positions(with_keys))
        event["inputs"].append(RESTORE)
        self.client.input([event])
        _sleep_until(t0 + self.tap_s + TAP_SETTLE_S)


def _event(transition: str, keys: Iterable[str]) -> dict:
    return {"kind": "keyboard", "transition": transition, "inputs": [MATRIX_KEYS[int(p[0]) * 8 + int(p[1])]
                                                                      for p in keys]}


def _sleep_until(deadline: float) -> None:
    left = deadline - time.monotonic()
    if left > 0:
        time.sleep(left)
