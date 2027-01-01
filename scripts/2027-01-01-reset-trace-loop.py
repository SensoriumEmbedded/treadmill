"""2027-01-01: which bus cycle does a reset out of a running program land on, and does the C64 take it?

    treadmill exec --station <id> --fw ref=<ref> --define DbgSnoopTap --define DbgSnoopTapBigRing \\
        scripts/2027-01-01-reset-trace-loop.py --json \\
        [-- --program brk --cycles 60 --tag run --stop-after 0 --plain]

Firmware: a TR+ main image with the snoop tap's bus detail, its marks and its
"send again" mode (docs/ControlComms.md, "Snoop Tap"), built with DbgSnoopTap,
and with DbgSnoopTapBigRing for 32 times the cycles around each reset.
``--plain`` runs on any main image: nothing is armed or taken, and the verdicts come
from the screen and the board's text alone. Station: a TR+ running its main
image (DMA), an SD card, video.

A C128 holds its 8502 where it stands while the Z80 starts after a reset,
and a /RESET that first reads low in the PCL push, the P push or the low
vector read of a BRK, IRQ or NMI entry is lost: the menu cartridge never
starts and the TeensyROM waits at "Boot: in progress" (the firmware's
docs/Architecture/Constraints.md, "On a C128, /RESET must not fall in an
interrupt's entry"). This loop resets a C64 out of a program that is in such
an entry most of the time, records the bus around each reset, and says from
the ring which cycle /RESET fell in (``treadmill.observe.resetring``).

One cycle: at the menu, launch the program and wait for it; arm the
recorder; launch the program again while it runs (RemoteLaunch's fall-back:
the menu cartridge goes in under the running program, then /RESET, and the
menu launches the file); watch for the program to come back; reset the C64
and wait for the menu. ``--program``:

    brk          rstloop.a's BRK loop through the RAM vector, KERNAL out
    brk-kernal   its BRK loop through the KERNAL's handler
    jmp          its JMP loop: no interrupt's entry to land in
    irq, nmi     that JMP under a timer IRQ or NMI every 27 cycles
    game         Jupiter Lander from the TeensyROM's own menu

With a loop program the ring is taken while the program runs again, and the
cycle's own reset is recorded and taken too (``-over`` and ``-end``). With
the game the ring is taken at the menu, after the cycle's reset, so that no
large USB reply goes out while a cartridge with its VIC cycles served runs;
a failed cycle's is taken at once. With the game, use ``--plain``: on a C128
(#29, TeensyROM c50258f6) the board stopped answering USB as soon as the
recorder was armed on every page under Jupiter Lander, and only a reboot
of the Teensy brought it back. A take is repeated in the tap's "send
again" mode until a whole reply comes. A cycle whose program does not come
back is marked ``check``, and $0000-$03FF and $C000-$C0FF are read by DMA
before its reset: a loop program's marker ($C0FF = $A5, $C0FE counting) says
the reset read its vector from RAM. No DMA runs in a good cycle. The KERNAL
is read three times at the menu before the first cycle, page by page the
copy two reads agree on, to check the recorder's read data against.

``--stop-after N`` stops after N cycles whose second launch the board took,
if none of them failed: the recorder may have moved the timing. ``--plain``
is for a build without the recorder.

``result``: ``cycles``, ``over_not_back`` (second launches whose program did
not come back), ``over_refused``, ``first_launch_not_seen``,
``hangs_at_end_reset``, ``over_rings`` and ``end_rings`` (rings saved),
``first_low`` (for each kind of cycle /RESET first read low in: how often
the 8502 then ran its reset sequence, ``full``, and how often not,
``half``), ``stopped_by_rule`` and ``rows``, one per cycle. Under
``artifacts``: each ring as ``<tag>-<n>-over.ring.gz`` and
``<tag>-<n>-end.ring.gz``, the stills, the memory of a failed cycle, and
the rows as they grow. ``python -m treadmill.observe.resetring <artifacts>``
tables the rings.

The loop program it pushed to the card is deleted at the end, the recorder
is stopped, and the board is left at the menu.
"""

import argparse
import collections
import json
import time

import cv2

from treadmill.link import SNOOP_AGAIN, SNOOP_ARM, SNOOP_STOP, LinkError, NoReply, TransportError
from treadmill.observe import resetring
from treadmill.probes.game import LANDER, game_source
from treadmill.programs.build import assemble

LOOPS = {"brk": "rstloop_brk", "brk-kernal": "rstloop_brk_kernal", "jmp": "rstloop_jmp",
         "irq": "rstloop_irq", "nmi": "rstloop_nmi"}
MENU_WAIT_S = 45.0
BEFORE_LAUNCH_S = 2.0   # a launch sent while the menu list is still being drawn can start the wrong program
LIKE_MIN = 0.8          # a frame this like the program's first screen shows the program
TAKE_TRIES = 8          # for a reply that came short; a board that does not answer is asked twice
KERNAL, KERNAL_SIZE = 0xE000, 0x2000

parser = argparse.ArgumentParser()
parser.add_argument("--program", choices=[*LOOPS, "game"], default="brk")
parser.add_argument("--cycles", type=int, default=2)
parser.add_argument("--tag", default="run", help="starts each file name under artifacts")
parser.add_argument("--stop-after", type=int, default=0,
                    help="stop after this many cycles if no second launch failed in them")
parser.add_argument("--plain", action="store_true", help="a build without the recorder: no rings")
opts = parser.parse_args()
GAME = opts.program == "game"
UP_S, OVER_WAIT_S = (8.0, 25.0) if GAME else (5.0, 15.0)
TRACE_END = not GAME and not opts.plain     # the cycle's own reset is recorded too

if not board.dma_allowed():
    raise SystemExit("this needs a TR+ running its main image (DMA)")
if video is None:
    raise SystemExit("this needs video: the program is seen coming back on the screen")
if not opts.plain:
    try:
        link.snoop_tap(SNOOP_STOP, entries=False)
    except LinkError as e:
        raise SystemExit(f"this needs a build with DbgSnoopTap and the tap's bus detail, or --plain: {e}")


def signature(image):
    small = cv2.resize(image, (64, 48), interpolation=cv2.INTER_AREA)
    grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype("float32")
    return grey - float(grey.mean())


def like(a, b):
    if a is None or b is None:
        return None
    scale = float((a * a).sum()) ** 0.5 * float((b * b).sum()) ** 0.5
    return round(float((a * b).sum()) / scale, 3) if scale else 0.0


def frame():
    latest = video.latest()
    return None if latest is None else latest.image


def still(name, image=None):
    """Saves the frame; returns (its file name or why there is none, its signature or None)."""
    image = frame() if image is None else image
    if image is None:
        return "no frame", None
    cv2.imwrite(str(artifacts / f"{opts.tag}-{name}.png"), image)
    return f"{opts.tag}-{name}.png", signature(image)


def dma_wait():
    """No DMA right after a C128's reset or launch."""
    time.sleep(max(0.0, board.dma_hold_until - time.monotonic(), link.dma_hold_until - time.monotonic()))


def memory(name):
    """$0000-$03FF and $C000-$C0FF by DMA: the 1,280 bytes and their file name, or None and why."""
    dma_wait()
    try:
        data = b"".join(link.read_memory(a, 256) for a in (0x0000, 0x0100, 0x0200, 0x0300, 0xC000))
    except (LinkError, TransportError) as e:
        return None, f"read failed: {e}"
    (artifacts / f"{opts.tag}-{name}-mem.bin").write_bytes(data)
    return data, f"{opts.tag}-{name}-mem.bin"


def serial_since(t):
    text = link.stream.tap.since(t).decode("latin-1")
    return " / ".join(line.strip() for line in text.splitlines() if line.strip())[-1500:]


def state():
    try:
        return board.state().kind
    except (LinkError, TransportError) as e:
        return f"no answer: {e}"


def save_rows():
    (artifacts / f"reset-trace-{opts.tag}-rows.json").write_text(
        json.dumps({"tag": opts.tag, "program": opts.program, "rows": rows}, indent=1), encoding="utf-8")


def arm():
    """Start recording every page, with no ring sent back. The error's text, or None."""
    if opts.plain:
        return None
    try:
        link.snoop_tap(SNOOP_ARM, resetring.ALL_PAGES, entries=False)
    except (LinkError, TransportError) as e:
        return str(e)
    return None


def take(name):
    """The ring, saved and summed up: asked for again until a whole reply comes."""
    if opts.plain:
        return {"brief": "no recorder"}
    out, silent = {}, 0
    for attempt in range(TAKE_TRIES):
        try:
            ring = link.snoop_tap(SNOOP_AGAIN)
        except (LinkError, TransportError) as e:
            out["error"] = str(e)
            silent += isinstance(e, (NoReply, TransportError))
            if silent == 2:
                break
            time.sleep(1.0)
            continue
        out.pop("error", None)
        out.update(file=f"{opts.tag}-{name}.ring.gz", hz=ring.hz, recorded=ring.recorded, skipped=ring.skipped,
                   frozen=ring.triggered, asked=attempt + 1)
        resetring.save(artifacts / out["file"], ring)
        out["sum"] = resetring.summarize(ring.hz, ring.entries, kernal)
        out["brief"] = resetring.brief(out["sum"])
        how = resetring.start(ring.entries)
        out["start"] = None if how is None else "full" if how.full else "half"
        return out
    out["brief"] = f"NO RING: {out.get('error')}"
    return out


def served(t):
    """The menu booted and launched the file: the board's text has the handler change after the reset."""
    text = serial_since(t)
    return "Resetting C64" in text and "Loading IO handler: None" in text.rsplit("Resetting C64", 1)[1]


def launch_over(n, row):
    """The second launch, with the program running. Fills the row; True when the program came back."""
    row["arm_error"] = arm()
    if row["arm_error"]:
        log(f"[trace] {n:3d} the recorder was not armed: {row['arm_error']}")
    t1 = time.monotonic()
    try:
        link.launch(remote, drive)
    except (LinkError, TransportError) as e:
        row["over_launch_error"] = str(e)
        log(f"[trace] {n:3d} the second launch was not taken: {e}")
    left_at = back_at = back_image = low = served_at = None
    while time.monotonic() - t1 < OVER_WAIT_S:
        time.sleep(0.5 if GAME else 0.05)       # a loop program is back in under half a second
        image = frame()
        score = like(reference, None if image is None else signature(image))
        if score is None:
            continue
        low = score if low is None else min(low, score)
        if left_at is None and score < LIKE_MIN:    # the program's screen is gone (a loop's hardly changes)
            left_at = round(time.monotonic() - t1, 1)
        if not GAME:
            # A loop's screen looks the same before and after, so the board's text decides; the still is
            # taken a second later.
            if served_at is None:
                served_at = time.monotonic() if served(t1) else None
            elif time.monotonic() - served_at > 1.0 and score >= LIKE_MIN:
                back_at, back_image = round(served_at - t1, 1), image
                break
        elif left_at is not None and score >= LIKE_MIN:
            back_at, back_image = round(time.monotonic() - t1, 1), image
            break
    row["over_left_s"], row["over_back_s"], row["over_like_low"] = left_at, back_at, low
    row["over_serial"] = serial_since(t1)
    row["over_resets"] = row["over_serial"].count("Resetting C64")
    row["over"], _ = still(f"{n:03d}-over", back_image)
    if back_at is None:
        row["check"] = ("second launch: the screen never left the program" if GAME and left_at is None
                        else "second launch: program not seen again")
        row["over_state"] = state()
        time.sleep(5)
        row["over2"], _ = still(f"{n:03d}-over+5s")
    if back_at is None or TRACE_END:
        row["over_ring"] = take(f"{n:03d}-over")
    if back_at is None:
        data, row["over_mem"] = memory(f"{n:03d}-over")
        if data:
            row["over_01F0"] = " ".join(f"{b:02X}" for b in data[0x1F0:0x200])
            row["over_marker"] = f"$C0FE={data[0x4FE]:02X} $C0FF={data[0x4FF]:02X}"
    return back_at is not None


def read_kernal():
    """The 8 KB at $E000 by DMA, three times: for each page the copy two reads agree on. The menu
    banks the KERNAL out now and then, and a page read then is the RAM under it. None when a page
    never read the same twice."""
    dma_wait()
    reads = [link.read_memory(KERNAL, KERNAL_SIZE) for _ in range(3)]
    pages = []
    for at in range(0, KERNAL_SIZE, 256):
        page, count = collections.Counter(r[at:at + 256] for r in reads).most_common(1)[0]
        if count < 2:
            return None
        pages.append(page)
    return b"".join(pages)


pushed = None
if GAME:
    _, drive, remote = game_source(LANDER)
else:
    prg = assemble(LOOPS[opts.program], primary=firmware.primary if firmware else None)
    drive, remote = "sd", f"/treadmill/{prg.name}"
kernal = None
rows, reference, failed, counted = [], None, 0, 0
try:
    board.ensure_menu()
    if not GAME:
        link.push_file(prg.read_bytes(), remote, drive)
        pushed = remote
    if not opts.plain:
        try:
            kernal = read_kernal()
        except (LinkError, TransportError) as e:
            log(f"[trace] the KERNAL was not read ({e}); the rings are saved without the read check")
        if kernal is None:
            log("[trace] no KERNAL page read the same twice; the rings are saved without the read check")
        elif kernal[0x1FFC:0x1FFE] != resetring.C64_RESET.to_bytes(2, "little"):
            log(f"[trace] $FFFC/D read by DMA at the menu is {kernal[0x1FFC]:02X} {kernal[0x1FFD]:02X}, not "
                "E2 FC: the KERNAL check of the rings means nothing in this run")
        if kernal is not None:
            (artifacts / f"{opts.tag}-kernal-as-read.bin").write_bytes(kernal)

    for n in range(opts.cycles):
        row = {"n": n, "program": opts.program, "at": time.strftime("%H:%M:%S")}
        time.sleep(BEFORE_LAUNCH_S)
        link.launch(remote, drive)
        time.sleep(UP_S)
        row["before"], shown = still(f"{n:03d}-before")
        if reference is None:
            reference = shown       # the first cycle's screen with the program up: look at its still
        row["before_like"] = like(reference, shown)
        if row["before_like"] is not None and row["before_like"] < LIKE_MIN:
            row["check"] = "first launch: program not seen"
        back = launch_over(n, row)
        refused = "over_launch_error" in row    # the board did not take the launch: no reset to count
        counted += not refused
        failed += not back and not refused
        log(f"[trace] {n:3d} over: {'program back' if back else row['check'].upper()} "
            f"({'left ' + str(row['over_left_s']) + ' s, ' if GAME else ''}back {row['over_back_s']} s, "
            f"resets {row['over_resets']}"
            f"{', marker ' + row['over_marker'] if row.get('over_marker') else ''})")
        if TRACE_END:
            row["end_arm_error"] = arm()
        t0 = time.monotonic()

        def rings():
            """What is still in the board: the fall-back's ring (game) or the cycle's own reset's."""
            if TRACE_END:
                row["end_ring"] = take(f"{n:03d}-end")
            elif "over_ring" not in row:
                row["over_ring"] = take(f"{n:03d}-over")
            text = f"over: {row['over_ring']['brief']}"
            return text + (f" | end: {row['end_ring']['brief']}" if TRACE_END else "")

        try:
            board.reset()
            board.wait_for_menu(MENU_WAIT_S)
            row["menu_s"] = round(time.monotonic() - t0, 1)
            log(f"[trace] {n:3d} end: menu after {row['menu_s']} s; {rings()}")
        except Exception as e:
            row["hung"] = str(e)
            row["state"] = state()
            row["still"], _ = still(f"{n:03d}-hang")
            row["serial"] = serial_since(t0)
            time.sleep(5)
            row["still2"], _ = still(f"{n:03d}-hang+5s")
            row["rings"] = rings()
            data, row["mem"] = memory(f"{n:03d}-hang")
            row["01F0"] = " ".join(f"{b:02X}" for b in data[0x1F0:0x200]) if data else None
            before = len(board.recoveries)
            try:
                board.ensure_menu()
                row["recovered_by"] = board.recoveries[before:]
            except Exception as e2:
                row["recovered_by"] = f"FAILED: {e2}"
                rows.append(row)
                save_rows()
                log(f"[trace] {n:3d} end: HUNG at the reset, recovery failed ({e2}); stopping")
                break
            log(f"[trace] {n:3d} end: HUNG at the reset ({row['state']}), $01F0: {row['01F0']} "
                f"({row['mem']}), recovered by {row['recovered_by']}; {row['rings']}")
        rows.append(row)
        save_rows()
        if opts.stop_after and counted == opts.stop_after and not refused and failed == 0:
            log(f"[trace] no failed second launch in the first {opts.stop_after} cycles whose launch "
                "was taken; stopping here")
            break
finally:
    if not opts.plain:
        try:
            link.snoop_tap(SNOOP_STOP, entries=False)
        except (LinkError, TransportError) as e:
            log(f"[trace] the recorder did not stop: {e}")
    board.ensure_menu()
    if pushed:
        link.delete_file(pushed, drive)

first_low = collections.defaultdict(lambda: {"full": 0, "half": 0})
for row in rows:
    for ring in (row.get("over_ring"), row.get("end_ring")):
        low = ((ring or {}).get("sum") or {}).get("first_low")
        if low and ring.get("start"):
            first_low[low["step"]][ring["start"]] += 1
result = {"tag": opts.tag, "program": opts.program, "cycles": len(rows),
          "over_not_back": sum(1 for r in rows
                               if r.get("check", "").startswith("second") and "over_launch_error" not in r),
          "over_refused": sum(1 for r in rows if "over_launch_error" in r),
          "first_launch_not_seen": sum(1 for r in rows if r.get("check", "").startswith("first")),
          "hangs_at_end_reset": sum(1 for r in rows if "hung" in r),
          "over_rings": sum(1 for r in rows if (r.get("over_ring") or {}).get("file")),
          "end_rings": sum(1 for r in rows if (r.get("end_ring") or {}).get("file")),
          "first_low": dict(first_low),
          "stopped_by_rule": bool(opts.stop_after and counted == opts.stop_after and failed == 0
                                  and opts.cycles > len(rows)),
          "rows": rows}
(artifacts / f"reset-trace-{opts.tag}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
log(f"[trace] {opts.tag}: {result['cycles']} cycles, {result['over_not_back']} second launches not back, "
    f"{result['over_refused']} refused, {result['hangs_at_end_reset']} hangs at the end reset; "
    f"/RESET first low in: {result['first_low']}")
