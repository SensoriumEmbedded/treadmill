"""2026-12-08: does a SwiftLink call to a BBS stop receiving partway through a key recipe?

    treadmill exec --station <id> scripts/2026-12-08-swiftlink-bbs-recipe.py --json [-- --calls 10]

Firmware: any build with the built-in CCGMS; 0.9.0.2 is the one the report is on.
Station: a TR+ on Ethernet with a route to the internet, real keys on the
matrix (the keyboard board, or a C64 Ultimate's REST keys) and video. The
screen is read off the picture, so no DMA runs while the call is up;
``--exact`` reads it by DMA instead, for a station whose video read does not
settle on the BBS's colors.

A user's TR+ stops receiving from bbs.retrocampus.com:6510 a few keys into a
call: the BBS's data no longer arrives while the TR+ keeps sending keys, the
terminal later shows NO CARRIER, and ``+++`` then a redial connects again
without a reset. His recipe: 1 (Global News), 1 (CNN), 1 and RETURN (the top
story), then SPACE at the bottom of the page, which is where it stops.

This launches CCGMS from the TeensyROM menu, types ``atc`` as he does, then
``--calls`` times dials ``--host``, plays the recipe and hangs up with
``+++``, with no reset between calls unless ``--reset-between``. After each
key it waits for the screen to change and settle. A key the screen never
answers within ``--timeout`` seconds is a freeze: it then waits ``--carrier``
seconds for NO CARRIER and sends ``+++``. Every screen is written under the
artifacts folder, named by call and step.

``result`` holds, per call: each step's verdict (``ok``, ``changed`` when the
screen moved but the expected words were not read, ``frozen``), the seconds
from the dial to each key and from each key to the first change, and for a
freeze whether NO CARRIER showed before and after the ``+++``; then the counts, and
``exit_reset_failed`` when the reset at the end did not reach the menu. It
places real calls to the BBS, so keep ``--calls`` small. The board is reset
to the menu on the way out.
"""

import argparse
import time

from treadmill.c64.keys import RETURN, SPACE
from treadmill.link.trlink import LinkError

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="bbs.retrocampus.com:6510")
parser.add_argument("--calls", type=int, default=10)
parser.add_argument("--timeout", type=float, default=20.0, help="seconds a key's answer may take")
parser.add_argument("--connect", type=float, default=40.0, help="seconds the dial may take to show the welcome menu")
parser.add_argument("--carrier", type=float, default=150.0, help="seconds to wait for NO CARRIER after a freeze")
parser.add_argument("--reset-between", action="store_true", help="reset and relaunch CCGMS before each call")
parser.add_argument("--exact", action="store_true", help="read the screen by DMA (a TR+), not off the picture")
opts = parser.parse_args()

CCGMS = "/Utilities/CCGMS 2021 Term       +SwiftLink "     # MainMenuItems.h: the name, its spaces included
# (step, keys, the words its answer should show). The words are matched in lower case; a miss with a changed,
# settled screen still goes on, as "changed".
RECIPE = (("global-news", b"1", "cnn"),
          ("cnn", b"1", ""),
          ("top-story", bytes([ord("1"), RETURN]), ""),
          ("next-page", bytes([SPACE]), ""))
WELCOME = "global"       # the welcome menu's row "Global 1 ... 2 ... 3 ... 4", under its News heading
MOVED_CELLS = 20        # more cells than a cursor's blink and a few unsure video cells
POLL_S = 0.5
SETTLE_S = 2.0          # a screen that holds this long has finished drawing
ESCAPE_GUARD_S = 1.5    # quiet time each side of +++

if hw_keys is None:
    raise SystemExit("no real keys on this station (a keyboard board or a C64 Ultimate's REST keys): CCGMS reads "
                     "the keyboard itself and a call up must not see DMA")
if opts.exact and not board.dma_allowed():
    raise SystemExit("--exact needs DMA (a TR+ on its main image)")


def read():
    return screen.read(exact=opts.exact)


def text_of(r) -> str:
    return r.text().lower()


def moved(a, b) -> int:
    return int((a.codes != b.codes).sum())


def save(name: str, r) -> None:
    (artifacts / f"{name}.screen.txt").write_text("\n".join(r.rows()) + "\n", encoding="utf-8")


def type_line(line: str) -> None:
    hw_keys.press(line.upper().encode("ascii") + bytes([RETURN]))


def answer(before, words: str, timeout: float) -> dict:
    """Wait for the screen to answer a key just pressed: ``words`` read on
    it, or a change from ``before`` that then holds for SETTLE_S."""
    t0 = time.monotonic()
    first_change = None
    last, last_moved_at = before, t0
    while time.monotonic() - t0 < timeout:
        time.sleep(POLL_S)
        now = read()
        at = time.monotonic()
        if moved(before, now) > MOVED_CELLS and first_change is None:
            first_change = at - t0
        if moved(last, now) > MOVED_CELLS:
            last_moved_at = at
        last = now
        if words and words in text_of(now):
            return {"verdict": "ok", "first_change_s": first_change, "read": now}
        if first_change is not None and at - last_moved_at >= SETTLE_S and not words:
            return {"verdict": "ok", "first_change_s": first_change, "read": now}
    return {"verdict": "changed" if first_change is not None else "frozen", "first_change_s": first_change,
            "read": last}


def wait_words(words: str, timeout: float):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        r = read()
        if words in text_of(r):
            return time.monotonic() - t0, r
        time.sleep(POLL_S)
    return None, read()


def launch_ccgms() -> None:
    link.launch(CCGMS, "teensy")
    time.sleep(5.0)
    type_line("atc")
    time.sleep(2.0)
    r = read()
    save("ccgms-atc", r)
    log("CCGMS after atc:\n" + "\n".join(row for row in r.rows() if row.strip()))


def hang_up(tag: str) -> dict:
    time.sleep(ESCAPE_GUARD_S)
    hw_keys.press(b"+++")
    time.sleep(ESCAPE_GUARD_S)
    seconds, r = wait_words("no carrier", 10.0)     # the abort line itself wraps across two rows
    save(f"{tag}-hangup", r)
    return {"hung_up_s": seconds}


def call(n: int) -> dict:
    tag = f"call{n:02d}"
    entry = {"call": n, "steps": [], "frozen_at": None}
    before = read()
    type_line("atdt " + opts.host)
    dialed = time.monotonic()
    seconds, r = wait_words(WELCOME, opts.connect)
    save(f"{tag}-welcome", r)
    entry["welcome_s"] = seconds
    if seconds is None:
        entry["frozen_at"] = "connect" if moved(before, r) <= MOVED_CELLS else "welcome"
        log(f"{tag}: no welcome menu in {opts.connect:g} s  <-- {entry['frozen_at']}")
        entry.update(hang_up(tag))
        return entry
    time.sleep(SETTLE_S)
    for step, codes, words in RECIPE:
        before = read()
        key_at = time.monotonic() - dialed
        hw_keys.press(codes)
        got = answer(before, words, opts.timeout)
        save(f"{tag}-{step}", got["read"])
        entry["steps"].append({"step": step, "key_at_s": round(key_at, 2), "verdict": got["verdict"],
                               "first_change_s": got["first_change_s"]})
        log(f"{tag} {step}: key at {key_at:.1f} s, {got['verdict']}"
            f"{'' if got['verdict'] != 'frozen' else '  <-- FROZEN'}")
        if got["verdict"] == "frozen":
            entry["frozen_at"] = step
            seconds, r = wait_words("no carrier", opts.carrier)
            save(f"{tag}-after-freeze", r)
            entry["no_carrier_s"] = seconds
            break
    entry.update(hang_up(tag))
    return entry


result = {"host": opts.host, "calls": [], "clean": 0, "frozen": 0}
try:
    launch_ccgms()
    for n in range(1, opts.calls + 1):
        if opts.reset_between and n > 1:
            board.reset()
            board.wait_for_menu()
            launch_ccgms()
        entry = call(n)
        result["calls"].append(entry)
        result["frozen" if entry["frozen_at"] else "clean"] += 1
        time.sleep(3.0)
finally:
    board.reset()
    try:
        board.wait_for_menu()
    except LinkError as e:      # seen once on a C64 Ultimate: the reset out of CCGMS left BASIC's READY.
        log(f"the reset out of CCGMS did not reach the menu ({e}); recovering")
        result["exit_reset_failed"] = str(e)
        board.ensure_menu()
log(f"{result['clean']} clean, {result['frozen']} frozen of {len(result['calls'])} calls to {opts.host}")
