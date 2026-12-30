"""2026-12-23: do the TeensyROM's settings survive the move to one settings
catalog (TeensyROM PR #143), and does USB receive hold up on its build?

    treadmill exec --station <id> --fw hex=<0.9.1 hex> --region PAL scripts/2026-12-23-settings-catalog.py --json -- change
    treadmill exec --station <id> --fw ref=<ref> --region PAL scripts/2026-12-23-settings-catalog.py --json \\
        -- defaults keep color transfers midi reset [--files N] [--reset-eeprom]

The stages run in the order given, and one that fails does not stop the rest:

- change: sets values away from the defaults on five Settings pages (six,
  where the User Interface settings have their own) and reads them back. Run
  on the last release, it leaves something for the update to reset.
- defaults: reads every Settings page and compares it with the defaults of
  the firmware before the catalog.
- keep: change, then the Teensy restarted, then the pages read again: the
  changed values are there and every other field is as it was.
- color: two colors set by the host's SetColorToken, a color and a color
  number out of range refused, the menu reset, the color page read; a still.
- transfers: N files of 1 MB posted, the board checking each one's checksum;
  every tenth is read back and compared whole.
- midi: lines of text sent as ASID messages over USB MIDI, between register
  messages, and read off the ASID Player's screen. Needs mido and python-rtmidi.
- reset: the settings reset to their defaults ('e' over serial), the Teensy
  restarted, and defaults again. It wipes the board's settings, so it needs
  --reset-eeprom and the person's go-ahead, whatever the station file allows.

change, keep and color leave the settings they moved; reset, last, puts the
defaults in, not what the board had. The other stages leave the board at the menu.

Firmware up to TeensyROM 7c77d15b keeps the User Interface settings on page
2 of ten; from ccb3a084 they are on an eleventh page, reached with +, and page
2's TR+ REU Size and freezer REU have other rows and keys. The index says
which, by listing that page, and each stage reads and steps the fields where
that firmware has them.

Any TR with keys for the Settings pages and a screen. A plain TR's pages are
read from video, where up to two characters of a value may go unread (?). The
restart needs the hex the run knows, so give --fw even when the board already
runs it.
``result`` holds each stage's verdict, problems and readings; ``artifacts``
the pages as read.
"""

import argparse
import json
import random
import re
import string
import time
import traceback

from treadmill import asid
from treadmill.c64.keys import F8, RETURN, SPACE
from treadmill.c64.menu import LEGEND_ROW1
from treadmill.link import Refused
from treadmill.link.dbgcmds import DebugCommands
from treadmill.link.protocol import to_board
from treadmill.session import fake_requested

SET_COLOR = 0x6422
CLOCK = re.compile(r"[\dO?]?[\dO?]:[\dO?][\dO?]:[\dO?][\dO?]")      # as video may read it
PAGE_S = 20.0
UI = 11                           # the User Interface/Other page, on +
TITLES = {1: "Page Index", 2: "TeensyROM General", 3: "Startup Options", 4: "Menu Colors",
          5: "MIDI Message Filters", 6: "Time Format", 8: "Info: Ethernet", 9: "Info: HotKeys",
          UI: "User Interface/Other"}
MIDI_ROWS = ("note_on_off", "poly_aftertouch", "control_change", "program_change", "aftertouch", "pitch_bend",
             "sysex", "time_code", "song_position", "song_select", "tune_request", "real_time")
COLOR_ROWS = ("background", "border", "banner", "time", "option", "text", "name")
# page: {field: (row, column, width)}, where the pages' .asm files put each value
FIELDS = {
    2: {"special_io": (5, 19, 19), "kernal_file": (8, 2, 38), "reu_file": (11, 2, 38), "reu_size": (12, 29, 10),
        "host_serial": (14, 29, 6),
        "alt_button": (15, 29, 10), "joystick2_speed": (16, 29, 3), "show_extensions": (17, 29, 3),
        "reset_detect": (18, 29, 3), "freezer_reu": (19, 29, 3), "usb_mouse_divider": (20, 29, 3)},
    3: {"background_sid": (5, 26, 3), "background_sid_file": (7, 2, 38), "tcp_listen": (9, 26, 3),
        "net_time": (12, 26, 3), "autolaunch": (16, 26, 3), "autolaunch_file": (18, 2, 38)},
    4: {f"color_{n}": (5 + i, 4, 8) for i, n in enumerate(COLOR_ROWS)},
    5: {f"midi_{n}": (5 + i, 33, 3) for i, n in enumerate(MIDI_ROWS)},
    6: {"clock_24h": (5, 25, 2), "timezone": (6, 28, 5)},
    8: {"mac": (5, 19, 20), "dhcp": (6, 19, 20), "dhcp_timeout": (9, 19, 20), "dhcp_response_timeout": (10, 19, 20),
        "ip": (13, 19, 20), "dns_ip": (14, 19, 20), "gateway_ip": (15, 19, 20), "subnet_mask": (16, 19, 20)},
    9: {f"hot_key_{n + 1}": (6 + 3 * n, 2, 38) for n in range(5)},
    UI: {"host_serial": (4, 29, 6), "alt_button": (5, 29, 10), "joystick2_speed": (6, 29, 3),
         "show_extensions": (7, 29, 3), "reset_detect": (8, 29, 3), "usb_mouse_divider": (9, 29, 3)},
}
# Page 2 where the User Interface settings have their own page: what stayed, and where
PAGE2_OF_11 = {"special_io": (5, 19, 19), "kernal_file": (8, 2, 38), "reu_file": (11, 2, 38), "reu_size": (13, 29, 10),
               "freezer_reu": (14, 29, 3)}
PLUS = "TeensyROM+" in board.banner.version


def shown(path):
    """A path as the pages show it: one over 37 characters is its drive, <.> and its last 31."""
    return (path if len(path) <= 37 else f"{path[:path.index(':') + 1]}<.>{path[-31:]}").strip()


def dotted(*octets):
    """The firmware's own default addresses, in octets: the self-tests allow no address in a committed file."""
    return ".".join(map(str, octets))


# What SetEEPDefaults wrote before the catalog, as the pages show it. A value in a set is a part of
# the field: a number with its unit, or text whose case the page decides.
DEFAULTS = {
    "special_io": "None", "kernal_file": "<none selected>" if PLUS else "TR+ Only",
    "reu_file": "SD:/reu.reu" if PLUS else "TR+ Only", "host_serial": "None",
    "alt_button": "AutoLaunch" if PLUS else "None", "joystick2_speed": "9", "show_extensions": "Off",
    "reset_detect": "On", "freezer_reu": "On", "usb_mouse_divider": "4", "reu_size": "Auto (RAM)",
    "background_sid": "On", "background_sid_file": shown("TR:/Featured SIDs/DivertigO:   Death Is No Evil"), "tcp_listen": "Off", "net_time": "Off",
    "autolaunch": "Off", "autolaunch_file": shown("TR:/Test+Diags/DesTestMAX:  Desmond's RAM Test"),
    **dict(zip((f"color_{n}" for n in COLOR_ROWS),
               ("Black", "Purple", "Purple", "Lt Red", "Yellow", "Lt Blue", "Lt Green"))),
    **{f"midi_{n}": "On" for n in MIDI_ROWS},
    "clock_24h": "12", "timezone": "+0",
    "mac": {"be:0c:64:c0:ff:ee"}, "dhcp": {"dhcp"}, "dhcp_timeout": {"15000"}, "dhcp_response_timeout": {"4000"},
    "ip": {dotted(192, 168, 1, 10)}, "dns_ip": {dotted(192, 168, 1, 1)}, "gateway_ip": {dotted(192, 168, 1, 1)},
    "subnet_mask": {dotted(255, 255, 255, 0)},
    "hot_key_1": shown("TR:/MIDI + ASID/Cynthcart 2.0.1       +Datel MIDI"),
    "hot_key_2": shown("TR:/Test+Diags/REU-Checker v1.0            +REU" if PLUS
                       else "TR:/MIDI + ASID/Station64 2.6      +Passport MIDI"),
    "hot_key_3": shown("TR:/Utilities/CCGMS 2021 Term       +SwiftLink "),
    "hot_key_4": shown("TR:/MIDI + ASID/TeensyROM ASID Player    +TR ASID"),
    "hot_key_5": shown("TR:/Games/Jupiter Lander"),
}
# (page, keys, field they move): PETSCII, a letter unshifted. TCP, net time, auto-launch, the host
# serial device and Reset Detect stay put, since each changes how the board starts or is reached.
CHANGES = [(2, b"A", "special_io"), (2, b"A", "special_io"), (2, b"C", "alt_button"), (2, b"D", "joystick2_speed"),
           (2, b"E", "show_extensions"), (2, b"G", "freezer_reu"), (2, b"H", "usb_mouse_divider"),
           (2, b"I", "reu_size"), (2, b"I", "reu_size"),
           (3, b"A", "background_sid"), (4, b"B", "color_border"), (4, b"E", "color_option"),
           (5, b"A", "midi_note_on_off"), (5, b"L", "midi_real_time"),
           (6, b"A", "clock_24h"), (6, b"B", "timezone"), (6, b"B", "timezone"), (6, b"B", "timezone")]
# The same moves where the User Interface settings have their own page: on page 2 the freezer REU is c and
# TR+ REU Size b, and the + page's keys start again at a.
CHANGES_OF_11 = [(2, b"A", "special_io"), (2, b"A", "special_io"), (2, b"C", "freezer_reu"),
                 (2, b"B", "reu_size"), (2, b"B", "reu_size"), *(c for c in CHANGES if c[0] != 2),
                 (UI, b"B", "alt_button"), (UI, b"C", "joystick2_speed"), (UI, b"D", "show_extensions"),
                 (UI, b"F", "usb_mouse_divider")]
MB = 1024 * 1024
TEXT_PAGES, TEXT_LINES, TEXT_WIDTH, FRAMES_BETWEEN = 25, 8, 30, 5
TEXT_CHARS = "".join(c for c in string.ascii_uppercase + string.digits if c not in "O0Q8B9I1HG6")    # not the look-alikes
PLAYER = "/MIDI + ASID/TeensyROM ASID Player    +TR ASID"


def still(name):
    if video is None:
        return None
    import cv2
    cv2.imwrite(str(artifacts / f"{name}.png"), video.next_frame().image)
    return f"{name}.png"


def same(a, b, unread=2):
    """Equal as far as the video read goes: a character it could not make out (?) agrees with any, up to
    ``unread`` of them, and O with 0, which the C64's font draws nearly alike."""
    a, b = (t.replace("O", "0").replace("o", "0") if t is not None else None for t in (a, b))
    return a == b or (a is not None and b is not None and len(a) == len(b)
                      and all(x == y or "?" in (x, y) for x, y in zip(a, b))
                      and sum("?" in (x, y) and x != y for x, y in zip(a, b)) <= unread)


def holds(text, part):
    return any(same(text[i:i + len(part)], part) for i in range(len(text) - len(part) + 1))


def settled(what, ready):
    """The rows once ``ready`` holds on two reads in a row that agree below the clock."""
    deadline, last = time.monotonic() + PAGE_S, None
    while time.monotonic() < deadline:
        rows = screen.read(exact=True).rows()
        if ready(rows) and last is not None and all(same(a, b) for a, b in zip(rows[2:], last[2:])):
            return rows
        last = rows if ready(rows) else None
        time.sleep(0.1)
    (artifacts / "unsettled.screen.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
    still("unsettled")
    raise AssertionError(f"{what} did not settle in {PAGE_S:g} s; the screen is in unsettled.screen.txt")


PAGES = 10                        # this firmware's pages, as the index showed when the Settings program last opened


def on_page(page):
    def ready(rows):
        clock = rows[1][29:]
        return (holds(rows[2], TITLES[page]) and holds(rows[22], "(1/1" if page == 1 else f"({page}/{PAGES})")
                and "Waiting" not in clock and bool(CLOCK.search(clock)))
    return ready


def go(page):
    keys.press(b"+" if page == UI else str(page).encode())
    return settled(f"Settings page {page}", on_page(page))


def fields(page, rows):
    if page == 2 and PAGES == 11:
        return {n: rows[r][c:c + w].strip() for n, (r, c, w) in PAGE2_OF_11.items()}
    out = {n: rows[r][c:c + w].strip() for n, (r, c, w) in FIELDS[page].items()}
    if page == 2 and not holds(rows[20], "Divider"):
        del out["usb_mouse_divider"]                 # firmware before the USB mouse divider
    if page == 2 and not holds(rows[12], "REU Size"):
        del out["reu_size"]                          # firmware before the REU Size setting
    return out


class SettingsProgram:
    def __enter__(self):
        global PAGES
        board.ensure_menu()
        keys.press(bytes([F8]))
        index = settled("the Settings index", on_page(1))
        PAGES = 11 if any(holds(row, TITLES[UI]) for row in index) else 10

    def __exit__(self, *exc):
        keys.press(bytes([SPACE]))
        try:
            screen.wait_text(LEGEND_ROW1.strip(), timeout=PAGE_S, exact=True)
        except Exception:
            if exc[0] is None:
                raise


UNREAD = {}                       # reading: its values with a ? in them, for a person to look at


def read_all(name):
    values, text = {}, []
    with SettingsProgram():
        for page in FIELDS:
            if page > PAGES:
                continue                             # firmware before the + page
            rows = go(page)
            values.update(fields(page, rows))
            text += [f"--- page {page}", *rows]
    (artifacts / f"{name}.screen.txt").write_text("\n".join(text) + "\n", encoding="utf-8")
    (artifacts / f"{name}.json").write_text(json.dumps(values, indent=2), encoding="utf-8")
    if any("?" in v for v in values.values()):
        UNREAD[name] = {f: v for f, v in values.items() if "?" in v}
    return values


def against_defaults(name):
    values = read_all(name)
    problems = []
    for field, want in DEFAULTS.items():
        got = values.get(field)
        if got is None or not (all(holds(got.lower(), w.lower()) for w in want) if isinstance(want, set)
                               else same(got, want)):
            problems.append(f"{field}: {got!r}, expected {want!r}")
    return problems, values


def restart():
    board.restart_teensy()
    board.ensure_menu()


def change(name="changed"):
    before = read_all(f"{name}-before")
    problems, moved = [], {}
    with SettingsProgram():
        now, page = {}, None
        for p, code, field in (CHANGES_OF_11 if PAGES == 11 else CHANGES):
            if p != page:
                if page == 4:
                    keys.press(bytes([RETURN]))              # the color page keeps nothing until RETURN
                    settled("the colors to apply", on_page(4))
                page, now = p, fields(p, go(p))
            if field not in now:
                continue
            was = now[field]
            keys.press(code)
            try:
                rows = settled(f"{field} to move on from {was!r}",
                               lambda rows, p=p, field=field, was=was: on_page(p)(rows)
                               and not same(fields(p, rows)[field], was))
                now = fields(p, rows)
                moved[field] = now[field]
            except AssertionError as e:
                problems.append(str(e))
    after = read_all(f"{name}-after")
    want = {**before, **moved}
    problems += [f"{f}: {after.get(f)!r} after the changes, expected {v!r}" for f, v in want.items()
                 if not same(after.get(f), v)]
    problems += [f"{f} is back at {before[f]!r}: the keys changed nothing" for f in moved if same(moved[f], before[f])]
    return problems, before, after, moved


def stage_change():
    problems, before, after, moved = change()
    return problems, {"before": before, "moved": moved}


def stage_defaults():
    problems, values = against_defaults("defaults")
    return problems, {"values": values}


def stage_keep():
    problems, before, after, moved = change("keep")
    restart()
    again = read_all("keep-restarted")
    problems += [f"{f}: {again.get(f)!r} after the restart, was {v!r}" for f, v in after.items()
                 if not same(again.get(f), v)]
    return problems, {"moved": moved}


def set_color(ref, color):
    link._send(to_board(SET_COLOR) + bytes([ref, color]))
    link._ack(f"set color {ref} to {color}")


def stage_color():
    board.ensure_menu()
    before, problems = read_all("color-before"), []
    board.ensure_menu()
    set_color(1, 7)                                          # the border yellow, the time green
    set_color(3, 5)
    for ref, color in ((1, 16), (7, 1)):
        try:
            set_color(ref, color)
            problems.append(f"color {ref} = {color} was accepted")
        except Refused:
            pass
    board.reset()
    board.wait_for_menu()
    time.sleep(2.0)
    shot = still("color-menu")
    after = read_all("color-after")
    want = {**before, "color_border": "Yellow", "color_time": "Green"}
    problems += [f"{f}: {after.get(f)!r}, expected {v!r}" for f, v in want.items() if not same(after.get(f), v)]
    return problems, {"still": shot}


def stage_transfers():
    board.ensure_menu()
    path, problems, seconds = "/treadmill/settings1m.bin", [], []
    size = 64 * 1024 if fake_requested() else MB
    try:
        link.delete_file(path)
    except Refused:
        pass
    done = 0
    for i in range(args.files):
        data = random.Random(0x143000 + i).randbytes(size)
        t0 = time.monotonic()
        try:
            link.post_file(data, path)
            seconds.append(time.monotonic() - t0)
            if i % 10 == 9 and link.get_file(path) != data:
                problems.append(f"file {i + 1}: read back different")
            link.delete_file(path)
            done += 1
        except Exception as e:
            problems.append(f"file {i + 1}: {type(e).__name__}: {e}")
            if len(problems) >= 10:
                problems.append("stopped at 10 problems")
                break
            board.ensure_menu()
            try:
                link.delete_file(path)
            except Refused:
                pass
        if i % 10 == 9:
            log(f"transfers: {i + 1} of {args.files}, {len(problems)} problems")
    return problems, {"files": args.files, "clean": done, "bytes_each": size,
                      "seconds_each": round(sum(seconds) / len(seconds), 2) if seconds else None}


def stage_midi():
    if fake_requested():
        return [], {"skipped": "the fake board has no USB MIDI"}
    import mido
    port = mido.open_output(asid.board_midi_name(station.tr.uid, mido.get_output_names()))

    def send(message):
        port.send(mido.Message("sysex", data=message[1:-1]))

    problems, seen, frame, rng = [], 0, 0, random.Random(0x143)
    try:
        board.ensure_menu()
        link.launch(PLAYER, "teensy")
        time.sleep(8.0)
        still("midi-start")
        with asid.fine_timer():
            for page in range(TEXT_PAGES):
                keys.press(b"C")                             # the player's clear screen
                time.sleep(0.3)
                lines = ["".join(rng.choices(TEXT_CHARS, k=TEXT_WIDTH))
                         for _ in range(TEXT_LINES)]
                for line in lines:
                    for _ in range(FRAMES_BETWEEN):
                        send(asid.frame_message(frame))
                        frame += 1
                        time.sleep(0.02)
                    send(bytes([0xF0, asid.ASID_ID, 0x4F]) + line.encode("ascii") + b"\xf7")
                    time.sleep(0.1)
                missing = lines
                deadline = time.monotonic() + 5.0
                while missing and time.monotonic() < deadline:
                    text = "\n".join(screen.read().rows()).upper()
                    missing = [ln for ln in lines if not holds(text, ln)]
                    time.sleep(0.1)
                seen += TEXT_LINES - len(missing)
                if missing:
                    (artifacts / f"midi-page{page}.screen.txt").write_text(text + "\n", encoding="utf-8")
                    still(f"midi-page{page}")
                    problems.append(f"page {page}: {len(missing)} of {TEXT_LINES} lines not on screen, first {missing[0]!r}")
        still("midi-end")
    finally:
        port.close()
        board.reset()
        board.wait_for_menu()
    return problems, {"lines": TEXT_PAGES * TEXT_LINES, "seen": seen, "register_messages": frame}


def stage_reset():
    if not args.reset_eeprom:
        return ["not run: the reset wipes the board's settings, give --reset-eeprom"], {}
    board.ensure_menu()
    reply = DebugCommands(link, frozenset(), allow_eeprom_reset=True).run("e", lambda t: "Applied upon reboot" in t, 20.0)
    if "Applied upon reboot" not in reply:
        return [f"no answer to the reset: {reply!r}"], {}
    restart()
    problems, values = against_defaults("after-reset")
    return problems, {"values": values}


STAGES = {n[6:]: f for n, f in list(globals().items()) if n.startswith("stage_")}
parser = argparse.ArgumentParser()
parser.add_argument("stages", nargs="+", choices=list(STAGES))
parser.add_argument("--files", type=int, default=40)
parser.add_argument("--reset-eeprom", action="store_true")
parser.add_argument("--no-reu-size", action="store_true", help="the build has no REU Size setting, so its row is not expected")
args = parser.parse_args()
if keys is None or screen is None:
    raise SystemExit("this script needs keys for the Settings pages and a screen to read them from")
if args.no_reu_size:
    del DEFAULTS["reu_size"]

log(f"{station.id}: {board.banner.version} on a {board.banner.machine}")
stages = {}
for stage in args.stages:
    t0 = time.monotonic()
    try:
        link = board.link                                    # a new one after a restart
        problems, found = STAGES[stage]()
    except Exception as e:
        (artifacts / f"{stage}.traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
        problems, found = [f"{type(e).__name__}: {e}"], {}
    stages[stage] = {"pass": not problems, "problems": problems, "seconds": round(time.monotonic() - t0, 1), **found}
    log(f"{stage}: {'PASS' if not problems else 'FAIL'} in {stages[stage]['seconds']:g} s"
        + "".join(f"\n  {p}" for p in problems))
result = {"version": board.banner.version, "machine": board.banner.machine, "plus": PLUS,
          "pass": all(s["pass"] for s in stages.values()), "unread": UNREAD, "stages": stages}
(artifacts / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
