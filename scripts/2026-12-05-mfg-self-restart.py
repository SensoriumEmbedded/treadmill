"""2026-12-05: is a TR+ that restarts by itself told from one whose C64 was switched off?

    treadmill exec --station <id> scripts/2026-12-05-mfg-self-restart.py --json [-- --launch /none.gb --no-cycle]

Firmware: a TR+ build with an extension host installed. Station: a TR+,
video on a rig with a ``no_signal`` pattern, a card with the host's
packages, and ``power`` for the cycle. The restart comes from a file the
host takes and hands straight back: ``--launch`` names one on the card (a
package's ROM that is not there does it), or ``--key`` a menu hot key, 1 to
5, that holds one.

The manufacturing test takes a judged board for removed once it has left
USB. A session looped on one board: its last step's hot key launched a file
for the extension host, the TR+ restarted through the host, off USB for a
moment at each hand-over, and the session took its return for the next
board, again and again. This launches the file at the menu, then
power-cycles the station once (not with ``--no-cycle``), and through both
watches, every 20 ms, whether the board is on USB and whether the capture
counts no-signal frames.
``mfg.wait_removed`` runs on the same port and capture meanwhile: it must
keep waiting through the first (``restart.wait_returned`` false) and return
on the second (``cycle.wait_returned`` true). It names the restart only
when one of its looks, 0.5 s apart, lands in one of the drops, which last
about 0.2 s, so ``restart.wait_warned`` false is no failure. ``result``
holds the timeline, each event's seconds off USB and no-signal frames, what
the wait said and when it returned. Nothing on the board or the card is
changed, and the board is at the menu at the end.
"""

import argparse
import io
import json
import threading
import time
from types import SimpleNamespace

from treadmill import mfg
from treadmill.link.discover import teensyrom_uid
from treadmill.link.transport import list_teensyrom_ports

parser = argparse.ArgumentParser()
parser.add_argument("--launch", help="the card's file to launch, such as /none.gb")
parser.add_argument("--key", type=int, default=2, choices=range(1, 6), help="without --launch: the hot key to press")
parser.add_argument("--watch", type=float, default=40.0, help="most seconds to wait for the board to come back")
parser.add_argument("--back", type=float, default=6.0, help="seconds back on USB before the restart counts as over")
parser.add_argument("--no-cycle", action="store_true", help="leave the power cycle out")
opts = parser.parse_args()

if not opts.launch and (keys is None or not station.has("dma")):
    raise SystemExit("the hot key goes in by DMA: this needs a TR+ main image, or --launch")
if (video is None or getattr(video, "no_signal_frames", None) is None
        or not (station.rig.capture and station.rig.capture.no_signal)):
    raise SystemExit("this needs the station's capture, on a rig with a no_signal pattern to count frames by")
if not opts.no_cycle and not station.has("power"):
    raise SystemExit(f"station {station.id} has no power control; run with -- --no-cycle")

LAUNCH_S, LEAVE_S, POLL_S = 5.0, 15.0, 0.02


def on_usb() -> dict[str, str]:
    return {uid: p for p, s in list_teensyrom_ports() if (uid := teensyrom_uid(s))}


uid = station.tr.uid
port = on_usb().get(uid)
if port is None:
    raise SystemExit("the board is not on USB under its chip id")

t0 = time.monotonic()
timeline: list[dict] = []


def note(what: str) -> None:
    at = round(time.monotonic() - t0, 2)
    timeline.append({"at": at, "what": what})
    log(f"[{at:7.2f} s] {what}")


def serial_since(mark: int) -> str:
    return b"".join(c for _, c in board.link.stream.tap.chunks[mark:]).decode("latin-1")


class Watch(threading.Thread):
    """The board's port and the capture's no-signal count, at every look."""

    def __init__(self):
        super().__init__(name="self-restart-watch", daemon=True)
        self.stop = threading.Event()
        self.on = True
        self.changes: list[tuple[float, bool]] = []         # (when, on USB)
        self.count = video.no_signal_frames
        self.dark: list[list[float]] = []                   # [first no-signal frame, last] of each run of them

    def run(self) -> None:
        while not self.stop.is_set():
            now = time.monotonic()
            on = port in {p for p, _ in list_teensyrom_ports()}
            if on != self.on:
                self.changes.append((now, on))  # before ``on``: the main thread looks the change up once it sees it
                self.on = on
                note("the TR+ is back on USB" if on else "the TR+ left USB")
            count = video.no_signal_frames
            if count != self.count:
                if not self.dark or now - self.dark[-1][1] > 0.5:
                    self.dark.append([now, now])
                    note("the capture shows its no-signal pattern")
                self.dark[-1][1] = now
                self.count = count
            time.sleep(POLL_S)

    def away(self, since: float) -> list[float]:
        """How long each absence from USB that began after ``since`` lasted (None: still away)."""
        out, left = [], None
        for when, on in self.changes:
            if when < since:
                continue
            if not on:
                left = when
            elif left is not None:
                out.append(round(when - left, 2))
                left = None
        return out + ([None] if left is not None else [])


watch = Watch()
watch.start()

waiting = {"returned_at": None}
said = io.StringIO()
if hasattr(mfg, "wait_removed"):
    bench = SimpleNamespace(gone=lambda p: p not in {q for q, _ in list_teensyrom_ports()})

    def wait() -> None:
        mfg.wait_removed(bench, mfg.Console(out=said, color=False), mfg.VideoKit(video, None, None), port, uid)
        waiting["returned_at"] = time.monotonic()
        note("wait_removed returned: the board counts as removed")
    threading.Thread(target=wait, name="wait-removed", daemon=True).start()
    time.sleep(1.0)                                         # its first looks, with the board on USB
else:
    log("this checkout's mfg has no wait_removed: measuring only")

result = {"station": station.id, "launch": opts.launch, "key": None if opts.launch else opts.key}
try:
    # -- the TR+ restarting by itself -----------------------------------------------------------
    mark, frames, pressed = len(board.link.stream.tap.chunks), video.no_signal_frames, time.monotonic()
    if opts.launch:
        note(f"{opts.launch} launched from the card")
        try:
            board.link.launch(opts.launch, "sd")
        except Exception as e:      # the board may leave before its second Ack is read
            note(f"the launch's reply: {type(e).__name__}: {e}")
    else:
        note(f"hot key {opts.key} pressed at the menu")
        keys.press([0x30 + opts.key])
    launched = None
    while launched is None and time.monotonic() - pressed < LAUNCH_S:
        m = mfg.LAUNCHED.search(serial_since(mark))
        launched = m.group(1) if m else None
        time.sleep(0.05)
    note(f"launched {launched!r}" if launched else f"no launch line within {LAUNCH_S:g} s")
    while watch.on and time.monotonic() - pressed < LEAVE_S:
        time.sleep(0.05)
    restart = {"launched": launched, "left_usb": not watch.on or bool(watch.away(pressed))}
    if restart["left_usb"]:
        restart["left_after_s"] = round(next(w for w, on in watch.changes if w >= pressed and not on) - pressed, 2)
        while time.monotonic() - pressed < opts.watch:      # back, and staying: MinimalBoot's hand-over drops it again
            if watch.on and time.monotonic() - watch.changes[-1][0] >= opts.back:
                break
            time.sleep(0.05)
        restart["away_s"] = watch.away(pressed)
        restart["came_back"] = watch.on
    else:
        note(f"the board stayed on USB for {LEAVE_S:g} s: this launch does not restart it")
        board.reset()
    restart["no_signal_frames"] = video.no_signal_frames - frames
    if watch.on:
        if board.link.stream.ended or restart["left_usb"]:
            board.reconnect()
        board.wait_for_menu(30.0)
        note("the menu is back")
    restart["wait_warned"] = "restarted" in said.getvalue()
    restart["wait_returned"] = waiting["returned_at"] is not None
    result["restart"] = restart

    # -- the C64 switched off and on ------------------------------------------------------------
    if not opts.no_cycle:
        frames, cut = video.no_signal_frames, time.monotonic()
        note("power cycle through the station's power rung")
        timings = board.power_cycle()
        note("the menu is back after the power cycle")
        time.sleep(1.0)
        dark = [d for d in watch.dark if d[1] >= cut]
        left = next((w for w, on in watch.changes if w >= cut and not on), None)
        cycle = {"timings": timings, "away_s": watch.away(cut), "no_signal_frames": video.no_signal_frames - frames,
                 "no_signal_after_leaving_s": round(dark[0][0] - left, 2) if dark and left is not None else None,
                 "no_signal_for_s": round(dark[-1][1] - dark[0][0], 2) if dark else None}
        returned = waiting["returned_at"]
        cycle["wait_returned"] = returned is not None and returned >= cut
        cycle["wait_returned_after_leaving_s"] = (round(returned - left, 2)
                                                  if cycle["wait_returned"] and left is not None else None)
        result["cycle"] = cycle
finally:
    watch.stop.set()
    watch.join(timeout=2.0)
    result["timeline"] = timeline
    result["wait_said"] = said.getvalue().strip().splitlines()
    (artifacts / "self-restart.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
