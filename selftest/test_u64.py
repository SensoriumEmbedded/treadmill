"""A C64 Ultimate over the network: the REST client, the telnet menu driver
on the real firmware 1.1.0 bytes and on the fake, the ``u64`` power backend,
and a C64U station whose external reset is REST's, whose power cycle is
the Ultimate's own Power Cycle, and whose video standard is its System Mode
setting, set over REST and checked on the TR's banner after a reset."""

import base64
import inspect
import json
import threading
import time
from pathlib import Path

import pytest

from selftest.fake_board import start_fake_board
from selftest.fake_u64 import FakeUltimate
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_station_keyboard import QUIET
from treadmill.board import Board
from treadmill.cli import EXIT_OK, main
from treadmill.errors import EXIT_FAILED
from treadmill.link import Link, LinkError
from treadmill.link.trlink import NotAllowed
from treadmill.report.artifacts import describe_station
from treadmill.session import open_station
from treadmill.station import ConfigError, load_station
from treadmill.station.model import PowerSpec, Rig
from treadmill.station.power import U64_ON_BY_HAND, PowerUnavailable, U64Power, make_power
from treadmill.station.region import RegionError, set_standard
from treadmill.station.u64 import POWER_CYCLE, SYSTEM_MODE, U64, MenuError, U64Error, VtScreen

FIXTURE = Path(__file__).parent / "fixtures" / "u64_telnet_1.1.0.json"
FIXTURE_U64 = FIXTURE.with_name("u64_telnet_3.14d.json")


@pytest.fixture
def ult():
    u = FakeUltimate().start()
    yield u
    u.stop()


# -- the screen model and the menu driver --------------------------------------------------

def test_the_screen_reads_the_selection_from_the_real_menu_bytes():
    """Firmware 1.1.0 selects with bold white then ESC[27m, and draws each
    box's corner bold white too."""
    steps = json.loads(FIXTURE.read_text(encoding="utf-8"))["keys"]
    screen = VtScreen()
    seen = {}
    for key, data in steps:
        screen.feed(base64.b64decode(data))
        seen[key] = screen.selection
    assert seen == {"connect": "SD      SD Card", "F1": "Power & Reset", "Right": "Reset C64",
                    "Down": "Reboot C64", "Left1": "Power & Reset", "Left2": "SD      SD Card"}
    assert "*** C64 Ultimate (V1.49) 1.1.0 *** Remote ***" in screen.lines()[0]


def test_the_screen_reads_the_selection_from_an_elite_2_s_menu_bytes():
    """An Ultimate 64 Elite II, firmware 3.14d, selects with bold green, and
    draws its key hint bold white and a drive's status bold green."""
    steps = json.loads(FIXTURE_U64.read_text(encoding="utf-8"))["keys"]
    screen = VtScreen()
    seen = {}
    for key, data in steps:
        screen.feed(base64.b64decode(data))
        seen[key] = screen.selection
    assert seen["connect"].startswith("SD      SD Card")
    assert [seen[k] for k in ("F5", "Down1", "Right")] == ["Assembly 64", "C64 Machine", "Reset C64"]
    assert [seen[f"SubDown{n}"] for n in range(1, 5)] == ["Reboot C64", "Reboot (Clr Mem)", "Power OFF", "Power Cycle"]
    assert seen["Left1"] == "C64 Machine" and seen["Left2"] == seen["connect"]
    assert "*** Ultimate 64-II (V1.49) 3.14d *** Remote ***" in screen.lines()[0]


def test_the_screen_keeps_a_sequence_cut_between_reads():
    screen = VtScreen()
    screen.feed(b"\x1b[3;2H\x1b[0;3")
    screen.feed(b"7;1m\x1b[2")
    screen.feed(b"7mPower Cycle\x1b[0;31;2m")
    assert screen.selection == "Power Cycle"
    assert screen.lines()[2] == " Power Cycle"


def test_the_screen_keeps_an_item_split_between_reads():
    """The network can cut an item's text anywhere: the selection is the
    whole item, not the part the second read brought."""
    screen = VtScreen()
    screen.feed(b"\x1b[13;28H\x1b[0;37;1m\x1b[27mPower Cy")
    screen.feed(b"cle     ")
    assert screen.selection == "Power Cycle"
    screen.feed(b"\x1b[14;28H\x1b[27m\x1b[0;31;2mSave C64 Memory ")
    assert screen.selection == "Power Cycle"


def test_choose_walks_to_power_cycle_by_the_highlight(ult):
    with ult.client().menu() as menu:
        menu.choose(POWER_CYCLE)
    assert ult.keys == ["F1", "RIGHT", "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"]
    assert ult.chosen == ["Power Cycle"]


def test_choose_walks_an_elite_2_s_own_menu_to_power_cycle():
    u = FakeUltimate(firmware="3.14d").start()
    try:
        with u.client().menu() as menu:
            menu.choose(POWER_CYCLE)
        assert u.keys == ["F5", "DOWN", "RIGHT", "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"]
        assert u.chosen == ["Power Cycle"]
    finally:
        u.stop()


@pytest.mark.parametrize("fake, why", [
    ({"power_items": ["Reset C64", "Reboot C64", "Power OFF", "Save C64 Memory"]}, "the menu has no 'Power Cycle'"),
    ({"f1_opens": False}, "F1 opened no menu"),
])
def test_a_menu_that_is_not_the_one_expected_is_refused_and_closed(fake, why):
    """No Enter on whatever sits where Power Cycle should be, and the menus
    the walk opened are closed again."""
    u = FakeUltimate(**fake).start()
    try:
        with pytest.raises(MenuError, match=why):
            with u.client().menu() as menu:
                menu.choose(POWER_CYCLE)
        assert "ENTER" not in u.keys and u.chosen == []
        assert u.keys.count("LEFT") == (2 if "power_items" in fake else 0)
    finally:
        u.stop()


# -- REST ------------------------------------------------------------------------------------

class _Tr:
    def __init__(self):
        self.resets = 0

    def external_reset(self):
        self.resets += 1


def test_rest_calls_and_their_failures():
    tr = _Tr()
    u = FakeUltimate(tr=tr).start()
    try:
        c = u.client()
        assert c.info()["firmware_version"] == "1.1.0" and c.answers()
        c.reset()
        assert tr.resets == 1 and ("PUT", "/v1/machine:reset") in u.calls
        with pytest.raises(U64Error, match="HTTP 404") as refused:
            c._request("GET", "/v1/machine:input")
        assert refused.value.answered
        u.up = False
        assert not c.answers()
        with pytest.raises(U64Error, match="does not answer") as quiet:
            c.info()
        assert not quiet.value.answered
    finally:
        u.stop()


def test_read_memory_is_the_ultimate_s_own_dma_read_of_the_c64():
    """``machine:readmem`` answers the bytes as a binary attachment, whatever
    image the TR runs; the client checks the address and the length first
    and the count of bytes that came back."""
    u = FakeUltimate().start()
    try:
        c = u.client()
        u.memory[0xC000:0xC008] = bytes([0x20, 0x01, 0xF3, 0x0D, 0x00, 0xF9, 0x06, 0x00])
        assert c.read_memory(0xC000, 8) == bytes([0x20, 0x01, 0xF3, 0x0D, 0x00, 0xF9, 0x06, 0x00])
        assert c.read_memory(0xFFFF, 1) == bytes(1) and ("GET", "/v1/machine:readmem") in u.calls
        for address, length in ((0x10000, 1), (0xFFFF, 2), (0xC000, 0)):
            with pytest.raises(ValueError, match="outside"):
                c.read_memory(address, length)
    finally:
        u.stop()

def test_a_password_goes_with_every_call_and_to_the_telnet_prompt():
    u = FakeUltimate(password="sesame").start()
    try:
        bare = u.client()
        bare.password = None
        with pytest.raises(U64Error, match="HTTP 403"):
            bare.info()
        with pytest.raises(MenuError, match="u64_password"):
            bare.menu()
        c = u.client()
        assert c.info()["product"] == "C64 Ultimate"
        with c.menu() as menu:
            menu.choose(POWER_CYCLE)
        assert u.chosen == ["Power Cycle"]
    finally:
        u.stop()


def test_system_mode_is_read_and_set_through_the_configs_api(ult):
    """The item as firmware 1.1.0 describes it; the PUT takes the value as a
    query argument; only PAL and NTSC are ever set, refused before any call."""
    c = ult.client()
    assert c.system_mode() == "NTSC"
    item = c.config_item(*SYSTEM_MODE)
    assert item["values"][:2] == ["PAL", "NTSC"] and item["default"] == "PAL"
    c.set_system_mode("pal")
    assert ult.system_mode == "PAL" and ult.mode_sets == ["PAL"]
    assert ("PUT", "/v1/configs/U64 Specific Settings/System Mode") in ult.calls
    with pytest.raises(ValueError, match="PAL or NTSC"):
        c.set_system_mode("PAL-60")
    assert ult.mode_sets == ["PAL"]
    with pytest.raises(U64Error, match="did not describe the item"):
        c.config_item("U64 Specific Settings", "No Such Item")
    with pytest.raises(U64Error, match="HTTP 404"):
        c.config_item("Drive C Settings", "Drive")


def test_a_firmware_without_the_configs_route_is_refused_with_the_code():
    u = FakeUltimate(configs=False).start()
    try:
        with pytest.raises(U64Error, match="HTTP 404") as e:
            u.client().set_system_mode("PAL")
        assert e.value.answered and u.system_mode == "NTSC"
    finally:
        u.stop()


# -- the power backend ------------------------------------------------------------------------

def test_the_backend_checks_cycles_and_powers_off(ult):
    power = U64Power(ult.client())
    assert power.check() == "on" and power.identity["fw"] == "1.1.0"
    power.cycle(5.0)
    assert ult.chosen == ["Power Cycle"] and not ult.up
    assert power.wait_up(2.0)
    power.identity = {}
    power.off_latched()
    assert not ult.client().answers() and power.identity["fw"] == "1.1.0"
    with pytest.raises(PowerUnavailable, match="off already"):
        power.off_latched()
    with pytest.raises(PowerUnavailable, match="presses its power button"):
        power.on()
    ult.press_power_button()
    power.on()
    with pytest.raises(PowerUnavailable, match="no held power off"):
        power.off()


def test_the_check_needs_the_telnet_menu_a_cycle_goes_through():
    u = FakeUltimate(telnet=False).start()
    try:
        with pytest.raises(PowerUnavailable, match="Telnet Service"):
            U64Power(u.client()).check()
    finally:
        u.stop()


def test_the_password_stays_out_of_the_rig_s_repr():
    rig = Rig(id="r", u64_url="http://u64.invalid", u64_password="sesame")
    assert "sesame" not in repr(rig) and "u64_password" not in repr(rig)


def test_a_power_cycle_the_ultimate_ignores_fails(monkeypatch):
    import treadmill.station.power as power_module

    monkeypatch.setattr(power_module, "U64_DOWN_S", 0.5)
    u = FakeUltimate(ignores_power=True).start()
    try:
        with pytest.raises(PowerUnavailable, match="never went down"):
            U64Power(u.client()).cycle(5.0)
    finally:
        u.stop()


def test_the_fake_s_power_cycle_stays_down_longer_than_a_wait_looks_away(ult):
    """``U64.wait()`` looks every ``poll`` s, and the fake's REST was down
    0.2 s on its fast clock: a cycle could come back between two looks and
    read as never having gone down (``test_treadmill_power_on_a_c64u_station``,
    about one run in twelve)."""
    poll = inspect.signature(U64.wait).parameters["poll"].default
    client = ult.client()
    ult.power_cycle()
    t0 = time.monotonic()
    while client.answers() and time.monotonic() - t0 < 5:
        time.sleep(0.005)
    down = time.monotonic()
    while not client.answers() and time.monotonic() - down < 5:
        time.sleep(0.005)
    assert time.monotonic() - down > poll


def test_a_u64_backend_needs_the_rig_s_address(tmp_path):
    with pytest.raises(PowerUnavailable, match="u64_url"):
        make_power(PowerSpec(backend="u64"), rig=Rig(id="r"))
    assert isinstance(make_power(PowerSpec(backend="u64"), rig=Rig(id="r", u64_url="http://u64.invalid")), U64Power)
    (tmp_path / "rigs").mkdir()
    (tmp_path / "rigs" / "r.toml").write_text('id = "r"\n[power]\nbackend = "u64"\n', encoding="utf-8")
    from treadmill.station.config import load_rig
    with pytest.raises(ConfigError, match="u64_url"):
        load_rig("r", tmp_path)


# -- a C64U station ----------------------------------------------------------------------------

STATION = ('id = "u"\nrig = "rigU"\n[machine]\nid = "c64u"\nmodel = "C64U"\nregion = "switchable"\n'
           '[tr]\nuid = "19277260"\n')
FIXED = STATION.replace('id = "u"', 'id = "ufixed"').replace('region = "switchable"', 'region = "NTSC"')
RIG = 'id = "rigU"\nu64_url = "http://u64.invalid"\n[capture]\ndevice = 0\n[power]\nbackend = "u64"\n'


@pytest.fixture
def u64_lab(lab: Path) -> Path:  # noqa: F811
    data = lab / "data"
    (data / "rigs" / "rigU.toml").write_text(RIG, encoding="utf-8")
    (data / "stations" / "u.toml").write_text(STATION, encoding="utf-8")
    (data / "stations" / "ufixed.toml").write_text(FIXED, encoding="utf-8")
    return lab


def _open(ultimate_up: bool = True, station: str = "u", **ultimate):
    """The station with the fake TeensyROM and a fake Ultimate it sits in;
    ``ultimate`` goes to the fake."""
    fake, stream = start_fake_board()
    u = FakeUltimate(tr=fake, **ultimate).start()
    u.up = ultimate_up
    board = Board.open(load_station(station), link_factory=lambda: Link(stream),
                       power_factory=lambda: U64Power(u.client()), u64_factory=u.client)
    board.close_hooks.append(u.stop)
    board.reconnect_hook = lambda: Link(fake.host_stream)
    return board, fake, u


def test_a_c64u_station_has_its_rest_reset_and_power(u64_lab):
    board, _, u = _open()
    try:
        assert board.station.has("c64u", "u64_api", "ext_reset", "power", "reset_sense", "region_switch")
        assert board.u64_info["firmware_version"] == "1.1.0" and board.power_state == "on"
        board.ext_reset()
        board.wait_for_menu(5.0)
        assert ("PUT", "/v1/machine:reset") in u.calls
        assert "Button detected" in board.link.stream.tap.all().decode("latin-1")
        meta = describe_station(board)
        assert meta["u64"] == {"open": True, "product": "C64 Ultimate", "fw": "1.1.0", "fpga": "122",
                               "core": "1.49", "problem": None, "settings": None, "keys": False,
                               "keys_problem": board.u64_input_problem}
        assert "invalid" not in json.dumps(meta)
    finally:
        board.close()


def test_a_deaf_tr_plus_in_a_c64u_comes_back_through_the_rest_reset(u64_lab):
    board, fake, _ = _open()
    try:
        reboots = []
        board.reboot_hook = lambda: reboots.append("reboot")
        fake.deaf = True
        board.events.feed(b"Loading IO handler: TR_BASIC\r\n")
        board.ensure_menu()
        assert board.recoveries == ["ext-reset"] and reboots == []
    finally:
        board.close()


def test_a_power_cycle_through_the_ultimate_s_menu(u64_lab):
    board, _, u = _open()
    try:
        timings = board.power_cycle()
        assert u.chosen == ["Power Cycle"] and board.power.cut_at is not None
        assert set(timings) == {"off_s", "left_usb_s", "usb_back_s", "menu_s"}
        assert all(v is not None and v >= 0 for v in timings.values())
        assert board.u64 is not None and u.up and board.recoveries == []
        board.link.ping()
    finally:
        board.close()


def test_the_ladder_climbs_to_the_ultimate_s_power_cycle(u64_lab):
    board, _, u = _open()
    try:
        def fails() -> None:
            raise LinkError("no answer")
        board._rung_reset = fails
        board.ext_reset = fails
        board.link.stream.close()
        board.ensure_menu()
        assert board.recoveries == ["power-cycle"] and u.chosen == ["Power Cycle"]
        board.link.ping()
    finally:
        board.close()


def test_an_ultimate_that_does_not_answer_takes_its_caps_away(u64_lab):
    board, _, _ = _open(ultimate_up=False)
    try:
        assert not board.station.has("u64_api") and not board.station.has("ext_reset")
        assert not board.station.has("region_switch")
        assert not board.station.has("power") and board.power_problem and board.u64_problem
        with pytest.raises(NotAllowed, match="C64 Ultimate: .*does not answer"):
            board.ext_reset()
        with pytest.raises(NotAllowed, match=r"lacks region_switch \(C64 Ultimate: .*does not answer"):
            set_standard(board, "PAL")
    finally:
        board.close()


# -- the video standard: System Mode over REST -------------------------------------------------

def test_a_c64u_station_switches_its_standard_by_system_mode_and_a_rest_reset(u64_lab):
    """The PUT, then the reset a TR+ senses, then the banner: the standard
    is what the TR measured, not what the Ultimate was told."""
    board, _, u = _open()
    try:
        assert board.station.has("region_switch") and board.station.standard == "NTSC"
        said = []
        assert set_standard(board, "pal", log=said.append) is True
        assert board.station.standard == "PAL" and board.banner.video == "PAL"
        assert u.mode_sets == ["PAL"] and u.system_mode == "PAL"
        put, reset = ("PUT", "/v1/configs/U64 Specific Settings/System Mode"), ("PUT", "/v1/machine:reset")
        assert u.calls.index(put) < u.calls.index(reset)
        assert "Button detected" in board.link.stream.tap.all().decode("latin-1")
        assert any("[u64] System Mode set to PAL" in line for line in said), said
        assert set_standard(board, "PAL") is False and u.mode_sets == ["PAL"]       # already there
        assert set_standard(board, "NTSC") is True and board.station.standard == "NTSC"
        assert u.mode_sets == ["PAL", "NTSC"] and u.calls.count(reset) == 2
        assert describe_station(board)["standard"] == "NTSC"
    finally:
        board.close()


def test_a_plain_tr_in_a_c64u_resets_the_c64_itself_after_system_mode(u64_lab):
    """Without reset sensing a REST reset would leave the TR in its handler,
    so the TR's own reset follows the PUT, and it measures the standard again."""
    board, _, u = _open()
    try:
        board.mask({"reset_sense", "dma", "screen_dma"})
        resets = []
        reset = board.reset
        board.reset = lambda **kw: (resets.append(1), reset(**kw))
        assert set_standard(board, "PAL") is True
        assert resets == [1] and ("PUT", "/v1/machine:reset") not in u.calls
        assert board.station.standard == "PAL" and u.system_mode == "PAL"
    finally:
        board.close()


def test_a_system_mode_the_c64_does_not_follow_fails_by_the_banner(u64_lab):
    board, _, u = _open(ignores_mode=True)
    try:
        with pytest.raises(RegionError, match="System Mode PAL left the C64 in NTSC") as e:
            set_standard(board, "PAL")
        assert "the Ultimate reports System Mode NTSC" in str(e.value)
        assert u.mode_sets == ["PAL"] and board.station.standard == "NTSC"
    finally:
        board.close()


def test_a_c64u_whose_region_is_fixed_has_no_region_switch(u64_lab):
    board, _, u = _open(station="ufixed")
    try:
        assert board.station.has("c64u", "u64_api", "ext_reset") and not board.station.has("region_switch")
        with pytest.raises(NotAllowed, match=r'lacks region_switch \(its region is "NTSC", not "switchable"'):
            set_standard(board, "PAL")
        assert u.mode_sets == []
    finally:
        board.close()


def test_a_power_cycle_puts_the_run_s_region_back_on_a_c64u(u64_lab):
    """A Power Cycle brings back the System Mode saved in flash; the run's
    --region is set again once the menu is back, as on a Kawari."""
    board, _, u = _open()
    try:
        assert set_standard(board, "PAL") is True
        board.region = "PAL"
        board.power_cycle()
        assert u.chosen == ["Power Cycle"] and u.mode_sets == ["PAL", "PAL"]
        assert u.system_mode == "PAL" and board.station.standard == "PAL" and board.banner.video == "PAL"
    finally:
        board.close()


def test_run_region_both_on_a_c64u_station_is_pal_then_ntsc(u64_lab, capsys):
    code = main(["run", "--station", "u", "--region", "both", "--reports", str(u64_lab / "reports"), "--json",
                 "--", "-k", "test_identity", *QUIET])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    runs = json.loads(out)["runs"]
    assert [r["station"]["standard"] for r in runs] == ["PAL", "NTSC"]
    assert all(r["summary"] == {"passed": 1} for r in runs), runs
    assert all("region_switch" in r["station"]["caps"] for r in runs)


def test_the_region_hardware_test_passes_on_a_c64u_without_a_keyboard_board(u64_lab, capsys):
    code = main(["run", "--station", "u", "--tests", "tests/keyboard/test_region_switch.py", "--reports",
                 str(u64_lab / "reports"), "--json", "--", *QUIET])
    out, _ = capsys.readouterr()
    run = json.loads(out)
    assert code == EXIT_OK and run["summary"] == {"passed": 1}, run["tests"]


def test_run_region_on_a_c64u_whose_region_is_fixed_stops_with_the_reason(u64_lab, capsys):
    code = main(["run", "--station", "ufixed", "--region", "PAL", "--reports", str(u64_lab / "reports"), "--json",
                 "--", "-k", "test_identity", *QUIET])
    out, err = capsys.readouterr()
    assert code == 2, err
    assert 'lacks region_switch (its region is "NTSC", not "switchable")' in json.loads(out)["aborted"]


def test_treadmill_power_on_a_c64u_station(u64_lab, capsys):
    assert main(["power", "--station", "u", "status"]) == EXIT_OK
    assert "the C64 Ultimate's own power control, on, fw 1.1.0" in capsys.readouterr().out
    assert main(["power", "--station", "u", "cycle", "--json"]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["power"] == {"backend": "u64", "on": True, "state": "on", "problem": None, "fw": "1.1.0",
                            "product": "C64 Ultimate"}
    assert out["timings"]["menu_s"] is not None
    assert main(["power", "--station", "u", "off", "--latch", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"station": "u", "backend": "u64", "fw": "1.1.0", "power": "off",
                                                   "latched": True}
    assert main(["power", "--station", "u", "off", "--latch"]) == EXIT_OK
    assert "a person presses its power button" in capsys.readouterr().out
    assert main(["power", "--station", "u", "on"]) == EXIT_OK


class _PipeSerial:
    """pyserial's port over the fake board's pipe, as a TR's COM port is
    once nothing holds the board."""

    def __init__(self, stream):
        self._s = stream

    @property
    def in_waiting(self):
        return len(self._s._buf)

    def read(self, n):
        import serial
        data = self._s.read(n, 0.1)
        if not data and self._s.ended:
            raise serial.SerialException("ClearCommError failed: the device is gone")
        return data

    def write(self, data):
        self._s.write(data)

    def flush(self):
        pass

    def close(self):
        pass


def _tr_in_a_c64u_on_the_real_open_path(monkeypatch):
    """The fake TR+ in a fake C64 Ultimate, opened as a real board is, over a
    monkeypatched pyserial. While ``silent`` it is held as an extension host
    holds it (MPE and SIDHost, 2026-12-10): its port stays on USB and an
    open of it waits on usbser.sys for minutes (backlog 63). Returns the fake
    board, the fake Ultimate, the serial opens tried (True for one while
    held) and the event that lets a held open fail."""
    import serial

    import treadmill.board as board_module
    import treadmill.link.discover as discover
    import treadmill.station.power as power_module
    monkeypatch.delenv("TREADMILL_FAKE_BOARD")              # the real open path, over the monkeypatched pyserial
    fake, _ = start_fake_board()
    u = FakeUltimate(tr=fake).start()
    monkeypatch.setattr(power_module, "U64", lambda url, password=None: u.client())
    monkeypatch.setattr(board_module, "U64", lambda url, password=None: u.client())
    uid = load_station("u").tr.uid
    seen = [fake.host_stream]

    def listed() -> list[tuple[str, str]]:
        # The fake Ultimate keeps its TR off for 0.07 s, less than the USB watch's poll: a stream that ended since
        # the last listing is a board that was gone, as cycle_power's own fake path counts it.
        if seen[0].ended:
            seen[0] = fake.host_stream
            return []
        return [("COM7", f"TEENSYROM-SERIAL-{uid}")] if fake.powered else []
    monkeypatch.setattr(discover, "list_teensyrom_ports", listed)
    gone, opens = threading.Event(), []

    def opened(port, *args, **kwargs):
        opens.append(fake.silent)
        if fake.silent:                                     # usbser.sys waiting 30 s on each request
            gone.wait(30)
            raise serial.SerialException(f"could not open port '{port}': OSError(22, 'The semaphore timeout')")
        return _PipeSerial(fake.host_stream)
    monkeypatch.setattr(serial, "Serial", opened)
    return fake, u, opens, gone


def _held_tr_in_a_c64u(monkeypatch):
    fake, u, opens, gone = _tr_in_a_c64u_on_the_real_open_path(monkeypatch)
    fake.silent = True                                      # the extension host: nothing answers on USB
    return u, opens, gone


def test_power_status_on_a_c64u_whose_tr_port_will_not_open(u64_lab, monkeypatch, capsys):
    """``power status`` is how to see that a cycle can recover a held TR+,
    and it opened the station first: on that board it failed, exit 4 after
    the open's 5 s, without naming the power control. It now opens nothing
    on the TR and says whether the board is on USB."""
    u, opens, gone = _held_tr_in_a_c64u(monkeypatch)
    try:
        code = main(["power", "--station", "u", "status", "--json"])
    finally:
        gone.set()
        u.stop()
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    assert opens == [], "nothing on the TR opened"
    assert json.loads(out) == {"power": {"backend": "u64", "on": True, "state": "on", "problem": None, "fw": "1.1.0",
                                         "product": "C64 Ultimate"}, "ok": True, "tr_on_usb": True}
    assert u.chosen == [], "nothing switched"


def test_power_cycle_on_a_c64u_whose_tr_port_will_not_open(u64_lab, monkeypatch, capsys):
    """An extension host holding the TR+ in a C64 Ultimate (MPE, 2026-12-10).
    ``power cycle`` opened the station first and hung there with nothing
    printed; it now cycles without opening the port, and opens it once the
    board is back at its menu."""
    u, opens, gone = _held_tr_in_a_c64u(monkeypatch)
    result = {}
    t = threading.Thread(target=lambda: result.update(
        code=main(["power", "--station", "u", "cycle", "--json"])), daemon=True)
    try:
        t.start()
        t.join(30)
        assert not t.is_alive(), f"power cycle still running after 30 s; serial opens so far: {opens}"
    finally:
        gone.set()
        t.join(10)
        u.stop()
    out, err = capsys.readouterr()
    assert result["code"] == EXIT_OK, err
    assert u.chosen == ["Power Cycle"] and opens and not any(opens), "no open while the extension held the board"
    timings = json.loads(out)["timings"]
    assert all(v is not None and v >= 0 for v in timings.values()), timings
    assert "the TeensyROM is on USB; cutting the power without opening it" in err


def test_power_cycle_opens_again_when_minimalboot_hands_over(u64_lab, monkeypatch, capsys):
    """A TR+ powers up in MinimalBoot, which starts the main image with its
    USB gone for about 0.2 s. The cycle opened the station as soon as the
    board was back on USB, and the open's probe met the hand-over: "the
    connection to the board closed", exit 4 (the Kawari C64, registry 002b,
    on a mains relay, 2026-12-11). It now opens it again once the board is
    back."""
    import serial
    fake, u, opens, gone = _tr_in_a_c64u_on_the_real_open_path(monkeypatch)
    restart, opened, armed = fake.usb_restart, serial.Serial, []

    def powered_up(delay=0.3):
        armed.append(True)                                  # this boot is MinimalBoot's
        restart(delay)

    def handing_over(port, *args, **kwargs):
        raw = opened(port, *args, **kwargs)
        if armed:                                           # the main image starts as the host opens the port:
            armed.clear()                                   # this stream ends now, the next comes 0.2 s later
            fake.end.close()
            restart(0.2)
        return raw
    fake.usb_restart = powered_up
    monkeypatch.setattr(serial, "Serial", handing_over)
    result = {}
    t = threading.Thread(target=lambda: result.update(
        code=main(["power", "--station", "u", "cycle", "--json"])), daemon=True)
    try:
        t.start()
        t.join(30)
        assert not t.is_alive(), "power cycle still running after 30 s"
    finally:
        gone.set()
        t.join(10)
        u.stop()
    out, err = capsys.readouterr()
    assert result["code"] == EXIT_OK, err
    assert len(opens) == 2, opens
    assert json.loads(out)["timings"]["menu_s"] is not None


def test_power_on_says_a_person_switches_a_c64u_on(u64_lab, monkeypatch, capsys):
    import treadmill.session as session_module

    def off_ultimate(station, tr=None):
        u = FakeUltimate(tr=tr).start()
        u.up = False
        return u
    monkeypatch.setattr(session_module, "fake_ultimate", off_ultimate)
    assert main(["power", "--station", "u", "on"]) == EXIT_FAILED
    assert U64_ON_BY_HAND.split(":")[0] in capsys.readouterr().err
