"""A C64 Ultimate's settings: the ones a TeensyROM needs, and its Kernal ROM.

The TeensyROM repository's ``docs/TeensyROM_C64U.cfg`` is the settings file
a C64 Ultimate's owner loads for a TeensyROM: the cartridge port given to
the external cartridge, the Ultimate's own devices moved out of
$DE00-$DFFF, the SIDs at $D400 and $D420. A run or a script on a C64
Ultimate station opens with each of its lines held against what the
Ultimate reports (``guard``), and so are Turbo Control and CPU Speed, since
a turbo changes every bus timing the suite measures. A SID socket the
Ultimate reports as ``Unmapped`` passes: the file moves a fitted chip out
of the TeensyROM's way, and an empty socket is out of it already.

The Kernal ROM setting names a file in the Ultimate's ROM folder, ``""``
its built-in Kernal. The station's ``kernal:`` capability comes from it
when the station opens (``kernal_name``), and ``set_kernal`` switches it
for a test and reboots the C64 into it.
"""

from __future__ import annotations

import configparser
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from treadmill.errors import EXIT_NO_STATION, TreadmillError
from treadmill.link.trlink import NotAllowed
from treadmill.station.u64 import KERNAL_ROM, U64, U64Error

if TYPE_CHECKING:
    from treadmill.board import Board

CFG = Path("docs") / "TeensyROM_C64U.cfg"
SENSED = b"Button detected"         # what a TR+ prints when it senses a reset it did not make
SENSED_S = 5.0                      # from the reboot's REST answer to that line; a switch took 3.1 s on a C64U
NO_TURBO = {("U64 Specific Settings", "Turbo Control"): "Off", ("U64 Specific Settings", "CPU Speed"): "1"}
UNMAPPED = "Unmapped"


class SettingsDrift(TreadmillError):
    """A C64 Ultimate's settings are not the ones the TeensyROM needs."""

    code = EXIT_NO_STATION


def wanted_settings(cfg: Path) -> dict[tuple[str, str], str]:
    """Every setting a TeensyROM settings file sets, by (category, item)."""
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",), comment_prefixes=(";",),
                                       inline_comment_prefixes=None, strict=False)
    parser.optionxform = str        # the Ultimate's item names are case-sensitive
    parser.read(cfg, encoding="utf-8")
    return {(section, item): value for section in parser.sections() for item, value in parser.items(section)}


def _same(have: object, want: str) -> bool:
    return str(have).strip().lower() == want.strip().lower()


def drift(client: U64, wanted: dict[tuple[str, str], str]) -> list[str]:
    """One line per setting the Ultimate has other than ``wanted``; none when
    all hold. A category is read once."""
    problems = []
    for category in dict.fromkeys(cat for cat, _ in wanted):
        items = client.config_category(category)
        for (cat, item), want in wanted.items():
            if cat != category:
                continue
            have = items.get(item)
            if have is None:
                problems.append(f"{cat} / {item}: the Ultimate has no such setting (wanted {want})")
            elif not _same(have, want) and not (item.startswith("SID Socket") and _same(have, UNMAPPED)):
                problems.append(f"{cat} / {item}: {str(have).strip()}, wanted {want}")
    return problems


def guard(board: Board, checkout: Path | None, log=print) -> None:
    """Hold a C64 Ultimate station's settings to the TeensyROM's, from
    ``checkout``'s settings file; SettingsDrift names each one that differs.
    A station that isn't a C64 Ultimate, or whose REST is off, passes; one
    whose checkout has no settings file passes with a log line saying so.
    ``board.u64_settings`` records which."""
    if board.u64 is None or not board.station.machine.is_c64u:
        return
    cfg = checkout / CFG if checkout else None
    if cfg is None or not cfg.is_file():
        board.u64_settings = f"not checked: no {CFG.as_posix()} in the firmware checkout"
        log(f"[u64] settings {board.u64_settings}")
        return
    try:
        problems = drift(board.u64, {**wanted_settings(cfg), **NO_TURBO})
    except U64Error as e:
        raise SettingsDrift(f"station {board.station.id}: the C64 Ultimate's settings could not be read: {e}") from None
    if problems:
        board.u64_settings = "drifted"
        lines = "\n  ".join(problems)
        raise SettingsDrift(f"station {board.station.id}: the C64 Ultimate's settings are not the ones a TeensyROM "
                            f"needs ({CFG.as_posix()} in the firmware checkout, and no turbo):\n  {lines}\n"
                            "Set them in the Ultimate's menu, or load that file there")
    board.u64_settings = "held"


def kernal_name(rom_file: str) -> str:
    """The name a ``kernal:`` capability carries for a Kernal ROM file:
    ``stock`` for the Ultimate's built-in Kernal."""
    if not rom_file:
        return "stock"
    low = rom_file.lower()
    if "jaffy" in low:
        return "JaffyDOS"
    if "jiffy" in low:
        return "JiffyDOS"
    return rom_file.rsplit(".", 1)[0]


def kernal_file(client: U64, want: str) -> str:
    """The Ultimate's Kernal ROM file for ``want``: one of its presets by
    file name, or by the name ``kernal_name`` gives it (``stock``,
    ``JiffyDOS``)."""
    presets = client.kernal_presets()
    if want in presets:
        return want
    match = [p for p in presets if kernal_name(p).lower() == want.lower()]
    if len(match) == 1:
        return match[0]
    offered = ", ".join(f"{p!r} ({kernal_name(p)})" for p in presets) or "none"
    raise NotAllowed(f"the C64 Ultimate has no Kernal ROM {want!r}; it offers {offered}")


def set_kernal(board: Board, want: str, log=print) -> str:
    """Switch the C64 Ultimate's Kernal ROM to ``want`` (see ``kernal_file``)
    and reboot the C64 into it: a plain reset keeps the Kernal it had. The
    setting is changed in memory only, so a power cycle brings back the
    owner's. The station's ``kernal:`` capability follows. Returns the file
    the setting held before, for putting it back."""
    if board.u64 is None:
        why = f" ({board.u64_problem})" if board.u64_problem else ""
        raise NotAllowed(f"station {board.station.id} has no C64 Ultimate REST to switch its Kernal{why}")
    client = board.u64
    file = kernal_file(client, want)
    before = client.kernal_rom()
    if file != before:
        client.set_config(*KERNAL_ROM, file)
        log(f"[u64] Kernal ROM set to {file!r} ({kernal_name(file)}); rebooting the C64 into it")
        t0 = time.monotonic()
        client.reboot()
        if board.station.has("reset_sense"):
            # The menu answers until the TR+ acts on the reset, so it is not yet the new Kernal's.
            deadline = t0 + SENSED_S
            while SENSED not in board.link.stream.tap.since(t0):
                if time.monotonic() >= deadline:
                    raise U64Error(f"the C64 Ultimate rebooted into Kernal ROM {file!r} and the TR+ did not sense "
                                   f"the reset within {SENSED_S:g} s", answered=True)
                time.sleep(0.05)
        board.wait_for_menu()
    board.set_machine(replace(board.station.machine, kernal=kernal_name(file)))
    return before
