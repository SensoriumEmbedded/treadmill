"""A station opened outside pytest: the library way in, and what the CLI,
``shell`` and ``exec`` use.

``open_station("rigA-sys29-trplus")`` locks the rig, opens the board, opens
the capture when the rig has one, loads or makes the calibration, loads the
glyph bank, and hands back a ``Session`` whose ``screen`` reads through the
policy of section 2.2. The pytest fixtures build the same objects through
the same helpers, so a test and a script see one behavior. With
``TREADMILL_FAKE_BOARD`` set, the station is the self-tests' fake board and
its rendered screen, so every way in works with no hardware.
``open_linkless()`` opens a station without its TeensyROM (``--no-link``):
the rig lock, the capture, the keyboard board and the C64 Ultimate's REST.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from treadmill.board import STAYED_ON, Board, open_keyboard
from treadmill.c64.keys import HwKeys, KernalKeys, Keys, U64Keys
from treadmill.c64.menu import MenuDriver
from treadmill.errors import EXIT_USAGE, TreadmillError
from treadmill.link import DebugCommands, LinkError, TransportError
from treadmill.link.state import MENU_READY
from treadmill.observe.calibrate import (
    LAYOUT_MENU, Calibration, CalibrationError, calibration_path, find_text_area, refine, with_bleed,
)
from treadmill.observe.capture import CaptureError, FrameSource, check_picture, open_capture
from treadmill.observe.channels import ScreenChannel, XCheck, from_dump
from treadmill.observe.glyphs import GlyphBank, GlyphError, bootstrap_bank, load_chargen
from treadmill.station import Station, load_station
from treadmill.station.config import data_dir
from treadmill.station.kbd import KeyboardBoard
from treadmill.station.lock import RigLock
from treadmill.station.region import STANDARDS
from treadmill.station.u64 import U64, U64Error

if TYPE_CHECKING:
    from treadmill.firmware.prepare import FirmwareRun

CHARGEN_ENV = "TREADMILL_CHARGEN"
FAKE_ENV = "TREADMILL_FAKE_BOARD"     # the self-tests: a fake board instead of a port
FAKE_U64_FW_ENV = "TREADMILL_FAKE_U64_FW"   # the self-tests: the fake Ultimate's firmware, 1.1.0 when unset


def fake_requested() -> bool:
    return bool(os.environ.get(FAKE_ENV))


def bank_path(station: Station, root: Path | None = None) -> Path:
    """The station's own bank, keyed like its calibration: a bank learns one
    picture's blur and spill, and the PAL Kawari menu reads with no unsure
    cell on its own bank against three to five a frame on the C128's."""
    std = f"__{station.standard}" if station.standard else ""
    return (Path(root or data_dir()) / "glyphs"
            / f"{station.rig.capture.capture_class}__{station.machine.id}{std}.npz")


def unkeyed_fits(station: Station) -> bool:
    """Whether the machine's file from before files were kept per standard
    can be this station's. It names no standard, so it is only taken when
    the station's is unknown or is the machine's one fixed standard: on a
    machine that switches, it may be the other standard's, whose cells are a
    different shape (25.7x21.0 px PAL against 24.8x25.2 NTSC on one Kawari
    C64), and the frame size does not tell them apart."""
    return station.standard is None or station.machine.region.upper() == station.standard


def find_bank(station: Station, root: Path | None = None) -> Path:
    """The bank a station reads with: its own for the standard it runs when
    one was harvested; else the one harvested on its machine before banks
    were kept per standard, when it fits (``unkeyed_fits``); else the one
    for the rig's capture class. With none of them, where its own goes."""
    own = bank_path(station, root)
    machine = bank_path(replace(station, standard=None), root)
    shared = own.with_name(f"{station.rig.capture.capture_class}.npz")
    candidates = (own, machine, shared) if unkeyed_fits(station) else (own, shared)
    return next((p for p in candidates if p.is_file()), own)


def station_calibration_path(station: Station, root: Path | None = None) -> Path:
    """Where the station's calibration is saved: per capture class, machine
    and the standard its board reports."""
    return calibration_path(root or data_dir(), station.rig.capture.capture_class, station.machine.id,
                            station.standard)


def find_calibration(station: Station, root: Path | None = None) -> Path:
    """The calibration a station reads with: its own for the standard it
    runs, else the one saved for its machine before calibrations were kept
    per standard, when it fits (``unkeyed_fits``)."""
    own = station_calibration_path(station, root)
    machine = calibration_path(root or data_dir(), station.rig.capture.capture_class, station.machine.id)
    return machine if not own.is_file() and machine.is_file() and unkeyed_fits(station) else own


def open_video(station: Station, log=print) -> FrameSource | None:
    """The rig's capture, or None (with the reason logged) when it has none
    or it will not open."""
    if station.rig.capture is None:
        return None
    try:
        src = open_capture(station.rig.capture)
    except CaptureError as e:
        log(f"[video] {e}")
        return None
    log(f"[video] {src.describe()}")
    return src


def picture_ok(board: Board, video: FrameSource, log=print) -> bool:
    """False when the board is at its menu and the capture shows only black
    (``check_picture``). Anywhere else a black screen can be the machine's
    own, so it is not judged."""
    try:
        at_menu = board.state().kind == MENU_READY
    except (LinkError, TransportError):
        return True
    if not at_menu:
        return True
    try:
        check_picture(video)
    except CaptureError as e:
        log(f"[video] {e}")
        return False
    return True


def load_bank(station: Station, chargen: str | None = None, root: Path | None = None, log=print) -> GlyphBank | None:
    """The harvested bank (``find_bank``); failing that, a bootstrap from a
    character ROM named by ``chargen`` or TREADMILL_CHARGEN; failing that,
    None."""
    path = find_bank(station, root)
    if path.is_file():
        bank = GlyphBank.load(path)
        log(f"[video] glyph bank {path.name}: {bank.harvested()} of 512 codes harvested")
        return bank
    rom = chargen or os.environ.get(CHARGEN_ENV)
    if rom:
        try:
            bank = bootstrap_bank(load_chargen(rom), station.rig.capture.capture_class)
        except (OSError, GlyphError) as e:
            log(f"[video] character ROM {rom}: {e}")
            return None
        log(f"[video] no glyph bank at {path}; bootstrapped from {Path(rom).name} (run treadmill harvest)")
        return bank
    log(f"[video] no glyph bank at {path} and no character ROM; run treadmill harvest --station {station.id}")
    return None


def stored_calibration(station: Station, video: FrameSource, *, root: Path | None = None,
                       log=print) -> Calibration | None:
    """The saved calibration (``find_calibration``) when it fits the frames
    the capture delivers now, else None."""
    path = find_calibration(station, root)
    if not path.is_file():
        return None
    frame = video.wait_stable(agree=2, timeout=15.0)
    cal = Calibration.load(path)
    if not cal.fits(frame.image):
        log(f"[video] calibration {path.name} is for {cal.frame_w}x{cal.frame_h}, frames are "
            f"{frame.size[0]}x{frame.size[1]}")
        return None
    if cal.bleed is None:                      # saved before the border's bleed was part of one
        cal = with_bleed(frame.image, cal)
    log(f"[video] calibration {path.name}: cell {cal.cell_w:.1f}x{cal.cell_h:.1f} px, {cal.method}")
    return cal


def load_or_calibrate(board: Board, video: FrameSource, bank: GlyphBank | None, *, root: Path | None = None,
                      force: bool = False, save: bool = True, log=print) -> Calibration:
    """The stored calibration when it fits the frames; otherwise a fresh one
    from the menu, refined against a DMA read when the board allows it, and
    saved for the standard the board reports."""
    station = board.station
    path = station_calibration_path(station, root)
    if not force:
        cal = stored_calibration(station, video, root=root, log=log)
        if cal is not None:
            return cal
    board.ensure_menu()
    frame = video.wait_stable(agree=2, timeout=15.0)
    cal = find_text_area(frame.image, LAYOUT_MENU)
    if bank is not None and board.dma_allowed():
        dma = from_dump(board.link.read_screen())
        cal = with_bleed(frame.image, refine(frame.image, cal, dma.codes, dma.charset, bank))
    cal = Calibration(**{**cal.__dict__, "capture_class": station.rig.capture.capture_class,
                         "machine_id": station.machine.id})
    if save:
        cal.save(path)
    log(f"[video] calibrated: origin ({cal.x0:.1f}, {cal.y0:.1f}), cell {cal.cell_w:.2f}x{cal.cell_h:.2f} px, "
        f"{cal.method}, residual {cal.residual:.3f}" + (f", saved {path.name}" if save else ""))
    return cal


# -- the station's hands and tools, for fixtures and scripts alike ---------------

def fake_keyboard(station: Station, tr=None):
    """For the self-tests: a factory for a fake keyboard board with the chip
    id the station names, or None when the station names none. Given the
    fake TeensyROM, what it types reaches that fake's C64, its resets are
    that fake's external resets, and its ``V`` switches that fake's
    standard as the station's ``kawari_open`` says."""
    if station.keyboard is None:
        return None
    from selftest.fake_kbd import FakeKeyboard, getin_codes
    from treadmill.station.region import OTHER

    chip, opens = station.keyboard.chip, station.keyboard.kawari_open
    on_type = on_reset = on_video = None
    if tr is not None:
        on_type = lambda text: tr.press_keys(getin_codes(text))  # noqa: E731
        on_reset = tr.external_reset
        if opens:
            on_video = lambda j1: tr.set_video(opens if j1 == "open" else OTHER[opens])  # noqa: E731
    return lambda: KeyboardBoard.attach(
        FakeKeyboard(chip=chip, on_type=on_type, on_reset=on_reset, on_video=on_video).connect(),
        port="fake-keyboard")


def fake_relay(station: Station, tr=None):
    """For the self-tests: a factory for the rig's power control over a fake
    mains relay, or None when the rig has no serial-relay. Given the fake
    TeensyROM, a cut powers it off and the restore powers it on again as
    the machine it sits in would: the menu after a cold start, a Kawari in
    the standard its J1 open gives, and the board back on USB."""
    spec = station.rig.power
    if spec is None or spec.backend != "serial-relay":
        return None
    from selftest.fake_relay import FakeRelay
    from treadmill.station.power import SerialRelayPower

    opens = station.keyboard.kawari_open if station.keyboard and station.machine.has_kawari else None

    def switched(channel: int, on: bool) -> None:
        if tr is None or channel != spec.channel:
            return
        if not on:
            tr.power_off()
            return
        tr.powered = True
        tr.return_to_menu(sensed=False)
        if opens:
            tr.set_video(opens)
        tr.usb_restart(0.0)

    relay = FakeRelay(chip=spec.unit or "21474836", on_power=switched)
    return lambda: SerialRelayPower(spec, connect=relay.connect)


def fake_board_options(station: Station) -> dict:
    """For the self-tests: the fake TeensyROM's banner names the station's
    machine, as the main image's does once the menu reports a C128."""
    if not station.machine.is_c128:
        return {}
    from selftest.fake_board import BANNER

    return {"banner": BANNER.replace("C64 ", "C128")}


def fake_ultimate(station: Station, tr=None):
    """For the self-tests: a fake C64 Ultimate, started, for a station whose
    rig names one (``u64_url``, wherever it points), or None. Given the fake
    TeensyROM, its REST reset is that fake's external reset, and its Power
    Cycle and power off take that fake off USB."""
    if not station.rig.u64_url:
        return None
    from selftest.fake_u64 import FakeUltimate

    return FakeUltimate(tr=tr, password=station.rig.u64_password,
                        firmware=os.environ.get(FAKE_U64_FW_ENV) or "1.1.0").start()


def fake_power(station: Station, tr=None, ultimate=None):
    """For the self-tests: the rig's power control over a fake, the mains
    relay or the fake Ultimate's own, or None when the rig has neither."""
    spec = station.rig.power
    if spec is not None and spec.backend == "u64" and ultimate is not None:
        from treadmill.station.power import U64Power

        return lambda: U64Power(ultimate.client())
    return fake_relay(station, tr)


def latch_power(station_id: str, off: bool, power_factory=None) -> dict:
    """``treadmill power off --latch`` and ``power on``: the station's mains
    relay channel latched off (it stays off with no host attached, until
    ``on`` or a relay reset) or switched on, with the rig held while it
    switches and nothing held after. A C64 Ultimate's is REST's
    ``machine:poweroff``, and ``on`` only checks that a person switched it
    on again. The TeensyROM need not be on USB. ``power_factory`` replaces
    the backend (the self-tests)."""
    from treadmill.errors import EXIT_USAGE, TreadmillError
    from treadmill.station.power import U64Power, make_power

    station = load_station(station_id)
    spec = station.rig.power
    if spec is None or spec.backend not in ("serial-relay", "u64"):
        err = TreadmillError(f"station {station_id}: latching power off needs a serial-relay or u64 [power]; its "
                             f"rig has {spec.backend if spec else 'none'}")
        err.code = EXIT_USAGE
        raise err
    ultimate = None
    if power_factory is None and fake_requested():
        ultimate = fake_ultimate(station)
        power_factory = fake_power(station, ultimate=ultimate)
    power = power_factory() if power_factory is not None else make_power(spec, rig=station.rig)
    lock = RigLock(station.rig.id, wait=5.0).acquire()
    try:
        if off:
            power.off_latched()
        else:
            power.on()
    finally:
        power.close()
        lock.release()
        if ultimate is not None:
            ultimate.stop()
    if isinstance(power, U64Power):
        return {"station": station_id, "backend": "u64", "fw": power.identity.get("fw"),
                "power": "off" if off else "on", "latched": off}
    return {"station": station_id, "backend": spec.backend, "channel": power.channel,
            "unit": power.identity.get("chip"), "fw": power.identity.get("fw"), "power": "off" if off else "on",
            "latched": off}


def power_status(station_id: str, *, attended: bool = False) -> dict:
    """``treadmill power status``: the station's power control checked, and
    whether its TeensyROM is on USB by its serial string, with nothing
    switched and nothing on the TR opened, so it answers for a TR+ an
    extension host holds, whose port stays listed and does not open. A
    mains relay channel latched off raises PoweredDown. Returns the power
    control as ``describe_power`` gives it, ``ok`` when it can be used,
    and ``tr_on_usb``."""
    from types import SimpleNamespace

    from treadmill.link.discover import on_usb
    from treadmill.report.artifacts import describe_power
    from treadmill.station.power import PowerUnavailable, SerialRelayPower, make_power

    station = load_station(station_id)
    spec = station.rig.power
    if spec is None:
        err = TreadmillError(f"station {station_id}: its rig has no [power]")
        err.code = EXIT_USAGE
        raise err
    fake = ultimate = None
    lock = RigLock(station.rig.id, wait=5.0).acquire()
    try:
        present: Callable[[], bool]
        if fake_requested():
            from selftest.fake_board import start_fake_board

            fake, _ = start_fake_board(**fake_board_options(station))
            ultimate = fake_ultimate(station, fake)
            factory = fake_power(station, fake, ultimate)
            power = factory() if factory is not None else make_power(spec, attended, rig=station.rig)
            present = lambda: fake.powered  # noqa: E731
        else:
            power = make_power(spec, attended, rig=station.rig)
            present = lambda: on_usb(station.tr.uid)  # noqa: E731
        try:
            if isinstance(power, SerialRelayPower):
                power.on_if_latched(station.id, switch=False)
            try:
                state, problem = power.check(), None
            except PowerUnavailable as e:
                state, problem = None, str(e)
        finally:
            power.close()
        tr_on_usb = present()
    finally:
        lock.release()
        if ultimate is not None:
            ultimate.stop()
        if fake is not None:
            fake.host_stream.close()
    checked = SimpleNamespace(station=station.masked({"power"}) if problem else station, power=power,
                              power_state=state, power_problem=problem)
    described = describe_power(checked)
    return {"power": described, "ok": described["on"], "tr_on_usb": tr_on_usb}


def cycle_power(station_id: str, *, off_seconds: float | None = None, attended: bool = False, log=print) -> dict:
    """``treadmill power cycle``: one cycle of the station's power control
    with nothing on its TeensyROM opened before the cut, since what the
    command is for is a TR that does not answer USB and whose port may not
    even open, such as a TR+ an extension host holds (backlog 58, 63). The
    board's USB is watched by its serial string through the cut: one on USB
    before it and still there after it fails the cycle, as the ladder's
    rung does, and one that was not on USB is proved by coming back. Then
    the station is opened with the rig handed over, the board is waited on
    until its menu, and what the cycle undid is put back. Returns the power
    control as ``describe_power`` gives it and ``Board.power_cycle``'s
    timings."""
    from treadmill.firmware.flash import REAPPEAR_S
    from treadmill.link.discover import UsbWatch, on_usb
    from treadmill.report.artifacts import describe_power
    from treadmill.station.power import PowerUnavailable, SerialRelayPower, U64Power, make_power

    station = load_station(station_id)
    spec = station.rig.power
    if spec is None:
        err = TreadmillError(f"station {station_id}: its rig has no [power]")
        err.code = EXIT_USAGE
        raise err
    fake = ultimate = None
    handed = False
    lock = RigLock(station.rig.id, wait=5.0).acquire()
    try:
        present: Callable[[], bool]
        if fake_requested():
            from selftest.fake_board import start_fake_board

            fake, _ = start_fake_board(**fake_board_options(station))
            ultimate = fake_ultimate(station, fake)
            factory = fake_power(station, fake, ultimate)
            power = factory() if factory is not None else make_power(spec, attended, rig=station.rig)
            seen = [fake.host_stream]

            def present() -> bool:
                # The fakes' clocks run fast, so a cut can be over between two polls: a stream that ended since
                # the last one is a board that was gone, whatever is up now.
                if seen[0].ended:
                    seen[0] = fake.host_stream
                    return False
                return fake.powered
        else:
            power = make_power(spec, attended, rig=station.rig)
            present = lambda: on_usb(station.tr.uid)  # noqa: E731
        try:
            if isinstance(power, SerialRelayPower) and power.on_if_latched(station.id):
                log(f"[power] channel {power.channel} was latched off (power off --latch); turned it on")
                deadline = time.monotonic() + REAPPEAR_S
                while not present() and time.monotonic() < deadline:
                    time.sleep(0.5)
            try:
                power.check()
            except PowerUnavailable as e:
                raise PowerUnavailable(f"station {station.id} lacks power ({e})") from None
            watch = UsbWatch(present)
            try:
                log(f"[power] {station.id}: the TeensyROM is {'on' if watch.was_on else 'not on'} USB; cutting the "
                    "power without opening it")
                t_cut = time.monotonic()
                power.cycle(spec.off_seconds if off_seconds is None else off_seconds)
                t_on = time.monotonic()
                t_cut = getattr(power, "cut_at", None) or t_cut     # a C64 Ultimate's cut is the menu's Enter
                watch.sync()
                if watch.was_on and watch.left_at is None:
                    raise PowerUnavailable(getattr(power, "stayed_on", STAYED_ON))
                left = round(watch.left_at - t_cut, 2) if watch.left_at is not None else None
                log(f"[power] power back {t_on - t_cut:.1f} s after the cut"
                    + (f", the board having left USB {left} s after it" if left is not None else "")
                    + "; waiting for the board on USB")
                back = watch.wait_back(REAPPEAR_S)
            finally:
                watch.stop()
            timings = {"off_s": round(t_on - t_cut, 2), "left_usb_s": left,
                       "usb_back_s": round(max(back - t_on, 0.0), 2) if back is not None else None, "menu_s": None}
            if back is None:
                log(f"[power] the board's serial string was not on USB {REAPPEAR_S:g} s after power came back; "
                    "looking for it by opening the station")
            if isinstance(power, U64Power) and not power.wait_up():
                log("[power] the C64 Ultimate's REST did not answer again after the power cycle")
        finally:
            power.close()
        log("[power] opening the station; waiting for the menu")
        handed = True
        session = (_open_fake(station, attended=attended, fw_defines=(), caps_mask=frozenset(), video=False,
                              fake=fake, ultimate=ultimate, lock=lock) if fake is not None
                   else _open_after_cycle(station, attended=attended, lock=lock, present=present, log=log))
    except BaseException:
        if not handed:
            lock.release()
            if ultimate is not None:
                ultimate.stop()
        raise
    with session as s:
        b = s.board
        b.probe_pending = True       # what answers after a power cycle is probed again once the menu is up
        b.wait_for_menu()
        timings["menu_s"] = round(time.monotonic() - t_on, 2)
        b.after_power_cycle()
        return {"power": describe_power(b), "timings": timings}


def _open_after_cycle(station: Station, *, attended: bool, lock: RigLock, present: Callable[[], bool],
                      log=print) -> Session:
    """The station opened once a power cycle has brought its TR back. A TR+
    powers up in MinimalBoot, which starts the main image with its USB gone
    for about 0.2 s, and an open that meets that loses the board ("the
    connection to the board closed", the Kawari C64, registry 002b,
    2026-12-11): it is opened again once the board is back on USB, until the
    machine's boot timeout, as the ladder's reconnect looks again. A failed
    open has let go of the rig, so the rig is taken again first."""
    from treadmill.link.discover import NotFound

    deadline = time.monotonic() + station.machine.boot_timeout_s
    while True:
        try:
            return open_station(station.id, attended=attended, video=False, lock=lock, log=log)
        except (TransportError, LinkError, NotFound) as e:
            if time.monotonic() >= deadline:
                raise
            log(f"[power] the board went while the station opened ({e}); opening it again once it is back")
        time.sleep(0.5)
        while not present() and time.monotonic() < deadline:
            time.sleep(0.1)
        lock = RigLock(station.rig.id, wait=5.0).acquire()


def keyboard_line(kbd: KeyboardBoard | None, problem: str | None) -> str | None:
    """One log line on the station's keyboard board, or None when it names none."""
    if kbd is not None:
        ident = kbd.identity
        fitted = ",".join(sorted(kbd.fitted)) or "nothing"
        return (f"[kbd] keyboard board chip {kbd.chip} on {kbd.port}: {ident.get('mcu', '?')} "
                f"fw {ident.get('fw', '?')}, fitted {fitted}")
    if problem:
        return f"[kbd] {problem}; the keyboard board's capabilities are off"
    return None


def keys_for(board: Board | LinklessSession) -> Keys | None:
    """A way to press keys that reach GETIN, or None when the station has
    none: the KERNAL buffer by DMA when the TR+ can write it, else the
    matrix (``hw_keys_for``). ``--caps-mask dma`` sends a TR+'s keys through
    the matrix, ``keys_hw`` through DMA, ``keys_kernal`` nowhere."""
    st = board.station
    if not st.has("keys_kernal"):
        return None
    if st.has("dma"):
        return KernalKeys(board)
    return hw_keys_for(board)


def hw_keys_for(board: Board | LinklessSession) -> HwKeys | U64Keys | None:
    """Real keys on the matrix, with holds and RESTORE, or None when the
    station has none: the keyboard board when it is open, else the
    Ultimate's ``machine:input``."""
    if not board.station.has("keys_hw"):
        return None
    if board.kbd is not None:
        return HwKeys(board.kbd)
    u64 = getattr(board, "u64", None)
    return U64Keys(u64) if u64 is not None and board.station.u64_input else None


def menu_for(board: Board, screen: ScreenChannel) -> MenuDriver:
    """The main menu through the screen channel, able to move when the station presses keys."""
    return MenuDriver(screen, keys_for(board), board=board)


def dbg_for(board: Board) -> DebugCommands:
    """The single-letter debug commands, gated on the flashed build's defines."""
    defines = {c[len("fw:"):] for c in board.station.caps if c.startswith("fw:")}
    return DebugCommands(lambda: board.link, defines, allow_eeprom_reset=board.station.allow_eeprom_reset)


@dataclass
class Session:
    """An open station: board, optional video, and the screen channel."""
    board: Board
    video: FrameSource | None
    calibration: Calibration | None
    bank: GlyphBank | None
    xchecks: list[XCheck] = field(default_factory=list)

    @property
    def station(self) -> Station:
        return self.board.station

    @property
    def link(self):
        return self.board.link

    @property
    def kbd(self) -> KeyboardBoard | None:
        return self.board.kbd

    @property
    def has_video(self) -> bool:
        return self.video is not None and self.calibration is not None and self.bank is not None

    def match_standard(self, log=print) -> None:
        """The bank and calibration again, for the standard the board runs
        now. Both are kept per standard and loaded at the open, so a switch
        after it (a sweep's ``--region``) would read with the other
        standard's cell grid, whose frame size is the same."""
        if self.video is None or fake_requested():
            return
        try:
            self.bank = load_bank(self.board.station, None, log=log)
            self.calibration = load_or_calibrate(self.board, self.video, self.bank, log=log)
        except (CalibrationError, CaptureError, GlyphError) as e:
            log(f"[video] {e}")
            self.calibration = None
        if self.bank is None or self.calibration is None:
            self.board.mask({"video"})

    def screen_channel(self) -> ScreenChannel:
        return ScreenChannel(lambda: self.board.link, self.video if self.has_video else None, self.calibration,
                             self.bank, dma_allowed=self.board.dma_allowed, on_xcheck=self.xchecks.append)

    def keys(self) -> Keys | None:
        return keys_for(self.board)

    def hw_keys(self) -> HwKeys | U64Keys | None:
        return hw_keys_for(self.board)

    def menu(self, screen: ScreenChannel | None = None) -> MenuDriver:
        return menu_for(self.board, screen or self.screen_channel())

    def dbg(self) -> DebugCommands:
        return dbg_for(self.board)

    def close(self) -> None:
        try:
            if self.video is not None:
                self.video.close()
        finally:
            self.board.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _open_fake(station: Station, *, attended: bool, fw_defines: tuple[str, ...], caps_mask, video: bool,
               power_on_latched: bool = True, fake=None, ultimate=None, lock: RigLock | None = None) -> Session:
    """The self-tests' fake board as a station: its rendered screen is the
    capture, with the synthetic calibration and bank that read it. ``fake``
    and ``ultimate``: a fake board, and the fake Ultimate it sits in, already
    running (a power cycle's, opened after its cut)."""
    from selftest.fake_board import start_fake_board
    from selftest.synth import calibrated, fake_frame_source, harvested_bank
    from treadmill.link import Link

    if fake is None:
        fake, _ = start_fake_board(debug_defines=set(fw_defines), **fake_board_options(station))
        ultimate = fake_ultimate(station, fake)
    try:
        board = Board.open(station, attended=attended, link_factory=lambda: Link(fake.host_stream),
                           fw_defines=fw_defines, caps_mask=caps_mask, kbd_factory=fake_keyboard(station, fake),
                           power_factory=fake_power(station, fake, ultimate), power_on_latched=power_on_latched,
                           u64_factory=ultimate.client if ultimate else None, lock=lock)
    except BaseException:
        if ultimate is not None:
            ultimate.stop()
        raise
    if ultimate is not None:
        board.close_hooks.append(ultimate.stop)
    board.reconnect_hook = lambda: Link(fake.host_stream)       # the fake's USB coming back
    if not video:
        board.mask({"video"})
        return Session(board, None, None, None)
    cal = calibrated()
    return Session(board, fake_frame_source(fake), cal, harvested_bank(cal))


def guard_settings(board: Board, log=print, on_refusal=None) -> None:
    """A C64 Ultimate station's settings held to the TeensyROM's, from the
    rig's firmware checkout (``u64settings.guard``). ``on_refusal`` runs
    before SettingsDrift leaves, to let go of the station."""
    from treadmill.firmware.prepare import primary_checkout
    from treadmill.station.u64settings import SettingsDrift, guard

    try:
        guard(board, primary_checkout(board.station), log)
    except SettingsDrift:
        if on_refusal is not None:
            on_refusal()
        raise


def _log_latch(board: Board, log) -> None:
    if board.latch_cleared:
        log(f"[power] channel {board.power.channel} was latched off (power off --latch); turned it on")


def open_station(station_id: str, *, attended: bool = False, video: bool = True, chargen: str | None = None,
                 calibrate: bool = True, firmware: "FirmwareRun | None" = None,
                 caps_mask: set[str] | frozenset[str] = frozenset(), power_on_latched: bool = True,
                 settings_guard: bool = False, lock: RigLock | None = None, log=print) -> Session:
    """Lock, open and probe the station; open its capture and the video
    channel's calibration and bank where they exist. ``lock``: the rig's
    lock, held already and handed over (``Board.open``). ``firmware`` is what
    ``prepare_firmware()`` put on the board, or found there: its defines
    become ``fw:`` capabilities and its hex gives the recovery ladder its
    reboot rung. A mains relay channel latched off is turned on, unless
    ``power_on_latched`` is False (a status check), which refuses instead.
    ``settings_guard``: a C64 Ultimate's settings are held to the
    TeensyROM's (``u64settings.guard``), and the open refused when one
    differs; for what runs tests or scripts, not for calibrating or
    switching power."""
    station = load_station(station_id)
    fw_defines = tuple(firmware.defines) if firmware is not None else ()
    if fake_requested():
        session = _open_fake(station, attended=attended, fw_defines=fw_defines, caps_mask=caps_mask,
                                   video=video, power_on_latched=power_on_latched, lock=lock)
        _log_latch(session.board, log)
        if settings_guard:
            guard_settings(session.board, log, on_refusal=session.close)
        return session
    board = Board.open(station, attended=attended, fw_defines=fw_defines, caps_mask=caps_mask, firmware=firmware,
                       power_on_latched=power_on_latched, lock=lock)
    _log_latch(board, log)
    if settings_guard:
        guard_settings(board, log, on_refusal=board.close)
    line = keyboard_line(board.kbd, board.kbd_problem)
    if line:
        log(line)
    src = bank = cal = None
    try:
        src = open_video(board.station, log) if video else None
        if src is not None and not picture_ok(board, src, log):
            src.close()
            src = None
        if src is None and video:
            board.mask({"video"})
        if src is not None:
            try:
                bank = load_bank(board.station, chargen, log=log)
                if calibrate:
                    cal = load_or_calibrate(board, src, bank, log=log)
            except (CalibrationError, CaptureError, GlyphError) as e:
                log(f"[video] {e}")
            if bank is None or cal is None:
                board.mask({"video"})
    except BaseException:
        # Calibrating goes through the board (ensure_menu, a DMA read): what it raises must not leave
        # the rig locked and the port and capture open in this process.
        if src is not None:
            src.close()
        board.close()
        raise
    return Session(board, src, cal, bank)


# -- a station without its TeensyROM ----------------------------------------------

@dataclass
class LinklessSession:
    """A station opened without its TeensyROM (``--no-link``): the rig held,
    the capture, the keyboard board and the C64 Ultimate's REST open, for a
    script about the machine or the keyboard board itself. The screen reads
    video only, from the stored calibration, since making one needs the
    TR's menu. The ``u64`` fields are ``Board``'s, for the same record."""
    station: Station
    lock: RigLock
    kbd: KeyboardBoard | None
    kbd_problem: str | None
    video: FrameSource | None
    calibration: Calibration | None
    bank: GlyphBank | None
    u64: U64 | None = None
    u64_problem: str | None = None
    u64_input_problem: str | None = None
    u64_info: dict = field(default_factory=dict)
    close_hooks: list = field(default_factory=list)

    @property
    def has_video(self) -> bool:
        return self.video is not None and self.calibration is not None and self.bank is not None

    def screen_channel(self) -> ScreenChannel:
        return ScreenChannel(None, self.video if self.has_video else None, self.calibration, self.bank)

    def keys(self) -> Keys | None:
        return keys_for(self)

    def hw_keys(self) -> HwKeys | U64Keys | None:
        return hw_keys_for(self)

    def close(self) -> None:
        try:
            if self.video is not None:
                self.video.close()
        finally:
            try:
                if self.kbd is not None:
                    self.kbd.close()
            finally:
                try:
                    for hook in self.close_hooks:
                        hook()
                finally:
                    self.lock.release()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class LinklessUsage(TreadmillError):
    code = EXIT_USAGE


def open_linkless_u64(ls: LinklessSession, factory=None) -> None:
    """The C64 Ultimate the rig names, as ``Board.open_u64`` opens it: its
    REST, its ``machine:input`` keys when the route answers, and without
    either the reason. ``factory`` replaces the client (the self-tests)."""
    rig = ls.station.rig
    if not rig.u64_url:
        return
    client = factory() if factory is not None else U64(rig.u64_url, rig.u64_password)
    try:
        ls.u64_info = client.info()
    except U64Error as e:
        ls.u64_problem = str(e)
        return
    ls.u64 = client
    ls.u64_input_problem = client.input_problem()
    if ls.u64_input_problem is None:
        ls.station = ls.station.with_u64_input(True)


def linkless_standard(ls: LinklessSession, stated: str | None, log=print) -> str | None:
    """The standard the C64 runs, with no TR banner to report it: the C64
    Ultimate's System Mode, else the registry's fixed region, else the one
    ``stated`` (``--region``). A Kawari is told only by ``stated``: its
    registry region is not what the keyboard board's ``V`` last left, and
    its J1 does not say either, since J1 open gives whatever model the
    Kawari last saved (backlog 56). A stated one that differs from what the
    machine says is refused."""
    known = source = None
    if ls.u64 is not None:
        try:
            mode = ls.u64.system_mode()
        except U64Error as e:
            log(f"[u64] System Mode: {e}")
            mode = None
        if mode in STANDARDS:
            known, source = mode, "the C64 Ultimate's System Mode"
        elif mode is not None:
            log(f"[u64] System Mode {mode} is neither PAL nor NTSC; the standard is unknown")
            source = f"the C64 Ultimate's System Mode {mode}"
    region = ls.station.machine.region.upper()
    if source is None and region in STANDARDS and not ls.station.machine.has_kawari:
        known, source = region, f"machine {ls.station.machine.id}'s registry region"
    stated = stated.upper() if stated else None
    if stated is not None and stated not in STANDARDS:
        raise LinklessUsage(f"video standard {stated!r}; PAL or NTSC")
    if stated is not None and source is not None and stated != known:
        raise LinklessUsage(f"--region {stated} with --no-link states the standard the C64 runs, and it runs "
                            f"{known or 'neither PAL nor NTSC'} by {source}; without the TR it is not switched")
    if known is None and stated is not None:
        known, source = stated, "--region"
    if known is not None:
        log(f"[video] standard {known}, from {source}")
    return known


def open_linkless(station_id: str, *, video: bool = True, chargen: str | None = None,
                  caps_mask: set[str] | frozenset[str] = frozenset(), standard: str | None = None,
                  log=print) -> LinklessSession:
    """Lock the rig and open the station's keyboard board, C64 Ultimate and
    capture, never its TeensyROM. The capabilities are the rig's, the
    keyboard board's and the Ultimate's: no ``serial`` and no DMA, and no
    ``video`` or ``screen`` unless a stored calibration fits the frames.
    The keys are a linked session's minus DMA: the keyboard board's, else
    the Ultimate's ``machine:input``. The calibration and bank are the
    ones for the standard ``linkless_standard`` finds; ``standard`` states
    it where the machine cannot tell it (``--region``)."""
    station = load_station(station_id)
    lock = RigLock(station.rig.id, wait=5.0).acquire()
    session = None
    try:
        fake = fake_requested()
        kbd, problem = open_keyboard(station, fake_keyboard(station) if fake else None, discover=not fake)
        if kbd is not None:
            station = station.with_keyboard(kbd.fitted)
        session = LinklessSession(station, lock, kbd, problem, None, None, None)
        line = keyboard_line(kbd, problem)
        if line:
            log(line)
        ultimate = fake_ultimate(station) if fake else None
        if ultimate is not None:
            session.close_hooks.append(ultimate.stop)
        open_linkless_u64(session, ultimate.client if ultimate else None)
        if session.u64_problem:
            log(f"[u64] C64 Ultimate: {session.u64_problem}; going on without its REST")
        elif session.u64_input_problem:
            log(f"[u64] C64 Ultimate: {session.u64_input_problem}")
        session.station = replace(session.station, standard=linkless_standard(session, standard, log))
        if video and not fake:
            session.video = src = open_video(session.station, log)
            if src is not None:
                try:
                    session.bank = load_bank(session.station, chargen, log=log)
                    session.calibration = stored_calibration(session.station, src, log=log)
                    if session.calibration is None:
                        log(f"[video] no stored calibration fits; video is off (treadmill calibrate --station "
                            f"{station.id} makes one from the TR's menu)")
                except (CalibrationError, CaptureError, GlyphError) as e:
                    log(f"[video] {e}")
        removed = set(caps_mask) | {"serial"}
        if not session.has_video:
            removed |= {"video", "screen"}
        if session.station.rig.u64_url and session.u64 is None:
            kbd_reset = kbd is not None and "reset" in (session.station.kbd_fitted or ())
            removed |= {"u64_api", "region_switch"} if kbd_reset else {"u64_api", "region_switch", "ext_reset"}
        session.station = session.station.masked(removed)
        return session
    except BaseException:
        if session is not None:
            session.close()
        else:
            lock.release()
        raise
