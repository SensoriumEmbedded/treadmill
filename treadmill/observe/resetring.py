"""A reset in the snoop tap's ring: the cycle /RESET fell in, and how the CPU started.

A TeensyROM+ image built with ``DbgSnoopTap`` records the C64's bus cycles
(``docs/ControlComms.md`` in the firmware, "Snoop Tap"). With bus detail
armed on every page (``ALL_PAGES``) each cycle is an entry of ARM cycle
stamp, address, data and info, where info holds the levels of /ROML, /ROMH,
/IO1, /IO2, BA and /RESET and whether the cycle was a read, and the
firmware's steps around a reset go in as marks (info ``MARK``, the step in
data). The firmware keeps the cycles up to the first assert mark and a
short run after it, none while /RESET is held, then half a ring from the
release mark, and freezes the ring until it is taken. In the rings this was
written on, a C128's 8502 had fetched its vector within 132 cycles of the
release mark; the smaller ring keeps 512 from it, and an image that also
defines ``DbgSnoopTapBigRing`` 16,384, with that many more before the assert
for ``--watch`` to replay.

A ring is saved as ``.ring.gz``: gzip of the tap's reply, header then
entries, oldest first.

What a ring is read for (the firmware's ``docs/Architecture/Constraints.md``,
"On a C128, /RESET must not fall in an interrupt's entry"): a C128 holds its
8502 where it stands while the Z80 starts, and a reset whose first low cycle
is the PCL push, the P push or the low vector read of a BRK, IRQ or NMI
entry is lost; so is one that falls while the VIC has stopped the 8502 in
that read. ``first_low`` names that cycle from the cycles before it alone,
because once /RESET is low the 8502 no longer finishes the sequence it was
in. ``start`` says whether the 8502 then ran its reset sequence.

A cycle is the CPU's own when BA is high or it is a write: a read with BA
low is one the VIC has stopped. The cycle after a bad line can still carry
the VIC's address with BA already high, so after an entry's three pushes
only a read of a vector's low byte counts as the CPU's.

As a program, ``python -m treadmill.observe.resetring``:

    <file>.ring.gz [--before N] [--after N]
        the ring summed up, then its cycles: the last N before the first
        assert mark (default 40), every mark, the first N after the release
        mark (default 120). Times are uS from the release mark. Lines: L
        /ROML, H /ROMH, 1 /IO1, 2 /IO2, B BA, R /RESET, a letter when high.
    <folder>... [--watch]
        one line per ring, then the cycle /RESET fell in against the start.
        ``--watch`` also replays "assert on the Nth read in a row with BA high" over
        the cycles before each assert and counts where it could have fired
        on an unsafe cycle or the one before it.
"""

from __future__ import annotations

import collections
import gzip
import sys
from dataclasses import dataclass
from pathlib import Path

from treadmill.link.trlink import SNOOP_ENTRY, SNOOP_HEADER, SnoopTake

ROML, ROMH, IO1, IO2, BA, RESET, READ = 1, 2, 4, 8, 16, 32, 64
MARK = 0xC8
(MK_LAUNCH, MK_FREED, MK_FALLBACK, MK_BTN_ASSERT, MK_ASSERT, MK_LINES, MK_HANDLER, MK_RELEASE,
 MK_DONE) = range(1, 10)
MARK_NAMES = {MK_LAUNCH: "launch", MK_FREED: "freed", MK_FALLBACK: "fall-back",
              MK_BTN_ASSERT: "assert(button)", MK_ASSERT: "assert", MK_LINES: "lines",
              MK_HANDLER: "handler", MK_RELEASE: "release", MK_DONE: "reset done"}
ALL_PAGES = bytes([1 | 2 | 64]) * 256      # every page: writes, reads, bus detail
C64_RESET = 0xFCE2                         # where the C64 KERNAL's reset vector points
PCL_PUSH, P_PUSH, VECTOR_LOW = "PCL push", "P push", "vector low read"
UNSAFE = (PCL_PUSH, P_PUSH, VECTOR_LOW)
VECTORS_LOW = (0xFFA, 0xFFC, 0xFFE)
MODE_SWITCH = 0xD505                       # the C128's MMU mode register
START_WITHIN = 200                         # CPU cycles after the hand-over to find the vector fetch in

Entry = tuple[int, int, int, int]


def save(path: Path, take: SnoopTake) -> None:
    head = SNOOP_HEADER.pack(take.hz, take.recorded, take.skipped, take.page_cycles,
                             1 if take.triggered else 0, len(take.entries))
    body = b"".join(SNOOP_ENTRY.pack(*e) for e in take.entries)
    Path(path).write_bytes(gzip.compress(head + body, 6))


def load(path: Path) -> SnoopTake:
    data = gzip.decompress(Path(path).read_bytes())
    hz, recorded, skipped, page_cycles, frozen, count = SNOOP_HEADER.unpack_from(data)
    body = data[SNOOP_HEADER.size:SNOOP_HEADER.size + count * SNOOP_ENTRY.size]
    return SnoopTake(hz, recorded, skipped, page_cycles, bool(frozen),
                     list(SNOOP_ENTRY.iter_unpack(body)))


def since(a: int, b: int) -> int:
    """Stamp a minus stamp b, in ARM cycles, across the 32-bit wrap."""
    d = (a - b) & 0xFFFFFFFF
    return d - 0x100000000 if d & 0x80000000 else d


def is_mark(e: Entry) -> bool:
    return e[3] == MARK


def lines(info: int) -> str:
    return "".join(c if info & bit else "-" for c, bit in
                   (("L", ROML), ("H", ROMH), ("1", IO1), ("2", IO2), ("B", BA), ("R", RESET)))


def cycle(e: Entry) -> str:
    """``0842r00``; a ``b`` after it when BA is low."""
    return f"{e[1]:04X}{'r' if e[3] & READ else 'W'}{e[2]:02X}{'' if e[3] & BA else 'b'}"


def line(i: int, e: Entry, hz: int, ref: int) -> str:
    us = since(e[0], ref) * 1e6 / hz
    if is_mark(e):
        return f"{i:6d} {us:12.1f} uS  == {MARK_NAMES.get(e[2], e[2])} =="
    return f"{i:6d} {us:12.1f} uS  ${e[1]:04X} {'r' if e[3] & READ else 'W'} {e[2]:02X}  {lines(e[3])}"


def _mark(entries: list[Entry], *steps: int) -> int | None:
    return next((i for i, e in enumerate(entries) if is_mark(e) and e[2] in steps), None)


def _taken(e: Entry) -> bool:
    return bool(e[3] & BA) or not e[3] & READ


def _stack_write(e: Entry) -> bool:
    # A C128 puts $D1xx on the port for $01xx in the cycle /RESET first reads low, so that
    # cycle counts by its low twelve bits; every cycle before it has the address as it is.
    page = e[1] >> 8
    return not e[3] & READ and (page == 0x01 or (page == 0xD1 and not e[3] & RESET))


def steps(bus: list[Entry]) -> list[tuple[str, bool, int]]:
    """For each bus cycle, in order: what the CPU does in it, whether a reset that first reads
    low there is lost, and the reads in a row with BA high up to it, which is what the
    firmware's watch counts. A cycle the VIC has stopped the CPU in is named for the read the
    CPU waits in."""
    out = []
    pushes = reads = run = 0        # stack writes in a row, going down; reads since; reads in a row
    jsr = False                     # the pushes are a JSR's: it reads the stack before them
    before: Entry | None = None     # the CPU's last cycle
    for e in bus:
        run = run + 1 if e[3] & READ and e[3] & BA else 0
        entered = pushes == 3
        wait_low = entered and reads == 0
        if e[3] & READ and (not e[3] & BA or (wait_low and e[1] & 0xFFF not in VECTORS_LOW)):
            step = VECTOR_LOW if wait_low else "vector high read" if entered and reads == 1 else "read"
            out.append((f"{step}, stopped by the VIC", wait_low, run))
            continue
        if e[3] & READ:
            reads += 1
            step = VECTOR_LOW if wait_low else "vector high read" if entered and reads == 2 else "read"
        else:
            if not _stack_write(e):
                pushes, step = 0, "write"
            else:
                follows = (before is not None and _stack_write(before)
                           and (before[1] - e[1]) & 0xFF == 1)
                if not follows:
                    jsr = before is not None and bool(before[3] & READ) and before[1] == e[1]
                pushes = pushes + 1 if follows else 1
                step = ("JSR's PCL push" if jsr else PCL_PUSH) if pushes == 2 else \
                    P_PUSH if pushes == 3 else "stack write"
            reads = 0
        out.append((step, step in UNSAFE, run))
        before = e
    return out


@dataclass(frozen=True)
class FirstLow:
    """The first bus cycle with /RESET low."""
    index: int          # among the bus cycles before the release mark
    step: str
    unsafe: bool        # a C128 loses a reset that first reads low here
    reads: int          # reads in a row with BA high, up to and including it
    cycles: str         # it and the cycles before it


@dataclass(frozen=True)
class Start:
    """How the CPU came out of the reset."""
    full: bool          # it fetched its vector: $FFFC, then $FFFD
    vector: int | None
    cycles: str         # its first cycles, when it did not


def _before_release(entries: list[Entry]) -> list[Entry]:
    return [e for e in entries[:_mark(entries, MK_RELEASE)] if not is_mark(e)]


def first_low(entries: list[Entry]) -> FirstLow | None:
    bus = _before_release(entries)
    k = next((i for i, e in enumerate(bus) if not e[3] & RESET), None)
    if k is None:
        return None
    step, unsafe, run = steps(bus[:k + 1])[k]
    return FirstLow(k, step, unsafe, run, " ".join(cycle(e) for e in bus[max(0, k - 8):k + 1]))


def start(entries: list[Entry]) -> Start | None:
    """None when the ring does not show it: no release mark, or neither a C128's hand-over to
    the 8502 nor a vector fetch after the release."""
    release = _mark(entries, MK_RELEASE)
    if release is None:
        return None
    after = [e for e in entries[release + 1:] if not is_mark(e)]
    switch = next((i for i, e in enumerate(after)
                   if e[1] == MODE_SWITCH and not e[3] & READ and e[2] & 0x41 == 0x41), None)
    cpu = [e for e in (after if switch is None else after[switch + 1:]) if _taken(e)]
    if switch is not None:
        cpu = cpu[:START_WITHIN]
    for lo, hi in zip(cpu, cpu[1:]):
        if lo[1] == 0xFFFC and hi[1] == 0xFFFD and lo[3] & READ and hi[3] & READ:
            return Start(True, lo[2] | hi[2] << 8, "")
    if switch is None:
        return None
    return Start(False, None, " ".join(cycle(e) for e in cpu[:5]))


def watch(entries: list[Entry], reads: int) -> tuple[int, int, list[tuple[int, str]]]:
    """An assert on the ``reads``-th read in a row with BA high, replayed over the cycles
    before the real one: the cycles it could fire on, the longest wait between two of them, and those
    where that cycle or the next is unsafe, as (index, the cycles around it)."""
    bus = _before_release(entries)
    k = next((i for i, e in enumerate(bus) if not e[3] & RESET), len(bus) - 1)
    told = steps(bus[:k + 1])
    fires, longest, last, bad = 0, 0, 0, []
    for i in range(k):
        if told[i][2] >= reads:
            fires += 1
            longest, last = max(longest, i - last), i
            if told[i][1] or told[i + 1][1]:
                bad.append((i, " ".join(cycle(e) for e in bus[max(0, i - 6):i + 3])))
    return fires, longest, bad


def summarize(hz: int, entries: list[Entry], kernal: bytes | None = None) -> dict:
    """What a ring holds, as plain values (JSON-able). ``kernal``: the 8 KB at $E000 to check
    the reads after the vector fetch against."""
    out: dict = {"entries": len(entries), "marks": [], "bus": sum(1 for e in entries if not is_mark(e))}
    release = _mark(entries, MK_RELEASE)
    first_assert = _mark(entries, MK_BTN_ASSERT, MK_ASSERT)
    ref = entries[release][0] if release is not None else (entries[-1][0] if entries else 0)
    for i, e in enumerate(entries):
        if is_mark(e):
            out["marks"].append({"step": MARK_NAMES.get(e[2], str(e[2])), "index": i,
                                 "ms": round(since(e[0], ref) * 1e3 / hz, 3)})
    out["release_seen"] = release is not None
    low = first_low(entries)
    out["first_low"] = None if low is None else {"step": low.step, "unsafe": low.unsafe,
                                                 "reads": low.reads, "cycles": low.cycles}
    if first_assert is not None:
        out["bus_before_assert"] = sum(1 for e in entries[:first_assert] if not is_mark(e))
        if entries and not is_mark(entries[0]):
            out["ring_starts_ms"] = round(since(entries[0][0], ref) * 1e3 / hz, 3)
    if release is None:
        return out
    after = [e for e in entries[release + 1:] if not is_mark(e)]
    out["bus_after_release"] = len(after)
    out["reset_high_after"] = next((i for i, e in enumerate(after) if e[3] & RESET), None)

    def find(pred, begin=0):
        return next((i for i in range(begin, len(after)) if pred(after[i])), None)

    switch = find(lambda e: e[1] == MODE_SWITCH and not e[3] & READ and e[2] & 0x41 == 0x41)
    out["d505_write"] = None if switch is None else {"cycle": switch, "data": f"{after[switch][2]:02X}"}
    lo = find(lambda e: e[1] == 0xFFFC and e[3] & READ and e[3] & BA)
    if lo is not None:
        hi = find(lambda e: e[1] == 0xFFFD and e[3] & READ and e[3] & BA, lo + 1)
        vector = after[lo][2] | (after[hi][2] << 8 if hi is not None else 0)
        out["vector"] = {"cycle": lo, "lo": f"{after[lo][2]:02X}",
                         "hi": None if hi is None else f"{after[hi][2]:02X}",
                         "address": f"${vector:04X}", "kernal": hi is not None and vector == C64_RESET,
                         "cycles_after_d505": None if switch is None else lo - switch,
                         "flags_lo": lines(after[lo][3])}
        if hi is not None:
            out["next"] = [f"${e[1]:04X}{'r' if e[3] & READ else 'W'}{e[2]:02X}" for e in after[hi + 1:hi + 9]]
    else:
        out["vector"] = None
    if kernal is not None and lo is not None:
        right = total = 0
        wrong = []
        for e in after[lo:]:
            if e[1] >= 0xE000 and e[3] & READ and e[3] & BA and e[3] & ROMH and e[3] & ROML:
                total += 1
                if e[2] == kernal[e[1] - 0xE000]:
                    right += 1
                elif len(wrong) < 6:
                    wrong.append(f"${e[1]:04X} read {e[2]:02X}, ROM {kernal[e[1] - 0xE000]:02X}")
        out["kernal_reads"] = {"right": right, "total": total, "wrong": wrong}
    return out


def brief(s: dict) -> str:
    """One line for a log."""
    if not s.get("entries"):
        return "ring empty"
    marks = ", ".join(f"{m['step']} {m['ms']:+.1f} ms" for m in s["marks"]) or "no marks"
    text = f"{s['entries']:,} entries ({marks})"
    low = s.get("first_low")
    if low:
        text += f"; /RESET fell in a {low['step']}" + (" (UNSAFE)" if low["unsafe"] else "")
    if not s["release_seen"]:
        return text + "; NO RELEASE MARK"
    v = s.get("vector")
    if v is None:
        text += "; no $FFFC read after the release"
    else:
        text += (f"; $FFFC/D read {v['lo']} {v['hi']} = {v['address']} "
                 f"({'KERNAL' if v['kernal'] else 'NOT THE KERNAL'}) at cycle {v['cycle']}"
                 + ("" if v["cycles_after_d505"] is None else f", {v['cycles_after_d505']} after the $D505 write"))
    k = s.get("kernal_reads")
    if k:
        text += f"; KERNAL reads {k['right']:,} of {k['total']:,} right" + \
            (f" ({'; '.join(k['wrong'][:2])})" if k["wrong"] else "")
    return text


def listing(path: Path, before: int = 40, after: int = 120) -> list[str]:
    take = load(path)
    entries = take.entries
    out = [f"{path}: {take.hz} Hz, {take.recorded} recorded, {take.skipped} skipped, "
           f"{'frozen' if take.triggered else 'not frozen'}",
           brief(summarize(take.hz, entries))]
    first_assert, release = _mark(entries, MK_BTN_ASSERT, MK_ASSERT), _mark(entries, MK_RELEASE)
    if not entries:
        return out
    ref = entries[release][0] if release is not None else entries[-1][0]
    begin = max(0, (len(entries) if first_assert is None else first_assert) - before)
    end = len(entries) if release is None else min(len(entries), release + 1 + after)
    skipping = False
    for i in range(begin, end):
        held = (first_assert is not None and release is not None
                and first_assert + 12 < i < release - 4 and not is_mark(entries[i]))
        if held and not skipping:
            out.append("       ...")
        skipping = held
        if not held:
            out.append(line(i, entries[i], take.hz, ref))
    return out


def table(folders: list[Path], with_watch: bool = False) -> list[str]:
    out, counts, misfits = [], collections.Counter(), []
    fired = {2: [0, 0, []], 3: [0, 0, []]}
    for path in sorted(p for folder in folders for p in Path(folder).glob("*.ring.gz")):
        name = path.name[:-len(".ring.gz")]
        entries = load(path).entries
        low, how = first_low(entries), start(entries)
        if low is None or how is None:
            out.append(f"{name:16} no reset to read: "
                       f"{'no cycle with /RESET low' if low is None else 'the start is not in the ring'}")
            continue
        came = "full" if how.full else "HALF"
        counts[(low.step, came)] += 1
        if low.unsafe == how.full:
            misfits.append(name)
        out.append(f"{name:16} reads in a row {low.reads:3}  {low.step:34} | {low.cycles:62} | "
                   + (f"full ${how.vector:04X}" if how.full else f"HALF {how.cycles}"))
        if with_watch:
            for n, total in fired.items():
                fires, longest, bad = watch(entries, n)
                total[0] += fires
                total[1] = max(total[1], longest)
                total[2] += [(name, *b) for b in bad]
    out.append("")
    out.append(f"{'/RESET first low in':36} {'full':>5} {'HALF':>5}")
    for step in sorted({s for s, _ in counts}, key=lambda s: (s.split(",")[0] not in UNSAFE, s)):
        out.append(f"  {step:34} {counts[(step, 'full')]:5} {counts[(step, 'HALF')]:5}")
    out.append(f"  {'all':34} {sum(n for (_, c), n in counts.items() if c == 'full'):5} "
               f"{sum(n for (_, c), n in counts.items() if c == 'HALF'):5}")
    out.append(f"rings that do not fit the rule (unsafe and full, or safe and half): {len(misfits)}"
               + (f": {' '.join(misfits)}" if misfits else ""))
    if with_watch:
        for n, (fires, longest, bad) in fired.items():
            out.append(f"a watch for {n} reads in a row: could fire on {fires} cycles, longest wait "
                       f"{longest} cycles, on or before an unsafe cycle: {len(bad)}")
            out += [f"    {name} at {i}: {cycles}" for name, i, cycles in bad[:12]]
    return out


def main(argv: list[str]) -> int:
    def option(name: str, default: int) -> int:
        return int(argv[argv.index(name) + 1]) if name in argv else default

    paths = [Path(a) for i, a in enumerate(argv)
             if not a.startswith("--") and (i == 0 or argv[i - 1] not in ("--before", "--after"))]
    if not paths or "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0 if "--help" in argv or "-h" in argv else 2
    files = [p for p in paths if p.is_file()]
    for path in files:
        print("\n".join(listing(path, option("--before", 40), option("--after", 120))))
    folders = [p for p in paths if p.is_dir()]
    if folders:
        print("\n".join(table(folders, "--watch" in argv)))
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        print(f"not found: {' '.join(missing)}", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
