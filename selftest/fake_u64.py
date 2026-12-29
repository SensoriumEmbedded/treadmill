"""A C64 Ultimate on localhost: its REST API and its telnet menu, closely
enough for treadmill's Ultimate client, the ``u64`` power backend and the
recovery ladder to be tested with no hardware.

REST answers the calls treadmill makes and 404s the rest, as firmware 1.1.0
does for the newer routes. ``firmware="1.2.1"`` is the later one: its
``/v1/info``, its Kernal ROM presets without ``""`` (which it still takes),
and ``machine:input``: a tap's keys reach the fake TeensyROM's C64 as the
GETIN code the KERNAL's tables give them, from the fake's own copy of
those tables; holds and RESTOREs are recorded (``held``, ``restores``), not
scanned. ``machine:writemem`` writes the fake's own 64 KB on either.

The telnet menu draws as Commodore's C64U firmware 1.1.0 does
(``fixtures/u64_telnet_1.1.0.json`` holds the real bytes): F1 opens the
tasks menu, an item is selected by drawing it bold white then
``ESC[27m``, the others dim red, each box's corner bold white.
``firmware="3.14d"`` is an Ultimate 64 Elite II (``fixtures/u64_telnet_3.14d.json``):
its title, F5 for the tasks menu, "C64 Machine" for Power & Reset, bold
green for the selected item and dim white for the others.
``f1_opens=False`` is a build whose tasks menu is on another key,
``power_items`` a Power & Reset menu without Power Cycle, and
``telnet=False`` an Ultimate whose Telnet Service is off.

Power Cycle and ``machine:poweroff`` take the fake TeensyROM (when given)
off USB, as the machine's power going would, and REST stops answering:
a closed connection, no reply. Power Cycle brings both back on its own, on
the real one's timing times ``time_scale``, REST no sooner than
``REST_DOWN_MIN_S`` after it went; after a power off only
``press_power_button()`` does.

The configs API has the categories treadmill reads, set as a TeensyROM
needs them (the TeensyROM repository's ``docs/TeensyROM_C64U.cfg``, the
sockets empty), with System Mode and the Kernal ROM as firmware 1.1.0
lists them; ``settings`` is the fake's own copy, for a test to change. A
Kernal ROM set is loaded by ``machine:reboot``, not by a reset, and shows
at $F7F5 ($33 for JiffyDOS). Pause and resume are counted. The debug stream
sends datagrams to wherever ``streams/debug:start`` names, as the real one
lays them out: entries from ``trace_source`` (a callable giving one
datagram's entries as bytes; a quiet loop when None), ``drop`` datagram
numbers left out as a network would lose them, nothing at all with
``stream_silent``. Setting System Mode reclocks
the fake TeensyROM's C64 at once (its banner says the new standard from the
next version reply on, as the real one's does once the C64 is reset), and
lives in memory: a Power Cycle brings back ``saved_mode``, the one "in
flash", and ``saved_kernal``, and stops the debug stream. ``ignores_mode=True`` is an Ultimate that answers the PUT and stays
in its standard; ``configs=False`` one whose firmware has no configs route.
"""

from __future__ import annotations

import inspect
import json
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from treadmill.station.u64 import U64

ROOT = ["SD      SD Card", "Flash   Internal Memory", "Temp    RAM Disk"]
TASKS = ["Power & Reset", "Built-in Drive A", "Built-in Drive B", "Software IEC", "Printer", "Configuration",
         "Streams", "Developer", "Return to Main Menu"]
POWER = ["Reset C64", "Reboot C64", "Reboot (Clr Mem)", "Power OFF", "Power Cycle", "Save C64 Memory",
         "Save REU Memory"]
SUBMENUS = {"Power & Reset": "power", "C64 Machine": "power"}
TASKS_U64 = ["Assembly 64", "C64 Machine", "Built-in Drive A", "Built-in Drive B", "Software IEC", "Printer",
             "Configuration", "Streams", "Developer"]

# From Enter on Power Cycle, on a C64 Ultimate with firmware 1.1.0: the TR+ left USB at 1.1 s and was back at
# 4.5 s, REST was gone by 2.1 s and back at 10.8 s.
OFF_AT, TR_BACK_AT, REST_BACK_AT = 1.0, 4.5, 10.8
# U64.wait() looks every `poll` s: REST down for less than that, as the fast clock makes it (0.2 s at 0.02), can
# come back between two looks, and the Power Cycle then reads as never having gone down.
REST_DOWN_MIN_S = 2 * inspect.signature(U64.wait).parameters["poll"].default

SELECTED, OTHER = b"\x1b[0;37;1m\x1b[27m", b"\x1b[27m\x1b[0;31;2m"
SELECTED_U64, OTHER_U64 = b"\x1b[0;32;1m\x1b[27m", b"\x1b[27m\x1b[0;37;2m"
INFO = {"product": "C64 Ultimate", "firmware_version": "1.1.0", "fpga_version": "122", "core_version": "1.49",
        "hostname": "C64-Ultimate-FAKE", "unique_id": "000000", "errors": []}
CATEGORIES = ["Audio Mixer", "SID Addressing", "U64 Specific Settings", "C64 and Cartridge Settings",
              "Network Settings", "Modem Settings"]
SYSTEM_MODES = ["PAL", "NTSC", "PAL-60", "NTSC-50", "PAL-60/L", "NTSC-50/L"]
KERNALS = ["", "JiffyDOS_C64.bin"]
# Per firmware: its /v1/info versions, the Kernal ROM presets it lists, and whether machine:input answers.
FIRMWARES = {
    "1.1.0": ({"firmware_version": "1.1.0", "fpga_version": "122", "core_version": "1.49"}, KERNALS, False),
    "1.2.1": ({"firmware_version": "1.2.1", "fpga_version": "126", "core_version": "1.50"}, KERNALS[1:], True),
    "3.14d": ({"product": "Ultimate 64-II", "firmware_version": "3.14d", "fpga_version": "122",
               "core_version": "1.49", "hostname": "Ultimate-64-II-FAKE"}, KERNALS[1:], False),
}
# machine:input's key names by matrix position (CIA1 port A bit x 8 + port B bit), and what the KERNAL's decode
# tables at $EB81 (plain) and $EBC2 (SHIFT) give GETIN for each; 01, 02 and 04 are SHIFT, C= and CTRL.
INPUT_KEYS = ("inst_del return cursor_left_right f7 f1 f3 f5 cursor_up_down 3 w a 4 z s e left_shift "
              "5 r d 6 c f t x 7 y g 8 b h u v 9 i j 0 m k o n plus p l minus period colon at comma "
              "pound star semicolon clr_home right_shift equals arrow_up slash "
              "1 arrow_left ctrl 2 space commodore q run_stop").split()
DECODE_PLAIN = bytes.fromhex(
    "140d1d8885868711 335741345a534501 3552443643465458 3759473842485556"
    "39494a304d4b4f4e 2b504c2d2e3a402c 5c2a3b13013d5e2f 315f043220025103")
DECODE_SHIFTED = bytes.fromhex(
    "948d9d8c898a8b91 23d7c124dad3c501 25d2c426c3c6d4d8 27d9c728c2c8d5d6"
    "29c9ca30cdcbcfce dbd0ccdd3e5bba3c a9c05d93013dde3f 215f0422a002d183")
SHIFTS = {"left_shift", "right_shift"}
JIFFY_AT, JIFFY = 0xF7F5, 0x33       # what JiffyDOS has at $F7F5 and a stock Kernal does not
SETTINGS = {
    "U64 Specific Settings": {"C64U Model": "Starlight Edition", "HDMI Scan Resolution": "PC 1024 x 768",
                              "Turbo Control": "Off", "CPU Speed": " 1"},
    "C64 and Cartridge Settings": {"Cartridge Preference": "External", "Bus Operation Mode": "Writes",
                                   "Fast Reset": "Enabled", "Kernal ROM": "JiffyDOS_C64.bin",
                                   "RAM Expansion Unit": "Disabled", "Map Ultimate Audio $DF20-DFFF": "Disabled",
                                   "Command Interface": "Disabled"},
    "Modem Settings": {"ACIA (6551) Mapping": "Off"},
    "Data Streams": {"Stream Debug to": "239.0.1.66:11002", "Debug Stream Mode": "6510 Only"},
    "SID Addressing": {"SID Socket 1 Address": "Unmapped", "SID Socket 2 Address": "Unmapped",
                       "UltiSID 1 Address": "$D400", "UltiSID 2 Address": "$D420"},
}


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _at(y: int, x: int) -> bytes:
    return f"\x1b[{y};{x}H".encode()


def _box(x: int, y: int, w: int, h: int) -> bytes:
    out = _at(y, x) + b"\x1b[0;37;1m\x1b(0l\x1b[0;37;2m" + b"q" * (w - 2) + b"k"
    out += _at(y + h - 1, x) + b"m" + b"q" * (w - 2) + b"\x1b[0;31;2mj\x1b[0;37;2m"
    for row in range(y + 1, y + h - 1):
        out += _at(row, x) + b"x" + _at(row, x + w - 1) + b"x"
    return out + b"\x1b(B"


class _Menu:
    def __init__(self, items: list[str], x: int, y: int, width: int,
                 colors: tuple[bytes, bytes] = (SELECTED, OTHER)):
        self.items, self.x, self.y, self.width, self.sel = items, x, y, width, 0
        self.selected, self.other = colors

    def draw(self) -> bytes:
        out = b""
        for i, item in enumerate(self.items):
            out += _at(self.y + i, self.x) + (self.selected if i == self.sel else self.other) + item.ljust(self.width).encode()
        return out


class FakeUltimate:
    def __init__(self, tr=None, *, password: str | None = None, f1_opens: bool = True,
                 power_items: list[str] | None = None, time_scale: float = 0.02, ignores_power: bool = False,
                 info: dict | None = None, telnet: bool = True, system_mode: str = "NTSC", ignores_mode: bool = False,
                 configs: bool = True, firmware: str = "1.1.0"):
        self.tr = tr
        self.firmware = firmware
        versions, self.kernal_presets, self.input_route = FIRMWARES[firmware]
        self.system_mode = system_mode              # System Mode as the machine runs it
        self.saved_mode = system_mode               # the one in flash: back after a power cycle
        self.ignores_mode = ignores_mode            # answers the PUT and stays in its standard
        self.configs = configs                      # the configs route exists
        self.mode_sets: list[str] = []              # every value the PUT was given
        self.password = password
        self.f1_opens = f1_opens
        self.power_items = list(POWER if power_items is None else power_items)
        self.time_scale = time_scale
        self.ignores_power = ignores_power       # chooses Power Cycle and stays up
        self.info = {**INFO, **versions} if info is None else dict(info)
        self.held: set[str] = set()                 # machine:input's held keys, by name
        self.restores: list[tuple[str, ...]] = []   # each RESTORE tap, with the keys down in it
        self.inputs: list[dict] = []                # every machine:input event applied
        self.telnet = telnet                      # False: the Telnet Service is off, nothing listens on its port
        self.up = True                            # REST and telnet answer
        self.latched = False                      # powered off until the button
        self.calls: list[tuple[str, str]] = []
        self.memory = bytearray(65536)          # what machine:readmem answers from
        self.settings = {cat: dict(items) for cat, items in SETTINGS.items()}
        self.saved_kernal = self.settings["C64 and Cartridge Settings"]["Kernal ROM"]    # the one in flash
        self._load_kernal(self.saved_kernal)
        self.paused = False
        self.pauses: list[str] = []                 # pause and resume, in order
        self.trace_port = _free_udp_port()           # where its clients have the debug stream sent
        self.trace_source = None                    # one datagram's entries as bytes; a quiet loop when None
        self.drop: set[int] = set()                 # datagram sequence numbers a network loses
        self.stream_silent = False                  # answers the start and sends nothing (a firewall's view)
        self.streams: list[str] = []                # every start and stop, with its target
        self._streaming = threading.Event()
        self.chosen: list[str] = []
        self.keys: list[str] = []
        self._conns: list[socket.socket] = []
        self._lock = threading.Lock()
        self._http: ThreadingHTTPServer | None = None
        self._telnet: socketserver.ThreadingTCPServer | None = None
        self._dead_port = 0

    # -- life ---------------------------------------------------------------------------

    def start(self) -> "FakeUltimate":
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), _Http)
        self._http.daemon_threads = True
        self._http.ult = self  # type: ignore[attr-defined]
        servers = [(self._http, "fake-u64-http")]
        if self.telnet:
            self._telnet = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Telnet)
            self._telnet.daemon_threads = True
            self._telnet.ult = self  # type: ignore[attr-defined]
            servers.append((self._telnet, "fake-u64-telnet"))
        else:
            with socket.socket() as s:            # a port nothing listens on
                s.bind(("127.0.0.1", 0))
                self._dead_port = s.getsockname()[1]
        for server, name in servers:
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, name=name,
                             daemon=True).start()
        return self

    def stop(self) -> None:
        self._streaming.clear()
        for server in (self._http, self._telnet):
            if server is not None:
                server.shutdown()
                server.server_close()
        self._drop_sessions()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._http.server_address[1]}"

    @property
    def telnet_port(self) -> int:
        return self._telnet.server_address[1] if self._telnet is not None else self._dead_port

    def client(self) -> U64:
        return U64(self.url, self.password, telnet_port=self.telnet_port, timeout=1.0, telnet_quiet=0.05,
                   trace_host="127.0.0.1", trace_port=self.trace_port)

    # -- the debug stream ------------------------------------------------------------------------

    def stream_start(self, target: str) -> None:
        self.streams.append(f"start {target}")
        self.stream_stop(record=False)
        host, _, port = target.rpartition(":")
        self._streaming.set()
        threading.Thread(target=self._stream, args=((host, int(port)),), name="fake-u64-debug", daemon=True).start()

    def stream_stop(self, record: bool = True) -> None:
        if record:
            self.streams.append("stop")
        self._streaming.clear()
        time.sleep(0.01)

    def _stream(self, target: tuple[str, int]) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        quiet = bytes.fromhex("cde5a5ff") * 360   # a read of $E5CD, the KERNAL's wait for a key
        seq = 0
        try:
            while self._streaming.is_set():
                if not self.stream_silent and seq not in self.drop:
                    body = self.trace_source() if self.trace_source is not None else quiet
                    sock.sendto(bytes((seq & 0xFF, seq >> 8 & 0xFF, 0, 0)) + body, target)
                seq = (seq + 1) & 0xFFFF
                time.sleep(0.001)
        finally:
            sock.close()

    # -- the machine's power ----------------------------------------------------------------

    def _drop_sessions(self) -> None:
        with self._lock:
            conns, self._conns = self._conns, []
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except OSError:
                pass

    def _machine_off(self) -> None:
        self.up = False
        self._streaming.clear()                       # the real one's streams do not survive a restart
        self._drop_sessions()
        if self.tr is not None:
            self.tr.power_off()

    def _tr_on(self) -> None:
        if self.tr is not None:
            self.tr.powered = True
            self.tr.return_to_menu(sensed=False)
            self.tr.usb_restart(0.0)

    def power_cycle(self) -> None:
        if self.ignores_power:
            return
        s = self.time_scale

        def run() -> None:
            time.sleep(OFF_AT * s)
            self._machine_off()
            off = time.monotonic()
            time.sleep((TR_BACK_AT - OFF_AT) * s)
            self._apply_mode(self.saved_mode)
            self._load_kernal(self.saved_kernal)
            self._tr_on()
            time.sleep(max((REST_BACK_AT - TR_BACK_AT) * s, off + REST_DOWN_MIN_S - time.monotonic()))
            self.up = True
        threading.Thread(target=run, name="fake-u64-cycle", daemon=True).start()

    def power_off(self) -> None:
        self.latched = True

        def run() -> None:
            time.sleep(0.2 * self.time_scale)
            self._machine_off()
        threading.Thread(target=run, name="fake-u64-off", daemon=True).start()

    def press_power_button(self) -> None:
        if self.latched:
            self.latched = False
            self._tr_on()
            self.up = True

    def reset(self) -> None:
        if self.tr is not None:
            self.tr.external_reset()

    # -- the configs ---------------------------------------------------------------------------

    def _apply_mode(self, mode: str) -> None:
        self.system_mode = mode
        if self.tr is not None and mode in ("PAL", "NTSC"):
            self.tr.set_video(mode)

    def set_system_mode(self, value: str) -> str | None:
        """The PUT: the error the firmware would answer with, or None."""
        self.mode_sets.append(value)
        for mode in SYSTEM_MODES:
            if mode.lower() == value.lower():
                if not self.ignores_mode:
                    self._apply_mode(mode)
                return None
        return f"Value '{value}' is not a valid choice for item System Mode"

    def config_values(self, category: str) -> dict:
        items = dict(self.settings[category])
        if category == "U64 Specific Settings":
            items["System Mode"] = self.system_mode
        return {category: items}

    def config_item(self, category: str, item: str) -> dict | None:
        if (category, item) == ("U64 Specific Settings", "System Mode"):
            return {"current": self.system_mode, "values": list(SYSTEM_MODES), "default": "PAL"}
        if (category, item) == ("C64 and Cartridge Settings", "Kernal ROM"):
            return {"current": self.settings[category][item], "presets": list(self.kernal_presets), "default": ""}
        if item in self.settings[category]:
            return {"current": self.settings[category][item], "default": self.settings[category][item]}
        return None

    def set_config(self, category: str, item: str, value: str) -> str | None:
        """A PUT other than System Mode: the error the firmware would answer with, or None."""
        if item not in self.settings[category]:
            return f"Item '{item}' not found in this configuration category [{category}]."
        if item == "Kernal ROM" and value not in KERNALS:
            return f"Value '{value}' is not a valid choice for item Kernal ROM"
        self.settings[category][item] = value
        return None

    def _load_kernal(self, rom: str) -> None:
        self.settings["C64 and Cartridge Settings"]["Kernal ROM"] = rom
        self.kernal_loaded = rom
        self.memory[JIFFY_AT] = JIFFY if "jiffy" in rom.lower() else 0x20

    def reboot(self) -> None:
        """``machine:reboot``: the Kernal ROM setting loaded, then the C64 reset."""
        self._load_kernal(self.settings["C64 and Cartridge Settings"]["Kernal ROM"])
        self.reset()

    # -- machine:input ------------------------------------------------------------------------

    def input(self, events: object) -> str | None:
        """``POST machine:input``'s events, checked whole before any is
        applied as the firmware does: the error it would answer, or None."""
        if not isinstance(events, list) or not 1 <= len(events) <= 64:
            return "events must be a list of 1 to 64 events"
        for e in events:
            if not isinstance(e, dict) or e.get("kind") not in ("keyboard", "release_all"):
                return f"unsupported event {e!r}"
            if e["kind"] == "keyboard":
                names, transition = e.get("inputs"), e.get("transition")
                if transition not in ("press", "release", "tap"):
                    return f"unknown transition {transition!r}"
                if not isinstance(names, list) or not 1 <= len(names) <= 8 or len(set(names)) != len(names):
                    return "inputs must be 1 to 8 distinct key names"
                for name in names:
                    if name not in INPUT_KEYS and not (name == "restore" and transition == "tap"):
                        return f"unknown or misplaced key {name!r}"
        for e in events:
            self.inputs.append(e)
            if e["kind"] == "release_all":
                self.held.clear()
            elif e["transition"] == "press":
                self.held.update(e["inputs"])
            elif e["transition"] == "release":
                self.held.difference_update(e["inputs"])
            else:
                self._tap(e["inputs"])
        return None

    def _tap(self, names: list[str]) -> None:
        keys = [n for n in names if n != "restore"]
        if "restore" in names:
            self.restores.append(tuple(sorted({*keys, *self.held})))
            return
        down = {*keys, *self.held}
        shifted = bool(down & SHIFTS)
        for name in keys:
            if name in SHIFTS or name in ("commodore", "ctrl"):
                continue
            code = (DECODE_SHIFTED if shifted else DECODE_PLAIN)[INPUT_KEYS.index(name)]
            if self.tr is not None:
                self.tr.press_keys(bytes([code]))

    # -- the telnet menu ---------------------------------------------------------------------

    def choose(self, item: str) -> None:
        self.chosen.append(item)
        if item == "Power Cycle":
            self.power_cycle()
        elif item == "Reset C64":
            self.reset()
        elif item == "Power OFF":
            self.power_off()


class _Http(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args) -> None:
        pass

    def _reply(self, code: int, body: dict | None) -> None:
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve(self, method: str) -> None:
        ult: FakeUltimate = self.server.ult  # type: ignore[attr-defined]
        if not ult.up:
            self.close_connection = True
            return
        if ult.password and self.headers.get("X-Password") != ult.password:
            self._reply(403, {"errors": ["Forbidden."]})
            return
        split = urlsplit(self.path)
        path = unquote(split.path)
        query = {k: v[-1] for k, v in parse_qs(split.query, keep_blank_values=True).items()}
        ult.calls.append((method, path))
        if path.startswith("/v1/configs") and ult.configs:
            self._configs(method, path[len("/v1/configs"):].strip("/").split("/") if path != "/v1/configs" else [],
                          query)
        elif (method, path) == ("GET", "/v1/version"):
            self._reply(200, {"version": "0.1", "errors": []})
        elif (method, path) == ("GET", "/v1/info"):
            self._reply(200, ult.info)
        elif (method, path) == ("PUT", "/v1/machine:reset"):
            ult.reset()
            self._reply(200, {"errors": []})
        elif (method, path) == ("PUT", "/v1/machine:poweroff"):
            ult.power_off()
            self._reply(200, {"errors": []})
        elif (method, path) == ("GET", "/v1/machine:readmem"):
            self._readmem(query)
        elif (method, path) == ("PUT", "/v1/machine:writemem"):
            self._writemem(query)
        elif path == "/v1/machine:input" and ult.input_route and method in ("GET", "POST"):
            if method == "POST":
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                    error = ult.input(body.get("events") if isinstance(body, dict) else None)
                except ValueError:
                    error = "the body is not JSON"
                if error:
                    self._reply(400, {"errors": [error]})
                    return
            self._reply(200, {"keyboard": sorted(ult.held), "errors": []})
        elif (method, path) == ("PUT", "/v1/machine:reboot"):
            ult.reboot()
            self._reply(200, {"errors": []})
        elif (method, path) == ("PUT", "/v1/streams/debug:start"):
            if "ip" not in query:
                self._reply(400, {"errors": ["Function start requires parameter ip"]})
            else:
                ult.stream_start(query["ip"])
                self._reply(200, {"errors": []})
        elif (method, path) == ("PUT", "/v1/streams/debug:stop"):
            ult.stream_stop()
            self._reply(200, {"errors": []})
        elif method == "PUT" and path in ("/v1/machine:pause", "/v1/machine:resume"):
            ult.paused = path.endswith("pause")
            ult.pauses.append(path.rsplit(":", 1)[1])
            self._reply(200, {"errors": []})
        else:
            self._reply(404, None)

    def _readmem(self, query: dict) -> None:
        """``machine:readmem`` as firmware 1.1.0 answers it: the bytes as a
        binary attachment, from the fake's own 64 KB."""
        ult: FakeUltimate = self.server.ult  # type: ignore[attr-defined]
        try:
            address = int(query["address"], 16)
            assert 0 <= address <= 0xFFFF
        except (KeyError, ValueError, AssertionError):
            self._reply(400, {"errors": ["Invalid address"]})
            return
        try:
            length = int(query.get("length", "256"))
            assert 1 <= length <= 65536
        except (ValueError, AssertionError):
            self._reply(400, {"errors": ["Invalid length"]})
            return
        if address + length > 65536:
            self._reply(400, {"errors": ["Memory read exceeds location $FFFF"]})
            return
        data = bytes(ult.memory[address:address + length])
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _writemem(self, query: dict) -> None:
        """``machine:writemem``'s PUT form: 1 to 128 bytes in ``data`` as hex."""
        ult: FakeUltimate = self.server.ult  # type: ignore[attr-defined]
        try:
            address, data = int(query["address"], 16), bytes.fromhex(query["data"])
            assert 0 <= address and 1 <= len(data) <= 128 and address + len(data) <= 65536
        except (KeyError, ValueError, AssertionError):
            self._reply(400, {"errors": ["Invalid address or data"]})
            return
        ult.memory[address:address + len(data)] = data
        self._reply(200, {"address": f"{address:04x}-{address + len(data) - 1:04x}", "errors": []})

    def _configs(self, method: str, parts: list[str], query: dict) -> None:
        """The configs route as firmware 1.1.0 answers it, for the one
        category the fake has; names are matched exactly, not as patterns."""
        ult: FakeUltimate = self.server.ult  # type: ignore[attr-defined]
        if method == "GET":
            if not parts:
                self._reply(200, {"categories": CATEGORIES, "errors": []})
            elif parts[0] not in ult.settings:
                self._reply(404, {"errors": [f"No configuration category matches '{parts[0]}'."]})
            elif len(parts) == 1:
                self._reply(200, {**ult.config_values(parts[0]), "errors": []})
            else:
                item = ult.config_item(parts[0], parts[1])
                self._reply(200, {parts[0]: {parts[1]: item} if item else {}, "errors": []})
        elif method == "PUT" and len(parts) == 2 and "value" in query:
            if parts[0] not in ult.settings:
                self._reply(404, {"errors": [f"There is no config category that matches '{parts[0]}'"]})
            elif parts != ["U64 Specific Settings", "System Mode"]:
                error = ult.set_config(parts[0], parts[1], query["value"])
                self._reply((404 if "not found" in error else 400) if error else 200,
                            {"errors": [error] if error else []})
            else:
                error = ult.set_system_mode(query["value"])
                self._reply(400 if error else 200, {"errors": [error] if error else []})
        else:
            self._reply(400, {"errors": [("When using the 'value' argument, the path should have two elements; "
                                          "the config category and the config item name.")]})

    def do_GET(self) -> None:
        self._serve("GET")

    def do_PUT(self) -> None:
        self._serve("PUT")

    def do_POST(self) -> None:
        self._serve("POST")


class _Telnet(socketserver.BaseRequestHandler):
    def setup(self) -> None:
        self.ult: FakeUltimate = self.server.ult  # type: ignore[attr-defined]
        with self.ult._lock:
            self.ult._conns.append(self.request)
        self.elite2 = self.ult.firmware == "3.14d"
        self.colors = (SELECTED_U64, OTHER_U64) if self.elite2 else (SELECTED, OTHER)
        self.stack = [_Menu(ROOT, 2, 4, 58, self.colors)]

    def send(self, data: bytes) -> None:
        self.request.sendall(data)

    def handle(self) -> None:
        try:
            self._serve()
        except OSError:              # the host closed first: a check that only connects, or a session after Enter
            pass

    def _serve(self) -> None:
        if not self.ult.up:
            return
        if self.ult.password:
            self.send(b"Password: \xff\xfb\x01")
            line = b""
            while not line.endswith(b"\n"):
                byte = self.request.recv(1)
                if not byte:
                    return
                line += byte
            if line.strip().decode("latin-1") != self.ult.password:
                self.send(b"\r\nIncorrect password!\r\n")
                return
        title = b"Ultimate 64-II (V1.49) 3.14d" if self.elite2 else b"C64 Ultimate (V1.49) 1.1.0"
        self.send(b"\xff\xfe\x22\xff\xfb\x01\x1bc\x1b[0;37;2m\x1b[1;1H" + _at(1, 6)
                  + b"\x1b[0;37;1m*** " + title + b" *** Remote ***\x1b[0;37;2m"
                  + _box(1, 3, 60, 21) + self.stack[0].draw()
                  + _at(24, 53) + b"\x1b[0;37;1mF7=HELP\x1b[0;37;2m")
        buf = b""
        while True:
            try:
                chunk = self.request.recv(64)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while buf:
                for name, seq in (("F1", b"\x1b[11~"), ("F5", b"\x1b[15~"), ("UP", b"\x1b[A"), ("DOWN", b"\x1b[B"),
                                  ("RIGHT", b"\x1b[C"), ("LEFT", b"\x1b[D"), ("ENTER", b"\r")):
                    if buf.startswith(seq):
                        buf = buf[len(seq):]
                        self.ult.keys.append(name)
                        self.key(name)
                        break
                else:
                    if buf.startswith(b"\x1b") and len(buf) < 5:
                        break                    # the rest of the sequence is coming
                    buf = buf[1:]

    def key(self, name: str) -> None:
        top = self.stack[-1]
        if name in ("F1", "F5"):
            if name == ("F5" if self.elite2 else "F1") and self.ult.f1_opens and len(self.stack) == 1:
                menu = _Menu(TASKS_U64 if self.elite2 else TASKS, 17, 8, 28, self.colors)
                self.stack.append(menu)
                self.send(_box(16, 7, 30, len(menu.items) + 2) + menu.draw())
        elif name in ("UP", "DOWN"):
            top.sel = max(0, top.sel - 1) if name == "UP" else min(len(top.items) - 1, top.sel + 1)
            self.send(top.draw())
        elif name == "RIGHT":
            item = top.items[top.sel]
            if len(self.stack) > 1 and SUBMENUS.get(item) == "power":
                menu = _Menu(self.ult.power_items, 28, 9, 16, self.colors)
                self.stack.append(menu)
                self.send(_box(27, 8, 18, len(menu.items) + 2) + menu.draw())
        elif name == "LEFT":
            if len(self.stack) > 1:
                self.stack.pop()
                self.send(self.stack[-1].draw())
        elif name == "ENTER":
            if len(self.stack) > 1:
                item = top.items[top.sel]
                del self.stack[1:]
                self.send(self.stack[0].draw())
                self.ult.choose(item)

    def finish(self) -> None:
        with self.ult._lock:
            if self.request in self.ult._conns:
                self.ult._conns.remove(self.request)
