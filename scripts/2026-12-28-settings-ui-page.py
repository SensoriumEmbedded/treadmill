"""2026-12-28: the Settings program's page on the + key, Config: User
Interface/Other, which took six settings off page 2 (Config: TeensyROM
General), and page 2 as that left it (TeensyROM ccb3a084).

    treadmill exec --station <id> --fw ref=<ref> scripts/2026-12-28-settings-ui-page.py --json \\
        -- pages nav items page2 keep

Firmware: TeensyROM from ccb3a084; a build without the + page is refused.

The stages run in the order given, and one that fails does not stop the rest:

- pages: every page by its key (1-9, 0, +): its title, "(N/11)" and the
  1-9,0,+ legend on row 22, the second footer line on row 23 and nothing on
  row 24 (a first footer line over 39 columns would wrap and push it down);
  the index lists the + page; the rows page 2 gave up are empty. Stills of
  the index, page 2 and the + page.
- nav: + from every page; CRSR right from + to page 1, left from 1 to +,
  left from + to page 10, right from 10 to +.
- items: on the + page each key steps its own setting as the page's source
  says (a full round each, so each ends where it began) while the other
  five hold; page 2's keys do nothing there. Host serial's step from NFC to
  TRCont sets Special IO to None, as it did on page 2: that is checked, then
  Special IO is put back.
- page2: c, b/B and a/A on page 2 each move their setting and bring it back
  with the others held; the keys the page does not use (C d D e f g h H i I)
  do nothing, there or to the + page's settings.
- keep: five of the six settings moved one step, the Teensy restarted, the
  page read again, the settings put back. Host serial is left out: NFC or
  TRCont changes what the Teensy does when it starts.

Every page is read before the first stage and after the last, and every
setting of page 2 and the + page is put back to what the first read found,
whatever the stages did. Any TR with keys for the Settings pages and a
screen; a plain TR's pages are read from video, where a character may go
unread (?). The restart needs the hex the run knows, so give --fw even when
the board already runs it. ``result`` holds each stage's verdict, problems
and readings; ``artifacts`` the pages as read.
"""

import argparse
import json
import re
import time
import traceback

from treadmill.c64.keys import CRSR_LEFT, CRSR_RIGHT, F8, SPACE
from treadmill.c64.menu import LEGEND_ROW1

CLOCK = re.compile(r"[\dO?]?[\dO?]:[\dO?][\dO?]:[\dO?][\dO?]")      # as video may read it
PAGE_S = 20.0
PAGE_KEYS = b"1234567890+"                                           # page N is PAGE_KEYS[N - 1]
PAGES = len(PAGE_KEYS)
INDEX, GENERAL, UI = 1, 2, 11
TITLES = {1: "Page Index", 2: "TeensyROM General", 3: "Startup Options", 4: "Menu Colors", 5: "MIDI Message Filters",
          6: "Time Format", 7: "Info: General", 8: "Info: Ethernet", 9: "Info: HotKeys", 10: "Installed Extension",
          11: "User Interface/Other"}
# page: {field: (row, column, width)}, where the pages' .asm files put each value
FIELDS = {
    GENERAL: {"special_io": (5, 19, 19), "reu_size": (13, 29, 10), "freezer_reu": (14, 29, 3)},
    UI: {"host_serial": (4, 29, 6), "alt_button": (5, 29, 10), "joystick2_speed": (6, 29, 3),
         "show_extensions": (7, 29, 3), "reset_detect": (8, 29, 3), "usb_mouse_divider": (9, 29, 3)},
}
LABELS = {
    GENERAL: {5: "Special IO:", 13: "TR+ REU Size:", 14: "RR/FC3-101/SS TR+REU:"},
    UI: {4: "USB Host Serial Dev:", 5: "TR+ Alt Btn Action:", 6: "Joystick2 Speed:", 7: "Show File Extensions:",
         8: "TR+ Ext Reset Detect:", 9: "USB Mouse Divider:"},
}
EMPTY_ROWS = {GENERAL: (12, *range(15, 21)), UI: range(10, 21)}
NUMBERS = ("joystick2_speed", "usb_mouse_divider")
HOST, ALT, ON_OFF = ("None", "NFC", "TRCont"), ("AutoLaunch", "Pause/Unp", "TR Menu", "Reboot TR", "None"), ("Off", "On")


def same(a, b, unread=2):
    """Equal as far as the video read goes: a character it could not make out (?) agrees with any, up to
    ``unread`` of them, and O with 0, which the C64's font draws nearly alike."""
    a, b = (t.replace("O", "0").replace("o", "0") if t is not None else None for t in (a, b))
    return a == b or (a is not None and b is not None and len(a) == len(b)
                      and all(x == y or "?" in (x, y) for x, y in zip(a, b))
                      and sum("?" in (x, y) and x != y for x, y in zip(a, b)) <= unread)


def holds(text, part):
    return any(same(text[i:i + len(part)], part) for i in range(len(text) - len(part) + 1))


def after(order, value, by=1):
    """The entry ``by`` places on from ``value`` in a setting's round."""
    at = next((i for i, v in enumerate(order) if same(v, value)), None)
    if at is None:
        raise AssertionError(f"{value!r} is none of {', '.join(order)}")
    return order[(at + by) % len(order)]


# The + page's keys as Pg_UISettings.asm writes them: the setting each moves, and what its value becomes.
STEPS = {
    "a": ("host_serial", lambda v: after(HOST, v)),
    "b": ("alt_button", lambda v: after(ALT, v)),
    "c": ("joystick2_speed", lambda v: str((int(v) + 1) % 16)),
    "C": ("joystick2_speed", lambda v: str((int(v) - 1) % 16)),
    "d": ("show_extensions", lambda v: after(ON_OFF, v)),
    "e": ("reset_detect", lambda v: after(ON_OFF, v)),
    "f": ("usb_mouse_divider", lambda v: str(int(v) % 31 + 1)),
    "F": ("usb_mouse_divider", lambda v: str((int(v) - 2) % 31 + 1)),
}
ROUNDS = "aaa" + "bbbbb" + "cCCc" + "dd" + "ee" + "fFFf"            # each setting out and back to where it began
KEEP, KEEP_BACK = "bcdef", "bbbbCdeF"
FORWARD = {"host_serial": ("a", 3), "alt_button": ("b", 5), "joystick2_speed": ("c", 16), "show_extensions": ("d", 2),
           "reset_detect": ("e", 2), "usb_mouse_divider": ("f", 31),
           "special_io": ("a", 48), "reu_size": ("b", 16), "freezer_reu": ("c", 2)}


def step(key, values):
    """The setting ``key`` moves on the + page, and what it becomes from ``values``."""
    field, becomes = STEPS[key]
    try:
        return field, becomes(values[field])
    except ValueError:
        raise AssertionError(f"{key}: {field} was not read: {values[field]!r}") from None


def pet(key):
    """A key as the pages' source names it (!convtab pet): a letter unshifted, a capital with SHIFT."""
    return ord(key) - 0x20 if key.islower() else ord(key) + 0x80 if key.isupper() else ord(key)


def press(key):
    keys.press(bytes([key if isinstance(key, int) else pet(key)]))


def still(name):
    if video is None:
        return None
    import cv2
    cv2.imwrite(str(artifacts / f"{name}.png"), video.next_frame().image)
    return f"{name}.png"


def settled(what, ready):
    """The rows once ``ready`` holds on two reads in a row that agree below the clock."""
    deadline, last, rows = time.monotonic() + PAGE_S, None, []
    while time.monotonic() < deadline:
        rows = screen.read(exact=True).rows()
        if ready(rows) and last is not None and all(same(a, b) for a, b in zip(rows[2:], last[2:])):
            return rows
        last = rows if ready(rows) else None
        time.sleep(0.1)
    (artifacts / "unsettled.screen.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
    still("unsettled")
    raise AssertionError(f"{what} did not show in {PAGE_S:g} s; the screen is in unsettled.screen.txt")


def on_page(page):
    def ready(rows):
        clock = rows[1][29:]
        return (holds(rows[2], TITLES[page]) and holds(rows[22], f"({page}/{PAGES})")
                and "Waiting" not in clock and bool(CLOCK.search(clock)))
    return ready


def go(page):
    press(PAGE_KEYS[page - 1])
    return settled(f"Settings page {page} of {PAGES} ({TITLES[page]})", on_page(page))


def fields(page, rows):
    out = {n: rows[r][c:c + w].strip() for n, (r, c, w) in FIELDS[page].items()}
    return {n: v.replace("O", "0").replace("o", "0") if n in NUMBERS else v for n, v in out.items()}


def read(page):
    """The page's settings, read again while a character of one went unread."""
    for _ in range(5):
        values = fields(page, go(page))
        if not any("?" in v for v in values.values()):
            break
    return values


def moved(page, values, field, want, what):
    """``values`` once the page shows ``field`` at ``want``; the settings that moved with it are problems."""
    rows = settled(what, lambda rows: on_page(page)(rows) and same(fields(page, rows)[field], want))
    got = fields(page, rows)
    others = [f"{what}: {f} went from {values[f]!r} to {got[f]!r} with it" for f in got
              if f != field and not same(got[f], values[f])]
    return {**values, field: want}, others


def unmoved(page, values, what):
    time.sleep(1.0)
    got = fields(page, settled(what, on_page(page)))
    return [f"{what}: {f} went from {values[f]!r} to {got[f]!r}" for f in got if not same(got[f], values[f])]


class SettingsProgram:
    def __enter__(self):
        board.ensure_menu()
        press(F8)
        rows = settled("the Settings index", lambda rows: holds(rows[2], TITLES[INDEX]) and bool(CLOCK.search(rows[1][29:])))
        if not holds(rows[22], f"({INDEX}/{PAGES})"):
            press(SPACE)
            raise AssertionError(f"this build's Settings program has no + page: its footer is {rows[22].strip()!r}")

    def __exit__(self, *exc):
        press(SPACE)
        try:
            screen.wait_text(LEGEND_ROW1.strip(), timeout=PAGE_S, exact=True)
        except Exception:
            if exc[0] is None:
                raise


def read_all(name):
    values, pages, text = {}, {}, []
    with SettingsProgram():
        for page in range(1, PAGES + 1):
            pages[page] = go(page)
            text += [f"--- page {page}", *pages[page]]
        for page in FIELDS:
            values.update(read(page))
    (artifacts / f"{name}.screen.txt").write_text("\n".join(text) + "\n", encoding="utf-8")
    (artifacts / f"{name}.json").write_text(json.dumps(values, indent=2), encoding="utf-8")
    return values, pages


def stage_pages():
    problems, seen = [], {}
    with SettingsProgram():
        for page in range(1, PAGES + 1):
            try:
                rows = seen[page] = go(page)
            except AssertionError as e:
                problems.append(str(e))
                continue
            if not holds(rows[22], "1-9,0,+"):
                problems.append(f"page {page}: no 1-9,0,+ legend on row 22: {rows[22].strip()!r}")
            if not holds(rows[23], "Exit to main") or rows[24].strip():
                problems.append(f"page {page}: the footer is not on rows 22 and 23: {rows[23].strip()!r} / {rows[24].strip()!r}")
            if page in (INDEX, GENERAL, UI):
                still(f"page{page}")
    if INDEX in seen and not any(holds(r, "+") and holds(r, "Config: User Interface/Other") for r in seen[INDEX][4:21]):
        problems.append("the index has no row for + Config: User Interface/Other")
    for page, labels in LABELS.items():
        rows = seen.get(page)
        if rows is None:
            continue
        problems += [f"page {page}, row {r}: {rows[r].strip()!r}, expected {label!r}" for r, label in labels.items()
                     if not holds(rows[r], label)]
        problems += [f"page {page}, row {r} is not empty: {rows[r].strip()!r}" for r in EMPTY_ROWS[page] if rows[r].strip()]
    (artifacts / "pages.screen.txt").write_text(
        "\n".join(line for page, rows in seen.items() for line in (f"--- page {page}", *rows)) + "\n", encoding="utf-8")
    return problems, {"footers": {page: rows[22].strip() for page, rows in seen.items()}}


def stage_nav():
    problems = []
    with SettingsProgram():
        for page in range(1, PAGES + 1):
            try:
                go(page)
                press("+")
                settled(f"the + page after + on page {page}", on_page(UI))
            except AssertionError as e:
                problems.append(str(e))
        go(UI)
        for key, name, to in ((CRSR_RIGHT, "CRSR right from the + page", 1), (CRSR_LEFT, "CRSR left from page 1", UI),
                              (CRSR_LEFT, "CRSR left from the + page", 10), (CRSR_RIGHT, "CRSR right from page 10", UI)):
            try:
                press(key)
                settled(f"page {to} after {name}", on_page(to))
            except AssertionError as e:
                problems.append(str(e))
                go(to)
    return problems, {}


def stage_items():
    problems, steps = [], []
    with SettingsProgram():
        general = read(GENERAL)
        was = now = read(UI)
        for key in ROUNDS:
            try:
                field, want = step(key, now)
                press(key)
                now, others = moved(UI, now, field, want, f"{key}: {field} at {want!r}")
                problems += others
                steps.append(f"{key}: {field} {want}")
            except AssertionError as e:
                problems.append(str(e))
                now = read(UI)
        for key in "ghHiIABDE":                                  # other pages' keys, and capitals this page does not use
            press(key)
        problems += unmoved(UI, now, "the + page after g h H i I A B D E")
        problems += [f"{f}: {now[f]!r} after its round, was {was[f]!r}" for f in was if not same(now[f], was[f])]
        after_rounds = read(GENERAL)
        if not same(after_rounds["special_io"], "None"):
            problems.append(f"Special IO is {after_rounds['special_io']!r} after host serial's step from NFC to TRCont, "
                            "which sets it to None")
        problems += [f"page 2's {f} went from {general[f]!r} to {after_rounds[f]!r}" for f in ("reu_size", "freezer_reu")
                     if not same(after_rounds[f], general[f])]
        problems += put_back(GENERAL, {"special_io": general["special_io"]})
    return problems, {"found": was, "steps": steps, "special_io_found": general["special_io"]}


def stage_page2():
    problems = []
    with SettingsProgram():
        ui = read(UI)
        was = now = read(GENERAL)
        for key, field, back in (("c", "freezer_reu", False), ("c", "freezer_reu", True), ("b", "reu_size", False),
                                 ("B", "reu_size", True), ("a", "special_io", False), ("A", "special_io", True)):
            press(key)
            try:
                what = f"{key}: {field} {'back at' if back else 'away from'} {was[field]!r}"
                rows = settled(what, lambda rows: on_page(GENERAL)(rows)
                               and same(fields(GENERAL, rows)[field], was[field]) == back)
                got = fields(GENERAL, rows)
                problems += [f"{what}: {f} went from {now[f]!r} to {got[f]!r} with it" for f in got
                             if f != field and not same(got[f], now[f])]
                now = got
            except AssertionError as e:
                problems.append(str(e))
                now = read(GENERAL)
        for key in "CdDefghHiI":                                 # keys this page does not use
            press(key)
        problems += unmoved(GENERAL, now, "page 2 after C d D e f g h H i I")
        go(UI)
        problems += unmoved(UI, ui, "the + page after page 2's keys")
    return problems, {"found": was}


def stage_keep():
    problems = []
    with SettingsProgram():
        was = now = read(UI)
        for key in KEEP:
            field, want = step(key, now)
            press(key)
            now, others = moved(UI, now, field, want, f"{key}: {field} at {want!r}")
            problems += others
    board.restart_teensy()
    board.ensure_menu()
    with SettingsProgram():
        again = read(UI)
        problems += [f"{f}: {again[f]!r} after the restart, was set to {v!r}" for f, v in now.items() if not same(again[f], v)]
        now = again
        for key in KEEP_BACK:
            field, want = step(key, now)
            press(key)
            now, others = moved(UI, now, field, want, f"{key}: {field} back to {want!r}")
            problems += others
        problems += [f"{f}: {now[f]!r} at the end, was {was[f]!r}" for f in was if not same(now[f], was[f])]
    return problems, {"found": was, "kept_over_restart": {STEPS[k][0]: again[STEPS[k][0]] for k in KEEP}}


def put_back(page, found):
    """Each of ``found``'s settings stepped on its page until it shows what was found. Host serial goes before
    Special IO, which its round resets."""
    problems = []
    now = read(page)
    for field, want in found.items():
        key, most = FORWARD[field]
        for _ in range(most):
            if same(now[field], want):
                break
            was = now[field]
            press(key)
            try:
                rows = settled(f"{field} to move on from {was!r}", lambda rows: on_page(page)(rows)
                               and not same(fields(page, rows)[field], was))
                now = fields(page, rows)
            except AssertionError as e:
                problems.append(str(e))
                break
        if not same(now[field], want):
            problems.append(f"{field} could not be put back: {now[field]!r}, found {want!r}")
    return problems


STAGES = {n[6:]: f for n, f in list(globals().items()) if n.startswith("stage_")}
parser = argparse.ArgumentParser()
parser.add_argument("stages", nargs="+", choices=list(STAGES))
args = parser.parse_args()
if keys is None or screen is None:
    raise SystemExit("this script needs keys for the Settings pages and a screen to read them from")

log(f"{station.id}: {board.banner.version} on a {board.banner.machine}")
found, pages_before = read_all("before")
stages = {}
for stage in args.stages:
    t0 = time.monotonic()
    try:
        problems, readings = STAGES[stage]()
    except Exception as e:
        (artifacts / f"{stage}.traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
        problems, readings = [f"{type(e).__name__}: {e}"], {}
    stages[stage] = {"pass": not problems, "problems": problems, "seconds": round(time.monotonic() - t0, 1), **readings}
    log(f"{stage}: {'PASS' if not problems else 'FAIL'} in {stages[stage]['seconds']:g} s" + "".join(f"\n  {p}" for p in problems))

left, changed_rows = [], []
try:
    with SettingsProgram():
        left += put_back(UI, {f: found[f] for f in FIELDS[UI]})
        left += put_back(GENERAL, {f: found[f] for f in FIELDS[GENERAL]})
    at_end, pages_after = read_all("after")
    left += [f"{f}: {at_end[f]!r} at the end, found {v!r}" for f, v in found.items() if not same(at_end[f], v)]
    changed_rows = [f"page {page}, row {r}: {a.strip()!r} -> {b.strip()!r}" for page in pages_before
                    for r, (a, b) in enumerate(zip(pages_before[page], pages_after[page])) if 2 <= r <= 20 and not same(a, b, 4)]
except Exception as e:
    (artifacts / "put-back.traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
    left.append(f"{type(e).__name__}: {e}")
log("settings as found: " + ("yes" if not left else "NO" + "".join(f"\n  {p}" for p in left)))
result = {"version": board.banner.version, "machine": board.banner.machine,
          "pass": all(s["pass"] for s in stages.values()) and not left, "found": found, "not_put_back": left,
          "rows_changed_on_any_page": changed_rows, "stages": stages}
(artifacts / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
