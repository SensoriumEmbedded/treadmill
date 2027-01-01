"""Assemble the suite's own C64 programs with ACME at test time: PRGs,
cartridge images wrapped as .crt files, and raw payloads a test writes into
memory by DMA.

The sources live next to this file; the assembler is the firmware
checkout's cached one (``tools/.cache/acme-*/**/acme``) or ``TREADMILL_ACME``.
Outputs land in the run's work root, never in the repository.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

from treadmill.errors import TreadmillError
from treadmill.firmware.checkout import DEFAULT_WORK_ROOT

SOURCES = Path(__file__).parent
PROGRAMS = {
    "allcodes_ug0": ("allcodes.a", {"CHARSET": 0, "PAGE": 0}),
    "allcodes_ug1": ("allcodes.a", {"CHARSET": 0, "PAGE": 1}),
    "allcodes_lu0": ("allcodes.a", {"CHARSET": 1, "PAGE": 0}),
    "allcodes_lu1": ("allcodes.a", {"CHARSET": 1, "PAGE": 1}),
    "hello": ("hello.a", {}),
    "reuclient": ("reuclient.a", {}),
    "reuclient_sprites": ("reuclient.a", {"SPRITES": 1}),
    "reuclient_ff00": ("reuclient.a", {"FF00": 1}),
    "reureadback": ("reureadback.a", {}),
    "reureadback_sprites": ("reureadback.a", {"SPRITES": 1}),
    "reureadback_hammer": ("reureadback.a", {"HAMMER": 1}),
    "reureadback_hammer_sprites": ("reureadback.a", {"HAMMER": 1, "SPRITES": 1}),
    "reureadback_swift": ("reureadback.a", {"HAMMER": 1, "SWIFT": 1}),
    "reustream": ("reustream.a", {}),
    "refresh": ("refresh.a", {}),
    "cpuwatch": ("cpuwatch.a", {}),
    "fkeyvec": ("fkeyvec.a", {}),
    # The stock KERNAL's filler run; the probe gives the machine's own (treadmill.probes.krread).
    "krread": ("krread.a", {"MARK": 0xE4B7, "LEN": 28, "FILL": 0xAA, "PAT": 0x0F}),
    "krwrites": ("krwrites.a", {"MARK": 0xE4B7, "HOME": 0}),
    "krscroll": ("krscroll.a", {}),
    "krhold": ("krhold.a", {}),
    # Loops to reset a C64 out of (treadmill.observe.resetring): a BRK through RAM and through
    # the KERNAL, a JMP, and that JMP under a timer IRQ or NMI every 27 cycles.
    "rstloop_brk": ("rstloop.a", {"BRKLOOP": 1}),
    "rstloop_brk_kernal": ("rstloop.a", {"BRKLOOP": 1, "KERNAL": 1}),
    "rstloop_jmp": ("rstloop.a", {}),
    "rstloop_irq": ("rstloop.a", {"IRQ": 1}),
    "rstloop_nmi": ("rstloop.a", {"NMI": 1}),
}
# Code with no load address, written into a running machine by DMA: the source
# sets its own origin, and ``origin`` is where the test writes it.
PAYLOADS = {
    "tputecho": ("tputecho.a", {}, 0xC000),
    "asidlog": ("asidlog.a", {}, 0xC000),
    "menuread": ("menuread.a", {}, 0xC000),
}

CHIP_SIZE = 0x2000
CRT_SIGNATURE = b"C64 CARTRIDGE   "


class Cartridge(NamedTuple):
    """Chips assembled back to back, wrapped as a .crt."""
    source: str
    defines: dict[str, int]
    hardware: int                   # the CRT hardware type
    name: str                       # the CRT name, 32 characters at most
    loads: tuple[int, ...]          # each chip's load address, in the order assembled
    lines: tuple[int, int]          # (EXROM, GAME) as the header gives them
    banks: tuple[int, ...] = ()     # each chip's bank; all 0 when empty
    chip_size: int = CHIP_SIZE      # every chip's size
    signature: bytes = CRT_SIGNATURE


# An EasyFlash image's header names Ultimax mode and its ROMH chips load at $A000.
CRT_EASYFLASH = 32
CRT_NORMAL = 0
CRT_SIGNATURE_C128 = b"C128 CARTRIDGE  "
CARTRIDGES = {
    # Bank 1 has a ROML only: the loop alternates the bank through $DE00 in 8K mode.
    "idread": Cartridge("idread.a", {}, CRT_EASYFLASH, "TREADMILL IDREAD", (0x8000, 0xA000, 0x8000), (1, 0),
                        (0, 0, 1)),
    # An 8K Ultimax image (EXROM high, GAME low): the TeensyROM serves it with its VIC cycles on.
    "vicrom": Cartridge("vicrom.a", {}, CRT_NORMAL, "TREADMILL VICROM", (0xE000,), (1, 0)),
    # With the CPU counting its own reads of ROMH from a loop in RAM.
    "vicrom-cpu": Cartridge("vicrom.a", {"CPU": 1}, CRT_NORMAL, "TREADMILL VICROM CPU", (0xE000,), (1, 0)),
    # And with the screen matrix and sprites in ROMH: the VIC reads those while Phi2 is high.
    "vicrom-high": Cartridge("vicrom.a", {"HIGH": 1, "CPU": 1}, CRT_NORMAL, "TREADMILL VICROM HIGH", (0xE000,),
                             (1, 0)),
    # Ultimax too: sprites in complementary pairs over blank characters, judged by the collision registers.
    "viccol": Cartridge("viccol.a", {}, CRT_NORMAL, "TREADMILL VICCOL", (0xE000,), (1, 0)),
    # And with the screen matrix and the sprites fetched from ROMH as well, while Phi2 is high.
    "viccol-high": Cartridge("viccol.a", {"HIGH": 1}, CRT_NORMAL, "TREADMILL VICCOL HIGH", (0xE000,), (1, 0)),
    # Bank 0 of a 2 MB EasyFlash image; treadmill.programs.easyflash adds the other banks.
    "efbanks": Cartridge("efbanks.a", {"LAST": 127, "LOOPFROM": 0, "ALIAS": 1}, CRT_EASYFLASH, "TREADMILL EFBANKS",
                         (0x8000, 0xA000), (1, 0)),
    # A C128 function ROM to the CRT spec (PR #59): 16 KB at $8000 and 16 KB at $C000, generic hardware.
    "c128cart": Cartridge("c128cart.a", {}, CRT_NORMAL, "TREADMILL C128 CART", (0x8000, 0xC000), (1, 1),
                          chip_size=0x4000, signature=CRT_SIGNATURE_C128),
    # Its ROML as a C64 16 KB cartridge lays it out, 8 KB at $8000 and $A000: no C128 layout.
    "c128cart-a000": Cartridge("c128cart.a", {"A000": 1}, CRT_NORMAL, "TREADMILL C128 A000", (0x8000, 0xA000),
                               (1, 1), signature=CRT_SIGNATURE_C128),
}
# The sparse grid allcodes.a draws: cell i of page p shows code p * 228 + i.
SPARSE_ROWS, SPARSE_COLS, SPARSE_CELLS = 12, 19, 228


def sparse_cell(i: int) -> int:
    """Screen cell index (0..999) of grid cell ``i``."""
    return (1 + 2 * (i // SPARSE_COLS)) * 40 + 1 + 2 * (i % SPARSE_COLS)


def sparse_pages() -> list[tuple[list[int], list[int]]]:
    """For each page, (screen cell indices, codes shown there)."""
    pages = []
    for page in range(2):
        first = page * SPARSE_CELLS
        count = SPARSE_CELLS if page == 0 else 256 - SPARSE_CELLS
        pages.append(([sparse_cell(i) for i in range(count)], [first + i for i in range(count)]))
    return pages
ACME_ENV = "TREADMILL_ACME"
PRG_LOAD = 0x0801
CRT_HEADER = 0x40


class AssembleError(TreadmillError):
    pass


def find_acme(primary: Path | None = None) -> Path | None:
    env = os.environ.get(ACME_ENV)
    if env:
        return Path(env)
    on_path = shutil.which("acme")
    if on_path:
        return Path(on_path)
    if primary is not None:
        hits = sorted(Path(primary).glob("tools/.cache/acme-*/**/acme.exe")) or \
            sorted(p for p in Path(primary).glob("tools/.cache/acme-*/**/acme") if p.is_file())
        if hits:
            return hits[-1]
    return None


def crt_image(rom: bytes, name: str, hardware: int, loads: tuple[int, ...], lines: tuple[int, int],
              banks: tuple[int, ...] = (), chip_size: int = CHIP_SIZE, signature: bytes = CRT_SIGNATURE) -> bytes:
    """A .crt file: the 64-byte header (``signature``, version 1.0, ``lines``
    as EXROM and GAME) and one CHIP packet per ``chip_size`` bytes of ``rom``,
    loading at ``loads`` in order, in ``banks`` (all bank 0 when empty). The
    format's multi-byte fields are big-endian."""
    if len(rom) != chip_size * len(loads):
        raise AssembleError(f"{len(loads)} chip(s) are {chip_size * len(loads)} bytes, not {len(rom)}")
    banks = banks or (0,) * len(loads)
    if len(banks) != len(loads):
        raise AssembleError(f"{len(loads)} chip(s) but {len(banks)} bank(s)")
    header = (signature + CRT_HEADER.to_bytes(4, "big") + (0x0100).to_bytes(2, "big")
              + hardware.to_bytes(2, "big") + bytes(lines) + bytes(6)
              + name.encode("ascii")[:32].ljust(32, bytes(1)))
    chips = b"".join(chip_packet(bank, load, rom[i * chip_size:(i + 1) * chip_size])
                     for i, (load, bank) in enumerate(zip(loads, banks)))
    return header + chips


def chip_packet(bank: int, load: int, rom: bytes) -> bytes:
    """One CHIP packet of a .crt: ``rom`` as a ROM chip (type 0) in ``bank``,
    loading at ``load``."""
    return (b"CHIP" + (0x10 + len(rom)).to_bytes(4, "big") + bytes(2) + bank.to_bytes(2, "big")
            + load.to_bytes(2, "big") + len(rom).to_bytes(2, "big") + rom)


def assemble(name: str, out_dir: Path | None = None, primary: Path | None = None,
             acme: Path | None = None, extra: dict[str, int] | None = None) -> Path:
    """``name`` from PROGRAMS, assembled to ``<out_dir>/<name>[-<extra>].prg``,
    from CARTRIDGES, to ``<name>.crt``, or from PAYLOADS, to a raw ``<name>.bin``
    assembled at its origin (the ``ORIGIN`` define); ``extra`` adds or
    overrides assembler defines (``{"COLOR": 14}``)."""
    cartridge = CARTRIDGES.get(name)
    payload = PAYLOADS.get(name)
    if cartridge is None and payload is None and name not in PROGRAMS:
        raise AssembleError(f"no program {name!r}; one of {', '.join([*PROGRAMS, *CARTRIDGES, *PAYLOADS])}")
    if cartridge:
        source, defines = cartridge.source, cartridge.defines
    elif payload:
        source, defines = payload[0], {**payload[1], "ORIGIN": payload[2]}
    else:
        source, defines = PROGRAMS[name]
    if extra:
        defines = {**defines, **extra}
        name += "".join(f"-{k.lower()}{v}" for k, v in sorted(extra.items()))
    acme = acme or find_acme(primary)
    if acme is None:
        raise AssembleError(f"ACME not found: set {ACME_ENV}, put acme on PATH, or point at a firmware "
                            "checkout with tools/.cache")
    out_dir = Path(out_dir or DEFAULT_WORK_ROOT / "programs")
    out_dir.mkdir(parents=True, exist_ok=True)
    plain = cartridge is not None or payload is not None
    out = out_dir / (f"{name}.bin" if plain else f"{name}.prg")
    cmd = [str(acme), "-f", "plain" if plain else "cbm", "-o", str(out)]
    cmd += [f"-D{k}={v}" for k, v in defines.items()]
    cmd.append(source)
    result = subprocess.run(cmd, cwd=str(SOURCES), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode != 0 or not out.is_file():
        raise AssembleError(f"acme failed for {name}:\n{result.stdout}{result.stderr}")
    data = out.read_bytes()
    if cartridge:
        crt = out.with_suffix(".crt")
        crt.write_bytes(crt_image(data, cartridge.name, cartridge.hardware, cartridge.loads, cartridge.lines,
                                  cartridge.banks, cartridge.chip_size, cartridge.signature))
        return crt
    if payload:
        if not data:
            raise AssembleError(f"{out} is empty")
        return out
    if len(data) < 3 or int.from_bytes(data[:2], "little") != PRG_LOAD:
        raise AssembleError(f"{out} does not load at ${PRG_LOAD:04X}")
    return out
