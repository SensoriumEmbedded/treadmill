"""A C64 Ultimate (or Ultimate 64) over the network: its REST API and its telnet menu.

The rig's ``u64_url`` is the Ultimate's REST base (``http://<address>``),
and ``u64_password`` its Network Password, sent as ``X-Password``, when one
is set. Only the calls treadmill uses are here.

The telnet menu (port 23) is the Ultimate's own menu drawn as a VT100
screen: the only way to its "Power Cycle", which on an Elite II board (a C64
Ultimate) has the ESP32 that owns the power rail switch the machine off and
on again. REST has no such call, and its ``machine:poweroff`` has no
counterpart that switches the machine back on. The menu is driven by
reading the highlight after every key and refusing, with the screen it saw,
as soon as the menu is not what the path names: a build without Power
Cycle must not get an Enter on whatever sits in its place. Commodore's C64U
firmware opens the tasks menu with F1 and files Power Cycle under
"Power & Reset"; the Ultimate 64's own firmware (seen on an Elite II, 3.14d)
uses F5 and "C64 Machine". The menu's title line says which it is.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import time
import urllib.error
import urllib.request
from typing import Callable
from urllib.parse import quote, urlencode, urlsplit

from treadmill.errors import EXIT_NO_STATION, TreadmillError

REST_S = 3.0                # a call's own timeout; the Ultimate answers in about 10 ms on a LAN
TELNET_PORT = 23
QUIET_S = 0.4               # the menu draws a key's reply in one burst; this long without a byte ends it
KEY_S = 5.0                 # the longest a key's reply may take
MAX_ITEMS = 40              # more Downs than any menu has items: the walk has gone round
POWER_CYCLE = ("Power & Reset", "Power Cycle")
U64_TITLE = "*** Ultimate 64"       # the title line's start on the Ultimate 64's own firmware
U64_NAMES = {"Power & Reset": "C64 Machine"}    # its name for a C64U menu item, where they differ
# The video standard, in the configs API: category and item (``/v1/configs/U64 Specific Settings/System Mode``).
SYSTEM_MODE = ("U64 Specific Settings", "System Mode")
# The Kernal ROM setting: a file name, "" for the built-in Kernal. Firmware 1.1.0 lists both as presets;
# 1.2.1 lists only the files and still takes "".
KERNAL_ROM = ("C64 and Cartridge Settings", "Kernal ROM")

# The keyboard matrix as machine:input names its keys, by position: the CIA1 port A bit times 8 plus the
# port B bit, the order of the KERNAL's decode tables ($EB81). RESTORE is not in the matrix.
MATRIX_KEYS = (
    "inst_del", "return", "cursor_left_right", "f7", "f1", "f3", "f5", "cursor_up_down",
    "3", "w", "a", "4", "z", "s", "e", "left_shift",
    "5", "r", "d", "6", "c", "f", "t", "x",
    "7", "y", "g", "8", "b", "h", "u", "v",
    "9", "i", "j", "0", "m", "k", "o", "n",
    "plus", "p", "l", "minus", "period", "colon", "at", "comma",
    "pound", "star", "semicolon", "clr_home", "right_shift", "equals", "arrow_up", "slash",
    "1", "arrow_left", "ctrl", "2", "space", "commodore", "q", "run_stop",
)
RESTORE = "restore"
INPUT_EVENTS = 64           # events in one machine:input request, the route's own limit

KEYS = {"F1": b"\x1b[11~", "F5": b"\x1b[15~", "UP": b"\x1b[A", "DOWN": b"\x1b[B", "RIGHT": b"\x1b[C", "LEFT": b"\x1b[D",
        "ENTER": b"\r"}


class U64Error(TreadmillError):
    """The Ultimate refused a call, or doesn't answer. ``answered`` tells the
    two apart: a call the Ultimate never answered may still have acted."""

    code = EXIT_NO_STATION

    def __init__(self, message: str, answered: bool = False, status: int | None = None):
        super().__init__(message)
        self.answered = answered
        self.status = status        # the HTTP status of a refusal


class MenuError(U64Error):
    """The telnet menu was not what the path expected; nothing was selected."""


def _errors(body: bytes) -> str:
    try:
        errors = json.loads(body).get("errors") or []
    except (ValueError, AttributeError):
        return ""
    return "; ".join(str(e) for e in errors if e)


class U64:
    """The Ultimate's REST API at ``url``. ``telnet_port``, ``telnet_quiet``,
    and ``trace_host`` and ``trace_port`` (where its debug stream goes, when
    not this host's address on the route to it, port 11002) are for a fake."""

    def __init__(self, url: str, password: str | None = None, *, timeout: float = REST_S,
                 telnet_port: int = TELNET_PORT, telnet_quiet: float = QUIET_S, trace_host: str | None = None,
                 trace_port: int | None = None):
        self.url = url.rstrip("/")
        self.password = password
        self.timeout = timeout
        self.telnet_port = telnet_port
        self.telnet_quiet = telnet_quiet
        self.trace_host = trace_host
        self.trace_port = trace_port

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""

    def _request(self, method: str, path: str, params: dict | None = None,
                 timeout: float | None = None, body: dict | None = None) -> bytes:
        query = f"?{urlencode(params)}" if params else ""
        data = json.dumps(body).encode() if body is not None else b"" if method in ("PUT", "POST") else None
        req = urllib.request.Request(self.url + path + query, method=method, data=data)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        if self.password:
            req.add_header("X-Password", self.password)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            why = _errors(e.read()) or e.reason
            raise U64Error(f"the C64 Ultimate refused {method} {path}: HTTP {e.code} {why}", answered=True,
                           status=e.code) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            why = getattr(e, "reason", None) or e
            raise U64Error(f"the C64 Ultimate does not answer {method} {path} ({why})") from None

    def info(self) -> dict:
        """``/v1/info``: product, firmware_version, fpga_version, core_version, hostname."""
        body = self._request("GET", "/v1/info")
        try:
            return json.loads(body)
        except ValueError:
            raise U64Error(f"the C64 Ultimate's /v1/info is not JSON: {body[:80]!r}", answered=True) from None

    def answers(self, timeout: float = 0.5) -> bool:
        try:
            self._request("GET", "/v1/version", timeout=timeout)
            return True
        except U64Error as e:
            return e.answered

    def wait(self, up: bool, timeout: float, poll: float = 0.25) -> bool:
        """Until the Ultimate answers (``up``) or stops answering; False when
        ``timeout`` ran out first."""
        deadline = time.monotonic() + timeout
        while True:
            if self.answers() == up:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)

    def reset(self) -> None:
        """``machine:reset``: the C64's reset, on the cartridge port too, so
        a TR+ senses it (seen on a C64 Ultimate, firmware 1.1.0)."""
        self._request("PUT", "/v1/machine:reset")

    def poweroff(self) -> None:
        self._request("PUT", "/v1/machine:poweroff")

    def reboot(self) -> None:
        """``machine:reboot``: the C64 reset with its cartridge and system
        ROMs set up again, which is when a changed Kernal ROM setting is
        loaded (``C64::init_system_roms``); a plain reset keeps the old one."""
        self._request("PUT", "/v1/machine:reboot")

    def pause(self) -> None:
        """``machine:pause``: the C64's CPU held, everything in memory as it was."""
        self._request("PUT", "/v1/machine:pause")

    def resume(self) -> None:
        self._request("PUT", "/v1/machine:resume")

    def config_category(self, category: str) -> dict:
        """``GET /v1/configs/<category>``: every item's current value, by name."""
        path = f"/v1/configs/{quote(category)}"
        body = self._request("GET", path)
        try:
            items = json.loads(body)[category]
        except (ValueError, KeyError, TypeError):
            items = None
        if not isinstance(items, dict):
            raise U64Error(f"the C64 Ultimate's {path} did not list the category: {body[:120]!r}", answered=True)
        return items

    def set_config(self, category: str, item: str, value: str) -> None:
        """One setting, in memory: nothing here writes the Ultimate's flash,
        so a power cycle brings back what its owner saved."""
        self._request("PUT", f"/v1/configs/{quote(category)}/{quote(item)}", {"value": value})

    def stream_start(self, stream: str, target: str) -> None:
        """``streams/<stream>:start``: ``video``, ``audio`` or ``debug`` sent
        by UDP to ``target`` (``address:port``), over wired Ethernet only.
        Video and debug share hardware: starting video stops debug."""
        self._request("PUT", f"/v1/streams/{stream}:start", {"ip": target})

    def stream_stop(self, stream: str) -> None:
        """Stopping a stream that is not running is not an error."""
        self._request("PUT", f"/v1/streams/{stream}:stop")

    def kernal_rom(self) -> str:
        """The Kernal ROM setting: a file in the Ultimate's ROM folder, or
        ``""`` for its built-in Kernal."""
        return str(self.config_item(*KERNAL_ROM)["current"])

    def kernal_presets(self) -> list[str]:
        """The Kernal ROM files the Ultimate offers, and ``""`` (its built-in
        one), which firmware 1.2.1 takes and does not list."""
        presets = [str(p) for p in self.config_item(*KERNAL_ROM).get("presets") or []]
        return presets if "" in presets else ["", *presets]

    def input(self, events: list[dict]) -> dict:
        """``POST /v1/machine:input``: ``events`` applied in order (at most
        ``INPUT_EVENTS``), and what is held after. A tap is queued, so this
        returns before the last queued key is up."""
        if not 1 <= len(events) <= INPUT_EVENTS:
            raise ValueError(f"{len(events)} input events; 1 to {INPUT_EVENTS} in one request")
        return self._json("POST", "/v1/machine:input", body={"events": events})

    def input_state(self) -> dict:
        """``GET /v1/machine:input``: the keys and joystick inputs held now."""
        return self._json("GET", "/v1/machine:input")

    def input_problem(self) -> str | None:
        """None when ``machine:input`` answers, else why it doesn't: a
        firmware without the route (C64 Ultimate before 1.2.0, Ultimate 64
        before 3.15), an FPGA without the block that drives the lines."""
        try:
            self.input_state()
            return None
        except U64Error as e:
            if e.status != 404:
                return str(e)
        try:
            version = self.info().get("firmware_version", "?")
        except U64Error:
            version = "?"
        return (f"its firmware {version} has no machine:input "
                "(a C64 Ultimate needs 1.2.0 or later, an Ultimate 64 3.15 or later)")

    def _json(self, method: str, path: str, body: dict | None = None) -> dict:
        reply = self._request(method, path, body=body)
        try:
            return json.loads(reply)
        except ValueError:
            raise U64Error(f"the C64 Ultimate's {method} {path} is not JSON: {reply[:80]!r}", answered=True) from None

    def read_memory(self, address: int, length: int = 256) -> bytes:
        """``machine:readmem``: ``length`` bytes from ``address`` by the
        Ultimate's own DMA on the cartridge bus, so it works whatever
        image the TR runs (MinimalBoot refuses the TR's). What comes back
        under a ROM or an IO register follows the bank configuration at
        the moment of the read, and the counters a program keeps are read
        as it runs, the same as the TR's DMA read."""
        if not 0 <= address <= 0xFFFF or not 1 <= length <= 0x10000 - address:
            raise ValueError(f"a read of {length} bytes at ${address:04X} is outside $0000-$FFFF")
        data = self._request("GET", "/v1/machine:readmem", {"address": f"{address:04X}", "length": length})
        if len(data) != length:
            raise U64Error(f"the C64 Ultimate answered {len(data)} bytes to a read of {length} at ${address:04X}",
                           answered=True)
        return data

    def write_memory(self, address: int, data: bytes) -> None:
        """``machine:writemem``: ``data`` (1 to 128 bytes) written from
        ``address`` by the Ultimate's DMA, in one bus hold, through the bank
        configuration of the moment as a CPU write would be."""
        if not 1 <= len(data) <= 128 or not 0 <= address <= 0x10000 - len(data):
            raise ValueError(f"a write of {len(data)} bytes at ${address:04X}: 1 to 128 bytes, within $0000-$FFFF")
        self._request("PUT", "/v1/machine:writemem", {"address": f"{address:04X}", "data": data.hex().upper()})

    def config_item(self, category: str, item: str) -> dict:
        """``GET /v1/configs/<category>/<item>``: the item in full, as
        ``{"current": ..., "values": [...], "default": ...}`` (an enumeration)
        or with ``min``, ``max`` and ``format`` (a number)."""
        path = f"/v1/configs/{quote(category)}/{quote(item)}"
        body = self._request("GET", path)
        try:
            return json.loads(body)[category][item]
        except (ValueError, KeyError, TypeError):
            raise U64Error(f"the C64 Ultimate's {path} did not describe the item: {body[:120]!r}",
                           answered=True) from None

    def system_mode(self) -> str:
        """The System Mode setting's current value: ``PAL``, ``NTSC`` or one
        of the hybrids (``PAL-60``, ``NTSC-50``, ``PAL-60/L``, ``NTSC-50/L``)."""
        return str(self.config_item(*SYSTEM_MODE)["current"])

    def set_system_mode(self, standard: str) -> None:
        """Set the Ultimate's System Mode to ``PAL`` or ``NTSC``, in memory.

        The setting is ``U64 Specific Settings`` / ``System Mode`` (seen on a
        C64 Ultimate with firmware 1.1.0 on 2026-12-01: values PAL, NTSC,
        PAL-60, NTSC-50, PAL-60/L, NTSC-50/L; default PAL). The PUT answers
        once the change has been applied: the firmware's ``at_close_config``
        runs the U64 configurator's ``effectuate_settings``, which sets the
        machine's clock PLL for the new standard, the VIC's video format and
        the HDMI mode (``u64_config.cc``). It does not reset the C64, which
        keeps running under the new clock, and the TeensyROM measures the
        standard only when it starts its menu, so the caller resets the C64
        afterwards (``machine:reset``, which a TR+ senses) and reads the
        standard from the TR's banner. The change lives in memory: a power
        cycle brings back the mode saved in flash, and nothing here calls
        ``configs:save_to_flash``, so the machine's own setting is left as
        its owner saved it."""
        standard = standard.upper()
        if standard not in ("PAL", "NTSC"):
            raise ValueError(f"System Mode {standard!r}; PAL or NTSC")
        category, item = SYSTEM_MODE
        self._request("PUT", f"/v1/configs/{quote(category)}/{quote(item)}", {"value": standard})

    def telnet_answers(self, timeout: float = 2.0) -> bool:
        """The telnet menu takes a connection; it is closed at once, before
        any key."""
        try:
            socket.create_connection((self.host, self.telnet_port), timeout=timeout).close()
            return True
        except OSError:
            return False

    def menu(self) -> "TelnetMenu":
        return TelnetMenu.connect(self.host, self.telnet_port, password=self.password, quiet=self.telnet_quiet)


# -- the telnet menu ------------------------------------------------------------------------

_ESC = re.compile(rb"\x1b(\[[0-9;]*[A-Za-z~]|[c78]|[()][0-9AB])")


class VtScreen:
    """The Ultimate's telnet screen, as far as its own VT100 writer
    (``Screen_VT100``) draws it: ``ESC c``, cursor moves, SGR colors, the
    line-drawing set, CR and LF; telnet's IAC commands are skipped. Colors
    accumulate as a terminal's do: the menu selects an item with a bold
    color (white on a C64U, green on an Elite II with firmware 3.14d) and
    then ``ESC[27m``, which turns reverse off and leaves the color; it draws
    every other item with ``ESC[27m`` first, or dim. ``selection`` is the
    last text of two or more characters drawn the first way. A run
    of text ends at an escape sequence or a line end, never at the end of
    what one read brought, since the network can split an item's text
    across two reads."""

    def __init__(self, rows: int = 25, cols: int = 80):
        self.rows, self.cols = rows, cols
        self._bold, self._dim, self._rev = False, False, False
        self._rev_last = False              # ESC[27m came after the color, not before it
        self._pending = b""
        self._run: list[str] = []
        self._run_selected = False
        self._last: str | None = None       # the last selected run that has ended
        self.clear()

    @property
    def selection(self) -> str | None:
        text = "".join(self._run).strip()
        if self._run_selected and len(text) >= 2:
            return text
        return self._last

    def clear(self) -> None:
        self.text = [[" "] * self.cols for _ in range(self.rows)]
        self.y = self.x = 0

    @property
    def _selected(self) -> bool:
        return self._bold and not self._dim and not self._rev and self._rev_last

    def _sgr(self, params: str) -> None:
        for p in params.split(";") if params else ["0"]:
            n = int(p) if p.isdigit() else 0
            self._rev_last = n == 27
            if n == 0:
                self._bold, self._dim, self._rev = False, False, False
            elif n == 1:
                self._bold = True
            elif n == 2:
                self._dim = True
            elif n == 7:
                self._rev = True
            elif n == 27:
                self._rev = False

    def _end_run(self) -> None:
        self._last = self.selection
        self._run = []

    def feed(self, data: bytes) -> None:
        data, self._pending = self._pending + data, b""
        i = 0
        while i < len(data):
            b = data[i]
            if b == 0xFF:                               # telnet IAC: the command and its option
                if i + 2 >= len(data):
                    self._pending = data[i:]
                    break
                i += 3
                continue
            if b == 0x1B:
                m = _ESC.match(data, i)
                if m is None:
                    if len(data) - i < 16:              # cut off mid-sequence: the rest comes next
                        self._pending = data[i:]
                        break
                    i += 1
                    continue
                self._end_run()
                seq = m.group(1)
                if seq == b"c":
                    self.clear()
                elif seq.startswith(b"[") and seq.endswith(b"H"):
                    row, _, col = seq[1:-1].partition(b";")
                    self.y = min(self.rows - 1, max(0, int(row or 1) - 1))
                    self.x = max(0, int(col or 1) - 1)
                elif seq.startswith(b"[") and seq.endswith(b"m"):
                    self._sgr(seq[1:-1].decode("ascii"))
                i = m.end()
                continue
            if b == 0x0D:
                self._end_run()
                self.x = 0
            elif b == 0x0A:
                self._end_run()
                self.y = min(self.rows - 1, self.y + 1)
            elif b >= 0x20:
                if self._run and self._run_selected != self._selected:
                    self._end_run()
                self._run_selected = self._selected
                self._run.append(chr(b))
                if self.x < self.cols:
                    self.text[self.y][self.x] = chr(b)
                self.x += 1
            i += 1

    def lines(self) -> list[str]:
        return ["".join(row).rstrip() for row in self.text]

    def dump(self) -> str:
        """The screen's text rows, trimmed, for an error message."""
        rows = self.lines()
        while rows and not rows[-1]:
            rows.pop()
        return "\n".join(f"|{r}" for r in rows)


class TelnetMenu:
    """One telnet session on the Ultimate's menu. The session has its own
    menu; the C64 keeps running under it."""

    def __init__(self, sock: socket.socket, password: str | None = None, quiet: float = QUIET_S):
        self.sock = sock
        self.quiet = quiet
        self.screen = VtScreen()
        self.depth = 0                  # menus this session has opened over the root list
        self.entered_at: float | None = None    # time.monotonic() when choose() sent its Enter
        self.sent: list[str] = []       # the keys, by name
        self._read(quiet=quiet * 2.5)   # the first screen comes in pieces
        if "Password:" in "\n".join(self.screen.lines()):
            if not password:
                self.close()
                raise MenuError("the C64 Ultimate's telnet menu asks for a password: set u64_password in the "
                                "rig file", answered=True)
            self.sock.sendall(password.encode("latin-1") + b"\n")
            self._read()

    @classmethod
    def connect(cls, host: str, port: int = TELNET_PORT, *, password: str | None = None, quiet: float = QUIET_S,
                timeout: float = KEY_S, opener: Callable[..., socket.socket] = socket.create_connection
                ) -> "TelnetMenu":
        try:
            sock = opener((host, port), timeout=timeout)
        except OSError as e:
            raise U64Error(f"the C64 Ultimate's telnet menu does not answer ({e})") from None
        return cls(sock, password, quiet)

    def _read(self, quiet: float | None = None, limit: float = KEY_S) -> None:
        quiet = self.quiet if quiet is None else quiet
        self.sock.settimeout(min(0.05, quiet / 2))
        end = time.monotonic() + limit
        last = time.monotonic()
        while time.monotonic() < end and time.monotonic() - last < quiet:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as e:
                raise U64Error(f"the C64 Ultimate's telnet menu dropped the session ({e})") from None
            if not chunk:
                raise U64Error("the C64 Ultimate closed the telnet session")
            self.screen.feed(chunk)
            last = time.monotonic()

    def press(self, key: str) -> str | None:
        """Send ``key`` (a name in KEYS) and read the redraw; the selection after it."""
        self.sent.append(key)
        try:
            self.sock.sendall(KEYS[key])
        except OSError as e:
            raise U64Error(f"the C64 Ultimate's telnet menu dropped the session ({e})") from None
        self._read()
        return self.screen.selection

    def _refuse(self, why: str) -> None:
        screen = self.screen.dump()
        self.back_out()
        raise MenuError(f"{why}. The telnet menu showed:\n{screen}", answered=True)

    def _walk_to(self, item: str) -> None:
        seen: list[str | None] = []
        sel = self.screen.selection
        while sel != item:
            if sel in seen or len(seen) >= MAX_ITEMS:
                self._refuse(f"the menu has no {item!r}: Down went through {', '.join(map(repr, seen))}")
            seen.append(sel)
            sel = self.press("DOWN")

    def select(self, path: tuple[str, ...] | list[str]) -> None:
        """Open the tasks menu and walk to ``path``'s last item, highlighted,
        without choosing it. ``path`` has the C64U's names."""
        key = "F1"
        if U64_TITLE in self.screen.lines()[0]:
            key, path = "F5", [U64_NAMES.get(item, item) for item in path]
        root = self.screen.selection
        if self.press(key) == root:
            self._refuse(f"{key} opened no menu")
        self.depth = 1
        for i, item in enumerate(path):
            self._walk_to(item)
            if i < len(path) - 1:
                if self.press("RIGHT") == item:
                    self._refuse(f"Right opened no menu under {item!r}")
                self.depth += 1

    def choose(self, path: tuple[str, ...] | list[str]) -> None:
        """Walk to ``path`` and press Enter on it. What comes back is read
        and dropped, never checked: an action like Power Cycle takes the
        session down with the machine. Closing with that reply unread would
        reset the connection, and a reset can lose the Enter itself."""
        self.select(path)
        self.sent.append("ENTER")
        try:
            self.sock.sendall(KEYS["ENTER"])
            self.entered_at = time.monotonic()
        except OSError as e:
            raise U64Error(f"the C64 Ultimate's telnet menu dropped the session before Enter ({e})") from None
        self.depth = 0
        try:
            self._read()
        except U64Error:
            pass

    def back_out(self) -> None:
        """Close the menus this session opened."""
        try:
            while self.depth > 0:
                self.press("LEFT")
                self.depth -= 1
        except U64Error:
            pass

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self) -> "TelnetMenu":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
