"""Power control backends: cut and restore the machine's mains.

``none`` refuses every call and ``manual`` asks whoever is at the bench.
``serial-relay`` drives the mains relay: a Teensy that switches the bench
supply's mains through a solid-state relay, with the supply's own switch as
its bypass (the mains-relay repository; its contract is
``docs/Host_Protocol.md``, proto 1). ``u64`` is a C64 Ultimate's own power
control, over the network (``U64Power``). The LAN smart plug would go behind
the same calls.

The mains relay is found by its USB serial string, ``MainsRelay_<chip id>``,
without opening any port, and is opened for each call and closed after it,
so nothing holds its port between power cycles. A closed port is a DTR drop,
which the relay answers by restoring power: only ``off()`` keeps the port
open, until ``on()`` or ``close()``. The exception is ``off_latched()``
(``OFF <ch> LATCH``, relay fw 1.1.0 and later): the relay keeps that channel
off with no port open and no time limit, until ``on()`` or a relay reset,
for powering a station down overnight. Opening a station (a run) turns a
latched channel on again: starting a run is the decision to power it up.
A status check reports the latch and switches nothing (``PoweredDown``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from treadmill.errors import EXIT_NO_STATION, TreadmillError
from treadmill.link.transport import ByteStream, TransportError, open_serial
from treadmill.station.kbd import Reply, parse_reply
from treadmill.station.model import PowerSpec, Rig
from treadmill.station.u64 import POWER_CYCLE, U64, U64Error

RELAY_PROTO = 1
RELAY_PREFIX = "MAINSRELAY_"     # as Windows reports it; the relay says MainsRelay_
REPLY_S = 2.0                    # a reply comes within this of the end of its action
CYCLE_MAX_MS = 60000             # the longest CYCLE the relay takes


class PowerUnavailable(TreadmillError):
    pass


class PoweredDown(TreadmillError):
    """The station's mains relay channel is latched off on purpose
    (``treadmill power off --latch``), met by an open that switches nothing."""

    code = EXIT_NO_STATION


def powered_down_message(station_id: str, channel: int) -> str:
    return (f"station {station_id} is powered down on purpose: the mains relay has channel {channel} latched off. "
            f"A run turns it on, or: treadmill power --station {station_id} on")


class Power:
    def check(self) -> str | None:
        """That the power control can be used, before anything needs it: the
        channel's state (``on``, ``off``, ``cycling``) where the backend can
        tell, else None. Raises PowerUnavailable when it can't be used."""
        return None

    def off(self) -> None:
        raise NotImplementedError

    def on(self) -> None:
        raise NotImplementedError

    def cycle(self, off_seconds: float) -> None:
        self.off()
        time.sleep(off_seconds)
        self.on()

    def close(self) -> None:
        """Let go of anything the backend holds open."""


class NullPower(Power):
    def __init__(self, why: str = "this station has no power control"):
        self.why = why

    def check(self) -> str | None:
        raise PowerUnavailable(self.why)

    def off(self) -> None:
        raise PowerUnavailable(self.why)

    def on(self) -> None:
        raise PowerUnavailable(self.why)


class ManualPower(Power):
    """Asks whoever is at the bench. Only for attended runs; an unattended
    run treats a manual station as having no power control."""

    def __init__(self, prompt=input):
        self._prompt = prompt

    def off(self) -> None:
        self._prompt("Switch the machine OFF, then press Enter: ")

    def on(self) -> None:
        self._prompt("Switch the machine ON, then press Enter: ")


# -- the mains relay ----------------------------------------------------------------

@dataclass(frozen=True)
class RelayPort:
    port: str
    serial: str      # the USB serial string as the OS reports it
    unit: str        # the relay's chip id


def relay_unit(serial_string: str | None) -> str | None:
    """The chip id in a mains relay's USB serial string, or None for any
    other device. Windows reports the string in capitals."""
    if not serial_string or not serial_string.upper().startswith(RELAY_PREFIX):
        return None
    unit = serial_string[len(RELAY_PREFIX):]
    return unit if unit.isdigit() else None


def find_relays() -> list[RelayPort]:
    """Every mains relay on USB, by serial string, whatever its vendor id; no
    port is opened."""
    from serial.tools import list_ports  # pyserial, imported here so the self-tests need no port

    out = []
    for p in list_ports.comports():
        unit = relay_unit(p.serial_number)
        if unit:
            out.append(RelayPort(p.device, p.serial_number, unit))
    return out


def find_relay(unit: str | None = None) -> RelayPort:
    """The mains relay with chip id ``unit``, or the only one on USB when
    ``unit`` is None."""
    relays = find_relays()
    match = [r for r in relays if unit is None or r.unit == str(unit)]
    if len(match) == 1:
        return match[0]
    seen = ", ".join(f"{r.port} (unit {r.unit})" for r in relays) or "none"
    if not match:
        want = f"unit {unit}" if unit else "at all"
        raise PowerUnavailable(f"no mains relay {want} on USB (a USB serial string MainsRelay_<chip id>); "
                               f"relays present: {seen}")
    raise PowerUnavailable(f"{len(match)} mains relays on USB ({seen}); name one as unit in the rig's [power]")


class SerialRelayPower(Power):
    """The mains relay. ``connect`` replaces discovery and the serial port
    (a fake relay in the self-tests)."""

    def __init__(self, spec: PowerSpec, connect: Callable[[], ByteStream] | None = None):
        self.spec = spec
        self._connect = connect
        self._held: ByteStream | None = None
        self.identity: dict[str, str] = {}      # the fields of the last ?
        self.latched = False                    # the channel was latched off at the last check()
        self.port: str | None = None

    @property
    def channel(self) -> int:
        return self.spec.channel

    def _open(self) -> ByteStream:
        if self._connect is not None:
            return self._connect()
        found = find_relay(self.spec.unit)
        self.port = found.port
        try:
            return open_serial(found.port)
        except TransportError as e:
            raise PowerUnavailable(f"mains relay unit {found.unit}: {e}") from None

    @staticmethod
    def _send(stream: ByteStream, data: bytes) -> None:
        try:
            stream.write(data)
        except TransportError as e:
            raise PowerUnavailable(f"mains relay: {e}") from None

    def _command(self, stream: ByteStream, line: str, timeout: float = REPLY_S) -> Reply:
        """``line``'s reply. ``EV`` lines, and replies to other commands, are passed over."""
        want = line.split()[0].upper()
        self._send(stream, line.encode("ascii") + b"\n")
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise PowerUnavailable(f"no reply to {line!r} from the mains relay within {timeout:g} s")
            chunk = stream.read_until(b"\n", left)
            if chunk is None:
                if stream.ended:
                    raise PowerUnavailable(f"the mains relay's port closed before it answered {line!r}")
                continue
            reply = parse_reply(chunk.decode("ascii", "replace").strip(), time.monotonic())
            if reply is not None and reply.cmd in (want, "*"):
                return reply

    def _session(self) -> ByteStream:
        """The relay's port, open and checked: it speaks proto 1, it is the
        unit the rig names, and it has the rig's channel. A bare LF first
        ends whatever a previous host left half sent."""
        stream = self._open()
        try:
            self._send(stream, b"\n")
            reply = self._command(stream, "?")
            if not reply.ok:
                raise PowerUnavailable(f"the mains relay refused '?': {reply.raw}")
            if reply.get("proto") != str(RELAY_PROTO):
                raise PowerUnavailable(f"the mains relay speaks protocol {reply.get('proto')}; "
                                       f"treadmill speaks {RELAY_PROTO}")
            if self.spec.unit and reply.get("chip") != str(self.spec.unit):
                raise PowerUnavailable(f"the mains relay is unit {reply.get('chip')}, not {self.spec.unit}")
            channels = reply.get("ch") or "0"
            if not channels.isdigit() or not 1 <= self.channel <= int(channels):
                raise PowerUnavailable(f"the mains relay has {channels} channel(s); the rig names channel "
                                       f"{self.channel}")
            self.identity = dict(reply.fields)
        except BaseException:
            stream.close()
            raise
        return stream

    def _off_ms(self, off_seconds: float) -> int:
        ms = round(off_seconds * 1000)
        lo = int(self.identity.get("min_off_ms") or 2000)
        if not lo <= ms <= CYCLE_MAX_MS:
            raise PowerUnavailable(f"off_seconds {off_seconds:g} is outside the mains relay's "
                                   f"{lo / 1000:g} to {CYCLE_MAX_MS / 1000:g} s")
        return ms

    def check(self) -> str | None:
        """Also notes in ``latched`` whether the channel is latched off
        (``STATE``'s ``latch=1``; a relay older than fw 1.1.0 never is)."""
        stream = self._session()
        try:
            states = (self.identity.get("state") or "").split(",")
            state = states[self.channel - 1] if len(states) >= self.channel else None
            self.latched = False
            if state == "off":
                reply = self._command(stream, f"STATE {self.channel}")
                self.latched = reply.ok and reply.get("latch") == "1"
        finally:
            stream.close()
        self._off_ms(self.spec.off_seconds)     # after the latch is read, so a bad off_seconds can't hide it
        return state

    def on_if_latched(self, station_id: str, switch: bool = True) -> bool:
        """A channel latched off is turned on (True), or with ``switch``
        False raises PoweredDown. False when it wasn't latched; a relay that
        doesn't answer is left for the open's own checks to report."""
        try:
            self.check()
        except PowerUnavailable:
            if not self.latched:      # a relay that doesn't answer; a latch read before a bad off_seconds still counts
                return False
        if not self.latched:
            return False
        if not switch:
            raise PoweredDown(powered_down_message(station_id, self.channel))
        self.on()
        self.latched = False
        return True

    def off_latched(self) -> None:
        """Off until ``on()`` or a relay reset, with no port held and no
        time limit: ``OFF <ch> LATCH``. The port is closed after."""
        self.close()
        stream = self._session()
        try:
            reply = self._command(stream, f"OFF {self.channel} LATCH")
        finally:
            stream.close()
        if not reply.ok:
            if reply.reason == "syntax":
                raise PowerUnavailable(f"the mains relay (fw {self.identity.get('fw', '?')}) has no OFF LATCH: "
                                       "it needs fw 1.1.0 or later")
            raise PowerUnavailable(f"the mains relay refused OFF {self.channel} LATCH: {reply.raw}")
        if reply.get("latch") != "1":
            raise PowerUnavailable(f"the mains relay did not latch channel {self.channel}: {reply.raw}")

    def cycle(self, off_seconds: float) -> None:
        """Off for ``off_seconds``, timed by the relay, which replies once power is back."""
        stream = self._session()
        try:
            ms = self._off_ms(off_seconds)
            reply = self._command(stream, f"CYCLE {self.channel} {ms}", timeout=ms / 1000 + REPLY_S)
        finally:
            stream.close()
        if not reply.ok:
            raise PowerUnavailable(f"the mains relay refused CYCLE {self.channel}: {reply.raw}")

    def off(self) -> None:
        """Off until ``on()`` or ``close()``: the port stays open meanwhile,
        and the relay restores power by itself after its limit (10 minutes)."""
        if self._held is not None:
            return
        stream = self._session()
        try:
            reply = self._command(stream, f"OFF {self.channel}")
        except BaseException:
            stream.close()
            raise
        if not reply.ok:
            stream.close()
            raise PowerUnavailable(f"the mains relay refused OFF {self.channel}: {reply.raw}")
        self._held = stream

    def on(self) -> None:
        stream, self._held = self._held, None
        if stream is None:
            stream = self._session()
        try:
            min_off = int(self.identity.get("min_off_ms") or 2000) / 1000
            reply = self._command(stream, f"ON {self.channel}", timeout=min_off + REPLY_S)
        finally:
            stream.close()
        if not reply.ok:
            raise PowerUnavailable(f"the mains relay refused ON {self.channel}: {reply.raw}")

    def close(self) -> None:
        stream, self._held = self._held, None
        if stream is not None:
            stream.close()


# -- a C64 Ultimate -----------------------------------------------------------------

# Power Cycle took the Ultimate's REST down within 2.1 s and brought it back at 10.8 s (a C64 Ultimate,
# firmware 1.1.0, 2026-11-30); the TR+ in it left USB at 1.1 s and was back at 4.5 s.
U64_DOWN_S = 10.0
U64_UP_S = 30.0
U64_ON_BY_HAND = ("the C64 Ultimate is off, or off the network, and nothing here can switch it on: it does not "
                  "power up when its supply comes on. A person presses its power button")
U64_STAYED_ON = ("the board stayed on USB through the C64 Ultimate's Power Cycle: it is not in this machine, or "
                 "its USB cable powers it")


class U64Power(Power):
    """A C64 Ultimate's own power control. A cycle is the "Power Cycle" in
    its menu, through the telnet menu: the Ultimate times its own off
    period, so ``off_seconds`` doesn't apply, and ``cycle`` returns once
    the Ultimate has stopped answering, leaving the ladder's reconnect to
    wait for the TeensyROM, which is back on USB well before the Ultimate's
    network. ``off_latched`` is REST's ``machine:poweroff``; nothing switches
    the machine on again but a person, so ``on`` only checks that someone
    did. There is no held off."""

    backend = "u64"
    stayed_on = U64_STAYED_ON

    def __init__(self, client: U64):
        self.client = client
        self.identity: dict[str, str] = {}
        self.cut_at: float | None = None     # when the last cycle's Enter went: a cycle's timings count from it

    def _identify(self) -> None:
        """``identity`` from ``/v1/info``; U64Error when it doesn't answer."""
        info = self.client.info()
        self.identity = {"fw": str(info.get("firmware_version") or ""), "product": str(info.get("product") or "")}

    def check(self) -> str | None:
        """REST answers, and so does the telnet menu a cycle goes through,
        whose service the Ultimate's Network Settings can turn off."""
        try:
            self._identify()
        except U64Error as e:
            raise PowerUnavailable(str(e)) from None
        if not self.client.telnet_answers():
            raise PowerUnavailable("the C64 Ultimate's telnet menu does not answer, and a power cycle goes "
                                   "through it: turn its Telnet Service on in Network Settings")
        return "on"

    def cycle(self, off_seconds: float) -> None:
        self.cut_at = None
        try:
            with self.client.menu() as menu:
                menu.choose(POWER_CYCLE)
                self.cut_at = menu.entered_at
        except U64Error as e:
            raise PowerUnavailable(f"Power Cycle not chosen: {e}") from None
        if not self.client.wait(up=False, timeout=U64_DOWN_S):
            raise PowerUnavailable(f"the C64 Ultimate still answered {U64_DOWN_S:g} s after its Power Cycle "
                                   "was chosen: it never went down")

    def wait_up(self, timeout: float = U64_UP_S) -> bool:
        return self.client.wait(up=True, timeout=timeout)

    def off(self) -> None:
        raise PowerUnavailable("a C64 Ultimate has no held power off: use a power cycle, or power off --latch")

    def off_latched(self) -> None:
        """Off until a person switches it on. ``machine:poweroff`` may take
        the machine down before it answers, so the call's own failure to
        answer is not a failure: the Ultimate going quiet is the check."""
        try:
            self._identify()
        except U64Error as e:
            raise PowerUnavailable(f"{e}: it is off already, or off the network") from None
        try:
            self.client.poweroff()
        except U64Error as e:
            if e.answered:
                raise PowerUnavailable(str(e)) from None
        if not self.client.wait(up=False, timeout=U64_DOWN_S):
            raise PowerUnavailable(f"the C64 Ultimate still answered {U64_DOWN_S:g} s after machine:poweroff")

    def on(self) -> None:
        try:
            self._identify()
        except U64Error as e:
            raise PowerUnavailable(str(e) if e.answered else U64_ON_BY_HAND) from None


def make_power(spec: PowerSpec | None, attended: bool = False, rig: Rig | None = None) -> Power:
    """The rig's power backend; ``rig`` gives ``u64`` its Ultimate."""
    if spec is None or spec.backend == "none":
        return NullPower()
    if spec.backend == "manual":
        return ManualPower() if attended else NullPower("manual power control asks a person: run with --attended")
    if spec.backend == "serial-relay":
        return SerialRelayPower(spec)
    if spec.backend == "u64":
        if rig is None or not rig.u64_url:
            raise PowerUnavailable("power backend 'u64' needs the rig's u64_url")
        return U64Power(U64(rig.u64_url, rig.u64_password))
    if spec.backend == "http-plug":
        raise PowerUnavailable(f"power backend {spec.backend!r} is not built yet")
    raise PowerUnavailable(f"unknown power backend {spec.backend!r}")
