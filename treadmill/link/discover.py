"""Find a station's board by its chip id, without guessing a port name.

A TeensyROM enumerates with PJRC's vendor id and a device serial string that
carries its chip id (the ``UID`` the version banner prints), so the port can
be matched without opening it. When the serial string does not say, the
candidates are opened one at a time and asked.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from treadmill.errors import EXIT_NO_STATION, TreadmillError
from treadmill.link.transport import TransportError, list_teensyrom_ports, open_serial
from treadmill.link.trlink import Link, LinkError


class NotFound(TreadmillError):
    code = EXIT_NO_STATION


@dataclass(frozen=True)
class Found:
    port: str
    uid: str
    by: str   # "serial-string" | "banner"


def _unnamed(serial_string: str | None) -> bool:
    """A PJRC device whose serial string doesn't say what it is: none at all,
    or PJRC's default number, as a TeensyROM firmware too old to name itself
    reports. Only those are opened and asked for a banner. A named device,
    another TeensyROM or a keyboard board, is never sent TeensyROM tokens."""
    return not serial_string or serial_string.isdigit()


def _matches(serial_string: str | None, uid: str) -> bool:
    return bool(serial_string) and serial_string.upper().endswith(uid.upper())


def teensyrom_uid(serial_string: str | None) -> str | None:
    """The chip id in a TeensyROM's USB serial string (``TeensyROM-Serial-12345678``,
    which Windows reports in capitals), or None for another PJRC device such
    as a keyboard board or a firmware too old to name itself."""
    if not serial_string or not serial_string.upper().startswith("TEENSYROM"):
        return None
    uid = serial_string.rsplit("-", 1)[-1]
    return uid if uid.isdigit() else None


def on_usb(uid: str) -> bool:
    """The board whose chip id is ``uid`` is on USB, by its serial string,
    with no port opened. A firmware too old to name itself is never seen."""
    return any(_matches(s, uid) for _, s in list_teensyrom_ports())


class UsbWatch:
    """A board coming and going on USB, polled on a thread of its own
    through ``present`` (``on_usb`` for a real board), with no port opened:
    a power cycle's proof that the cut reached the board, and its return,
    on a board whose port may never open (backlog 58, 63). ``left_at`` is
    the first time it was gone after being on USB, ``back_at`` the first
    time it was on USB after being gone or after the watch began without
    it; both ``time.monotonic()``."""

    def __init__(self, present: Callable[[], bool], poll: float = 0.1):
        self._present = present
        self._poll = poll
        self._cv = threading.Condition()
        self._stopped = False
        self._polls = 0
        self.was_on = self._on(False)
        self.left_at: float | None = None
        self.back_at: float | None = None
        self._thread = threading.Thread(target=self._run, name="usb-watch", daemon=True)
        self._thread.start()

    def _on(self, last: bool) -> bool:
        try:
            return bool(self._present())
        except Exception:        # a listing that failed says nothing: keep what was last seen
            return last

    def _run(self) -> None:
        on = self.was_on
        while True:
            with self._cv:
                if self._stopped:
                    return
            now_on, now = self._on(on), time.monotonic()
            with self._cv:
                if on and not now_on and self.left_at is None:
                    self.left_at = now
                elif now_on and not on and self.back_at is None and (self.left_at is not None or not self.was_on):
                    self.back_at = now
                on = now_on
                self._polls += 1
                self._cv.notify_all()
            time.sleep(self._poll)

    def sync(self, timeout: float = 5.0) -> None:
        """Until a poll that began after this call has ended, so what the
        watch says is no older than the call."""
        with self._cv:
            target = self._polls + 2
            self._cv.wait_for(lambda: self._polls >= target or self._stopped, timeout)

    def wait_back(self, timeout: float) -> float | None:
        """``back_at``, waiting up to ``timeout`` for it; None when the board
        did not come back on USB in that time."""
        with self._cv:
            self._cv.wait_for(lambda: self.back_at is not None or self._stopped, timeout)
            return self.back_at

    def stop(self) -> None:
        with self._cv:
            self._stopped = True
            self._cv.notify_all()


def wait_for_teensyrom(exclude: tuple[str, ...] = (), timeout: float | None = None, poll: float = 0.5) -> Found:
    """The first TeensyROM to be on USB, whichever board it is, found by its
    serial string without opening any port. A TR+ is powered by the machine,
    so this is how a board that was just switched on is noticed."""
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        for port, serial_string in list_teensyrom_ports():
            uid = teensyrom_uid(serial_string)
            if uid and port not in exclude:
                return Found(port, uid, "serial-string")
        if deadline is not None and time.monotonic() >= deadline:
            raise NotFound(f"no TeensyROM appeared on USB within {timeout:g} s")
        time.sleep(poll)


def find_port(uid: str, port_hint: str | None = None, timeout: float = 0.0) -> Found:
    """The serial port of the board whose chip id is ``uid``.

    Looks at the device serial strings first; only when none names the uid are
    the unnamed PJRC ports opened and their banners read, the hinted port first. With a
    ``timeout`` the search repeats until a board appears, for reconnecting after
    a flash or a reboot.
    """
    deadline = time.monotonic() + timeout
    while True:
        ports = list_teensyrom_ports()
        for port, serial_string in ports:
            if _matches(serial_string, uid):
                return Found(port, uid, "serial-string")
        candidates = [p for p, s in ports if _unnamed(s)]
        if port_hint and port_hint in candidates:
            candidates.remove(port_hint)
            candidates.insert(0, port_hint)
        for port in candidates:
            try:
                with Link(open_serial(port)) as link:
                    banner = link.banner()
            except (TransportError, LinkError):
                continue
            if banner.uid == uid:
                return Found(port, uid, "banner")
        if time.monotonic() >= deadline:
            seen = ", ".join(f"{p} ({s or 'no serial string'})" for p, s in ports) or "none"
            raise NotFound(f"no TeensyROM with chip id {uid}; PJRC ports present: {seen}")
        time.sleep(0.5)
