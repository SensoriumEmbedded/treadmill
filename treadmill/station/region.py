"""The machine's video standard, switched by whatever the station has for it.

A Kawari C64 is switched by the keyboard board's ``V`` (``kawari.py``). A
C64 Ultimate switches itself: its System Mode setting, set over its REST
API, reclocks the machine for the other standard without resetting it, so
the C64 is reset afterwards (REST's ``machine:reset``, which a TR+ senses;
a plain TR resets it itself) and the TeensyROM, which measures the standard
when its menu starts, reports the new one on its banner. The banner is the
check on both paths. ``run --region`` and the recovery ladder's power rung,
which undoes either switch, come through ``set_standard`` here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from treadmill.errors import TreadmillError
from treadmill.link.trlink import NotAllowed

if TYPE_CHECKING:
    from treadmill.board import Board

STANDARDS = ("PAL", "NTSC")
OTHER = {"PAL": "NTSC", "NTSC": "PAL"}
U64_SETTLE_S = 0.5      # after the PUT: the Ultimate's PLLs and HDMI re-lock before the C64 is reset under them


class RegionError(TreadmillError):
    """The switch was made, and the C64 is not in the standard asked for."""


def set_standard(board: Board, standard: str, log=print) -> bool:
    """Put the C64 in ``standard`` (PAL or NTSC); True when it was switched.
    A C64 already in it is left alone. A C64 Ultimate is switched through
    its System Mode, anything else through the keyboard board's ``V``."""
    standard = standard.upper()
    if standard not in STANDARDS:
        raise ValueError(f"video standard {standard!r}; PAL or NTSC")
    if board.station.standard == standard:
        return False
    if board.station.machine.is_c64u:
        return _switch_u64(board, standard, log)
    from treadmill.station.kawari import set_standard as kawari_set_standard

    return kawari_set_standard(board, standard, log)


def _switch_u64(board: Board, standard: str, log=print) -> bool:
    """System Mode over REST, the C64 reset, the menu back and the banner's
    standard checked. The station's TOD rate follows, where a keyboard board
    drives one."""
    import time

    st = board.station
    if board.u64 is None or not st.has("region_switch"):
        why = f" (C64 Ultimate: {board.u64_problem})" if board.u64_problem else ""
        if not why and st.machine.region.lower() != "switchable":
            why = f' (its region is "{st.machine.region}", not "switchable")'
        raise NotAllowed(f"station {st.id} runs {st.standard or 'an unknown standard'} and lacks "
                         f"region_switch{why}, so it cannot switch to {standard}")
    board.u64.set_system_mode(standard)
    log(f"[u64] System Mode set to {standard}; resetting the C64 so the TR measures the standard again")
    time.sleep(U64_SETTLE_S)
    if st.has("reset_sense", "ext_reset"):
        board.ext_reset()
    else:
        board.reset()
    board.wait_for_menu()
    board.probe()
    got = board.station.standard
    if got != standard:
        raise RegionError(f"System Mode {standard} left the C64 in {got or 'an unknown standard'} by the TR's "
                          f"banner: the Ultimate reports System Mode {board.u64.system_mode()}")
    board.apply_tod()
    return True
